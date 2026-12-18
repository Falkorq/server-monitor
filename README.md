<div align="center">

<p>
  <b>English</b> · <a href="README.ru.md">Русский</a>
</p>

<h1>Server Monitor</h1>

**Linux VPS telemetry → Telegram Material 3 cards, zero remote agents.**

Self-hosted Telegram bot monitoring one or two Linux servers with a single
dependency (`Pillow`). Polls remote hosts over existing SSH keys using only the
Python standard library, renders Material 3 PNG dashboards, updates live rich
Telegram menus in place, and triages incidents with Groq log analysis.

[![Python](https://img.shields.io/badge/Python-3.9%2B-3776AB?style=flat-square&logo=python&logoColor=white)](https://www.python.org/)
[![Dependencies](https://img.shields.io/badge/deps-Pillow_only-2CA5E0?style=flat-square)](m3/requirements.txt)
[![Transport](https://img.shields.io/badge/SSH-agentless-5B7EC2?style=flat-square)](#architecture)
[![Tests](https://img.shields.io/badge/tests-29_passed-2ea44f?style=flat-square)](#tests)
[![Quality](https://img.shields.io/badge/quality-clean-2ea44f?style=flat-square)](#tests)
[![License](https://img.shields.io/badge/license-MIT-2ea44f?style=flat-square)](LICENSE)

<img src="m3/preview-overview.png" alt="Server Monitor M3 overview card rendered with Pillow" width="760" />

<sub>Real Material 3 overview card rendered by <code>m3/canvas.py</code> with Onest Variable + Pillow</sub>

</div>

> [!NOTE]
> Server Monitor ships in two editions side by side: **[M3](m3/README.md)**
> (recommended — multi-server local + agentless SSH, Material 3 PNG cards, rich
> `TgAndroidIcons` live menu, PM2/systemd) and **[Classic](classic/README.md)**
> (single-server Ubuntu + PM2). No Prometheus, Grafana, open ports, or remote
> daemons required.

## Contents

- [What it monitors](#what-it-monitors)
- [Rendered cards](#rendered-cards)
- [Architecture](#architecture)
- [Commands & incident actions](#commands--incident-actions)
- [Quick start](#quick-start)
- [Configuration](#configuration)
- [Tests](#tests)
- [Project layout](#project-layout)
- [License](#license)

## What it monitors

| Metric / Capability | Details |
|---|---|
| **System resources** | Total & per-vCPU utilization, RAM, swap, primary disk usage, free GiB, uptime, hostname, and CPU temperature sensors |
| **Network & health** | RX/TX throughput, ICMP ping latency & packet loss, HTTP endpoint checks (status code, response latency, TLS certificate expiry) |
| **Process supervision** | PM2 processes & `systemd` services (memory/CPU including child processes via `/proc`, restart counts, log error spikes) |
| **Live Telegram dashboard** | Rich HTML table menu with `TgAndroidIcons` custom emojis edited in place every minute; PNG card updated every 5 minutes or instantly on tab switch |
| **Alerts & incident triage** | Threshold alerts with hold windows (CPU 85% / 3m, RAM 90%, disk 85%, swap 70%, loss 50%), reboot/unreachable detection, 1-click redacted log triage via Groq, and confirmation-gated service restarts |
| **Owner & viewer roles** | Owner gets full controls and threshold tuning; `viewers` get read-only access without restart or threshold permissions |

## Rendered cards

<table>
  <tr>
    <td align="center" width="50%">
      <img src="m3/preview-detail.png" alt="Server detail card with 24h CPU/RAM spline chart" />
      <br /><sub>Detail card · 24h CPU/RAM curve, per-core bars, network &amp; HTTP checks</sub>
    </td>
    <td align="center" width="50%">
      <img src="m3/preview-peaks.png" alt="24h peak metrics card across servers" />
      <br /><sub>24h Peaks card · daily maxima and timestamps per server</sub>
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

    subgraph VPS2["Secondary VPS (agentless)"]
        SSH["SSH key (BatchMode=yes)<br/>stdlib-only collector script"]
    end

    TG["Telegram<br/>Owner & Viewers"]
    GROQ["Groq API (optional)<br/>redacted log triage"]

    COL --> DB
    BOT <--> DB
    BOT --> CAN
    BOT <--> TG
    COL -->|1 min SSH poll| SSH
    BOT -.->|on-demand log analysis| GROQ
```

## Commands & incident actions

| Command | Purpose |
|---|---|
| `/start` | Open the live multi-server dashboard (edits in place) |
| `/servers` | Text status across all configured hosts |
| `/stats` | 24-hour summary and peak utilization |
| `/limits` | Daily peak metrics and timestamps |
| `/projects` | PM2 processes, systemd units, and HTTP/TLS checks |
| `/events` | Recent alerts, recoveries, and restarts |
| `/cards` | Resend fresh Material 3 PNG cards |
| `/settings` | View current alert thresholds and daily digest time |
| `/set ram 92` | Update alert threshold live |
| `/set daily 12:00` | Change daily digest time (Moscow time) |

Every project incident notification includes inline actions:
- **Analyze log** — redacts secrets/tokens and sends a bounded log excerpt to Groq.
- **Start** — restarts a stopped PM2 app or allowlisted `restart_systemd` unit after confirmation.
- **Clear events** — dismisses acknowledged incidents while keeping metric history intact.

## Quick start

### Option A: M3 edition with PM2 (recommended)

```bash
cd m3
bash install.sh
```

The installer prompts for your BotFather token, owner Telegram ID, primary host
label, and optional secondary SSH host details, writes a private `config.json`,
installs `Pillow`, and starts the process in PM2.

### Option B: M3 edition with systemd (no PM2)

```bash
cd m3
bash install-systemd.sh
```

### Preview cards locally without Telegram

```bash
cd m3
bash install.sh --preview
# Generates preview-overview.png, preview-detail.png, preview-peaks.png + preview.html
```

Or run a one-shot live check against configured hosts without starting the bot:

```bash
PYTHONPATH="$PWD/.vendor" python3 bot.py --config config.json --check
```

## Configuration

See [m3/config.example.json](m3/config.example.json) for the full schema (and
[m3/README.md](m3/README.md) for all keys):

- `transport`: `"local"` on the host running the bot, `"ssh"` for remote Linux hosts.
- `endpoints`: URL checks with optional `"tls": true` and `"slow_ms": 1500`.
- `services` / `restart_systemd`: display-only units vs. explicitly restartable units.
- `viewers`: read-only Telegram IDs.
- `groq_model`: optional Groq model for incident log triage (`bash install.sh --configure-groq`).

## Tests

```bash
pip install "Pillow>=10.4,<13" ruff
ruff check m3 classic
(cd m3 && python -m unittest -v test_monitor.py)
(cd classic && python -m unittest -v test_monitor.py)
```

**29 unit tests** (12 in `m3` + 17 in `classic`) run automatically on every push
via [GitHub Actions CI](.github/workflows/ci.yml), covering Pillow PNG card
generation, rich Telegram formatting, multi-server SQLite isolation, threshold
hold/recovery logic, SSH argument building, log redaction, and owner/viewer
permissions.

## Project layout

```text
m3/                              # Recommended multi-server Material 3 edition
  bot.py                         # Main loop, Telegram Bot API polling & inline actions
  canvas.py                      # Pillow M3 card renderer (overview, detail, 24h peaks)
  metrics.py · remote_collector.py # Local & agentless SSH stdlib telemetry collectors
  transport.py                   # BatchMode SSH transport runner
  state.py                       # Per-server SQLite storage, thresholds & event state
  project_actions.py             # Secret redaction, Groq log triage & safe restarts
  rich.py                        # TgAndroidIcons custom emoji & rich inline buttons
  demo.py · preview.html         # Offline demo card generator & gallery
  install.sh · install-systemd.sh # Interactive PM2 and systemd installers
  test_monitor.py                # 12 unit tests
classic/                         # Single-server Ubuntu + PM2 edition (17 unit tests)
pyproject.toml                   # Package metadata & ruff config
```

## License

[MIT](LICENSE)
