param(
    [string]$Port = 'COM6',
    [string]$Archive = (Join-Path $PSScriptRoot 'update.zip')
)

# Incremental, non-secret update over the K230 UART0 console (115200 8N1).
$bytes = [System.IO.File]::ReadAllBytes((Resolve-Path -LiteralPath $Archive))
$encoded = [Convert]::ToBase64String($bytes)
$sha = [System.Security.Cryptography.SHA256]::Create()
$hash = ([BitConverter]::ToString($sha.ComputeHash($bytes))).Replace('-', '').ToLowerInvariant()
$sha.Dispose()
$serial = [System.IO.Ports.SerialPort]::new($Port, 115200)
$serial.DtrEnable = $false
$serial.RtsEnable = $false
$serial.WriteTimeout = 5000
$serial.Open()

function Read-Until([string]$Pattern, [int]$Seconds = 12) {
    $output = ''
    $deadline = (Get-Date).AddSeconds($Seconds)
    while ((Get-Date) -lt $deadline) {
        if ($serial.BytesToRead -gt 0) {
            $output += $serial.ReadExisting()
            $clean = $output -replace '\x1b\[[0-9;?]*[ -/]*[@-~]', ''
            if ($clean -match $Pattern) { return $clean }
            if ($output.Length -gt 16000) { $output = $output.Substring($output.Length - 8000) }
        }
        Start-Sleep -Milliseconds 20
    }
    throw "Serial timeout waiting for $Pattern. Recent output: $($output.Substring([Math]::Max(0,$output.Length-500)))"
}

function Send-Command([string]$Command, [string]$Marker, [int]$Seconds = 12) {
    $serial.Write($Command + "; echo $Marker" + "`r")
    if ($Marker -eq '__ECHO_OFF__') {
        return Read-Until "(?s)$([regex]::Escape($Marker)).*$([regex]::Escape($Marker))" $Seconds
    }
    return Read-Until ([regex]::Escape($Marker)) $Seconds
}

try {
    $serial.DiscardInBuffer()
    $serial.Write("`r")
    $start = Read-Until '(?m)(login:|[#$] ?$)' 8
    if ($start -match 'login:') {
        $serial.Write("root`r")
        $null = Read-Until 'Password:' 8
        $serial.Write("root`r")
        $null = Read-Until '(?m)[#$] ?$' 10
    }
    $null = Send-Command 'stty -echo' '__ECHO_OFF__'
    $null = Send-Command 'rm -f /tmp/writeapi-update.b64 /tmp/writeapi-update.zip' '__CLEAN__'
    $chunkSize = 768
    for ($offset = 0; $offset -lt $encoded.Length; $offset += $chunkSize) {
        $part = $encoded.Substring($offset, [Math]::Min($chunkSize, $encoded.Length - $offset))
        $index = [int]($offset / $chunkSize)
        $null = Send-Command "printf '%s' '$part' >> /tmp/writeapi-update.b64" "__CHUNK_$($index)__"
        if (($index + 1) % 20 -eq 0) { Write-Host "Transferred $([Math]::Min($offset+$chunkSize,$encoded.Length)) / $($encoded.Length) base64 chars" }
    }
    $out = Send-Command 'base64 -d /tmp/writeapi-update.b64 > /tmp/writeapi-update.zip && sha256sum /tmp/writeapi-update.zip' '__HASH__' 20
    if ($out -notmatch [regex]::Escape($hash)) { throw "SHA256 mismatch. Board output: $out" }
    Write-Host "SHA256 verified: $hash"
    $out = Send-Command 'python3 -m zipfile -e /tmp/writeapi-update.zip /opt/writeapi && systemctl restart writeapi-web && systemctl is-active writeapi-web' '__DEPLOYED__' 30
    if ($out -notmatch '(?m)^active\r?$') { throw "Service did not report active: $out" }
    Write-Host 'K230 web service active after update.'
    $out = Send-Command 'sleep 3; python3 -c "import urllib.request; print(urllib.request.urlopen(\"http://127.0.0.1:8080/health\").read().decode())"' '__HEALTH__' 15
    if ($out -notmatch '"status":"ok"') { throw "Health endpoint failed: $out" }
    Write-Host 'Health endpoint returned status=ok.'
} finally {
    try { $serial.Write("stty echo`r") } catch {}
    $serial.Close()
}
