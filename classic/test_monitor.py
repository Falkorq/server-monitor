from io import BytesIO
from pathlib import Path
from tempfile import TemporaryDirectory
from types import SimpleNamespace
import unittest
from unittest.mock import patch
import json
from PIL import Image
from bot import Telegram, TelegramError, deliver_viewer_events, dispatch, live_status, send_history, send_projects, send_status, stamp
from canvas import core_equivalent, limits_panel, moscow_time, panel, sampled_peaks
from metrics import cpu_percent, tail_errors
from project_actions import ProjectActions, event_targets, redact
from state import SEP, Store, DEFAULTS, assess


def sample(at=123456):
    return {"at":at, "boot":"a", "cpu":30, "cores":[25,31,32,32], "ram":62, "ram_total":8*2**30,
            "ram_free":3*2**30, "disk":50, "disk_free":35*2**30, "swap":0, "swap_total":2**29,
            "temperature":None, "uptime":15000, "ping":24, "loss":0, "rx":13500, "tx":7400,
            "projects":{}, "top":{"cpu":None,"ram":None}, "endpoints":[]}


def project(online=1, restarts=0):
    return {"online":online, "cpu":10, "ram":2**25, "restarts":{"0":restarts},
            "errors":0, "errors_available":True, "pids":{}}


class Tests(unittest.TestCase):
    def test_clear_events_preserves_daily_stats_live_flags_and_new_events(self):
        with TemporaryDirectory() as directory:
            store = Store(Path(directory) / "store.sqlite")
            store.set("alerts", {"flags": {"ram": {"reported": True}}})
            with store.open() as db:
                store.add(db, 100, "restart", "Проект app перезапустился", "Ошибка")
            event = store.events()[0]
            store.daily("2026-11-29", 101, "Сводка", "")
            with store.open() as db:
                store.add(db, 102, "alarm", "Новое событие", "")
            self.assertEqual(store.clear_events(event["id"]), 1)
            self.assertIsNone(store.event(event["id"], 100))
            self.assertEqual([row["at"] for row in store.events()], [102])
            self.assertEqual([row["at"] for row in store.events(include_hidden=True)], [102, 100])
            self.assertEqual(store.pending()["kind"], "daily")
            self.assertTrue(store.get("alerts")["flags"]["ram"]["reported"])

    def test_groq_request_uses_recent_logs_with_redacted_secrets(self):
        with TemporaryDirectory() as directory:
            root = Path(directory)
            err = root / "app-error.log"
            outside = root.parent / "outside-should-not-be-read.log"
            err.write_text("Error: <example>\nBOT_TOKEN=123456:aaaaaaaaaaaaaaaaaaaaaaa\n"
                           "Authorization: Bearer secretvalue\nTraceback: settings.py\n", encoding="utf-8")
            seen = []
            def fetch(request, timeout):
                seen.append(json.loads(request.data))
                return BytesIO(b'{"choices":[{"message":{"content":"Checked"}}]}')
            fake = [{"name": "app", "pm2_env": {"pm_err_log_path": str(err), "pm_out_log_path": str(outside)}}]
            actions = ProjectActions({}, root, fetch=fetch, entries=lambda _cmd: fake)
            actions.pm2_logs = root
            with patch.object(actions, "key", return_value="gsk_test_value"):
                self.assertEqual(actions.analyze({"title": "Boom", "at": 100}, ["app"]), "Checked")
            text = seen[0]["messages"][1]["content"]
            self.assertIn("Traceback: settings.py", text)
            self.assertNotIn("aaaaaaaaaa", text)
            self.assertNotIn("secretvalue", text)
            self.assertNotIn("outside-should", text)
            self.assertNotIn("hidden-cookie", redact("Cookie: session=hidden-cookie; x=extra"))

    def test_restart_only_uses_stopped_instances_and_keeps_yui_protected(self):
        calls = []
        snapshots = iter([
            [{"name":"app","pm_id":1,"pm2_env":{"status":"online"}},
             {"name":"app","pm_id":2,"pm2_env":{"status":"stopped"}},
             {"name":"other","pm_id":3,"pm2_env":{"status":"errored"}}],
            [{"name":"app","pm_id":2,"pm2_env":{"status":"online"}}],
        ])
        def run(args, **kwargs):
            calls.append(args)
            return SimpleNamespace(returncode=0)
        actions = ProjectActions({"pm2":"pm2"}, ".", run=run, entries=lambda _cmd: next(snapshots))
        self.assertFalse(actions.can_restart("yui"))
        self.assertFalse(actions.can_restart("--all"))
        self.assertFalse(actions.can_restart("redis.service"))
        with patch("project_actions.time.sleep"):
            self.assertIn("Статус подтверждён", actions.restart("app"))
        self.assertEqual(calls,[["pm2","restart","2"]])
        self.assertEqual(event_targets({"title":"Всплеск ошибок"+SEP+"Sender","kind":"alarm"}, {"sender-bot":{}}),
                         ["sender-bot"])

    def test_restart_button_requires_owner_and_confirmation(self):
        with TemporaryDirectory() as directory:
            store = Store(Path(directory) / "store.sqlite")
            store.set("alerts", {"projects": {"app": {}}})
            with store.open() as db:
                store.add(db, 100, "project", "Проект app остановился", "0 из 1")
            key = store.events()[0]["id"]
            calls = []
            bot = SimpleNamespace(chat=42, call=lambda *args: None,
                                  send=lambda text, **options: calls.append((text, options)))
            actions = ProjectActions({}, directory)
            def press(command, sender=42):
                dispatch(bot, store, {"callback_query": {"id": "x", "from": {"id": sender},
                         "message": {"chat": {"id": 42, "type": "private"}}, "data": command}}, actions)
            with patch("bot.background_action") as run:
                press(f"restart:{key}:100")
                self.assertIn("Запустить app?", calls[-1][0])
                run.assert_not_called()
                press(f"confirm_restart:{key}:100", sender=99)
                run.assert_not_called()
                press(f"confirm_restart:{key}:100")
                run.assert_called_once()
                store.clear_events(key)
                press(f"confirm_restart:{key}:100")
                self.assertEqual(run.call_count, 1)
    def test_cpu(self):
        self.assertEqual(cpu_percent({"cpu":(100,10)}, {"cpu":(200,70)}), {"cpu":40})

    def test_cpu_hold_recovery_and_reboot(self):
        data = sample()
        state = {"flags":{}, "projects":{}}
        data["cpu"] = 88
        for minute in range(3):
            data["at"] = 123456 + minute * 60
            self.assertEqual(assess(data, None, state, DEFAULTS), [])
        data["at"] += 60
        self.assertEqual(assess(data, None, state, DEFAULTS)[0][1], "Процессор перегружен")
        data["at"] += 60
        self.assertEqual(assess(data, None, state, DEFAULTS), [])
        data["boot"], data["cpu"] = "b", 40
        self.assertEqual([event[0] for event in assess(data, None, state, DEFAULTS)], ["reboot", "recover"])

    def test_project_stop_recovery_and_restart(self):
        data = sample()
        data["projects"] = {"online":project(), "retired":project(0)}
        state = {"flags":{}, "projects":{}}
        self.assertEqual(assess(data, None, state, DEFAULTS), [])
        data["projects"]["online"] = project(0)
        self.assertEqual(assess(data, None, state, DEFAULTS)[0][0], "project")
        data["projects"]["online"] = project(1, 1)
        self.assertEqual([event[0] for event in assess(data, None, state, DEFAULTS)], ["recover", "restart"])

    def test_missing_pm2_does_not_claim_stopped(self):
        data = sample()
        data["projects"] = {"tiktok":project()}
        state = {"flags":{}, "projects":{}}
        assess(data, None, state, DEFAULTS)
        data.update(projects={"site.service":project()}, pm2_available=False)
        self.assertEqual(assess(data, None, state, DEFAULTS), [])

    def test_store_outbox_daily_and_api_recovery(self):
        with TemporaryDirectory() as directory:
            path = Path(directory) / "state.sqlite"
            store = Store(path)
            data = sample()
            data["ram"] = 91
            initial = data["at"]
            store.save_sample(data)
            self.assertEqual(store.latest()["ram"], 91)
            self.assertIn("Память", store.pending()["title"])
            db = Store(path)
            db.sent(db.pending()["id"])
            db.daily("2026-11-28", initial, "Сводка", "")
            db.daily("2026-11-28", initial, "Сводка", "")
            self.assertEqual(len(db.events(omit_daily=False)), 2)
            db.sent(db.pending()["id"])
            db.telegram_state(False, initial)
            db.telegram_state(True, initial + 130)
            self.assertIn("Telegram", db.pending()["title"])

    def test_owner_and_png(self):
        data = sample()
        self.assertEqual(Image.open(BytesIO(panel(data,[data],"Сервер работает нормально","28.11.2026"))).size,(1080,1109))
        calls = []
        class Fake:
            chat = 42
            def send(self,*args,**kwargs):
                calls.append((args,kwargs))
        with TemporaryDirectory() as directory:
            store = Store(Path(directory) / "checks.sqlite")
            bot = Fake()
            message = {"message":{"from":{"id":43},"chat":{"id":43,"type":"private"},"text":"/start"}}
            dispatch(bot,store,message)
            self.assertEqual(calls,[])
            message["message"].update({"from":{"id":42},"chat":{"id":42,"type":"private"},"text":"/set ram 95"})
            dispatch(bot,store,message)
            self.assertEqual(store.settings()["ram"],95)
            message["message"]["text"] = "/start"
            dispatch(bot,store,message)
            self.assertIn("первый замер",calls[-1][0][0])

    def test_server_limits_show_latest_peak_time_and_full_cpu_scale(self):
        class Fake:
            chat = 42

            def send(self, text, **kwargs):
                self.text, self.options = text, kwargs

        data = sample()
        data["cpu"], data["cpu_count"], data["disk_total"] = 80, 4, 70 * 2**30
        other = dict(data, at=data["at"] + 60, cpu=20, ram=92)
        peak_time = stamp(data["at"])
        self.assertEqual(core_equivalent(80, 4), "3,2 из 4 vCPU")
        self.assertEqual(sampled_peaks([data, other])["cpu"]["at"], data["at"])
        self.assertEqual(moscow_time(0), "03:00")
        self.assertEqual(Image.open(BytesIO(limits_panel(other, [data, other], peak_time))).size, (1080, 644))
        with TemporaryDirectory() as directory:
            store = Store(Path(directory) / "checks.sqlite")
            store.save_sample(data)
            store.save_sample(other)
            bot = Fake()
            dispatch(bot, store, {"message": {"from": {"id": 42}, "chat": {"id": 42, "type": "private"}, "text": "/limits"}})
            self.assertIn("Максимум сервера", bot.text)
            self.assertIn("3,2 из 4 vCPU", bot.text)
            self.assertIn(peak_time, bot.text)
            self.assertIn("70,0 ГиБ", bot.text)
            self.assertTrue(bot.options["photo"].startswith(b"\x89PNG"))

    def test_viewer_has_separate_panel_and_cannot_change_monitoring(self):
        class Fake:
            def __init__(self, chat, read_only=False):
                self.chat = chat
                self.read_only = read_only
                self.messages = []

            def send(self, text, **kwargs):
                self.messages.append((text, kwargs))
                return {"message_id": 5}

            def call(self, method, params):
                if method != "answerCallbackQuery":
                    raise AssertionError(method)

        with TemporaryDirectory() as directory:
            store = Store(Path(directory) / "checks.sqlite")
            store.save_sample(sample())
            with store.open() as db:
                store.add(db, 100, "alarm", "Контрольное событие", "Журнал проекта")
            event = store.events()[0]
            owner, viewer = Fake(42), Fake(43, read_only=True)

            def command(text, sender=43, chat_type="private"):
                dispatch(owner, store, {"message": {"from": {"id": sender},
                    "chat": {"id": sender, "type": chat_type}, "text": text}}, viewers={43: viewer})

            def callback(data):
                dispatch(owner, store, {"callback_query": {"id": "test", "from": {"id": 43},
                    "message": {"chat": {"id": 43, "type": "private"}}, "data": data}},
                    viewers={43: viewer})

            command("/start", sender=42)
            previous = store.get("live_dashboard")
            command("/start")
            self.assertEqual(store.get("live_dashboard"), previous)
            self.assertEqual(store.get("live_dashboard:43")["chat_id"], 43)
            command("/events")
            text, options = viewer.messages[-1]
            self.assertIn("Контрольное событие", text)
            self.assertNotIn("Журнал проекта", text)
            self.assertTrue({"projects", "stats", "events", "limits"} <= {
                b["callback_data"] for row in options["keyboard"] for b in row
            })
            self.assertTrue(all(b["callback_data"] not in {"clear_events", "settings"}
                                for row in options["keyboard"] for b in row))
            count = len(viewer.messages)
            command("/start", sender=44)
            command("/start", chat_type="group")
            command("/set ram 99")
            for action in (f"clear:{event['id']}", f"confirm_restart:{event['id']}:{event['at']}",
                           f"analyse:{event['id']}:{event['at']}"):
                callback(action)
            self.assertEqual(len(viewer.messages), count)
            self.assertEqual(store.settings()["ram"], DEFAULTS["ram"])
            self.assertIsNotNone(store.event(event["id"], event["at"]))

    def test_project_scope_filters_views_and_notifies_each_viewer_independently(self):
        class Fake:
            read_only = True
            projects = {"yui", "altyui"}

            def __init__(self, chat, blocked=False):
                self.chat = chat
                self.messages = []
                self.blocked = blocked

            def send(self, text, **kwargs):
                if self.blocked:
                    raise TelegramError(403)
                self.messages.append(text)

        with TemporaryDirectory() as directory:
            store = Store(Path(directory) / "checks.sqlite")
            base = 200_000
            data = sample(base + 200)
            data["projects"] = {"yui": project(), "altyui": project(), "tiktok": project()}
            store.save_sample(data)
            with store.open() as db:
                for at, kind, title in (
                    (100, "project", "Проект yui остановился"),
                    (201, "restart", "Проект tiktok перезапустился"),
                    (201, "project", "Проект yui остановился"),
                    (202, "restart", "Проект altyui перезапустился"),
                    (202, "recover", "Восстановлено" + SEP + "Проект yui остановился"),
                    (203, "reboot", "Сервер перезагрузился"),
                ):
                    store.add(db, base + at, kind, title, "Состояние проверено.")
            first, second = Fake(43, blocked=True), Fake(44)
            for viewer in (first, second):
                store.set_viewer_cursor(viewer.chat, [base + 200, 0])
                deliver_viewer_events(viewer, store, store.viewer_cursor(viewer.chat))
            self.assertEqual(len(second.messages), 3)
            self.assertIn("снова работает", second.messages[-1])
            self.assertNotIn("tiktok", "\n".join(second.messages))
            self.assertEqual(store.pending()["at"], base + 100)
            deliver_viewer_events(second, store, store.viewer_cursor(second.chat))
            self.assertEqual(len(second.messages), 3)
            second.messages.clear()
            send_projects(second, store)
            self.assertIn("yui", second.messages[0])
            self.assertIn("altyui", second.messages[0])
            send_history(second, store)
            self.assertIn("Сервер перезагрузился", second.messages[-1])
            send_status(second, store, daily=True)
            self.assertIn("altyui", second.messages[-1])
            self.assertNotIn("tiktok", "\n".join(second.messages))

    def test_dashboard_updates_in_place_and_stops_when_deleted(self):
        with TemporaryDirectory() as directory:
            store = Store(Path(directory) / "checks.sqlite")
            class Fake:
                chat = 42
                sent = 0
                deleted = False
                edits = []
                def send(self, text, **kwargs):
                    self.sent += 1
                    return {"message_id": self.sent}
                def edit_photo(self, message_id, text, image, buttons):
                    if self.deleted:
                        raise TelegramError(400, missing_message=True)
                    self.edits.append(message_id)
                    assert image.startswith(b'\x89PNG')
            bot = Fake()
            data = sample()
            store.save_sample(data)
            live_status(bot, store, background=True)
            self.assertEqual(bot.sent, 0)
            live_status(bot, store, new_panel=True)
            live_status(bot, store, background=True)
            self.assertEqual(bot.sent, 1)
            self.assertEqual(bot.edits, [])
            data["at"] += 60
            store.save_sample(data)
            live_status(bot, Store(store.path), background=True)
            self.assertEqual(bot.edits, [1])
            self.assertEqual(bot.sent, 1)
            live_status(bot, store, new_panel=True)
            data["at"] += 60
            store.save_sample(data)
            live_status(bot, store, background=True)
            self.assertEqual(bot.edits, [1, 2])
            bot.deleted = True
            data["at"] += 60
            store.save_sample(data)
            live_status(bot, store, background=True)
            self.assertIsNone(store.get("live_dashboard"))
            self.assertEqual(bot.sent, 2)

    def test_photo_edit_uses_multipart_media_reference(self):
        from unittest.mock import patch
        response = BytesIO(b'{"ok":true,"result":{"message_id":11}}')
        bot = Telegram("123:test", 42)
        with patch("urllib.request.urlopen", return_value=response) as client:
            bot.edit_photo(11,"Status",b"png",[])
        req = client.call_args.args[0]
        self.assertTrue(req.full_url.endswith("/editMessageMedia"))
        self.assertIn(b'"media": "attach://photo"', req.data)
        self.assertIn(b'name="photo"; filename="server.png"', req.data)

    def test_log_counter_ignores_info_and_carries_incomplete_lines(self):
        with TemporaryDirectory() as directory:
            path = Path(directory) / "project.log"
            path.write_bytes(b"old\n")
            cursor, _ = tail_errors(path, None)
            with path.open("ab") as stream:
                stream.write(
                    b"2026-11-28 14:28:57: 2026-11-28 14:28:57,110 - ACC 12 - INFO - Got difference for channel 123 updates\n"
                    b"2026-11-28 14:28:57,110 - httpx - INFO - HTTP Request: POST fake\n"
                    b"2026-11-28 14:28:57,110 - ACC 12 - ERROR - Destination closed\n"
                    b'[warning] ignored\n{"level":50,"msg":"failed"}\nRuntimeError: unfinished'
                )
            cursor, count = tail_errors(path, cursor)
            self.assertEqual(count, 2)
            with path.open("ab") as stream:
                stream.write(b" now complete\n")
            _, count = tail_errors(path, cursor)
            self.assertEqual(count, 1)

    def test_sender_burst_grouped_and_rearmed_after_quiet_period(self):
        state = {"flags": {}, "projects": {}}
        data = sample()
        data["projects"] = {"sender-bot":project(), "sender-manager":project()}
        for project_data in data["projects"].values():
            project_data["errors"] = 20
        events = assess(data, None, state, DEFAULTS)
        self.assertEqual(len(events),1)
        self.assertEqual(events[0][1],"Всплеск ошибок"+SEP+"Sender")
        self.assertIn("sender-bot"+SEP+"20",events[0][2])
        data["at"] += 60
        self.assertEqual(assess(data, None, state, DEFAULTS), [])
        data["at"] += 360
        for project_data in data["projects"].values():
            project_data["errors"] = 0
        self.assertEqual(assess(data, None, state, DEFAULTS), [])
        data["at"] += 600
        self.assertEqual(assess(data, None, state, DEFAULTS), [])
        data["at"] += 60
        data["projects"]["sender-bot"]["errors"] = 31
        self.assertEqual(len(assess(data,None,state,DEFAULTS)),1)


if __name__ == "__main__":
    unittest.main()
