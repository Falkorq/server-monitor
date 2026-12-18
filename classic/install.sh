#!/usr/bin/env bash
set -euo pipefail
umask 077
cd -- "$(dirname -- "$0")"
if [[ ${1:-} == --configure-groq ]]; then
  python3 - <<'PY'
import getpass
import os
from pathlib import Path
import re
import tempfile

with open("/dev/tty", "w", encoding="utf-8") as terminal:
    key = getpass.getpass("Ключ Groq: ", stream=terminal).strip()
if not re.fullmatch(r"gsk_[A-Za-z0-9_\-]{16,200}", key):
    raise SystemExit("Ключ Groq имеет неверный формат.")
folder = Path("data")
folder.mkdir(mode=0o700, exist_ok=True)
descriptor, name = tempfile.mkstemp(prefix=".groq-", dir=folder, text=True)
with os.fdopen(descriptor, "w", encoding="utf-8") as target:
    target.write(key + "\n")
Path(name).replace(folder / ".groq-key")
print("Ключ Groq сохранён.")
PY
  exit
fi
pm2_command="$(command -v pm2)"
if [[ ! -d .vendor/PIL ]]; then
  python3 -m pip --isolated install --disable-pip-version-check --only-binary=:all: --target .vendor -r requirements.txt
fi
export PYTHONPATH="$PWD/.vendor"
python3 - "$pm2_command" <<'PY'
import getpass
import json
import os
from pathlib import Path
import re
import sys
import urllib.request

path = Path("config.json")
if path.exists():
    print("Использую сохранённые настройки.")
    sys.exit(0)
template = json.loads(Path("config.example.json").read_text(encoding="utf-8-sig"))
try:
    terminal_in = open("/dev/tty", "r", encoding="utf-8")
except OSError:
    raise SystemExit("Запустите установщик в интерактивном SSH-терминале.") from None
with terminal_in, open("/dev/tty", "w", encoding="utf-8") as terminal_out:
    token = getpass.getpass("Токен нового бота от BotFather: ", stream=terminal_out).strip()
    if not re.fullmatch(r"\d+:[A-Za-z0-9_-]{20,}", token):
        raise SystemExit("Нужен действующий токен отдельного бота.")
    terminal_out.write("Telegram ID владельца: ")
    terminal_out.flush()
    owner = terminal_in.readline().strip()
    if not owner.isdecimal() or int(owner) <= 0:
        raise SystemExit("Telegram ID должен быть положительным числом.")
try:
    with urllib.request.urlopen(f"https://api.telegram.org/bot{token}/getMe", timeout=15) as result:
        identity = json.load(result)
    with urllib.request.urlopen(f"https://api.telegram.org/bot{token}/getWebhookInfo", timeout=15) as result:
        webhook = json.load(result)
except (OSError, ValueError):
    raise SystemExit("Telegram не подтвердил токен или соединение недоступно.") from None
if not identity.get("ok") or not webhook.get("ok") or webhook["result"].get("url"):
    raise SystemExit("Проверьте токен. Для отдельного бота webhook должен быть пустым.")
template.update(token=token, owner=int(owner), pm2=sys.argv[1])
temp = path.with_suffix(".tmp")
temp.write_text(json.dumps(template, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
os.chmod(temp, 0o600)
temp.replace(path)
print(f"Бот @{identity['result']['username']} подтверждён.")
PY
if "$pm2_command" describe server-monitor >/dev/null 2>&1; then
  "$pm2_command" restart server-monitor --update-env
else
  "$pm2_command" start "$PWD/bot.py" --interpreter "$(command -v python3)" --name server-monitor --cwd "$PWD" --kill-timeout 35000
fi
"$pm2_command" save
printf '%s\n' 'Откройте нового бота в Telegram и отправьте /start.'
