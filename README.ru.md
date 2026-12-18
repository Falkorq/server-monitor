<div align="center">

<p>
  <a href="README.md">English</a> · <b>Русский</b>
</p>

<h1>Server Monitor</h1>

**Телеметрия Linux-VPS → Material 3 карточки в Telegram, без агентов на серверах.**

Self-hosted Telegram-бот для мониторинга одного или двух Linux-серверов с
единственной зависимостью (`Pillow`). Опрашивает второй сервер по SSH-ключу
силами одной стандартной библиотеки Python, рендерит PNG-карточки Material 3,
обновляет живое rich-меню на месте и разбирает сбойные логи через Groq.

[![Python](https://img.shields.io/badge/Python-3.9%2B-3776AB?style=flat-square&logo=python&logoColor=white)](https://www.python.org/)
[![Dependencies](https://img.shields.io/badge/deps-только_Pillow-2CA5E0?style=flat-square)](m3/requirements.txt)
[![Transport](https://img.shields.io/badge/SSH-без_агента-5B7EC2?style=flat-square)](#архитектура)
[![Tests](https://img.shields.io/badge/tests-29_passed-2ea44f?style=flat-square)](#тесты)
[![Quality](https://img.shields.io/badge/quality-clean-2ea44f?style=flat-square)](#тесты)
[![License](https://img.shields.io/badge/license-MIT-2ea44f?style=flat-square)](LICENSE)

<img src="m3/preview-overview.png" alt="Обзорная Material 3 карточка Server Monitor" width="760" />

<sub>Реальная обзорная карточка Material 3, сгенерированная <code>m3/canvas.py</code> на Pillow + Onest Variable</sub>

</div>

> [!NOTE]
> В репозитории лежат две редакции: **[M3](m3/README.md)** (рекомендуемая —
> два сервера по local + SSH без агента, PNG-карточки Material 3, rich-меню с
> `TgAndroidIcons`, PM2/systemd) и **[Classic](classic/README.md)** (один сервер
> Ubuntu + PM2). Prometheus, Grafana, открытые порты и отдельные демоны не нужны.

## Содержание

- [Что отслеживает](#что-отслеживает)
- [Карточки интерфейса](#карточки-интерфейса)
- [Архитектура](#архитектура)
- [Команды и действия при инцидентах](#команды-и-действия-при-инцидентах)
- [Быстрый старт](#быстрый-старт)
- [Конфигурация](#конфигурация)
- [Тесты](#тесты)
- [Структура проекта](#структура-проекта)
- [Лицензия](#лицензия)

## Что отслеживает

| Метрика / Возможность | Подробности |
|---|---|
| **Ресурсы сервера** | Общая загрузка CPU и по ядрам, RAM, swap, основной диск, свободные GiB, uptime, hostname и датчики температуры |
| **Сеть и сайты** | Приём/отдача сети, ping и потери пакетов, HTTP-проверки сайтов (код ответа, задержка, срок TLS-сертификата) |
| **Процессы и службы** | PM2 и `systemd` (CPU/RAM с учётом дочерних процессов через `/proc`, счётчики перезапусков, всплески ошибок в логах) |
| **Живое меню в Telegram** | Табличное rich-меню с иконками `TgAndroidIcons` редактируется на месте раз в минуту; PNG-карточка — раз в 5 минут или сразу при переключении вида |
| **Алерты и разбор логов** | Пороги с выдержкой (CPU 85% / 3 мин, RAM 90%, диск 85%, swap 70%, потери 50%), перезагрузки и недоступность SSH-хоста, разбор очищенного лога через Groq и безопасный запуск по подтверждению |
| **Роли owner / viewers** | Владелец управляет порогами и перезапусками; `viewers` видят состояние в режиме только чтения |

## Карточки интерфейса

<table>
  <tr>
    <td align="center" width="50%">
      <img src="m3/preview-detail.png" alt="Детальная карточка сервера с графиком CPU/RAM за 24 часа" />
      <br /><sub>Детальная карточка · график CPU/RAM за 24ч, ядра, сеть и HTTP-проверки</sub>
    </td>
    <td align="center" width="50%">
      <img src="m3/preview-peaks.png" alt="Карточка пиковых нагрузок за сутки" />
      <br /><sub>Пики за 24 часа · максимальные значения и время по каждому серверу</sub>
    </td>
  </tr>
</table>

## Архитектура

```mermaid
flowchart LR
    subgraph VPS1["Основной VPS (Ubuntu · Python 3.9+)"]
        BOT["bot.py<br/>Telegram Bot API · rich.py"]
        COL["metrics.py<br/>/proc · systemd · pm2 · HTTP/TLS"]
        CAN["canvas.py<br/>рендер M3 PNG на Pillow"]
        DB[("SQLite<br/>история и события по серверам")]
    end

    subgraph VPS2["Второй VPS (без агента)"]
        SSH["SSH-ключ (BatchMode=yes)<br/>скрипт только на stdlib"]
    end

    TG["Telegram<br/>Владелец и зрители"]
    GROQ["Groq API (опционально)<br/>разбор очищенных логов"]

    COL --> DB
    BOT <--> DB
    BOT --> CAN
    BOT <--> TG
    COL -->|опрос по SSH раз в мин| SSH
    BOT -.->|анализ инцидента| GROQ
```

## Команды и действия при инцидентах

| Команда | Что делает |
|---|---|
| `/start` | Открыть живую панель серверов (обновляется на месте) |
| `/servers` | Текстовая сводка по серверам |
| `/stats` | Сводка и пики за 24 часа |
| `/limits` | Максимальные значения за сутки |
| `/projects` | PM2, службы systemd и проверки сайтов |
| `/events` | Последние алерты, перезапуски и восстановления |
| `/cards` | Отправить свежие PNG-карточки Material 3 |
| `/settings` | Текущие пороги и время ежедневной сводки |
| `/set ram 92` | Изменить порог на лету |
| `/set daily 12:00` | Изменить время суточной сводки (МСК) |

В уведомлениях о падении проектов доступны кнопки:
- **Разобрать журнал** — вырезает токены/секреты и отправляет фрагмент лога в Groq.
- **Запустить** — перезапускает остановленный PM2-процесс или разрешённый `restart_systemd` сервис после подтверждения.
- **Очистить события** — скрывает просмотренные записи, не трогая историю метрик.

## Быстрый старт

### Вариант А: редакция M3 с PM2 (рекомендуется)

```bash
cd m3
bash install.sh
```

Установщик запросит токен BotFather, Telegram ID владельца, имя первого сервера
и при необходимости параметры SSH второго сервера, создаст `config.json`,
установит `Pillow` и запустит процесс в PM2.

### Вариант Б: редакция M3 с systemd (без PM2)

```bash
cd m3
bash install-systemd.sh
```

### Локальное превью карточек без Telegram

```bash
cd m3
bash install.sh --preview
# Создаст preview-overview.png, preview-detail.png, preview-peaks.png и preview.html
```

Разовая проверка реальных серверов без запуска бота и рассылки:

```bash
PYTHONPATH="$PWD/.vendor" python3 bot.py --config config.json --check
```

## Конфигурация

Пример полной конфигурации — [m3/config.example.json](m3/config.example.json),
подробное описание ключей — в [m3/README.md](m3/README.md):

- `transport`: `"local"` для машины с ботом, `"ssh"` для удалённых Linux-хостов.
- `endpoints`: проверки URL с опциональными `"tls": true` и `"slow_ms": 1500`.
- `services` / `restart_systemd`: службы только для просмотра и белый список для перезапуска.
- `viewers`: Telegram ID в режиме только чтения.
- `groq_model`: модель Groq для разбора журналов (`bash install.sh --configure-groq`).

## Тесты

```bash
pip install "Pillow>=10.4,<13" ruff
ruff check m3 classic
(cd m3 && python -m unittest -v test_monitor.py)
(cd classic && python -m unittest -v test_monitor.py)
```

**29 юнит-тестов** (12 в `m3` + 17 в `classic`) автоматически прогоняются в
[GitHub Actions CI](.github/workflows/ci.yml) на каждом пуше: генерация PNG,
rich-разметка Telegram, изоляция серверов в SQLite, пороги/восстановления,
сборка SSH-аргументов, очистка секретов в логах и права `owner`/`viewers`.

## Структура проекта

```text
m3/                              # Основная многосерверная редакция Material 3
  bot.py                         # Главный цикл, Telegram Bot API и кнопки действий
  canvas.py                      # Рендер M3 PNG-карточек на Pillow
  metrics.py · remote_collector.py # Локальный сборщик и удалённый SSH-скрипт (stdlib)
  transport.py                   # Запуск SSH-команд в BatchMode
  state.py                       # SQLite-хранилище метрик, порогов и событий
  project_actions.py             # Очистка секретов, разбор в Groq и безопасный рестарт
  rich.py                        # Премиум-эмодзи TgAndroidIcons и rich-кнопки
  demo.py · preview.html         # Офлайн-генератор демо-карточек и галерея
  install.sh · install-systemd.sh # Интерактивные установщики PM2 и systemd
  test_monitor.py                # 12 юнит-тестов
classic/                         # Односерверная редакция Ubuntu + PM2 (17 тестов)
pyproject.toml                   # Метаданные проекта и конфиг ruff
```

## Лицензия

[MIT](LICENSE)
