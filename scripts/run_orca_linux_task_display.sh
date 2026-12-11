#!/usr/bin/env bash
# Invoked only under xvfb-run; no shared desktop or home is used by the WM.
set -euo pipefail
case "${3:-task}" in
  task) mode=--folder-two-run-task ;;
  stop) mode=--folder-two-run-stop ;;
  runbox) mode=--folder-runbox ;;
  file-view) mode=--folder-file-view ;;
  browser-dependency) mode=--folder-browser-dependency ;;
  run-journal) mode=--folder-run-journal ;;
  *) exit 2 ;;
esac
HOME="$2" /usr/bin/openbox > "$2/private-wm.log" 2>&1 &
wm=$!
trap 'kill "$wm" 2>/dev/null || true; wait "$wm" 2>/dev/null || true' EXIT
for i in {1..20}; do
  if /usr/bin/xprop -root _NET_SUPPORTING_WM_CHECK | grep -q 'window id # 0x'; then break; fi
  sleep .25
done
if [[ "$mode" == --folder-file-view || "$mode" == --folder-run-journal || "$mode" == --folder-browser-dependency ]]; then
  # The accessibility bus exists only inside this one disposable display/profile run.
  status=0
  HOME="$2" /usr/bin/dbus-run-session -- bash -c '
    set -euo pipefail
    if /usr/bin/gdbus call --session --dest org.a11y.Bus --object-path /org/a11y/bus \
      --method org.freedesktop.DBus.Properties.Set org.a11y.Status IsEnabled "<true>" >/dev/null 2>&1; then
      export DREAMING_SLP_CI_ATSPI=private
    else
      unset DREAMING_SLP_CI_ATSPI
    fi
    python -B -E -s -X utf8 \
      -m scripts.probe_orca_linux_runtime --electron "$3" "$1" > "$2"
  ' _ "$1" "$2/private-atspi-receipt.json" "$mode" > "$2/private-atspi-bus.log" 2>&1 || status=$?
  if [[ -s "$2/private-atspi-receipt.json" ]]; then
    cat "$2/private-atspi-receipt.json"
  else
    printf '%s\n' '{"classification":"LOCAL_PRIVATE_AT_SPI_RECEIPT_MISSING","provider":"NOT_RUN","windowsAcceptance":"NOT_RUN"}'
    status=2
  fi
  exit "$status"
else
  python -B -E -s -X utf8 -m scripts.probe_orca_linux_runtime --electron "$mode" "$1"
fi
