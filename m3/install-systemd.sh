#!/usr/bin/env bash
set -euo pipefail
umask 077
cd -- "$(dirname -- "$0")"

target=${TARGET:-/opt/server-monitor}
if [[ ${EUID:-0} -ne 0 ]]; then
  printf '%s\n' 'Запустите от root: sudo bash install-systemd.sh'
  exit 1
fi
if [[ ! -f config.json ]]; then
  printf '%s\n' 'Нет config.json. Сначала создайте его по config.example.json.'
  exit 1
fi

mkdir -p -- "$target"
if [[ $(pwd -P) != $(cd -- "$target" && pwd -P) ]]; then
  for file in bot.py canvas.py metrics.py state.py project_actions.py transport.py remote_collector.py rich.py requirements.txt; do
    cp -a -- "$file" "$target/"
  done
  rm -rf -- "$target/assets"
  cp -a -- assets "$target/"
  if [[ ! -f "$target/config.json" ]]; then
    cp -- config.json "$target/config.json"
    chmod 600 "$target/config.json"
  fi
fi
mkdir -p -- "$target/data" "$target/.ssh"
chmod 700 -- "$target/data" "$target/.ssh"

if [[ ! -x "$target/.venv/bin/python" ]]; then
  python3 -m venv "$target/.venv"
fi
"$target/.venv/bin/pip" install --disable-pip-version-check --quiet -r "$target/requirements.txt"

cat > /etc/systemd/system/server-monitor.service <<EOF
[Unit]
Description=Server Monitor M3 Telegram bot
After=network-online.target
Wants=network-online.target

[Service]
Type=simple
WorkingDirectory=$target
Environment=PYTHONUNBUFFERED=1
Environment=PYTHONDONTWRITEBYTECODE=1
Environment=TZ=Europe/Moscow
ExecStart=$target/.venv/bin/python $target/bot.py --config $target/config.json
Restart=always
RestartSec=5
KillSignal=SIGTERM
TimeoutStopSec=35
UMask=0077
NoNewPrivileges=true
PrivateTmp=true
ProtectSystem=strict
ProtectHome=true
ReadWritePaths=$target/data $target/.ssh

[Install]
WantedBy=multi-user.target
EOF

systemctl daemon-reload
systemctl enable server-monitor.service >/dev/null

if python3 - "$target/config.json" <<'PY'
import json, re, sys
config = json.load(open(sys.argv[1], encoding='utf-8-sig'))
raise SystemExit(0 if re.fullmatch(r'\d+:[A-Za-z0-9_-]{20,}', str(config.get('token', ''))) else 1)
PY
then
  systemctl restart server-monitor.service
  printf '%s\n' 'Служба server-monitor запущена. Проверка: systemctl status server-monitor --no-pager'
else
  printf '%s\n' 'Служба установлена, но токен в config.json пустой. Заполните token и выполните: systemctl restart server-monitor'
fi

if grep -q '"transport"[[:space:]]*:[[:space:]]*"ssh"' "$target/config.json"; then
  printf '%s\n' 'Для SSH-сервера проверьте ключ в /opt/server-monitor/.ssh и known_hosts.'
fi
