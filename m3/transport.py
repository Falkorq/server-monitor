"""SSH transport used by remote collectors and project actions.

The bot never opens an inbound port on the monitored machines: it only runs
short Python scripts over an existing SSH key connection.
"""
from __future__ import annotations

import re
from pathlib import Path
from uuid import uuid4

import shlex
import subprocess


class TransportError(RuntimeError):
    """Raised when an SSH command cannot be completed."""


HOST_RE = re.compile(r"[A-Za-z0-9_.:@-]{1,255}\Z")
USER_RE = re.compile(r"[A-Za-z0-9_.-]{1,64}\Z")


def ssh_args(server: dict) -> list[str]:
    host = str(server.get("host") or "").strip()
    user = str(server.get("user") or "").strip()
    if not host or host.startswith("-") or not HOST_RE.fullmatch(host):
        raise TransportError("Не указан корректный SSH-хост.")
    if user and (user.startswith("-") or not USER_RE.fullmatch(user)):
        raise TransportError("В SSH-пользователе есть недопустимые символы.")
    args = [
        "ssh",
        "-T",
        "-o", "BatchMode=yes",
        "-o", "ConnectTimeout=8",
        "-o", "StrictHostKeyChecking=accept-new",
        "-o", "IdentitiesOnly=yes",
        "-o", "ServerAliveInterval=5",
        "-o", "ServerAliveCountMax=2",
        "-o", "LogLevel=ERROR",
    ]
    port = server.get("port")
    if port:
        args += ["-p", str(int(port))]
    key = server.get("key")
    if key:
        args += ["-i", str(Path(key).expanduser())]
    for option in server.get("ssh_options", []) or []:
        args += ["-o", str(option)]
    args.append(f"{user}@{host}" if user else host)
    return args


def run_ssh(server: dict, command: str, *, timeout: int = 30, data: bytes | None = None) -> str:
    args = [*ssh_args(server), command]
    try:
        result = subprocess.run(
            args,
            input=data,
            capture_output=True,
            timeout=timeout,
            check=False,
        )
    except (OSError, subprocess.SubprocessError) as error:
        raise TransportError(f"SSH не запустился: {error}") from None
    stdout = result.stdout.decode("utf-8", "replace")
    stderr = result.stderr.decode("utf-8", "replace").strip()
    if result.returncode:
        detail = stderr.splitlines()[-1][:240] if stderr else f"код {result.returncode}"
        raise TransportError(f"SSH вернул ошибку: {detail}")
    return stdout


def remote_python(server: dict, script: str, *, timeout: int = 32) -> str:
    """Run a Python script on the remote host and return its stdout.

    Markers protect the result from login-shell banners and from anything a
    library might print before or after the script.
    """
    start = f"__MONITOR_{uuid4().hex}_START__"
    end = f"__MONITOR_{uuid4().hex}_END__"
    wrapped = (
        "import sys\n"
        f"sys.stdout.write({start!r} + '\\n')\n"
        "sys.stdout.flush()\n"
        + script
        + f"\nsys.stdout.write('\\n' + {end!r} + '\\n')\n"
        "sys.stdout.flush()\n"
    )
    python = shlex.quote(str(server.get("python") or "python3"))
    stdout = run_ssh(server, f"{python} -", timeout=timeout, data=wrapped.encode("utf-8"))
    left = stdout.find(start)
    right = stdout.find(end, left + len(start)) if left >= 0 else -1
    if left < 0 or right < 0:
        detail = " ".join(stdout.split())[-240:]
        raise TransportError(f"Удалённый скрипт не вернул данные. {detail}".strip())
    return stdout[left + len(start):right].strip()
