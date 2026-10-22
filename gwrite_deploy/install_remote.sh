#!/bin/bash
set -Eeuo pipefail

PACKAGE=/tmp/gwrite_k230_deploy_20261017.tar.gz
STAGE="/opt/.gwrite-stage-$$"
GWRITE_BACKUP="/opt/gwrite.backup-$$"
MENU_BACKUP="/root/hexbot_task_menu.py.gwrite-backup-$$"
LOADER_BACKUP="/opt/dexarm/dexarm/gcode_loader.py.gwrite-backup-$$"
LAUNCHER_BACKUP="/usr/local/bin/gwrite.gwrite-backup-$$"
OLD_GWRITE=0
OLD_LAUNCHER=0
OLD_LOADER=0
NEW_INSTALLED=0
MENU_CHANGED=0
LOADER_CHANGED=0
LAUNCHER_CHANGED=0

rollback() {
    status=$?
    if [ "$status" -ne 0 ]; then
        if [ "$MENU_CHANGED" -eq 1 ] && [ -f "$MENU_BACKUP" ]; then
            cp -f "$MENU_BACKUP" /root/hexbot_task_menu.py
        fi
        if [ "$LOADER_CHANGED" -eq 1 ]; then
            if [ "$OLD_LOADER" -eq 1 ] && [ -f "$LOADER_BACKUP" ]; then
                cp -f "$LOADER_BACKUP" /opt/dexarm/dexarm/gcode_loader.py
            else
                rm -f /opt/dexarm/dexarm/gcode_loader.py
            fi
        fi
        if [ "$LAUNCHER_CHANGED" -eq 1 ]; then
            if [ "$OLD_LAUNCHER" -eq 1 ] && [ -f "$LAUNCHER_BACKUP" ]; then
                cp -f "$LAUNCHER_BACKUP" /usr/local/bin/gwrite
            else
                rm -f /usr/local/bin/gwrite
            fi
        fi
        if [ "$NEW_INSTALLED" -eq 1 ]; then
            rm -rf /opt/gwrite
        fi
        if [ "$OLD_GWRITE" -eq 1 ] && [ -d "$GWRITE_BACKUP" ]; then
            mv "$GWRITE_BACKUP" /opt/gwrite
        fi
        systemctl restart hexbot-task-ui.service || true
    fi
    if [ -d "$STAGE" ]; then
        rm -rf "$STAGE"
    fi
    exit "$status"
}
trap rollback EXIT

test -f "$PACKAGE"
mkdir -p "$STAGE"
tar -xzf "$PACKAGE" --strip-components=1 -C "$STAGE"
cd "$STAGE"
g++ -std=c++17 -O2 -pthread bin/GwriteCli.cpp src/hanzi.cpp -o bin/gwrite-gcode
chmod 0755 bin/gwrite-gcode
/usr/bin/python3 -c 'import ast,pathlib; ast.parse(pathlib.Path("bin/gwrite.py").read_text(encoding="utf-8")); ast.parse(pathlib.Path("hexbot_task_menu.py").read_text(encoding="utf-8")); ast.parse(pathlib.Path("dexarm/gcode_loader.py").read_text(encoding="utf-8"))'
/usr/bin/python3 bin/gwrite.py --list

if [ -e /opt/gwrite ]; then
    mv /opt/gwrite "$GWRITE_BACKUP"
    OLD_GWRITE=1
fi
mv "$STAGE" /opt/gwrite
NEW_INSTALLED=1
if [ -f /root/hexbot_task_menu.py ]; then
    cp -p /root/hexbot_task_menu.py "$MENU_BACKUP"
fi
cp /opt/gwrite/hexbot_task_menu.py /root/.hexbot_task_menu.py.new-$$
mv /root/.hexbot_task_menu.py.new-$$ /root/hexbot_task_menu.py
MENU_CHANGED=1
if [ -f /opt/dexarm/dexarm/gcode_loader.py ]; then
    cp -p /opt/dexarm/dexarm/gcode_loader.py "$LOADER_BACKUP"
    OLD_LOADER=1
fi
install -D -m 0644 /opt/gwrite/dexarm/gcode_loader.py /opt/dexarm/dexarm/.gcode_loader.py.new-$$
mv /opt/dexarm/dexarm/.gcode_loader.py.new-$$ /opt/dexarm/dexarm/gcode_loader.py
LOADER_CHANGED=1
if [ -e /usr/local/bin/gwrite ]; then
    cp -p /usr/local/bin/gwrite "$LAUNCHER_BACKUP"
    OLD_LAUNCHER=1
fi
install -m 0755 /opt/gwrite/gwrite-launcher /usr/local/bin/gwrite
LAUNCHER_CHANGED=1

if systemctl is-active --quiet hexbot-task-ui.service; then
    systemctl restart hexbot-task-ui.service
    sleep 2
    if ! systemctl is-active --quiet hexbot-task-ui.service; then
        journalctl -u hexbot-task-ui.service -n 30 --no-pager || true
        exit 1
    fi
fi

trap - EXIT
printf 'Gwrite installed at /opt/gwrite\n'
printf 'Task UI service: '
systemctl is-active hexbot-task-ui.service || true
printf 'Dataset files: '
find /opt/gwrite/hanzi_data -maxdepth 1 -type f | wc -l
printf 'Dataset bytes: '
/usr/bin/python3 -c 'from pathlib import Path; p=Path("/opt/gwrite/hanzi_data"); fs=[f for f in p.iterdir() if f.is_file()]; print(sum(f.stat().st_size for f in fs))'
printf 'Build: '
if [ -x /opt/gwrite/bin/gwrite-gcode ]; then
    printf 'native generator executable\n'
else
    printf 'generator binary is missing or not executable\n' >&2
    exit 1
fi
printf 'Backups: %s %s %s\n' "$GWRITE_BACKUP" "$MENU_BACKUP" "$LAUNCHER_BACKUP"
