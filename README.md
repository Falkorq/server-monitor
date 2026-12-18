<div align="center">

<p>
  <b>English</b> · <a href="README.ru.md">Русский</a>
</p>

<h1>Server Monitor</h1>

Self-hosted Telegram bot for monitoring one or two Linux VPS hosts with Pillow PNG cards,
live rich menus, and agentless SSH polling using Python stdlib.

[![Python](https://img.shields.io/badge/Python-3.9%2B-3776AB?style=flat-square&logo=python&logoColor=white)](https://www.python.org/)
[![Dependencies](https://img.shields.io/badge/deps-Pillow_only-2CA5E0?style=flat-square)](m3/requirements.txt)
[![Tests](https://img.shields.io/badge/tests-29_passed-2ea44f?style=flat-square)](#tests)
[![License](https://img.shields.io/badge/license-MIT-2ea44f?style=flat-square)](LICENSE)

<img src="m3/preview-overview.png" alt="Server Monitor M3 overview card" width="760" />

</div>

## Overview

Server Monitor includes two editions:
- **[M3](m3/README.md)** (recommended): monitors one local host and an optional second host over SSH, renders Material 3 PNG cards, edits a rich `TgAndroidIcons` menu in place, and tracks PM2 + systemd.
- **[Classic](classic/README.md)**: single-server Ubuntu + PM2 edition.

The remote server only needs Python 3.9+ and key-based SSH (`BatchMode=yes`). No Prometheus, Grafana, open ports, or remote daemons are needed.

## What it checks

| Category | Metrics |
|---|---|
| **Resources** | Total and per-vCPU load, RAM, swap, primary disk usage, free GiB, uptime, hostname, CPU temperature sensors |
| **Network and HTTP** | RX/TX throughput, ICMP ping and packet loss, HTTP status code, response latency, TLS certificate expiry |
| **Processes** | PM2 processes and `systemd` services (CPU/RAM including child processes via `/proc`, restarts, log error spikes) |
| **Dashboard** | Rich HTML table edited in place every minute; PNG card refreshed every 5 minutes or immediately on view switch |
| **Alerts and actions** | Threshold alerts with hold windows (CPU 85% / 3m, RAM 90%, disk 85%, swap 70%, loss 50%), reboot/offline notices, redacted log triage via Groq, confirmation-gated restarts |
| **Access roles** | Owner manages thresholds and restarts; `viewers` have read-only access |

## Cards

<table>
  <tr>
    <td align="center" width="50%">
      <img src="m3/preview-detail.png" alt="Detail card with 24h CPU and RAM chart" />
      <br /><sub>Detail view: 24h CPU/RAM curve, per-core bars, network and HTTP checks</sub>
    </td>
    <td align="center" width="50%">
      <img src="m3/preview-peaks.png" alt="24h peak values across servers" />
      <br /><sub>24h peaks: daily maxima and timestamps per host</sub>
    </td>
  </tr>
</table>

## Architecture

```mermaid
flowchart LR
    subgraph VPS1["Primary VPS (Ubuntu · Python 3.9+)"]
        BOT["bot.py<br/>Telegram Bot API · rich.py"]
        COL["metrics.py<br/>/proc · systemd · pm2 · HTTP/TLS"]
        CAN["canvas.py<br/>Pillow M3 PNG renderer"]
        DB[("SQLite<br/>per-server history & events")]
    end

    subgraph VPS2["Secondary VPS (SSH key)"]
        SSH["BatchMode SSH<br/>stdlib-only collector"]
    end

    TG["Telegram<br/>Owner & Viewers"]
    GROQ["Groq API (optional)<br/>redacted log triage"]

    COL --> DB
    BOT <--> DB
    BOT --> CAN
    BOT <--> TG
    COL -->|1 min SSH poll| SSH
    BOT -.->|on-demand analysis| GROQ
```

## Commands

| Command | Action |
|---|---|
| `/start` | Live multi-server panel (updates in place) |
| `/servers` | Text status of all hosts |
| `/stats` | 24h summary and peaks |
| `/limits` | Daily peak metrics and timestamps |
| `/projects` | PM2 apps, systemd units, HTTP/TLS checks |
| `/events` | Recent alerts, recoveries, restarts |
| `/cards` | Resend Material 3 PNG cards |
| `/settings` | Current alert thresholds and digest time |
| `/set ram 92` | Update threshold live |
| `/set daily 12:00` | Change daily summary time (MSK) |

Incident alerts include buttons to analyze a redacted log snippet via Groq, restart a stopped PM2 app or allowlisted `restart_systemd` unit (with confirmation), or clear acknowledged events.

## Quick start

With PM2 (recommended):

```bash
cd m3
bash install.sh
```

With systemd (no PM2):

```bash
cd m3
bash install-systemd.sh
```

Render local demo cards without Telegram:

```bash
cd m3
bash install.sh --preview
```

Run a one-shot check against configured servers without starting the bot:

```bash
PYTHONPATH="$PWD/.vendor" python3 bot.py --config config.json --check
```

Configuration schema: [m3/config.example.json](m3/config.example.json) and [m3/README.md](m3/README.md).

## Tests

```bash
pip install "Pillow>=10.4,<13" ruff
ruff check m3 classic
(cd m3 && python -m unittest -v test_monitor.py)
(cd classic && python -m unittest -v test_monitor.py)
```

29 unit tests (12 in `m3`, 17 in `classic`) run in [GitHub Actions](.github/workflows/ci.yml).

## Project layout

```text
m3/                              Multi-server Material 3 edition (12 tests)
  bot.py                         Polling loop, Telegram Bot API, inline actions
  canvas.py                      Pillow PNG renderer (overview, detail, peaks)
  metrics.py, remote_collector.py Local and SSH stdlib collectors
  transport.py                   BatchMode SSH runner
  state.py                       Per-server SQLite store, thresholds, events
  project_actions.py             Log redaction, Groq triage, safe restarts
  rich.py                        TgAndroidIcons custom emoji and inline buttons
  demo.py, preview.html          Offline demo card generator
  install.sh, install-systemd.sh PM2 and systemd installers
classic/                         Single-server Ubuntu + PM2 edition (17 tests)
pyproject.toml                   Metadata and ruff config
```

## License

[MIT](LICENSE)
