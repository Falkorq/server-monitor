from __future__ import annotations

from io import BytesIO
import json
from pathlib import Path
from tempfile import TemporaryDirectory
from types import SimpleNamespace
import threading
import unittest
from unittest.mock import patch

from PIL import Image

import bot
import demo
from canvas import overview_panel, peaks_panel, server_panel
from metrics import sampled_peaks
from project_actions import event_targets, redact
import rich
from remote_collector import build_script
from state import DEFAULTS, Store, assess
from transport import ssh_args


def sample(at=123456, **overrides):
    data = {
        "at": at, "boot": "a", "cpu": 30, "cores": [25, 31, 32, 32], "cpu_count": 4,
        "ram": 62, "ram_total": 8 * 2**30, "ram_free": 3 * 2**30,
        "disk": 50, "disk_free": 35 * 2**30, "disk_total": 80 * 2**30,
        "swap": 0, "swap_total": 2**29, "temperature": None, "uptime": 15000,
        "ping": 24, "loss": 0, "rx": 13500, "tx": 7400,
        "projects": {}, "top": {"cpu": None, "ram": None}, "endpoints": [],
        "pm2_available": True, "systemd_available": True, "hostname": "test",
    }
    data.update(overrides)
    return data


def project(online=1, restarts=0):
    return {"online": online, "cpu": 10, "ram": 2**25, "restarts": {"0": restarts},
            "errors": 0, "errors_available": True, "pids": {}}


class FakeActions:
    def __init__(self):
        self.analysis_lock = threading.Lock()
        self.restart_lock = threading.Lock()

    def can_restart(self, name):
        return True


def fake_server(server_id, index, name, tagline="", actions=None):
    return SimpleNamespace(id=server_id, name=name, short=server_id, tagline=tagline,
                           index=index, config={}, actions=actions or FakeActions())


class FakeBot:
    def __init__(self, chat=42, read_only=False):
        self.chat = chat
        self.read_only = read_only
        self.dashboard_lock = threading.Lock()
        self.messages = []
        self.edits = []
        self.calls = []

    def send(self, text, photo=None, keyboard=None):
        self.messages.append((text, photo, keyboard))
        return {"message_id": len(self.messages)}

    def edit_photo(self, message_id, text, photo, keyboard):
        self.edits.append((message_id, text, photo, keyboard))

    def send_rich(self, html, fallback_text, keyboard=None):
        self.messages.append((html, fallback_text, keyboard))
        return {"message_id": len(self.messages)}

    def edit_rich(self, message_id, html, fallback_text, keyboard):
        self.edits.append((message_id, html, fallback_text, keyboard))

    def send_photo(self, photo, keyboard=None):
        self.messages.append(("", photo, keyboard))
        return {"message_id": len(self.messages)}

    def edit_card(self, message_id, photo):
        self.edits.append((message_id, photo))

    def call(self, method, params=None, *args, **kwargs):
        self.calls.append((method, params))
        return None


class StoreTests(unittest.TestCase):
    def test_servers_are_isolated_and_events_carry_server(self):
        with TemporaryDirectory() as directory:
            store = Store(Path(directory) / "store.sqlite")
            store.save_sample("main", sample(1000, ram=91), store.settings())
            store.save_sample("edge", sample(1000, ram=20), store.settings())
            main_events = store.events(server="main")
            edge_events = store.events(server="edge")
            self.assertTrue(any("Память" in row["title"] for row in main_events))
            self.assertFalse(any("Память" in row["title"] for row in edge_events))
            self.assertEqual(store.latest("edge")["ram"], 20)
            self.assertEqual(store.series("main", 0)[0]["ram"], 91)

    def test_cpu_hold_recovery_and_reboot(self):
        data = sample()
        state = {"flags": {}, "projects": {}}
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
        data["projects"] = {"online": project(), "retired": project(0)}
        state = {"flags": {}, "projects": {}}
        self.assertEqual(assess(data, None, state, DEFAULTS), [])
        data["projects"]["online"] = project(0)
        self.assertEqual(assess(data, None, state, DEFAULTS)[0][0], "project")
        data["projects"]["online"] = project(1, 1)
        self.assertEqual([event[0] for event in assess(data, None, state, DEFAULTS)], ["recover", "restart"])


class LogicTests(unittest.TestCase):
    def test_status_labels(self):
        self.assertEqual(bot.status_of(sample(1000), {}, 1100, {}), ("работает нормально", "ok"))
        self.assertEqual(bot.status_of(sample(1000), {"ram": {"reported": True}}, 1100, {})[1], "warn")
        self.assertEqual(bot.status_of(sample(1000), {}, 1100, {"down_since": 800})[1], "down")
        self.assertEqual(bot.status_of(None, {}, 1100, {})[0], "идёт первый замер")
        self.assertEqual(bot.projects_label(sample(projects={"a": {"online": 1}, "b": {"online": 0}}), {}),
                         "проекты 1 / 2")

    def test_event_targets_and_redaction(self):
        self.assertEqual(event_targets({"title": "Проект app остановился", "kind": "project"}, {"app": {}}), ["app"])
        self.assertEqual(event_targets({"title": "Проект app остановился", "kind": "project"}, {}), [])
        text = redact("BOT_TOKEN=123456:aaaaaaaaaaaaaaaaaaaaaaaa\nAuthorization: Bearer secretvalue\nok")
        self.assertNotIn("aaaaaaaaaa", text)
        self.assertNotIn("secretvalue", text)


class CanvasTests(unittest.TestCase):
    def entries(self):
        first = demo.series(1, cpu=38, ram=61, disk=54, cores=4, ping=24, rx=1_250_000,
                            tx=340_000, uptime_s=18 * 86400)
        second = demo.series(2, cpu=14, ram=34, disk=28, cores=2, ping=31, rx=210_000,
                             tx=86_000, uptime_s=4 * 86400)
        result = []
        for index, (name, data) in enumerate((("main / nyx", first), ("edge / lux", second))):
            entry = {"index": index, "id": name.split()[0], "name": name, "tagline": "Москва",
                     "sample": data[-1], "online": True,
                     "status": {"tone": "ok", "label": "работает нормально"},
                     "projects_label": "проекты 3 / 3",
                     "capacity": {"line": "4 vCPU · 8 ГиБ RAM · 80 ГиБ диск"},
                     "peaks": sampled_peaks(data)}
            result.append(entry)
        return result, first

    def test_card_sizes_and_chart_is_visible(self):
        entries, series = self.entries()
        overview = Image.open(BytesIO(overview_panel(entries, demo.NOW)))
        detail = Image.open(BytesIO(server_panel(entries[0], series, "06.12 · 12:34 МСК")))
        peaks = Image.open(BytesIO(peaks_panel(entries, "06.12.2026 · 12:34 МСК", updated_at=demo.NOW)))
        self.assertEqual(overview.size, (1080, 1330))
        self.assertEqual(detail.size, (1080, 1414))
        self.assertEqual(peaks.size, (1080, 898))
        blue = 0
        for y in range(680, 920, 4):
            for x in range(140, 980, 4):
                red, green, value = detail.convert("RGB").getpixel((x, y))
                if value > red + 25 and value > green + 15:
                    blue += 1
        self.assertGreater(blue, 20)

    def test_rich_panel_uses_table_and_rich_buttons(self):
        entries, _ = self.entries()
        rich.EMOJI.ids = {rich.GLYPHS["shield"]: "111", rich.GLYPHS["chart"]: "222",
                          rich.GLYPHS["calendar"]: "333", rich.GLYPHS["refresh"]: "444",
                          rich.GLYPHS["projects"]: "555", rich.GLYPHS["clock"]: "666",
                          rich.GLYPHS["settings"]: "777", rich.GLYPHS["back"]: "888"}
        servers = [fake_server("main", 0, "main / nyx"), fake_server("edge", 1, "edge / lux")]
        html = bot.overview_rich(entries, demo.NOW, {"main": 10, "edge": 12})
        html += "\n" + bot.rich_nav(None, servers, "overview", True)
        self.assertIn("<table bordered striped compact>", html)
        self.assertIn("<tg-emoji emoji-id=\"111\">", html)
        self.assertIn('data="view:main"', html)
        self.assertIn('style="success"', html)
        plain = rich.rich_to_plain(html)
        self.assertIn("main / nyx", plain)
        self.assertNotIn("<tg-button", plain)
        rich.EMOJI.ids = {}

    def test_telegram_send_and_edit_rich(self):
        sent = BytesIO(b'{"ok":true,"result":{"message_id":12}}')
        client = bot.Telegram("123:test", 42)
        with patch("urllib.request.urlopen", return_value=sent) as opened:
            result = client.send_rich("<h1>Test</h1>", "Test", [])
        self.assertEqual(result["message_id"], 12)
        request = opened.call_args.args[0]
        self.assertTrue(request.full_url.endswith("/sendRichMessage"))
        payload = json.loads(request.data)
        self.assertEqual(payload["rich_message"]["html"], "<h1>Test</h1>")

    def test_telegram_edit_uses_multipart_photo(self):
        response = BytesIO(b'{"ok":true,"result":{"message_id":11}}')
        client = bot.Telegram("123:test", 42)
        with patch("urllib.request.urlopen", return_value=response) as opened:
            client.edit_photo(11, "Status", b"png", [])
        request = opened.call_args.args[0]
        self.assertTrue(request.full_url.endswith("/editMessageMedia"))
        self.assertIn(b'"media": "attach://photo"', request.data)
        self.assertIn(b'name="photo"; filename="server.png"', request.data)


class RemoteTests(unittest.TestCase):
    def test_remote_script_contains_server_settings(self):
        script = build_script({"pm2": "/usr/bin/pm2", "services": ["nginx.service"],
                               "endpoints": [{"name": "сайт", "url": "https://example.com"}]})
        self.assertIn("nginx.service", script)
        self.assertIn("https://example.com", script)
        self.assertIn("pm2", script)

    def test_ssh_arguments_include_port_and_key(self):
        args = ssh_args({"host": "203.0.113.10", "user": "root", "port": 2222, "key": "~/.ssh/id_ed25519"})
        self.assertIn("-p", args)
        self.assertIn("2222", args)
        self.assertIn("-i", args)
        self.assertTrue(any(item.endswith(".ssh/id_ed25519") or item.endswith(".ssh\\id_ed25519") for item in args))


class DispatchTests(unittest.TestCase):
    def test_owner_viewer_and_restart_permissions(self):
        with TemporaryDirectory() as directory:
            store = Store(Path(directory) / "store.sqlite")
            store.save_sample("main", sample(1000), store.settings())
            store.save_sample("edge", sample(1000), store.settings())
            store.set("alerts:main", {"projects": {"app": {}}})
            with store.open() as db:
                store.add(db, "main", 1000, "project", "Проект app остановился", "0 из 1")
            event = store.events(server="main")[0]
            servers = [fake_server("main", 0, "main / nyx"), fake_server("edge", 1, "edge / lux")]
            owner = FakeBot(42)
            viewer = FakeBot(43, read_only=True)
            bot.dispatch(owner, store, servers, {"message": {"from": {"id": 42}, "chat": {"id": 42,
                         "type": "private"}, "text": "/start"}})
            self.assertEqual(len(owner.messages), 2)
            self.assertIsNotNone(store.get("dashboard:42"))
            bot.dispatch(viewer, store, servers, {"message": {"from": {"id": 43}, "chat": {"id": 43,
                         "type": "private"}, "text": "/start"}}, viewers={43: viewer})
            self.assertEqual(len(viewer.messages), 2)
            self.assertIsNotNone(store.get("dashboard:43"))
            count = len(viewer.messages)
            bot.dispatch(viewer, store, servers, {"message": {"from": {"id": 43}, "chat": {"id": 43,
                         "type": "private"}, "text": "/set ram 95"}}, viewers={43: viewer})
            self.assertEqual(len(viewer.messages), count)
            bot.dispatch(owner, store, servers, {"message": {"from": {"id": 42}, "chat": {"id": 42,
                         "type": "private"}, "text": "/set ram 95"}})
            self.assertEqual(store.settings()["ram"], 95)
            bot.dispatch(owner, store, servers, {"callback_query": {"id": "1", "from": {"id": 42},
                         "message": {"chat": {"id": 42, "type": "private"}}, "data": "view:edge"}})
            self.assertTrue(owner.edits)
            with patch("bot.background_action") as action:
                bot.dispatch(owner, store, servers, {"callback_query": {"id": "2", "from": {"id": 42},
                             "message": {"chat": {"id": 42, "type": "private"}},
                             "data": f"restart:main:{event['id']}:{event['at']}"}})
                self.assertIn("Запустить", owner.messages[-1][0])
                bot.dispatch(owner, store, servers, {"callback_query": {"id": "3", "from": {"id": 42},
                             "message": {"chat": {"id": 42, "type": "private"}},
                             "data": f"cr:main:{event['id']}:{event['at']}"}})
                action.assert_called_once()
                bot.dispatch(viewer, store, servers, {"callback_query": {"id": "4", "from": {"id": 43},
                             "message": {"chat": {"id": 43, "type": "private"}},
                             "data": f"cr:main:{event['id']}:{event['at']}"}}, viewers={43: viewer})
                self.assertEqual(action.call_count, 1)


if __name__ == "__main__":
    unittest.main()

