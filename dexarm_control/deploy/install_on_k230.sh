#!/bin/bash
set -e
echo '=== compile + install k230_pinmux ==='
gcc -O2 -o /usr/local/bin/k230_pinmux /opt/dexarm/tools/k230_pinmux.c
chmod +x /usr/local/bin/k230_pinmux

echo '=== install systemd service ==='
cp /opt/dexarm/deploy/dexarm-pinmux.service /etc/systemd/system/dexarm-pinmux.service
systemctl daemon-reload
systemctl enable dexarm-pinmux.service
systemctl start dexarm-pinmux.service
systemctl status dexarm-pinmux.service --no-pager | head -6

echo '=== run pinmux now ==='
/usr/local/bin/k230_pinmux

echo '=== deploy done ==='
ls -l /usr/local/bin/k230_pinmux
