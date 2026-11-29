#!/usr/bin/env bash
# RegisterHub Linux 一键初始化（Ubuntu 22.04/24.04）
# 用法：sudo bash deploy/setup_linux.sh /opt/RegisterHub
set -euo pipefail

APP_DIR="${1:-/opt/RegisterHub}"
APP_USER="${SUDO_USER:-$(id -un)}"
# systemd 单元默认使用 registerhub 用户；如不存在则创建
if ! id -u registerhub >/dev/null 2>&1; then
  useradd -r -m -d "${APP_DIR}" -s /bin/bash registerhub || true
fi

if [[ $EUID -ne 0 ]]; then
  echo "请用 sudo 运行：sudo bash deploy/setup_linux.sh ${APP_DIR}"
  exit 1
fi

apt-get update
apt-get install -y python3 python3-venv python3-pip ca-certificates fonts-liberation \
  libnss3 libatk-bridge2.0-0 libatk1.0-0 libcups2 libdrm2 libgbm1 libgtk-3-0 \
  libxkbcommon0 libxcomposite1 libxdamage1 libxrandr2 xdg-utils

mkdir -p "${APP_DIR}" /var/log/registerhub
chown -R "${APP_USER}:${APP_USER}" "${APP_DIR}" /var/log/registerhub

cd "${APP_DIR}"
if [[ ! -d .venv ]]; then
  sudo -u "${APP_USER}" python3 -m venv .venv
fi
sudo -u "${APP_USER}" .venv/bin/pip install -r requirements.txt
sudo -u "${APP_USER}" .venv/bin/python -m playwright install --with-deps chromium

if [[ ! -f config.json ]]; then
  cp config.example.json config.json
  chown "${APP_USER}:${APP_USER}" config.json
fi
if [[ ! -f phones.txt ]]; then
  cp phones.example.txt phones.txt
  chown "${APP_USER}:${APP_USER}" phones.txt
fi

mkdir -p results
chmod 700 results
chown -R registerhub:registerhub "${APP_DIR}" /var/log/registerhub

echo "[+] 初始化完成：${APP_DIR}"
echo "[*] 编辑 ${APP_DIR}/config.json 与 ${APP_DIR}/phones.txt"
echo "[*] 首号验证：cd ${APP_DIR} && .venv/bin/python main.py --run workbuddy --count 1"
echo "[*] 批量运行：.venv/bin/python main.py --run workbuddy --count 0"
