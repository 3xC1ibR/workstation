#!/bin/bash
# Deploy the NetumScan print server from this skill source to the Raspberry Pi over SSH.
set -euo pipefail
host="${1:-bedside-printer}"
skill="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
stage="/tmp/netumscan-print-server-deploy"
ssh "$host" "rm -rf '$stage' && mkdir -m 0700 '$stage'"
scp -q "$skill/scripts/print_receipt.py" "$skill/scripts/print_server.py" \
  "$skill/deploy/install_print_server.sh" "$skill/deploy/netumscan-print-server.service" \
  "$skill/deploy/60-netumscan-printer.rules" "$skill/deploy/netumscan-usblp-blacklist.conf" \
  "$skill/deploy/print-server-configuration.json" "$host:$stage/"
scp -q -r "$skill/scripts/web" "$host:$stage/"
ssh "$host" "sudo bash '$stage/install_print_server.sh' && rm -rf '$stage'"
