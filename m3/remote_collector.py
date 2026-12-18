"""One-shot remote metrics probe.

The script is sent over SSH stdin, runs for about a second and prints one JSON
object. It only uses the Python standard library, so the second server needs
nothing except Python 3, an SSH account and the usual /proc filesystem.
"""
from __future__ import annotations

import json


SCRIPT = r'''
import glob
import json
import os
import re
import shutil
import socket
import ssl
import subprocess
import time
import urllib.error
import urllib.request
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

CFG = json.loads(__CONFIG__)
IGNORE = set(CFG.get("ignore_projects") or ["server-monitor"])
LOG_STATE = Path(CFG.get("state_dir") or (Path.home() / ".cache" / "server-monitor")) / "log_offsets.json"
LOG_PREFIX = re.compile(rb"^\s*(?:\d{4}-\d\d-\d\d[ T][\d:.+,Z-]+(?:\s+|:\s+))+")
LOG_LEVEL = re.compile(rb"^(?:(?:[\w.-]+|[A-Z]{2,12} \d+) - )*(?:\[)?(DEBUG|INFO|NOTICE|WARN(?:ING)?|ERROR|CRITICAL|FATAL)(?:\]|\s+-\s+|:\s+|\s+)", re.I)
RUNTIME_ERROR = re.compile(rb"^(?:Error:|[\w.]+(?:Error|Exception):|panic:|UnhandledPromiseRejection)", re.I)
ANSI = re.compile(rb"\x1b\[[0-9;]*m")


def load_offsets():
    try:
        data = json.loads(LOG_STATE.read_text(encoding="utf-8"))
        return data if isinstance(data, dict) else {}
    except (OSError, ValueError):
        return {}


def save_offsets(offsets):
    try:
        LOG_STATE.parent.mkdir(parents=True, exist_ok=True)
        temporary = LOG_STATE.with_suffix(".tmp")
        temporary.write_text(json.dumps(offsets, ensure_ascii=True), encoding="utf-8")
        temporary.replace(LOG_STATE)
    except OSError:
        pass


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
        "ram_total": mem["MemTotal"],
        "ram_free": mem["MemAvailable"],
        "swap": round((1 - mem["SwapFree"] / mem["SwapTotal"]) * 100, 1) if mem["SwapTotal"] else None,
        "swap_total": mem["SwapTotal"],
        "disk": round(disk.used / disk.total * 100, 1),
        "disk_free": disk.free,
        "disk_total": disk.total,
        "uptime": int(float(read("/proc/uptime").split()[0])),
        "boot": read("/proc/sys/kernel/random/boot_id").strip(),
        "temperature": max(thermal, default=None),
    }


def process_table():
    table = {}
    page = os.sysconf("SC_PAGE_SIZE")
    for directory in glob.glob("/proc/[0-9]*"):
        try:
            line = read(Path(directory) / "stat")
            opening, closing = line.find("("), line.rfind(")")
            values = line[closing + 2:].split()
            table[int(Path(directory).name)] = {
                "name": line[opening + 1:closing],
                "parent": int(values[1]),
                "ticks": int(values[11]) + int(values[12]),
                "start": int(values[19]),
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
        recent.append({"name": process["name"][:40], "ram": process["rss"],
                       "cpu": round(ticks / total * 100, 1)})
    return {"ram": max(recent, key=lambda item: item["ram"], default=None),
            "cpu": max(recent, key=lambda item: item["cpu"], default=None)}


def pm2_command():
    command = CFG.get("pm2") or shutil.which("pm2")
    if command:
        return command
    for path in ("/usr/local/bin/pm2", "/usr/bin/pm2"):
        if Path(path).is_file():
            return path
    versions = sorted(Path.home().glob(".nvm/versions/node/*/bin/pm2"))
    return str(versions[-1]) if versions else None


def pm2_entries():
    if not CFG.get("pm2_enabled", True):
        return {}
    command = pm2_command()
    if not command:
        return None
    home = Path(CFG.get("pm2_home") or os.environ.get("PM2_HOME") or (Path.home() / ".pm2"))
    try:
        with socket.socket(socket.AF_UNIX, socket.SOCK_STREAM) as connection:
            connection.settimeout(1)
            connection.connect(str(home / "rpc.sock"))
    except OSError:
        return None
    try:
        response = subprocess.run([command, "jlist"], text=True, capture_output=True,
                                  timeout=8, check=True)
        start = re.search(r"^[ \t]*\[\s*(?=\{|\])", response.stdout, re.M)
        if start is None:
            return None
        data, _ = json.JSONDecoder().raw_decode(response.stdout[start.start():].lstrip())
        return data if isinstance(data, list) else None
    except (OSError, ValueError, subprocess.SubprocessError):
        return None


def descendants(root, children):
    if not isinstance(root, int) or root <= 0:
        return set()
    found, queue = set(), [root]
    while queue:
        current = queue.pop()
        if current in found:
            continue
        found.add(current)
        queue.extend(children.get(current, []))
    return found


def pid_cpu(pids, before, after, duration):
    ticks_per_second = os.sysconf("SC_CLK_TCK")
    ticks = sum(max(0, after[pid]["ticks"] - before[pid]["ticks"])
                for pid in pids if pid in before and pid in after
                and before[pid]["start"] == after[pid]["start"])
    return round(ticks / (ticks_per_second * duration) * 100, 3)


def project_snapshot(before, after, duration):
    data = pm2_entries()
    if data is None:
        return None
    offsets = load_offsets()
    children = {}
    for pid, metrics in after.items():
        children.setdefault(metrics["parent"], []).append(pid)
    result = {}
    counted = set()
    for entry in data:
        env = entry.get("pm2_env") or {}
        name = entry.get("name")
        if not name or name in IGNORE:
            continue
        group = result.setdefault(name, {"online": 0, "instances": 0, "cpu": 0.0, "ram": 0,
                                         "restarts": {}, "pids": {}, "errors": 0,
                                         "errors_available": False})
        group["instances"] += 1
        pm_id = str(entry.get("pm_id"))
        if env.get("status") == "online":
            group["online"] += 1
            pid = entry.get("pid")
            group["pids"][pm_id] = pid
            pids = descendants(pid, children)
            group["cpu"] += pid_cpu(pids, before, after, duration)
            group["ram"] += sum(after[item]["rss"] for item in pids if item in after)
        group["restarts"][pm_id] = int(env.get("restart_time") or 0)
        path = env.get("pm_err_log_path")
        key = name + "\0" + str(path)
        if path and key not in counted:
            counted.add(key)
            cursor, count = tail_errors(path, offsets.get(key))
            if cursor is not None:
                group["errors_available"] = True
                offsets[key] = cursor
            group["errors"] += count
    save_offsets(offsets)
    return result


def service_snapshot(names, before, after, duration):
    if not names:
        return {}
    try:
        response = subprocess.run(
            ["systemctl", "show", "--property=Id,ActiveState,MainPID,NRestarts", "--", *names],
            text=True, capture_output=True, timeout=6,
        )
    except (OSError, subprocess.SubprocessError):
        return None
    children = {}
    for pid, metrics in after.items():
        children.setdefault(metrics["parent"], []).append(pid)
    groups = {}
    for section in response.stdout.strip().split("\n\n"):
        attrs = dict(line.split("=", 1) for line in section.splitlines() if "=" in line)
        name = attrs.get("Id")
        if not name or name not in names:
            continue
        pid = int(attrs.get("MainPID") or 0)
        online = attrs.get("ActiveState") == "active"
        pids = descendants(pid, children) if online else set()
        groups[name] = {
            "online": int(online), "instances": 1,
            "cpu": pid_cpu(pids, before, after, duration) if online else 0.0,
            "ram": sum(after[item]["rss"] for item in pids if item in after) if online else 0,
            "pids": {"systemd": pid} if online else {},
            "restarts": {"systemd": int(attrs.get("NRestarts") or 0)},
            "errors": 0, "errors_available": False,
        }
    return groups or None


def network_probe(hosts):
    for host in hosts:
        try:
            out = subprocess.run(
                ["ping", "-n", "-c", "3", "-i", "0.3", "-W", "1", "-w", "4", host],
                text=True, capture_output=True, timeout=5,
                env={**os.environ, "LC_ALL": "C"},
            )
            loss = re.search(r"([\d.]+)% packet loss", out.stdout)
            delay = re.search(r"= [\d.]+/([\d.]+)/[\d.]+/[\d.]+ ms", out.stdout)
            if delay and loss:
                return {"ping": float(delay[1]), "loss": float(loss[1]), "target": host}
        except (OSError, subprocess.TimeoutExpired):
            continue
    return {"ping": None, "loss": None, "target": None}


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


def safe_endpoint(target):
    try:
        return endpoint_probe(target)
    except Exception:
        return {"name": target.get("name", "?"), "ok": False, "status": None, "ms": 0,
                "slow_ms": target.get("slow_ms", 1500), "tls_days": None}


def main():
    before_cpu, before_net, before_proc = cpu_counters(), net_counters(), process_table()
    began = time.monotonic()
    time.sleep(0.75)
    after_cpu, after_net, after_proc = cpu_counters(), net_counters(), process_table()
    duration = max(0.05, time.monotonic() - began)
    cpu = cpu_percent(before_cpu, after_cpu)
    rates = [round(max(0, value - prev) / duration) for value, prev in zip(after_net, before_net)]
    with ThreadPoolExecutor(max_workers=5) as pool:
        ping_future = pool.submit(network_probe, CFG.get("ping_hosts") or ["1.1.1.1", "8.8.8.8"])
        endpoint_futures = [pool.submit(safe_endpoint, target) for target in CFG.get("endpoints", [])]
        pm2_future = pool.submit(project_snapshot, before_proc, after_proc, duration)
        service_future = pool.submit(service_snapshot, CFG.get("services", []),
                                     before_proc, after_proc, duration)
        ping = ping_future.result()
        pm2_projects = pm2_future.result()
        service_projects = service_future.result()
        endpoints = [future.result() for future in endpoint_futures]
    projects = ({**(pm2_projects or {}), **(service_projects or {})}
                if pm2_projects is not None or service_projects else None)
    sample = {
        "at": int(time.time()),
        **host_metrics(),
        "cpu": cpu.pop("cpu", None),
        "cores": list(cpu.values()),
        "cpu_count": len(after_cpu) - 1,
        **ping,
        "rx": rates[0],
        "tx": rates[1],
        "projects": projects,
        "endpoints": endpoints,
        "top": top_processes(after_proc, before_proc, duration),
        "pm2_available": pm2_projects is not None,
        "systemd_available": service_projects is not None,
        "hostname": socket.gethostname()[:46],
    }
    print(json.dumps(sample, ensure_ascii=True, separators=(",", ":")))


main()
'''


def build_script(server: dict) -> str:
    config = {
        "pm2": server.get("pm2") or "",
        "pm2_enabled": server.get("pm2") is not False,
        "pm2_home": server.get("pm2_home") or "",
        "state_dir": server.get("state_dir") or "",
        "services": server.get("services", []) or [],
        "endpoints": server.get("endpoints", []) or [],
        "ping_hosts": server.get("ping_hosts", ["1.1.1.1", "8.8.8.8"]) or [],
        "ignore_projects": server.get("ignore_projects", ["server-monitor"]) or [],
    }
    return SCRIPT.replace("__CONFIG__", repr(json.dumps(config, ensure_ascii=False)))
