#!/bin/bash
# Install or update the NetumScan print server on the Raspberry Pi. Run as root from the staged directory.
set -euo pipefail
stage="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
[ "$(id -u)" -eq 0 ] || { echo "Run as root." >&2; exit 1; }

missing=()
for package in python3-pil python3-usb; do
  dpkg-query -W -f='${Status}' "$package" 2>/dev/null | grep -q "install ok installed" || missing+=("$package")
done
if [ "${#missing[@]}" -gt 0 ]; then
  apt-get update -qq
  DEBIAN_FRONTEND=noninteractive apt-get install -y -qq "${missing[@]}"
fi

id netumscan-print >/dev/null 2>&1 \
  || useradd --system --no-create-home --home-dir /nonexistent --shell /usr/sbin/nologin --groups plugdev netumscan-print

install -d -m 0755 /opt/netumscan-print-server
install -m 0644 "$stage/print_receipt.py" "$stage/print_server.py" /opt/netumscan-print-server/
install -d -m 0755 /opt/netumscan-print-server/web
install -m 0644 "$stage"/web/index.html "$stage"/web/app.css "$stage"/web/app.js "$stage"/web/service-worker.js \
  "$stage"/web/manifest.webmanifest "$stage"/web/apple-touch-icon.png /opt/netumscan-print-server/web/

install -m 0644 "$stage/60-netumscan-printer.rules" /etc/udev/rules.d/60-netumscan-printer.rules
install -m 0644 "$stage/netumscan-usblp-blacklist.conf" /etc/modprobe.d/netumscan-usblp-blacklist.conf
if lsmod | grep -q '^usblp'; then modprobe -r usblp || true; fi
udevadm control --reload-rules
udevadm trigger --subsystem-match=usb --attr-match=idVendor=0416

# The live configuration is edited on the device; only install the template when none exists.
[ -f /etc/netumscan-print-server.json ] \
  || install -m 0644 "$stage/print-server-configuration.json" /etc/netumscan-print-server.json

install -m 0644 "$stage/netumscan-print-server.service" /etc/systemd/system/netumscan-print-server.service
systemctl daemon-reload
systemctl enable --quiet netumscan-print-server.service
systemctl restart netumscan-print-server.service

for attempt in $(seq 1 30); do
  if python3 -c "import json,urllib.request; print(json.load(urllib.request.urlopen('http://127.0.0.1:8631/v1/health', timeout=3))['server_version'])" 2>/dev/null; then
    exit 0
  fi
  sleep 2
done
echo "The print server did not answer its health check." >&2
journalctl -u netumscan-print-server.service -n 30 --no-pager >&2
exit 1
