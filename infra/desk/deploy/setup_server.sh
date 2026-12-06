#!/usr/bin/env bash
# ALPHA_DESK: deployment of the COLLECTOR profile on a fresh Ubuntu 22/24.
# Server profile = data collection only (liquidations, IV, PCP, fx sentiment,
# upbit-paper). TRADING bots on the server are NOT enabled by this script;
# see the private server notes (not published), section "Trading profile".
#
# Run (as root):  bash setup_server.sh <git-clone-url>
set -euo pipefail
REPO_URL="${1:?Usage: setup_server.sh <git-clone-url>}"

echo "== 1/6 System and security =="
apt-get update -qq
DEBIAN_FRONTEND=noninteractive apt-get install -y -qq \
  python3-venv python3-pip git ufw fail2ban unattended-upgrades curl
# firewall: SSH only; everything else is closed to the outside (a miner has nowhere to listen)
ufw default deny incoming
ufw default allow outgoing
ufw allow OpenSSH
ufw --force enable
systemctl enable --now fail2ban
dpkg-reconfigure -f noninteractive unattended-upgrades

echo "== 2/6 User and code =="
id -u alpha &>/dev/null || useradd -m -s /bin/bash alpha
if [ ! -d /opt/alpha_desk/.git ]; then
  git clone "$REPO_URL" /opt/alpha_desk
fi
chown -R alpha:alpha /opt/alpha_desk

echo "== 3/6 Python environment =="
sudo -u alpha python3 -m venv /opt/alpha_desk/venv
sudo -u alpha /opt/alpha_desk/venv/bin/pip install -q --upgrade pip
sudo -u alpha /opt/alpha_desk/venv/bin/pip install -q -r /opt/alpha_desk/requirements.txt

echo "== 4/6 Automated tests =="
cd /opt/alpha_desk
sudo -u alpha /opt/alpha_desk/venv/bin/python -m pytest tests/ -q

echo "== 5/6 systemd: collectors (Restart=always instead of watchdog) =="
cp /opt/alpha_desk/deploy/systemd/alpha@.service /etc/systemd/system/
cp /opt/alpha_desk/deploy/systemd/alpha-health.timer /etc/systemd/system/
cp /opt/alpha_desk/deploy/systemd/alpha-health.service /etc/systemd/system/
systemctl daemon-reload
COLLECTORS="liq_collector options_iv_collector pcp_monitor fx_sentiment_collector upbit_paper"
for c in $COLLECTORS; do
  systemctl enable --now "alpha@${c}.service"
done
systemctl enable --now alpha-health.timer

echo "== 6/6 Done =="
systemctl --no-pager --plain list-units 'alpha@*'
echo "Data accumulates in /opt/alpha_desk/{liq_live,iv_live,fx_sent,logs}"
echo "Copy to your machine:  rsync -az alpha@SERVER:/opt/alpha_desk/liq_live/ ./liq_live_server/"
