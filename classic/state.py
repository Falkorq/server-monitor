import json
import sqlite3
from contextlib import contextmanager
from html import escape
from pathlib import Path
import time

from metrics import core_count

DEFAULTS = {"cpu": 85, "cpu_minutes": 3, "ram": 90, "disk": 85, "swap": 70, "loss": 50, "daily": "12:00",
            "project_cpu": 65, "project_ram": 35, "project_errors": 30}
EMA = {"warn": "5963081376281403035", "ok": "5963188303787204251", "stats": "5996661423466356016",
       "clock": "5962814435474021054", "server": "5965277886981086603", "disk": "5785076194705678756",
       "ram": "5996614165941198760", "net": "5962852342855375809", "projects": "5996725006162206618"}
SYMBOLS = {"warn": "⚠️", "ok": "✅", "stats": "📈", "clock": "⏳", "server": "🛡️", "disk": "💾",
           "ram": "⚙️", "net": "🌐", "projects": "👤"}
SEP = "\u00a0\u00a0·\u00a0\u00a0"


def icon(name):
    return f'<tg-emoji emoji-id="{EMA[name]}">{SYMBOLS[name]}</tg-emoji>'


def pc(value):
    return f"{value:.0f}%" if value is not None else "—"


def numbered_bytes(value):
    return f"{value / 2**20:.0f} МиБ" if value < 2**30 else f"{value / 2**30:.2f} ГиБ".replace(".", ",")


class Store:
    def __init__(self, path):
        self.path = path
        Path(path).parent.mkdir(mode=0o700, parents=True, exist_ok=True)
        with self.open() as db:
            db.execute("PRAGMA journal_mode=WAL")
            db.executescript("""
                CREATE TABLE IF NOT EXISTS state (name TEXT PRIMARY KEY, value TEXT NOT NULL);
                CREATE TABLE IF NOT EXISTS samples (at INTEGER PRIMARY KEY, data TEXT NOT NULL);
                CREATE TABLE IF NOT EXISTS events (
                    id INTEGER PRIMARY KEY, at INTEGER NOT NULL, kind TEXT NOT NULL, title TEXT NOT NULL, body TEXT NOT NULL,
                    pending INTEGER NOT NULL DEFAULT 1
                );
                CREATE INDEX IF NOT EXISTS events_pending ON events(pending, id);
            """)
            db.execute("BEGIN IMMEDIATE")
            if "hidden" not in {column["name"] for column in db.execute("PRAGMA table_info(events)")}:
                db.execute("ALTER TABLE events ADD COLUMN hidden INTEGER NOT NULL DEFAULT 0")

    @contextmanager
    def open(self):
        db = sqlite3.connect(self.path, timeout=10)
        db.row_factory = sqlite3.Row
        try:
            with db:
                yield db
        finally:
            db.close()

    def get(self, key, default=None):
        with self.open() as db:
            row = db.execute("SELECT value FROM state WHERE name=?", (key,)).fetchone()
            return json.loads(row["value"]) if row else default

    def set(self, key, value):
        with self.open() as db:
            self.write(db, key, value)

    def settings(self):
        return {**DEFAULTS, **self.get("settings", {})}

    @staticmethod
    def write(db, key, value):
        db.execute("INSERT OR REPLACE INTO state VALUES (?,?)", (key, json.dumps(value, ensure_ascii=False)))

    @staticmethod
    def add(db, at, kind, title, body):
        db.execute("INSERT INTO events(at,kind,title,body) VALUES (?,?,?,?)", (at, kind, title, body))

    def daily(self, day, at, title, body):
        with self.open() as db:
            db.execute("BEGIN IMMEDIATE")
            row = db.execute("SELECT value FROM state WHERE name='daily'").fetchone()
            if row and json.loads(row["value"]) == day:
                return
            self.add(db, at, "daily", title, body)
            self.write(db, "daily", day)

    def sample_at(self, at):
        with self.open() as db:
            value = db.execute("SELECT data FROM samples WHERE at<=? AND at>=? ORDER BY at DESC LIMIT 1", (at, at - 120)).fetchone()
            return json.loads(value["data"]) if value else None

    def latest(self):
        with self.open() as db:
            row = db.execute("SELECT data FROM samples ORDER BY at DESC LIMIT 1").fetchone()
            return json.loads(row["data"]) if row else None

    def series(self, since):
        with self.open() as db:
            rows = db.execute("SELECT data FROM samples WHERE at>=? ORDER BY at", (since,)).fetchall()
            return [json.loads(row["data"]) for row in rows]

    def events(self, since=0, limit=12, omit_daily=True, include_hidden=False):
        with self.open() as db:
            return db.execute("""SELECT * FROM events WHERE at>=? AND (?=0 OR kind!='daily')
                                 AND (? OR hidden=0) ORDER BY id DESC LIMIT ?""",
                              (since, omit_daily, include_hidden, limit)).fetchall()

    def viewer_events_after(self, at, event_id):
        with self.open() as db:
            return db.execute('''SELECT * FROM events
                                 WHERE (at, id) > (?, ?) AND hidden=0
                                   AND kind IN ('project', 'restart', 'recover')
                                 ORDER BY at, id LIMIT 32''', (at, event_id)).fetchall()

    def viewer_cursor(self, chat):
        return self.get(f"viewer_events:{chat}", [int(time.time()), 0])

    def set_viewer_cursor(self, chat, cursor):
        self.set(f"viewer_events:{chat}", cursor)

    def event(self, key, at):
        with self.open() as db:
            return db.execute("SELECT * FROM events WHERE id=? AND at=? AND hidden=0", (key, at)).fetchone()

    def clear_events(self, through):
        with self.open() as db:
            return db.execute("""UPDATE events SET hidden=1, pending=0
                                 WHERE id<=? AND kind!='daily' AND hidden=0""", (through,)).rowcount

    def pending(self):
        with self.open() as db:
            return db.execute("SELECT * FROM events WHERE pending=1 ORDER BY id LIMIT 1").fetchone()

    def sent(self, key):
        with self.open() as db:
            db.execute("UPDATE events SET pending=0 WHERE id=?", (key,))

    def telegram_state(self, available, at):
        with self.open() as db:
            db.execute("BEGIN IMMEDIATE")
            row = db.execute("SELECT value FROM state WHERE name='telegram_down'").fetchone()
            previous = json.loads(row["value"]) if row else None
            if not available and previous is None:
                self.write(db, "telegram_down", at)
            if available and previous is not None:
                self.write(db, "telegram_down", None)
                if at - previous >= 120:
                    self.add(db, at, "recover", "Связь с Telegram восстановилась",
                             f"Бот не получал ответа от Telegram примерно {max(1, (at - previous) // 60)} мин. События за это время сохранены.")

    def save_sample(self, sample):
        at = sample["at"]
        old = self.sample_at(at - 600)
        settings = self.settings()
        with self.open() as db:
            db.execute("BEGIN IMMEDIATE")
            row = db.execute("SELECT value FROM state WHERE name='alerts'").fetchone()
            state = json.loads(row["value"]) if row else {"flags": {}, "projects": {}}
            for kind, title, body in assess(sample, old, state, settings):
                self.add(db, at, kind, title, body)
            self.write(db, "alerts", state)
            db.execute("INSERT OR REPLACE INTO samples VALUES (?,?)", (at, json.dumps(sample, ensure_ascii=False)))
            db.execute("DELETE FROM samples WHERE at<?", (at - 8 * 86400,))
            db.execute("DELETE FROM events WHERE at<? AND pending=0", (at - 30 * 86400,))
            # Condense an old backlog rather than sending obsolete alerts in bulk after reconnect.
            db.execute("UPDATE events SET pending=0 WHERE pending=1 AND at<? AND kind='daily'", (at - 86400,))


def assess(sample, old, state, settings):
    at, events = sample["at"], []
    flags = state["flags"]
    if state.get("error_counter_version") != 2:
        state["error_counter_version"] = 2
        for key in list(flags):
            if key.startswith("errors:"):
                del flags[key]
        for prior in state["projects"].values():
            prior["history"] = []

    def check(key, active, title, body, duration=0, kind="alarm", recover=True, clear=True):
        if active is None:
            return
        last = flags.get(key)
        if active:
            if not last:
                last = flags[key] = {"since": at, "reported": False}
            if not last["reported"] and at - last["since"] >= duration:
                last["reported"] = True
                events.append((kind, title, body))
            return
        if clear and last:
            if recover and last["reported"]:
                events.append(("recover", "Восстановлено" + SEP + title, "Показатель вернулся в норму."))
            flags.pop(key, None)

    if state.get("boot", sample["boot"]) != sample["boot"]:
        events.append(("reboot", "Сервер перезагрузился", "Доступ восстановлен. Проверьте, что проекты снова работают."))
        for key, last in list(flags.items()):
            if not last["reported"]:
                del flags[key]
    state["boot"] = sample["boot"]
    previous = state.get("last_sample", at)
    if at - previous > 150:
        for key, last in list(flags.items()):
            if not last["reported"]:
                del flags[key]
    state["last_sample"] = at
    labels = {
        "cpu": ("Процессор перегружен", "Проверьте раздел «Проекты» и выполняющиеся задачи."),
        "ram": ("Память почти заполнена", "Проверьте, какой процесс занял память."),
        "disk": ("Мало места на диске", f"Свободно {numbered_bytes(sample['disk_free'])}. Проверьте резервные копии и журналы."),
        "swap": ("Активно используется подкачка", "Приложения могут отвечать медленнее. Проверьте свободную память."),
    }
    for key, (title, guidance) in labels.items():
        value, threshold = sample.get(key), settings[key]
        earlier = old.get(key) if old else None
        consumer = sample["top"].get(key)
        addition = f"\n10 минут назад: {pc(earlier)}." if earlier is not None else ""
        if consumer and key in ("cpu", "ram"):
            if key == "cpu":
                count = core_count(sample)
                amount = (pc(consumer["cpu"] / count) + " от CPU сервера" if count else
                          pc(consumer["cpu"]) + " одного vCPU")
            else:
                amount = numbered_bytes(consumer["ram"])
            addition += f"\nНаибольший потребитель: <b>{escape(consumer['name'])}</b>{SEP}{amount}."
        check(key, None if value is None else value >= threshold, title,
              f"Сейчас <b>{pc(value)}</b>.{addition}\n{guidance}",
              settings["cpu_minutes"] * 60 if key == "cpu" else 0, clear=value is not None and value < threshold - 3)
    if old and old.get("ram") is not None:
        growth = sample["ram"] - old["ram"]
        check("ram_growth", growth >= 15 and settings["ram"] > sample["ram"] >= 75, "Память быстро заполняется",
              f"За 10 минут использование выросло с {pc(old['ram'])} до {pc(sample['ram'])}. Проверьте крупные процессы.",
              recover=False)
    if old and old.get("cpu") is not None and sample.get("cpu") is not None:
        check("cpu_spike", sample["cpu"] - old["cpu"] >= 45 and sample["cpu"] >= 80,
              "Резкий рост нагрузки", f"Процессор: {pc(old['cpu'])} около 10 минут назад, сейчас {pc(sample['cpu'])}.",
              duration=60, recover=False)
    check("network", sample["ping"] is None, "Проверка сети не отвечает",
          "Оба контрольных адреса не ответили на ping. Это может означать проблему с сетью или фильтрацию ICMP.", duration=120)
    check("loss", None if sample["loss"] is None else sample["loss"] >= settings["loss"], "Теряются сетевые пакеты",
          f"Не дошло {pc(sample['loss'])} тестовых пакетов.", duration=120)
    projects = sample.get("projects")
    pm2_available = sample.get("pm2_available", projects is not None)
    systemd_available = sample.get("systemd_available", projects is not None)
    check("pm2", not pm2_available, "PM2 не отвечает", "Состояние проектов PM2 временно неизвестно.", duration=120)
    check("systemd", not systemd_available, "systemd не отвечает", "Состояние системных служб временно неизвестно.", duration=120)
    if projects is not None:
        known = state["projects"]
        for name, project in projects.items():
            if project["online"] and name not in known:
                known[name] = {"restarts": project["restarts"], "expected": project["online"], "history": []}
        bad = []
        bursts = {}
        for name, prior in known.items():
            display = escape(name)
            project = projects.get(name)
            if not project and (name.endswith(".service") and not systemd_available
                                or not name.endswith(".service") and not pm2_available):
                continue
            online = project["online"] if project else 0
            expected = max(prior["expected"], online)
            prior["expected"] = expected
            if online < expected:
                bad.append(display)
            check("project:" + name, online < expected, f"Проект {name} остановился" if not online else f"Проект {name} потерял процессы",
                  f"Работает процессов: <b>{online} из {expected}</b>.", kind="project")
            if project is None:
                continue
            bump = sum(max(0, value - prior["restarts"].get(slot, value)) for slot, value in project["restarts"].items())
            old_pid, new_pid = prior.get("pids", {}).get("systemd"), project["pids"].get("systemd")
            if not bump and old_pid and new_pid and old_pid != new_pid:
                bump = 1
            if bump:
                events.append(("restart", f"Проект {name} перезапустился",
                               f"Перезапусков между проверками: <b>{bump}</b>."))
            prior["restarts"] = project["restarts"]
            prior["pids"] = project["pids"]
            ram = 100 * project["ram"] / sample["ram_total"]
            cpu = project["cpu"] / max(1, core_count(sample))
            check("pcpu:" + name, cpu >= settings["project_cpu"], f"Проект {name} нагружает процессор",
                  f"Доля от всех ядер: {pc(cpu)}.", duration=180)
            check("pram:" + name, ram >= settings["project_ram"], f"Проект {name} занял много памяти",
                  f"Используется {numbered_bytes(project['ram'])}{SEP}{pc(ram)} всей памяти.", duration=120)
            recent = [[then, count] for then, count in prior["history"] if then > at - 300]
            if project["errors"]:
                recent.append([at, project["errors"]])
            prior["history"] = recent
            count = sum(item[1] for item in recent)
            if project["errors_available"]:
                group = "Sender" if name in ("sender-bot", "sender-manager") else name
                bursts.setdefault(group, {})[name] = count
        for group, counters in bursts.items():
            count = sum(counters.values())
            key = "errors:" + group
            if count >= settings["project_errors"]:
                details = ", ".join(f"{escape(name)}{SEP}{value}" for name, value in counters.items() if value)
                check(key, True, f"Всплеск ошибок{SEP}{group}",
                      f"За 5 минут записано строк с ошибками: <b>{count}</b>.\n{details}",
                      recover=False)
                flags[key].pop("quiet_since", None)
            elif key in flags:
                quiet_since = flags[key].setdefault("quiet_since", at)
                if at - quiet_since >= 600:
                    check(key, False, "", "", recover=False)
        check("mass", len(bad) >= 3, "Сбой затронул несколько проектов", "Проверьте: " + ", ".join(bad[:8]), kind="project")
    for endpoint in sample.get("endpoints", []):
        name = endpoint["name"]
        check("endpoint:" + name, not endpoint["ok"], f"Сервис {name} не отвечает",
              "Проверка доступности не прошла. Проверьте сервис или его подключение к сайту.", duration=60, kind="project")
        check("slow:" + name, endpoint["ok"] and endpoint["ms"] > endpoint["slow_ms"], f"Сервис {name} отвечает медленно",
              f"Последняя проверка: {endpoint['ms']} мс.", duration=180)
        days = endpoint.get("tls_days")
        check("tls:" + name, None if days is None else days <= 14, f"Сертификат {name} скоро истечёт",
              f"До окончания срока осталось {days} дн. Проверьте автоматическое продление.", recover=False)
    return events
