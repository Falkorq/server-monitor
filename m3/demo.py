from __future__ import annotations

import math
from datetime import datetime
from pathlib import Path
import sys

VENDOR = Path(__file__).with_name(".vendor")
if VENDOR.is_dir() and str(VENDOR) not in sys.path:
    sys.path.insert(0, str(VENDOR))

from canvas import overview_panel, peaks_panel, server_panel
from metrics import MOSCOW

NOW = int(datetime(2026, 12, 6, 12, 34, tzinfo=MOSCOW).timestamp())


def series(seed, *, cpu, ram, disk, cores, ping, rx, tx, uptime_s):
    items = []
    for index in range(289):
        at = NOW - 86400 + index * 300
        wave = math.sin(index / 14 + seed) * 9 + math.sin(index / 5 + seed * 2) * 3
        cpu_value = max(4, min(99, cpu + wave + (14 if 95 < index < 110 else 0)))
        ram_value = max(10, min(99, ram + math.sin(index / 28 + seed) * 4 + index * 0.01))
        items.append({
            "at": at,
            "boot": "boot",
            "cpu": round(cpu_value, 1),
            "cores": [round(max(1, min(100, cpu_value + (core - 1) * 7 + math.sin(index + core) * 6)), 1)
                      for core in range(1, cores + 1)],
            "cpu_count": cores,
            "ram": round(ram_value, 1),
            "ram_total": 8 * 2**30,
            "ram_free": int((100 - ram_value) / 100 * 8 * 2**30),
            "disk": disk,
            "disk_total": 80 * 2**30,
            "disk_free": int((100 - disk) / 100 * 80 * 2**30),
            "swap": 0 if seed == 2 else 8,
            "swap_total": 0 if seed == 2 else 2 * 2**30,
            "uptime": uptime_s - (NOW - at),
            "temperature": 47 if seed == 1 else None,
            "ping": ping + math.sin(index / 9) * 3,
            "loss": 0 if seed == 1 else 0.5,
            "rx": rx + int(math.sin(index / 7) * 120000),
            "tx": tx + int(math.cos(index / 8) * 50000),
            "projects": {
                "yui": {"online": 1, "instances": 1, "cpu": 8, "ram": 350 * 2**20,
                        "restarts": {"0": 2}, "pids": {"0": 120}, "errors": 0, "errors_available": True},
                "altyui": {"online": 1, "instances": 1, "cpu": 4, "ram": 220 * 2**20,
                           "restarts": {"0": 0}, "pids": {"0": 121}, "errors": 0, "errors_available": True},
                "sender-bot": {"online": 0 if seed == 2 else 1, "instances": 1, "cpu": 2, "ram": 180 * 2**20,
                               "restarts": {"0": 1}, "pids": {"0": 122}, "errors": 0, "errors_available": True},
            },
            "endpoints": [
                {"name": "сайт", "ok": True, "status": 200, "ms": 203, "slow_ms": 1500, "tls_days": 64},
                {"name": "api", "ok": seed == 1, "status": 200 if seed == 1 else 502,
                 "ms": 412 if seed == 1 else 0, "slow_ms": 1500, "tls_days": 32},
            ],
            "top": {"cpu": {"name": "node", "cpu": 18, "ram": 380 * 2**20},
                    "ram": {"name": "node", "cpu": 18, "ram": 380 * 2**20}},
            "pm2_available": True,
            "systemd_available": True,
            "hostname": "nyx" if seed == 1 else "lux",
        })
    return items


def peaks(items):
    result = {}
    for key in ("cpu", "ram", "disk", "swap"):
        values = [item for item in items if item.get(key) is not None]
        result[key] = max(values, key=lambda item: (item[key], item["at"]), default=None)
    return result


def main():
    first = series(1, cpu=38, ram=61, disk=54, cores=4, ping=24, rx=1_250_000, tx=340_000,
                   uptime_s=18 * 86400 + 4 * 3600)
    second = series(2, cpu=14, ram=34, disk=28, cores=2, ping=31, rx=210_000, tx=86_000,
                    uptime_s=4 * 86400 + 2 * 3600)
    entries = [
        {"index": 0, "id": "main", "name": "main / nyx", "tagline": "Москва · основной",
         "sample": first[-1], "online": True, "status": {"tone": "ok", "label": "работает нормально"}},
        {"index": 1, "id": "edge", "name": "edge / lux", "tagline": "Питер · бэкап",
         "sample": second[-1], "online": True, "status": {"tone": "warn", "label": "сайт отвечает медленно"}},
    ]
    for entry, data in ((entries[0], first), (entries[1], second)):
        entry["peaks"] = peaks(data)
        entry["capacity"] = {"line": "4 vCPU · 8 ГиБ RAM · 80 ГиБ диск" if entry["index"] == 0
                             else "2 vCPU · 8 ГиБ RAM · 80 ГиБ диск"}
        entry["projects_label"] = "проекты 3 / 3" if entry["index"] == 0 else "проекты 2 / 3"
    open("preview-overview.png", "wb").write(overview_panel(entries, NOW))
    open("preview-detail.png", "wb").write(server_panel(entries[0], first, "06.12 · 12:34 МСК",
                                                         projects_label="проекты 3 / 3"))
    open("preview-peaks.png", "wb").write(peaks_panel(entries, "06.12.2026 · 12:34 МСК", updated_at=NOW))
    print("previews written")


if __name__ == "__main__":
    main()
