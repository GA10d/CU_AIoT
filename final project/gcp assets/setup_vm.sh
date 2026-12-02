#!/usr/bin/env bash
# One-time setup of the ASL word recognition server on a GCP VM (Ubuntu 22.04/24.04, CPU).
# Run from this folder:
#   bash setup_vm.sh            # venv + model + self-test
#   bash setup_vm.sh --service  # same, then install a systemd service on port 5000
#                               # (starts on boot, restarts on crash)
set -euo pipefail
cd "$(dirname "$0")"
PORT="${PORT:-5000}"

sudo apt-get update -qq
sudo apt-get install -y python3-venv >/dev/null

if [ ! -d venv ]; then
    python3 -m venv venv
fi
source venv/bin/activate
pip install -q --upgrade pip
pip install -q -r requirements.txt

python download_model.py
python test_server.py

if [ "${1:-}" = "--service" ]; then
    sudo tee /etc/systemd/system/asl-word.service >/dev/null <<EOF
[Unit]
Description=ASL word recognition server
After=network-online.target

[Service]
User=$USER
WorkingDirectory=$PWD
ExecStart=$PWD/venv/bin/gunicorn -w 1 --threads 8 -b 0.0.0.0:$PORT --access-logfile - app:app
Restart=always

[Install]
WantedBy=multi-user.target
EOF
    sudo systemctl daemon-reload
    sudo systemctl enable --now asl-word
    sleep 3
    curl -fsS "http://localhost:$PORT/health" && echo
    echo "[OK] Service running on port $PORT. Logs: journalctl -u asl-word -f"
else
    echo "[OK] Setup done. Start the server with:  source venv/bin/activate && python app.py"
    echo "     or install it as a service:          bash setup_vm.sh --service"
fi
