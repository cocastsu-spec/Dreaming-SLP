#!/usr/bin/env bash
# Invoked only under xvfb-run; no shared desktop or home is used by the WM.
set -euo pipefail
case "${3:-task}" in
  task) mode=--folder-two-run-task ;;
  stop) mode=--folder-two-run-stop ;;
  runbox) mode=--folder-runbox ;;
  file-view) mode=--folder-file-view ;;
  *) exit 2 ;;
esac
HOME="$2" /usr/bin/openbox > "$2/private-wm.log" 2>&1 &
wm=$!
trap 'kill "$wm" 2>/dev/null || true; wait "$wm" 2>/dev/null || true' EXIT
for i in {1..20}; do
  if /usr/bin/xprop -root _NET_SUPPORTING_WM_CHECK | grep -q 'window id # 0x'; then break; fi
  sleep .25
done
python -B -E -s -X utf8 -m scripts.probe_orca_linux_runtime --electron "$mode" "$1"
