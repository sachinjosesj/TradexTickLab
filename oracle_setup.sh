#!/bin/bash
# ==============================================================================
# oracle_setup.sh - Automated Oracle Cloud VPS Setup for Tradex Tick Recorder
# ==============================================================================
# Usage:
#   chmod +x oracle_setup.sh
#   ./oracle_setup.sh "YOUR_GITHUB_PAT_TOKEN" "YOUR_TRADEX_LOGIN_ID" "YOUR_TRADEX_PASSWORD"
# ==============================================================================

set -e

GITHUB_TOKEN="${1:-$GH_TOKEN}"
LOGIN_ID="${2:-S88857}"
PASSWORD="${3:-Selfie@686104}"
REPO_URL="https://x-access-token:${GITHUB_TOKEN}@github.com/sachinjosesj/TradexTickLab.git"

echo "================================================================="
echo "   TRADEX TICK RECORDER - ORACLE CLOUD VPS AUTOMATED SETUP       "
echo "================================================================="

# 1. Update system & install dependencies
echo "[1/5] Updating system packages & installing Python3..."
sudo apt-get update -y
sudo apt-get install -y python3 python3-pip python3-venv git curl

# 2. Setup project directory
INSTALL_DIR="$HOME/TradexTickLab"
if [ -d "$INSTALL_DIR" ]; then
    echo "[2/5] Updating existing directory $INSTALL_DIR..."
    cd "$INSTALL_DIR"
    git pull origin main || true
else
    echo "[2/5] Cloning repository into $INSTALL_DIR..."
    if [ -n "$GITHUB_TOKEN" ]; then
        git clone "$REPO_URL" "$INSTALL_DIR"
    else
        git clone "https://github.com/sachinjosesj/TradexTickLab.git" "$INSTALL_DIR"
    fi
    cd "$INSTALL_DIR"
fi

# 3. Create virtual environment & install requirements
echo "[3/5] Setting up Python virtual environment..."
python3 -m venv venv
source venv/bin/activate
pip install --upgrade pip
pip install requests

# 4. Configure Git credentials
echo "[4/5] Configuring Git user details..."
git config --global user.name "OracleCloud[bot]"
git config --global user.email "oracle-cloud@users.noreply.github.com"
if [ -n "$GITHUB_TOKEN" ]; then
    git remote set-url origin "$REPO_URL"
fi

# 5. Create Systemd Service for 24/7 Autopilot
echo "[5/5] Creating 24/7 Systemd Service (tradex-recorder.service)..."

SERVICE_FILE="/tmp/tradex-recorder.service"
cat <<EOF > "$SERVICE_FILE"
[Unit]
Description=Tradex MCX Crude Market Tick Recorder 24/7 Service
After=network.target network-online.target
Wants=network-online.target

[Service]
Type=simple
User=$USER
WorkingDirectory=$INSTALL_DIR
Environment="PYTHONUNBUFFERED=1"
Environment="TRADEX_LOGIN_ID=$LOGIN_ID"
Environment="TRADEX_PASSWORD=$PASSWORD"
ExecStart=$INSTALL_DIR/venv/bin/python -u tick_recorder.py --interval 1.0 --git-sync
Restart=always
RestartSec=5s

[Install]
WantedBy=multi-user.target
EOF

sudo mv "$SERVICE_FILE" /etc/systemd/system/tradex-recorder.service
sudo systemctl daemon-reload
sudo systemctl enable tradex-recorder.service
sudo systemctl restart tradex-recorder.service

echo ""
echo "================================================================="
echo "   SUCCESS! Tradex Tick Recorder is now active on Oracle Cloud!  "
echo "================================================================="
echo "  - Service Status: sudo systemctl status tradex-recorder.service"
echo "  - Live Logs:       sudo journalctl -u tradex-recorder.service -f"
echo "  - Restart Service: sudo systemctl restart tradex-recorder.service"
echo "================================================================="
