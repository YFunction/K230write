"""Keep K230 online: WHU-WLAN first, YFunction as fallback.

Runs as root under systemd. Wi-Fi associations are managed by netplan's
wpa_supplicant instance; this process selects its existing network profiles.
The web service starts only after an external HTTPS request succeeds.
"""

import json
import logging
import os
import subprocess
import time
import urllib.request

try:
    from wifi_provision import ProvisioningBusy, WifiError, ensure_saved_profile, linked, wifi_lock
except ModuleNotFoundError as exc:
    if exc.name != "wifi_provision":
        raise
    from network_setup.wifi_provision import ProvisioningBusy, WifiError, ensure_saved_profile, linked, wifi_lock


INTERFACE = "wlan0"
CAMPUS_SSIDS = ("WHU-STU", "WHU-WLAN", "WHU-WLAN-5G")
FALLBACK_SSID = "YFunction"
CHECK_URL = "https://example.com/"
CONFIG_PATH = "/etc/k230-network.json"
PORTAL_SCRIPT = "/root/whu_portal_login.py"
SERVER_UNIT = "writeapi-web.service"
POLL_SECONDS = 60
LOGIN_RETRY_SECONDS = 600

logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s")
log = logging.getLogger("k230-network")


def command(*args, timeout=12):
    result = subprocess.run(args, text=True, capture_output=True, timeout=timeout)
    if result.returncode:
        raise RuntimeError(f"{' '.join(args[:2])} failed: {result.stderr.strip() or result.stdout.strip()}")
    return result.stdout.strip()


def wpa(*args):
    return command("/usr/sbin/wpa_cli", "-i", INTERFACE, *args)


def status():
    fields = {}
    for line in wpa("status").splitlines():
        if "=" in line:
            key, value = line.split("=", 1)
            fields[key] = value
    return fields


def network_ids():
    result = {}
    for line in wpa("list_networks").splitlines()[1:]:
        parts = line.split("\t")
        if len(parts) >= 2:
            result[parts[1]] = parts[0]
    return result


def visible(ssid):
    # A current association remains useful if a scan fails transiently.
    if status().get("ssid") == ssid:
        return True
    with wifi_lock():
        wpa("scan")
    time.sleep(5)
    for line in wpa("scan_results").splitlines()[1:]:
        parts = line.split("\t", 4)
        if len(parts) == 5 and parts[4] == ssid:
            return True
    return False


def associate(ssid, wait_seconds=35, profile_id=None):
    with wifi_lock():
        current = status()
        network = profile_id if profile_id is not None else network_ids().get(ssid)
        if network is None:
            raise RuntimeError(f"No wpa_supplicant profile for {ssid}")
        if linked(current) and current.get("ip_address"):
            return current.get("id") == network
        if not linked(current) or current.get("id") != network:
            answer = wpa("select_network", network)
            if answer != "OK":
                raise RuntimeError(f"Could not select {ssid}: {answer}")
    deadline = time.monotonic() + wait_seconds
    while time.monotonic() < deadline:
        with wifi_lock():
            current = status()
        if linked(current) and current.get("ip_address"):
            return current.get("id") == network
        time.sleep(2)
    log.warning("%s did not associate and obtain IPv4 within %s seconds", ssid, wait_seconds)
    return False


def internet_ok():
    try:
        request = urllib.request.Request(CHECK_URL, headers={"User-Agent": "K230-network-check/1"})
        with urllib.request.urlopen(request, timeout=10) as response:
            return response.status == 200
    except Exception as exc:
        log.info("External HTTPS check failed: %s", type(exc).__name__)
        return False


def portal_login(config):
    user = config.get("whu_user", "")
    password = config.get("whu_password", "")
    if not user or not password:
        log.warning("WHU credentials are missing")
        return False
    env = os.environ.copy()
    env.update(WHU_USER=user, WHU_PASS=password)
    try:
        result = subprocess.run(
            ["/usr/bin/python3", PORTAL_SCRIPT], env=env, text=True,
            capture_output=True, timeout=90,
        )
    except subprocess.TimeoutExpired:
        log.warning("WHU portal login timed out")
        return False
    # The portal script has no secret-bearing diagnostic output, but only emit
    # a status here to keep future portal response changes out of the journal.
    log.info("WHU portal login exit status: %s", result.returncode)
    return result.returncode == 0 and internet_ok()


def server_running():
    return subprocess.run(["/usr/bin/systemctl", "is-active", "--quiet", SERVER_UNIT]).returncode == 0


def set_server(online):
    running = server_running()
    if online and not running:
        log.info("Network verified; starting %s", SERVER_UNIT)
        command("/usr/bin/systemctl", "start", SERVER_UNIT, timeout=30)
    elif not online and running:
        log.warning("No verified network; stopping %s", SERVER_UNIT)
        command("/usr/bin/systemctl", "stop", SERVER_UNIT, timeout=30)


def main():
    with open(CONFIG_PATH, encoding="utf-8") as stream:
        config = json.load(stream)
    campus_retry_at = {}
    while True:
        online = False
        selected = None
        try:
            current = status()
            current_ssid = current.get("ssid")
            # Keep an associated link while the portal or HTTPS probe is
            # temporarily unavailable. Selecting another wpa profile here
            # disconnects Tailscale and can strand the board on an absent AP.
            if (current.get("wpa_state") == "COMPLETED"
                    and current.get("ip_address")):
                selected = current_ssid
                online = internet_ok()
                if (not online and current_ssid in CAMPUS_SSIDS
                        and time.monotonic() >= campus_retry_at.get(current_ssid, 0)):
                    online = portal_login(config)
                    if not online:
                        campus_retry_at[current_ssid] = time.monotonic() + LOGIN_RETRY_SECONDS
                if online:
                    set_server(True)
                else:
                    log.warning("Keeping associated %s while Internet is unavailable", current_ssid)
                log.info("Network result: %s", selected if online else "linked/offline")
                time.sleep(POLL_SECONDS)
                continue
            with wifi_lock():
                try:
                    saved = ensure_saved_profile()
                except WifiError as exc:
                    log.warning("%s", exc)
                    saved = None
            if saved and associate(saved[0], profile_id=saved[1]):
                online = internet_ok()
                if online:
                    set_server(True)
                log.info("Network result: saved Wi-Fi")
                time.sleep(POLL_SECONDS)
                continue
            for campus_ssid in CAMPUS_SSIDS:
                if time.monotonic() < campus_retry_at.get(campus_ssid, 0):
                    continue
                if not visible(campus_ssid):
                    continue
                log.info("%s visible; checking association and login", campus_ssid)
                if not associate(campus_ssid):
                    # Radio/AP failures should be retried on the next cycle.
                    continue
                if internet_ok() or portal_login(config):
                    online, selected = True, campus_ssid
                    break
                campus_retry_at[campus_ssid] = time.monotonic() + LOGIN_RETRY_SECONDS
                log.warning("%s failed; retrying in %s seconds", campus_ssid, LOGIN_RETRY_SECONDS)
            if not online:
                log.info("Checking fallback network %s", FALLBACK_SSID)
                if visible(FALLBACK_SSID) and associate(FALLBACK_SSID) and internet_ok():
                    online, selected = True, FALLBACK_SSID
            with wifi_lock():
                current = status()
                if online or not (linked(current) and current.get("ip_address")):
                    set_server(online)
            log.info("Network result: %s", selected if online else "offline")
        except ProvisioningBusy:
            time.sleep(2)
            continue
        except Exception:
            log.exception("Network cycle failed")
            try:
                set_server(False)
            except Exception:
                log.exception("Could not stop server")
        time.sleep(POLL_SECONDS)


if __name__ == "__main__":
    main()
