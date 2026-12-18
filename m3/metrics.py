"""Local and remote metric collection.

Local samples are taken by a persistent Collector, so CPU and network rates
are measured over the previous minute. A remote sample runs a short stdlib
probe over SSH and measures rates over roughly one second.
"""
from __future__ import annotations

import concurrent.futures
import glob
import json
import os
from pathlib import Path
import re
import shutil
import socket
import ssl
import subprocess
import time
import urllib.error
import urllib.request
from datetime import timedelta, timezone

try:
    from zoneinfo import ZoneInfo

    MOSCOW = ZoneInfo("Europe/Moscow")
except Exception:  # Windows without tzdata, and unusual minimal images.
    MOSCOW = timezone(timedelta(hours=3))

from remote_collector import build_script
from transport import TransportError, remote_python


def read(path):
    return Path(path).read_text(encoding="utf-8")


def cpu_counters():
    counters = {}
    for line in read("/proc/stat").splitlines():
        parts = line.split()
        if not re.fullmatch(r"cpu\d*", parts[0]):
            break
        values = list(map(int, parts[1:9]))
        counters[parts[0]] = (sum(values), values[3] + values[4])
    return counters


def core_count(sample):
    return sample.get("cpu_count") or len(sample.get("cores", []))


def sampled_peaks(series, keys=("cpu", "ram", "disk", "swap")):
    return {
        key: max((item for item in series if item.get(key) is not None),
                 key=lambda item: (item[key], item["at"]), default=None)
        for key in keys
    }


def cpu_percent(before, after):
    result = {}
    for name, (total, idle) in after.items():
        if name not in before:
            continue
        old_total, old_idle = before[name]
        elapsed = total - old_total
        if elapsed > 0:
            result[name] = round(max(0, min(100, 100 * (1 - (idle - old_idle) / elapsed))), 1)
    return result


def net_counters():
    totals = [0, 0]
    for line in read("/proc/net/dev").splitlines()[2:]:
        iface, metrics = line.split(":", 1)
        if iface.strip() == "lo":
            continue
        values = metrics.split()
        totals[0] += int(values[0])
        totals[1] += int(values[8])
    return totals


def host_metrics():
    mem = {}
    for line in read("/proc/meminfo").splitlines():
        label, value = line.split(":", 1)
        mem[label] = int(value.split()[0]) * 1024
    disk = shutil.disk_usage("/")
    thermal = []
    for path in glob.glob("/sys/class/thermal/thermal_zone*/temp"):
        try:
            region = Path(path).parent
            sensor = read(region / "type").strip().lower()
            if not any(key in sensor for key in ("cpu", "pkg", "soc", "x86")):
                continue
            degrees = float(read(path)) / 1000
            if 0 < degrees < 150:
                thermal.append(round(degrees, 1))
        except (OSError, ValueError):
            continue
    return {
        "ram": round((1 - mem["MemAvailable"] / mem["MemTotal"]) * 100, 1),
        "ram_total": mem["MemTotal"], "ram_free": mem["MemAvailable"],
        "swap": round((1 - mem["SwapFree"] / mem["SwapTotal"]) * 100, 1) if mem["SwapTotal"] else None,
        "swap_total": mem["SwapTotal"],
        "disk": round(disk.used / disk.total * 100, 1), "disk_free": disk.free, "disk_total": disk.total,
        "uptime": int(float(read("/proc/uptime").split()[0])),
        "boot": read("/proc/sys/kernel/random/boot_id").strip(),
        "temperature": max(thermal, default=None),
    }


def network_probe(hosts):
    for host in hosts:
        try:
            out = subprocess.run(
                ["ping", "-n", "-c", "3", "-i", "0.3", "-W", "1", "-w", "4", host],
                text=True, capture_output=True, timeout=5, env={**os.environ, "LC_ALL": "C"},
            )
            loss = re.search(r"([\d.]+)% packet loss", out.stdout)
            delay = re.search(r"= [\d.]+/([\d.]+)/[\d.]+/[\d.]+ ms", out.stdout)
            if delay and loss:
                return {"ping": float(delay[1]), "loss": float(loss[1]), "target": host}
        except (OSError, subprocess.TimeoutExpired):
            continue
    return {"ping": None, "loss": None, "target": None}


def process_table():
    """Read operating-system counters and process names. Command lines stay private."""
    table = {}
    page = os.sysconf("SC_PAGE_SIZE")
    for directory in glob.glob("/proc/[0-9]*"):
        try:
            line = read(Path(directory) / "stat")
            opening, closing = line.find("("), line.rfind(")")
            values = line[closing + 2:].split()
            table[int(Path(directory).name)] = {
                "name": line[opening + 1:closing], "parent": int(values[1]),
                "ticks": int(values[11]) + int(values[12]), "start": int(values[19]),
                "rss": max(0, int(values[21])) * page,
            }
        except (OSError, ValueError, IndexError):
            continue
    return table


def top_processes(table, before, duration):
    total = max(1, os.sysconf("SC_CLK_TCK") * duration * (os.cpu_count() or 1))
    recent = []
    for pid, process in table.items():
        old = before.get(pid)
        ticks = max(0, process["ticks"] - old["ticks"]) if old and old["start"] == process["start"] else 0
        recent.append({"name": process["name"][:40], "ram": process["rss"], "cpu": round(ticks / total * 100, 1)})
    return {"ram": max(recent, key=lambda item: item["ram"], default=None),
            "cpu": max(recent, key=lambda item: item["cpu"], default=None)}


LOG_PREFIX = re.compile(rb"^\s*(?:\d{4}-\d\d-\d\d[ T][\d:.+,Z-]+(?:\s+|:\s+))+")
LOG_LEVEL = re.compile(rb"^(?:(?:[\w.-]+|[A-Z]{2,12} \d+) - )*(?:\[)?(DEBUG|INFO|NOTICE|WARN(?:ING)?|ERROR|CRITICAL|FATAL)(?:\]|\s+-\s+|:\s+|\s+)", re.I)
RUNTIME_ERROR = re.compile(rb"^(?:Error:|[\w.]+(?:Error|Exception):|panic:|UnhandledPromiseRejection)", re.I)
ANSI = re.compile(rb"\x1b\[[0-9;]*m")


def is_error_line(line):
    line = LOG_PREFIX.sub(b"", ANSI.sub(b"", line)).strip().removeprefix(b"- ")
    if line.startswith(b"{"):
        try:
            record = json.loads(line)
        except (UnicodeError, ValueError):
            return False
        if not isinstance(record, dict):
            return False
        level = record.get("level") or record.get("levelname") or record.get("severity")
        if isinstance(level, int):
            return level >= 50
        return str(level).lower() in {"error", "critical", "fatal", "alert", "emergency"}
    level = LOG_LEVEL.match(line)
    if level:
        return level[1].upper() in (b"ERROR", b"CRITICAL", b"FATAL")
    return bool(RUNTIME_ERROR.match(line))


def tail_errors(path, previous):
    if not path:
        return None, 0
    try:
        with open(path, "rb") as stream:
            stat = os.fstat(stream.fileno())
            current = [stat.st_dev, stat.st_ino, stat.st_size]
            if previous is None:
                return current, 0
            offset = previous[2] if current[:2] == previous[:2] and stat.st_size >= previous[2] else 0
            start = max(offset, stat.st_size - 65536)
            stream.seek(start)
            chunk = stream.read(stat.st_size - start)
            last_newline = chunk.rfind(b"\n")
            if last_newline < 0:
                current[2] = start
                return current, 0
            current[2] = start + last_newline + 1
            complete = chunk[:last_newline + 1]
            if start > offset:
                complete = complete.split(b"\n", 1)[1]
            return current, sum(is_error_line(line) for line in complete.split(b"\n"))
    except OSError:
        return previous, 0


def pm2_entries(command):
    if not command:
        return None
    home = Path(os.environ.get("PM2_HOME", str(Path.home() / ".pm2")))
    ping = home / "rpc.sock"
    try:
        with socket.socket(socket.AF_UNIX, socket.SOCK_STREAM) as connection:
            connection.settimeout(1)
            connection.connect(str(ping))
        response = subprocess.run([command, "jlist"], text=True, capture_output=True, timeout=8, check=True)
        start = re.search(r"^[ \t]*\[\s*(?=\{|\])", response.stdout, re.M)
        if start is None:
            return None
        data, _ = json.JSONDecoder().raw_decode(response.stdout[start.start():].lstrip())
        return data if isinstance(data, list) else None
    except (OSError, ValueError, subprocess.SubprocessError):
        return None


def project_snapshot(command, table, log_offsets, ignore=("server-monitor",)):
    data = pm2_entries(command)
    if data is None:
        return None
    result = {}
    counted_logs = {}
    children = {}
    for pid, metrics in table.items():
        children.setdefault(metrics["parent"], []).append(pid)
    for entry in data:
        env = entry.get("pm2_env") or {}
        name = entry.get("name")
        if not name or name in ignore:
            continue
        group = result.setdefault(name, {"online": 0, "instances": 0, "cpu": 0.0, "ram": 0,
                                         "restarts": {}, "pids": {}, "errors": 0, "errors_available": False})
        group["instances"] += 1
        pm_id = str(entry.get("pm_id"))
        if env.get("status") == "online":
            group["online"] += 1
            pid = entry.get("pid")
            group["pids"][pm_id] = pid
            queue = [pid]
            descendants = set()
            while queue:
                current = queue.pop()
                if current in descendants or not isinstance(current, int) or current <= 0:
                    continue
                descendants.add(current)
                queue.extend(children.get(current, []))
            pm = entry.get("monit") or {}
            group["cpu"] += float(pm.get("cpu") or 0)
            group["ram"] += int(pm.get("memory") or 0)
            group.setdefault("processes", []).extend(descendants)
        group["restarts"][pm_id] = int(env.get("restart_time") or 0)
        path = env.get("pm_err_log_path")
        key = name, path
        if path and key not in counted_logs:
            counted_logs[key] = True
            cursor, count = tail_errors(path, log_offsets.get(key))
            if cursor is not None:
                group["errors_available"] = True
                log_offsets[key] = cursor
            group["errors"] += count
    return result


def service_snapshot(names, table):
    if not names:
        return {}
    try:
        args = ["systemctl", "show", "--property=Id,ActiveState,MainPID,NRestarts", "--", *names]
        response = subprocess.run(args, text=True, capture_output=True, timeout=6)
    except (OSError, subprocess.SubprocessError):
        return None
    groups = {}
    for section in response.stdout.strip().split("\n\n"):
        attrs = dict(line.split("=", 1) for line in section.splitlines() if "=" in line)
        name = attrs.get("Id")
        if not name or name not in names:
            continue
        pid = int(attrs.get("MainPID") or 0)
        online = attrs.get("ActiveState") == "active"
        pids = {pid} if online and pid in table else set()
        while True:
            descendants = {key for key, item in table.items() if item["parent"] in pids} - pids
            if not descendants:
                break
            pids.update(descendants)
        groups[name] = {"online": int(online), "instances": 1, "cpu": 0.0, "ram": 0, "processes": list(pids),
                        "pids": {"systemd": pid}, "restarts": {"systemd": int(attrs.get("NRestarts") or 0)},
                        "errors": 0, "errors_available": False}
    return groups or None


def endpoint_probe(target):
    start = time.monotonic()
    try:
        request = urllib.request.Request(target["url"], method=target.get("method", "GET"),
                                         headers={"User-Agent": "ServerMonitor/2.0"})
        with urllib.request.urlopen(request, timeout=5) as response:
            status = response.status
    except urllib.error.HTTPError as error:
        status = error.code
        error.close()
    except (OSError, ValueError):
        status = None
    acceptable = target.get("status", [])
    ok = status is not None and (status in acceptable if acceptable else 200 <= status < 400)
    elapsed = int((time.monotonic() - start) * 1000)
    tls_days = None
    if target.get("tls"):
        from urllib.parse import urlsplit
        url = urlsplit(target["url"])
        if url.scheme == "https" and url.hostname:
            try:
                with socket.create_connection((url.hostname, url.port or 443), timeout=3) as sock:
                    with ssl.create_default_context().wrap_socket(sock, server_hostname=url.hostname) as conn:
                        expiry = ssl.cert_time_to_seconds(conn.getpeercert()["notAfter"])
                tls_days = int((expiry - time.time()) / 86400)
            except (OSError, ValueError, KeyError):
                pass
    return {"name": target["name"], "ok": ok, "status": status, "ms": elapsed,
            "slow_ms": target.get("slow_ms", 1500), "tls_days": tls_days}


class Collector:
    """Persistent local collector for the machine that runs the bot."""

    def __init__(self, config):
        self.config = config
        self.cpu = cpu_counters()
        self.net = net_counters()
        self.last = time.monotonic()
        self.processes = process_table()
        self.logs = {}
        raw_pm2 = config.get("pm2", None)
        self.pm2_enabled = raw_pm2 is not False
        self.pm2 = (raw_pm2 or shutil.which("pm2")) if self.pm2_enabled else None
        self.ignore = tuple(config.get("ignore_projects", ["server-monitor"]))
        self.pool = concurrent.futures.ThreadPoolExecutor(max_workers=5)
        self.endpoints = []
        self.endpoint_cache = []
        self.next_endpoint_check = 0

    def sample(self, at):
        now = time.monotonic()
        next_cpu, next_net = cpu_counters(), net_counters()
        next_processes = process_table()
        duration = max(0.05, now - self.last)
        cpu = cpu_percent(self.cpu, next_cpu)
        rates = [round(max(0, value - prev) / duration) for value, prev in zip(next_net, self.net)]
        active = top_processes(next_processes, self.processes, duration)
        next_net_probe = self.pool.submit(network_probe, self.config.get("ping_hosts", ["1.1.1.1", "8.8.8.8"]))
        pm = self.pool.submit(project_snapshot, self.pm2, next_processes, self.logs, self.ignore) if self.pm2_enabled else None
        services = self.pool.submit(service_snapshot, self.config.get("services", []), next_processes)
        self.cpu, self.net, self.last = next_cpu, next_net, now
        if not self.endpoints or at >= self.next_endpoint_check:
            self.endpoints = [self.pool.submit(endpoint_probe, target) for target in self.config.get("endpoints", [])]
            self.next_endpoint_check = at + 120
            self.endpoint_cache = []
            for future in self.endpoints:
                try:
                    self.endpoint_cache.append(future.result(timeout=7))
                except Exception:
                    continue
        pm_projects = pm.result() if pm is not None else {}
        service_projects = services.result()
        projects = {**(pm_projects or {}), **(service_projects or {})} if pm_projects is not None or service_projects else None
        if projects is not None:
            ticks_per_second = os.sysconf("SC_CLK_TCK")
            for project in projects.values():
                pids = set(project.pop("processes", []))
                old = self.processes
                ticks = sum(max(0, next_processes[pid]["ticks"] - old[pid]["ticks"]) for pid in pids
                            if pid in old and old[pid]["start"] == next_processes[pid]["start"])
                project["cpu"] = round(ticks / (ticks_per_second * duration), 3) * 100
                project["ram"] = sum(next_processes[pid]["rss"] for pid in pids)
        self.processes = next_processes
        endpoints = list(self.endpoint_cache)
        return {"at": at, **host_metrics(), "cpu": cpu.pop("cpu", None), "cores": list(cpu.values()), "cpu_count": len(next_cpu) - 1,
                **next_net_probe.result(), "rx": rates[0], "tx": rates[1], "projects": projects,
                "endpoints": endpoints, "top": active, "pm2_available": pm_projects is not None,
                "systemd_available": service_projects is not None, "hostname": socket.gethostname()[:46]}


class RemoteCollector:
    """Stateless collector that reads another server over SSH."""

    def __init__(self, server):
        self.server = server
        self.script = build_script(server)

    def sample(self, at):
        try:
            output = remote_python(self.server, self.script, timeout=int(self.server.get("timeout", 34)))
            sample = json.loads(output)
        except (TransportError, ValueError) as error:
            raise TransportError(str(error)) from None
        sample["at"] = at
        return sample


def make_collector(server):
    transport = (server.get("transport") or "local").lower()
    if transport == "local":
        return Collector(server)
    if transport == "ssh":
        return RemoteCollector(server)
    raise ValueError(f"Неизвестный транспорт {transport!r} у сервера {server.get('id')!r}")
