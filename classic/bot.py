import argparse
import datetime as dt
from html import escape
import json
import logging
import os
from pathlib import Path
import re
import signal
import threading
import time
import urllib.error
import urllib.request
from uuid import uuid4

from canvas import DAY, PEAK_METRICS, core_equivalent, gib, limits_panel, panel, percent, sampled_peaks
from metrics import Collector, MOSCOW, core_count
from project_actions import ProjectActions, event_targets
from state import SEP, EMA, Store, icon, numbered_bytes, pc

LOG = logging.getLogger("server-monitor")
SETTINGS = {
    "cpu": ("Процессор", 1, 100), "ram": ("Память", 1, 100), "disk": ("Диск", 1, 100),
    "swap": ("Подкачка", 1, 100), "loss": ("Потери пакетов", 1, 100),
    "cpu_minutes": ("Минуты высокой загрузки CPU", 1, 30),
    "project_cpu": ("Доля CPU одного проекта", 1, 100),
    "project_ram": ("Доля памяти одного проекта", 1, 100),
    "project_errors": ("Ошибок в журнале за 5 минут", 1, 500),
}
STOP = threading.Event()
DASHBOARD_LOCK = threading.Lock()
EVENT_LOCK = threading.Lock()
VIEW_COMMANDS = frozenset({"start", "status", "stats", "limits", "projects", "events"})

HOST_FLAGS = frozenset({"cpu", "ram", "disk", "swap", "ram_growth", "cpu_spike", "network", "loss", "pm2", "systemd"})
HOST_EVENTS = frozenset({
    "Сервер перезагрузился", "Процессор перегружен", "Память почти заполнена",
    "Мало места на диске", "Активно используется подкачка", "Память быстро заполняется",
    "Резкий рост нагрузки", "Проверка сети не отвечает", "Теряются сетевые пакеты",
    "PM2 не отвечает", "systemd не отвечает", "Связь с Telegram восстановилась",
})



def local_date(at):
    return dt.datetime.fromtimestamp(at, MOSCOW)


def stamp(at):
    return local_date(at).strftime("%d.%m.%Y" + SEP + "%H:%M МСК")


class TelegramError(Exception):
    def __init__(self, code=0, retry=0, missing_message=False):
        super().__init__(f"Telegram status {code}")
        self.code, self.retry, self.missing_message = code, retry, missing_message


class Telegram:
    def __init__(self, token, chat, *, read_only=False, projects=None):
        self.base = f"https://api.telegram.org/bot{token}/"
        self.chat = chat
        self.read_only = read_only
        self.projects = projects
        self.dashboard_lock = threading.Lock()

    def call(self, method, params, photo=None, timeout=18, fallback=True):
        if photo is not None:
            boundary = "monitor" + uuid4().hex
            items = []
            for key, value in params.items():
                item = json.dumps(value, ensure_ascii=False) if isinstance(value, (dict, list, bool)) else str(value)
                items.append(f'--{boundary}\r\nContent-Disposition: form-data; name="{key}"\r\n\r\n{item}\r\n'.encode())
            items.extend([
                f'--{boundary}\r\nContent-Disposition: form-data; name="photo"; filename="server.png"\r\nContent-Type: image/png\r\n\r\n'.encode(),
                photo, f"\r\n--{boundary}--\r\n".encode(),
            ])
            payload = b"".join(items)
            content = "multipart/form-data; boundary=" + boundary
        else:
            payload = json.dumps(params, ensure_ascii=False).encode()
            content = "application/json"
        request = urllib.request.Request(self.base + method, data=payload, headers={"Content-Type": content})
        try:
            with urllib.request.urlopen(request, timeout=timeout) as response:
                result = json.load(response)
        except urllib.error.HTTPError as error:
            try:
                result = json.load(error)
            except (OSError, ValueError):
                raise TelegramError(error.code) from None
            finally:
                error.close()
        except (ValueError, OSError):
            raise TelegramError() from None
        if result.get("ok"):
            return result.get("result")
        code, description = result.get("error_code", 0), result.get("description", "").lower()
        if method == "editMessageMedia" and code == 400 and "message is not modified" in description:
            return None
        if fallback and code == 400 and ("emoji" in description or "entities" in description):
            def plain(value):
                return re.sub(r'</?tg-emoji(?:\s+emoji-id="\d+")?>', "", value)

            clean = {key: plain(value) if key in ("text", "caption") and isinstance(value, str) else value
                     for key, value in params.items()}
            if isinstance(clean.get("media"), dict) and isinstance(clean["media"].get("caption"), str):
                clean["media"] = {**clean["media"], "caption": plain(clean["media"]["caption"])}
            markup = clean.get("reply_markup")
            if markup and "inline_keyboard" in markup:
                clean["reply_markup"] = {"inline_keyboard": [[{k: v for k, v in button.items()
                    if k != "icon_custom_emoji_id"} for button in row] for row in markup["inline_keyboard"]]}
            if clean != params:
                return self.call(method, clean, photo, timeout, fallback=False)
        missing = method == "editMessageMedia" and (code == 403 or code == 400 and any(
            text in description for text in ("message to edit not found", "message can't be edited", "message cannot be edited")
        ))
        raise TelegramError(code, result.get("parameters", {}).get("retry_after", 0), missing_message=missing)

    def send(self, text, photo=None, keyboard=None):
        params = {"chat_id": self.chat, "parse_mode": "HTML", "caption" if photo else "text": text}
        if keyboard:
            params["reply_markup"] = {"inline_keyboard": keyboard}
        if photo:
            return self.call("sendPhoto", params, photo)
        return self.call("sendMessage", params)

    def edit_photo(self, message_id, text, photo, keyboard):
        return self.call("editMessageMedia", {
            "chat_id": self.chat, "message_id": message_id,
            "media": {"type": "photo", "media": "attach://photo", "caption": text, "parse_mode": "HTML"},
            "reply_markup": {"inline_keyboard": keyboard},
        }, photo)


def button(text, command, symbol):
    return {"text": text, "callback_data": command, "icon_custom_emoji_id": EMA[symbol]}


def nav(bot):
    keyboard = [
        [button("Обновить", "status", "server"), button("Проекты", "projects", "projects")],
        [button("За сутки", "stats", "stats"), button("События", "events", "clock")],
        [button("Максимум сервера", "limits", "stats")],
    ]
    if not getattr(bot, "read_only", False):
        keyboard[-1].append(button("Пороги", "settings", "ram"))
    return keyboard


def status_of(sample, flags, now):
    reported = {key for key, alert in flags.items() if alert["reported"]}
    if now - sample["at"] > 180:
        return "Данные давно не обновлялись", 1
    if any(key.startswith(("project:", "endpoint:")) for key in reported):
        return "Часть проектов требует внимания", 1
    messages = {"ram": "Память почти заполнена", "disk": "Мало места на диске", "cpu": "Процессор перегружен",
                "ram_growth": "Память быстро заполняется", "network": "Проверка сети не отвечает",
                "pm2": "Статус проектов недоступен"}
    for key, message in messages.items():
        if key in reported:
            return message, 1
    if reported:
        return "Есть события для проверки", 1
    return "Сервер работает нормально", 0


def peak_quote(peaks):
    lines = []
    for key, label, _ in PEAK_METRICS:
        peak = peaks[key]
        if peak is None:
            lines.append(f"{label}{SEP}—")
            continue
        lines.append(f"{label}{SEP}<b>{pc(peak[key])}</b>{SEP}{stamp(peak['at'])}")
    return "<blockquote>" + "\n".join(lines) + "</blockquote>"


def summary(series, events):
    peaks = sampled_peaks(series)
    times = [item["at"] for item in series]
    hours = sum(min(60, newest - oldest) for oldest, newest in zip(times, times[1:])) / 3600
    violations = sum(item["kind"] in ("project", "alarm") for item in events)
    title = "За сутки без тревог" if not any(item["kind"] != "recover" for item in events) else "События за сутки"
    if hours < 22:
        title = "Сводка по доступным замерам"
    unexpected = [item for item in events if item["kind"] in ("project", "restart", "reboot")]
    listed = [f"• {escape(item['title'])}" for item in reversed(unexpected[:4])]
    lines = [f'{icon("stats")} <b>{title}</b>', "",
             "<b>Пики за 24 часа</b>", peak_quote(peaks), "",
             "<b>События</b>",
             f"Перезагрузок сервера: <b>{sum(item['kind']=='reboot' for item in events)}</b>",
             f"Перезапусков проектов: <b>{sum(item['kind']=='restart' for item in events)}</b>",
             f"Тревог: <b>{violations}</b>{SEP}Замеры за {hours:.1f} ч".replace(".", ","), *listed]
    return "\n".join(lines)


def scoped_project_name(item, projects):
    title = item["title"]
    if item["kind"] == "restart":
        return next((name for name in projects if title == f"Проект {name} перезапустился"), None)
    if item["kind"] in {"project", "recover"}:
        prefix = "Восстановлено" + SEP if item["kind"] == "recover" else ""
        return next((name for name in projects
                     if title in {f"{prefix}Проект {name} остановился", f"{prefix}Проект {name} потерял процессы"}), None)
    return None


def viewer_event_title(item, scope):
    if scope is not None and item["kind"] == "recover":
        name = scoped_project_name(item, scope)
        if name:
            return f"Проект {name} снова работает"
    return item["title"]


def scoped_history(events, projects):
    return [item for item in events if scoped_project_name(item, projects)
            or item["title"].removeprefix("Восстановлено" + SEP) in HOST_EVENTS]


def status_content(store, sample, daily=False, projects_scope=None):
    at = sample["at"]
    series = store.series(at - DAY)
    alerts = store.get("alerts", {})
    flags = alerts.get("flags", {})
    if projects_scope is not None:
        allowed_flags = HOST_FLAGS | {f"project:{name}" for name in projects_scope}
        flags = {name: flag for name, flag in flags.items() if name in allowed_flags}
    title, flagged = status_of(sample, flags, time.time())
    graphic = panel(sample, series, title, stamp(at), flagged, daily)
    if daily:
        events = (store.events(at - DAY, limit=2000, include_hidden=True) if projects_scope is None
                  else scoped_history(store.events(at - DAY, limit=-1), projects_scope))
        return summary(series, events), graphic

    projects = sample["projects"]
    if projects is None or (projects_scope is not None and not sample.get("pm2_available", True)):
        status = "Нет данных о проектах"
    else:
        configured = alerts.get("projects", {}) if projects_scope is None else projects_scope
        running = sum(bool(projects.get(name, {}).get("online")) for name in configured)
        status = f"работают {running} из {len(configured)}"
    text = (f'{icon("warn" if flagged else "ok")} <b>{title}</b>\n\n'
            f"<b>Проекты</b>\n<blockquote>{status}</blockquote>\n\n"
            f"{icon('clock')} Последний замер: {stamp(at)}")
    return text, graphic


def send_status(bot, store, daily=False):
    sample = store.latest()
    if sample is None:
        return bot.send(f'{icon("clock")} <b>Идёт первый замер</b>\nПанель будет готова примерно через минуту.', keyboard=nav(bot))
    text, graphic = status_content(store, sample, daily, getattr(bot, "projects", None))
    return bot.send(text, photo=graphic, keyboard=nav(bot))


def send_limits(bot, store):
    sample = store.latest()
    if sample is None:
        return bot.send(f'{icon("clock")} <b>Идёт первый замер</b>', keyboard=nav(bot))
    series = store.series(sample["at"] - DAY)
    peaks = sampled_peaks(series)
    count = core_count(sample)
    capacity = f"{count} vCPU" if count else "число vCPU неизвестно"
    cpu = peaks["cpu"]
    cpu_hint = (f"Пиковая загрузка {pc(cpu['cpu'])} — эквивалент "
                f"<b>{core_equivalent(cpu['cpu'], core_count(cpu))}</b>."
                if cpu and core_count(cpu) else "")
    text = (f'{icon("stats")} <b>Максимум сервера</b>\n\n'
            f"<b>Мощность</b>\n<blockquote>Процессор {capacity}\n"
            f"Память {gib(sample.get('ram_total'))}{SEP}Диск {gib(sample.get('disk_total'))}</blockquote>\n\n"
            f"<b>Пики за 24 часа</b>\n{peak_quote(peaks)}\n\n"
            f"100% — полная загрузка всех vCPU. {cpu_hint}").rstrip()
    photo = limits_panel(sample, series, "Последний замер  " + stamp(sample["at"]))
    return bot.send(text, photo=photo, keyboard=nav(bot))


def live_status(bot, store, *, background=False, new_panel=False, previous_panel=None):
    key = f"live_dashboard:{bot.chat}" if getattr(bot, "read_only", False) else "live_dashboard"
    with getattr(bot, "dashboard_lock", DASHBOARD_LOCK):
        current = store.get(key) or {}
        message_id = current.get("message_id") if not new_panel and current.get("chat_id") == bot.chat else None
        if not message_id and background:
            return
        if not message_id and previous_panel:
            message_id = previous_panel
        sample = store.latest()
        at = sample["at"] if sample else None
        if message_id and (at is None or (current.get("at") == at and message_id == current.get("message_id"))):
            return
        if message_id:
            text, graphic = status_content(store, sample, projects_scope=getattr(bot, "projects", None))
            try:
                bot.edit_photo(message_id, text, graphic, nav(bot))
            except TelegramError as error:
                if not error.missing_message:
                    raise
                store.set(key, None)
                if background:
                    return
                message_id = None
        if not message_id:
            result = send_status(bot, store)
            if not isinstance(result, dict) or not result.get("message_id"):
                return
            message_id = result["message_id"]
        store.set(key, {"chat_id": bot.chat, "message_id": message_id, "at": at})


def refresh_panels(bot, store):
    while not STOP.is_set():
        pause = 5
        try:
            live_status(bot, store, background=True)
        except TelegramError as error:
            pause = max(20, error.retry)
            LOG.info("Панель не обновлена (код %s).", error.code)
        except Exception:
            pause = 10
            LOG.exception("Не удалось обновить панель")
        STOP.wait(pause)


def send_projects(bot, store):
    sample = store.latest()
    if not sample or sample.get("projects") is None:
        bot.send(f'{icon("warn")} <b>Проекты недоступны для проверки</b>\nПовторите чуть позже.', keyboard=nav(bot))
        return
    known = store.get("alerts", {}).get("projects", {})
    groups = sample["projects"]
    scope = getattr(bot, "projects", None)
    names = known.keys() | groups.keys() if scope is None else scope
    lines = [f'{icon("projects")} <b>Проекты</b>\nОбновлено {stamp(sample["at"])}']
    for name in sorted(names):
        project = groups.get(name)
        if scope is not None and not sample.get("pm2_available", True):
            tag, detail = "Нет данных", ""
        elif project and project["online"]:
            tag = "Работает" if project["online"] >= known.get(name, {}).get("expected", 1) else "Работает частично"
            cpu = project["cpu"] / max(1, core_count(sample))
            detail = f"{SEP}CPU {pc(cpu)}{SEP}{numbered_bytes(project['ram'])}"
        else:
            tag = "Остановлен" if name in known else "Не отслеживается"
            detail = ""
        lines.append(f"<b>{escape(name[:60])}</b>\n<blockquote>{tag}{detail}</blockquote>")
    if scope is None and sample.get("endpoints"):
        lines.append("<b>Проверки ответа</b>")
        for site in sample["endpoints"]:
            status = f"{site['ms']} мс" if site["ok"] else "не отвечает"
            lines.append(f"{escape(site['name'][:60])}{SEP}{status}")
    for i in range(0, len(lines), 20):
        bot.send("\n\n".join(lines[i:i+20]), keyboard=nav(bot) if i == 0 else None)


def send_history(bot, store, actions=None):
    scope = getattr(bot, "projects", None)
    history = store.events(limit=12) if scope is None else scoped_history(store.events(limit=-1), scope)[:12]
    lines = [f'{icon("clock")} <b>Последние события</b>']
    lines.extend(f"<b>{escape(viewer_event_title(row, scope))}</b>\n{stamp(row['at'])}" for row in history)
    if not history:
        lines.append("Событий пока нет.")
    known = store.get("alerts", {}).get("projects", {}) if actions else {}
    keyboard = [[button(row["title"][:56], f"event:{row['id']}:{row['at']}", "clock")]
                for row in history if event_targets(row, known)][:4]
    if history and not getattr(bot, "read_only", False):
        keyboard.append([button("Очистить события", "clear_events", "clock")])
    bot.send("\n\n".join(lines), keyboard=keyboard + nav(bot))


def send_settings(bot, store):
    settings = store.settings()
    lines = [f'{icon("ram")} <b>Пороги уведомлений</b>', "", "<b>Сервер</b>"]
    for key, (title, _, _) in SETTINGS.items():
        unit = "" if key in ("cpu_minutes", "project_errors") else "%"
        if key == "project_cpu":
            lines.extend(["", "<b>Проекты</b>"])
        lines.append(f"{title}: <b>{settings[key]}{unit}</b>{SEP}<code>{key}</code>")
    lines.extend(["", f"<b>Сводка</b>{SEP}{settings['daily']} МСК", "",
                  "<blockquote>Изменение: <code>/set ram 92</code> или <code>/set daily 12:00</code></blockquote>"])
    bot.send("\n".join(lines), keyboard=nav(bot))


def change_setting(bot, store, command):
    match = re.fullmatch(r"/set(?:@\w+)?\s+(\w+)\s+([\d:]+)", command)
    if not match:
        return send_settings(bot, store)
    key, value = match.groups()
    is_daily = key == "daily" and re.fullmatch(r"(?:[01]\d|2[0-3]):[0-5]\d", value)
    if key in SETTINGS and value.isdecimal() and len(value) <= 3 and SETTINGS[key][1] <= int(value) <= SETTINGS[key][2]:
        value = int(value)
    elif not is_daily:
        bot.send(f'{icon("warn")} Проверьте параметр и значение. Текущие пороги доступны в /settings.')
        return
    store.set("settings", {**store.get("settings", {}), key: value})
    send_settings(bot, store)


def event_keyboard(event, store, actions):
    names = event_targets(event, store.get("alerts", {}).get("projects", {}))
    target = f"{event['id']}:{event['at']}"
    controls = [button("Разобрать журнал", "analyse:" + target, "stats")] if names and actions else []
    if controls and len(names) == 1 and event["title"].endswith(" остановился") and actions.can_restart(names[0]):
        controls.append(button("Запустить", "restart:" + target, "server"))
    return ([controls] if controls else []) + [[button("Проекты", "projects", "projects"), button("События", "events", "clock")]]


def send_event(bot, store, item, actions):
    severity = "ok" if item["kind"] == "recover" else "warn"
    title = viewer_event_title(item, getattr(bot, "projects", None))
    bot.send(f"{icon(severity)} <b>{escape(title)}</b>\n\n<blockquote>{item['body']}</blockquote>\n\n"
             f"{icon('clock')} {stamp(item['at'])}", keyboard=event_keyboard(item, store, actions))


def background_action(bot, lock, title, work):
    if not lock.acquire(blocking=False):
        return bot.send(f"<b>{title}</b>\n\nДождитесь завершения предыдущего запроса.")

    def run():
        try:
            bot.send(f"<b>{title}</b>\n\n<blockquote>{escape(work())}</blockquote>")
        except Exception:
            LOG.warning("Не удалось завершить действие проекта.")
        finally:
            lock.release()

    threading.Thread(target=run, daemon=True, name="project-action").start()


def dispatch(bot, store, update, actions=None, viewers=None):
    query = update.get("callback_query")
    message = query.get("message", {}) if query else update.get("message", {})
    sender = (query or message).get("from", {}).get("id")
    chat = message.get("chat", {})
    is_owner = sender == bot.chat
    viewer = (viewers or {}).get(sender) if type(sender) is int and not is_owner else None
    if chat.get("id") != sender or chat.get("type") != "private" or not (is_owner or viewer):
        if query:
            bot.call("answerCallbackQuery", {"callback_query_id": query["id"]})
        return
    text = message.get("text", "").strip() if not query else ""
    if query:
        bot.call("answerCallbackQuery", {"callback_query_id": query["id"]})
        command = query.get("data", "")
    else:
        match = re.match(r"^/(\w+)", text)
        command = match[1] if match else ""
    if viewer:
        if command not in VIEW_COMMANDS:
            return
        bot = viewer
        actions = None
    if command in ("start", "status"):
        existing = message.get("message_id") if query and "Последний замер:" in message.get("caption", "") else None
        live_status(bot, store, new_panel=command == "start", previous_panel=existing)
    elif command == "stats":
        send_status(bot, store, daily=True)
    elif command == "limits":
        send_limits(bot, store)
    elif command == "projects":
        send_projects(bot, store)
    elif command == "events":
        send_history(bot, store, actions)
    elif query and command == "clear_events":
        latest = store.events(limit=1)
        if latest:
            bot.send("<b>Очистить историю событий?</b>\n\nСписок событий будет очищен.",
                     keyboard=[[button("Очистить", f"clear:{latest[0]['id']}", "clock"), button("Отмена", "events", "server")]])
    elif query and re.fullmatch(r"clear:\d{1,18}", command):
        with EVENT_LOCK:
            store.clear_events(int(command.split(":")[1]))
        send_history(bot, store, actions)
    elif query and actions and (action := re.fullmatch(r"(event|analyse|restart|confirm_restart):(\d{1,18}):(\d{1,12})", command)):
        verb, key, at = action.groups()
        event = store.event(int(key), int(at))
        names = event_targets(event, store.get("alerts", {}).get("projects", {})) if event else []
        if not names:
            return bot.send("Событие недоступно.", keyboard=nav(bot))
        if verb == "event":
            return send_event(bot, store, event, actions)
        if verb == "analyse":
            return background_action(bot, actions.analysis_lock, "Разбор журнала", lambda: actions.analyze(event, names))
        if len(names) == 1 and event["title"].endswith(" остановился") and actions.can_restart(names[0]):
            if verb == "restart":
                bot.send(f"<b>Запустить {escape(names[0])}?</b>",
                         keyboard=[[button("Подтвердить", f"confirm_restart:{key}:{at}", "server"),
                                    button("Отмена", "projects", "projects")]])
            else:
                background_action(bot, actions.restart_lock, escape(names[0]), lambda: actions.restart(names[0]))
    elif command == "settings":
        send_settings(bot, store)
    elif command == "set":
        change_setting(bot, store, text)


def collect(collector, store, interval):
    # Use a full sampling window for CPU and network rates after startup.
    if STOP.wait(interval):
        return
    while not STOP.is_set():
        began = time.monotonic()
        try:
            now = int(time.time())
            sample = collector.sample(now)
            store.save_sample(sample)
            local = local_date(now)
            time_of_day = local.strftime("%H:%M")
            target = store.settings()["daily"]
            ran_before = store.get("daily_observed", None)
            if time_of_day >= target and (ran_before or time_of_day == target):
                store.daily(local.date().isoformat(), now, "Сводка за сутки", "")
            elif time_of_day < target or ran_before is None:
                store.set("daily_observed", time_of_day < target)
        except Exception:
            LOG.exception("Не удалось собрать метрики")
        STOP.wait(max(1, interval - (time.monotonic() - began)))


def notify(bot, store, actions=None):
    while not STOP.is_set():
        delay = 2
        try:
            with EVENT_LOCK:
                item = store.pending()
                if item is not None:
                    if item["kind"] == "daily":
                        send_status(bot, store, daily=True)
                    else:
                        send_event(bot, store, item, actions)
                    store.sent(item["id"])
                    delay = 1.1
        except TelegramError as error:
            delay = max(20, error.retry)
            if error.code in (400, 403):
                LOG.warning("Telegram не принял уведомление (код %s).", error.code)
        except Exception:
            LOG.exception("Не удалось отправить уведомление")
            delay = 10
        STOP.wait(delay)


def deliver_viewer_events(bot, store, cursor):
    for item in store.viewer_events_after(*cursor):
        if scoped_project_name(item, bot.projects):
            try:
                send_event(bot, store, item, None)
            except TelegramError as error:
                if error.code not in (400, 403):
                    raise
        cursor = [item["at"], item["id"]]
        store.set_viewer_cursor(bot.chat, cursor)


def notify_viewer(bot, store):
    cursor = store.viewer_cursor(bot.chat)
    store.set_viewer_cursor(bot.chat, cursor)
    while not STOP.is_set():
        delay = 3
        try:
            deliver_viewer_events(bot, store, store.viewer_cursor(bot.chat))
        except TelegramError as error:
            delay = max(15, error.retry)
            LOG.info("Уведомление зрителю отложено (код %s).", error.code)
        except Exception:
            delay = 15
            LOG.exception("Не удалось проверить события для зрителя")
        STOP.wait(delay)


def polling(bot, store, actions=None, viewers=None):
    offset = int(store.get("offset", 0))
    failures = 0
    while not STOP.is_set():
        try:
            updates = bot.call("getUpdates", {"offset": offset, "timeout": 20,
                               "allowed_updates": ["message", "callback_query"]}, timeout=28)
            store.telegram_state(True, int(time.time()))
            failures = 0
        except TelegramError as error:
            failures += 1
            if error.code in (0, 500, 502, 503, 504):
                store.telegram_state(False, int(time.time()))
            elif error.code in (401, 409) and failures in (1, 10):
                LOG.warning("Не удалось начать опрос Telegram (код %s).", error.code)
            STOP.wait(max(error.retry, min(45, 3 * failures)))
            continue
        for update in updates or []:
            try:
                dispatch(bot, store, update, actions, viewers)
            except TelegramError as error:
                LOG.info("Ответ Telegram не доставлен (код %s).", error.code)
            except Exception:
                LOG.exception("Не удалось обработать запрос")
            offset = update["update_id"] + 1
            store.set("offset", offset)


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--config", default="config.json")
    parser.add_argument("--check", action="store_true")
    parser.add_argument("--output", default="preview.png")
    args = parser.parse_args()
    config_path = Path(args.config).resolve()
    config = json.loads(config_path.read_text(encoding="utf-8-sig"))
    collector = Collector(config)
    if args.check:
        time.sleep(1)
        sample = collector.sample(int(time.time()))
        Path(args.output).write_bytes(panel(sample, [sample], "Проверка мониторинга", stamp(sample["at"])))
        print(f"CPU {percent(sample['cpu'])}, RAM {percent(sample['ram'])}, диск {percent(sample['disk'])}, "
              f"PM2: {len(sample['projects']) if sample['projects'] is not None else 'нет ответа'}, "
              f"ping: {sample['ping']} мс")
        return
    token = config.get("token", "")
    owner = config.get("owner", 0)
    if not re.fullmatch(r"\d+:[A-Za-z0-9_-]{20,}", token) or not isinstance(owner, int) or owner <= 0:
        raise SystemExit("Укажите токен отдельного бота и Telegram ID владельца.")
    viewer_ids = config.get("viewers", [])
    if not isinstance(viewer_ids, list) or any(type(user_id) is not int or user_id <= 0 for user_id in viewer_ids):
        raise SystemExit("Укажите положительные числовые Telegram ID в списке viewers.")
    scopes = config.get("viewer_projects", {})
    if (not isinstance(scopes, dict) or any(
        not isinstance(names, list) or not names or
        any(not isinstance(name, str) or not re.fullmatch(r"[a-zA-Z0-9_.@-]+", name) for name in names)
        for names in scopes.values()
    )):
        raise SystemExit("В viewer_projects нужны списки имён проектов по Telegram ID.")
    viewers = {
        user_id: Telegram(token, user_id, read_only=True,
                          projects=frozenset(scopes[str(user_id)]) if str(user_id) in scopes else None)
        for user_id in set(viewer_ids) - {owner}
    }
    os.umask(0o077)
    store = Store(str(config_path.parent / "data" / "monitor.sqlite3"))
    bot = Telegram(token, owner)
    actions = ProjectActions(config, config_path.parent)
    for event in (signal.SIGINT, signal.SIGTERM):
        signal.signal(event, lambda *_: STOP.set())
    threads = [
        threading.Thread(target=collect, args=(collector, store, 60), daemon=True, name="collector"),
        threading.Thread(target=notify, args=(bot, store, actions), daemon=True, name="notifier"),
        threading.Thread(target=refresh_panels, args=(bot, store), daemon=True, name="dashboard"),
    ]
    threads.extend(threading.Thread(target=refresh_panels, args=(viewer, store), daemon=True, name="viewer-dashboard")
                   for viewer in viewers.values())
    threads.extend(threading.Thread(target=notify_viewer, args=(viewer, store), daemon=True, name="viewer-notifier")
                   for viewer in viewers.values() if viewer.projects is not None)
    for thread in threads:
        thread.start()
    polling(bot, store, actions, viewers)
    for thread in threads:
        thread.join(timeout=8)


if __name__ == "__main__":
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s")
    main()
