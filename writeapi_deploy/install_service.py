"""Run on the K230 as root after bundle.zip is received."""

from pathlib import Path
from zipfile import ZipFile
import pwd
import shutil
import subprocess


root = Path('/opt/writeapi')
archive = Path('/tmp/bundle.zip')
if not archive.is_file():
    raise SystemExit('Missing /tmp/bundle.zip')

try:
    pwd.getpwnam('writeapi')
except KeyError:
    subprocess.run(
        ['useradd', '--system', '--home', str(root), '--shell', '/usr/sbin/nologin', 'writeapi'],
        check=True,
    )

root.mkdir(parents=True, exist_ok=True)
with ZipFile(archive) as bundle:
    bundle.extractall(root)
jobs = root / 'data' / 'jobs'
jobs.mkdir(parents=True, exist_ok=True)
shutil.chown(root / 'data', user='writeapi', group='writeapi')
shutil.chown(jobs, user='writeapi', group='writeapi')
(root / 'data').chmod(0o700)
jobs.chmod(0o700)

unit = '''[Unit]
Description=K230 calligraphy web interface
After=network-online.target
Wants=network-online.target

[Service]
Type=simple
User=writeapi
Group=writeapi
WorkingDirectory=/opt/writeapi
Environment=PYTHONDONTWRITEBYTECODE=1
ExecStart=/usr/bin/python3 /opt/writeapi/web_app.py
Restart=on-failure
RestartSec=5
NoNewPrivileges=true
PrivateTmp=true
ProtectSystem=strict
ProtectHome=true
ReadWritePaths=/opt/writeapi/data

[Install]
WantedBy=multi-user.target
'''
Path('/etc/systemd/system/writeapi-web.service').write_text(unit, encoding='utf-8')
subprocess.run(['systemctl', 'daemon-reload'], check=True)
subprocess.run(['systemctl', 'enable', 'writeapi-web.service'], check=True)
print('Deployed files and enabled writeapi-web.service; start after adding .env')
