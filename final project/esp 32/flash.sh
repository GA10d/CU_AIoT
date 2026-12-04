#!/usr/bin/env bash
# Upload the ASL smart-home firmware to the ESP32 Feather V2 (MicroPython) and reboot it.
#
#   ./flash.sh                  auto-detect the serial port
#   ./flash.sh /dev/cu.usbserial-XXXX
#   ./flash.sh --monitor        then attach to the REPL to watch the log (Ctrl-] to exit)
set -euo pipefail

ENV_NAME="aiot"
cd "$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"

PORT="${ESP32_PORT:-}"
MONITOR=0
for arg in "$@"; do
    case "$arg" in
        --monitor|-m) MONITOR=1 ;;
        /dev/*) PORT="$arg" ;;
        *) echo "[ERROR] unknown argument: $arg" >&2; exit 1 ;;
    esac
done

MPREMOTE=""
for c in /opt/anaconda3/envs/$ENV_NAME/bin/mpremote "$HOME/anaconda3/envs/$ENV_NAME/bin/mpremote" \
         "$HOME/miniconda3/envs/$ENV_NAME/bin/mpremote" "$HOME/miniforge3/envs/$ENV_NAME/bin/mpremote"; do
    [ -x "$c" ] && { MPREMOTE="$c"; break; }
done
[ -z "$MPREMOTE" ] && command -v mpremote >/dev/null 2>&1 && MPREMOTE="$(command -v mpremote)"
[ -z "$MPREMOTE" ] && { echo "[ERROR] mpremote not found: pip install mpremote" >&2; exit 1; }

if [ -z "$PORT" ]; then
    ports=()
    for p in /dev/cu.usbserial-* /dev/cu.SLAB_USBtoUART* /dev/cu.wchusbserial* /dev/cu.usbmodem*; do
        [ -e "$p" ] && ports+=("$p")
    done
    [ ${#ports[@]} -eq 0 ] && { echo "[ERROR] no ESP32 serial port found; plug the board in" >&2; exit 1; }
    [ ${#ports[@]} -gt 1 ] && { echo "[ERROR] several serial ports, pass one:" >&2; printf '    %s\n' "${ports[@]}" >&2; exit 1; }
    PORT="${ports[0]}"
fi
owners="$(lsof -n "$PORT" 2>/dev/null | awk 'NR>1 {print $1" (pid "$2")"}' | sort -u || true)"
[ -n "$owners" ] && { echo "[ERROR] $PORT is in use by: $owners (close that serial monitor)" >&2; exit 1; }

if [ ! -f config.py ]; then
    cp config.example.py config.py
    echo "[INFO] created config.py from config.example.py"
fi

echo "[INFO] Port: $PORT"
if ! board="$("$MPREMOTE" connect "$PORT" fs ls : 2>&1)"; then
    echo "[ERROR] the board does not answer on $PORT:" >&2; echo "$board" >&2
    echo "        press RESET on the ESP32 or replug it" >&2; exit 1
fi
if grep -q '^WIFI_SSID = ""' config.py && ! grep -q 'device_config.py' <<<"$board"; then
    echo "[ERROR] no Wi-Fi settings: fill in WIFI_SSID / WIFI_PASSWORD in config.py" >&2
    exit 1
fi
if grep -q '^WIFI_SSID = ""' config.py; then
    echo "[INFO] Wi-Fi: using the network in lab 5's device_config.py on the board"
else
    echo "[INFO] Wi-Fi: $(grep '^WIFI_SSID' config.py)"
fi

files=(main.py oled.py screen.py config.py)
echo "[INFO] Uploading ${files[*]} ..."
"$MPREMOTE" connect "$PORT" fs cp "${files[@]}" :
"$MPREMOTE" connect "$PORT" reset
echo "[OK] Done, the board is restarting."
if [ "$MONITOR" -eq 1 ]; then
    exec "$MPREMOTE" connect "$PORT" repl
else
    echo "     Watch the log: ./flash.sh --monitor   (or: $MPREMOTE connect $PORT repl)"
fi
