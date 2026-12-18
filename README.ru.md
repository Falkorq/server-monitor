<div align="center">

<p>
  <a href="README.md">English</a> · <b>Русский</b>
</p>

<h1>Server Monitor</h1>

Self-hosted Telegram-бот для мониторинга одного или двух Linux VPS с PNG-карточками на Pillow,
живым rich-меню и опросом второго сервера по SSH на стандартной библиотеке Python.

[![Python](https://img.shields.io/badge/Python-3.9%2B-3776AB?style=flat-square&logo=python&logoColor=white)](https://www.python.org/)
[![Dependencies](https://img.shields.io/badge/deps-только_Pillow-2CA5E0?style=flat-square)](m3/requirements.txt)
[![Tests](https://img.shields.io/badge/tests-29_passed-2ea44f?style=flat-square)](#тесты)
[![License](https://img.shields.io/badge/license-MIT-2ea44f?style=flat-square)](LICENSE)

<img src="m3/preview-overview.png" alt="Обзорная карточка Server Monitor M3" width="760" />

</div>

## О проекте

В репозитории две редакции:
- **[M3](m3/README.md)** (рекомендуемая): локальный сервер + второй по SSH, PNG-карточки Material 3, живое меню с `TgAndroidIcons`, PM2 и systemd.
- **[Classic](classic/README.md)**: версия для одного сервера Ubuntu с PM2.

На втором сервере нужны только Python 3.9+ и вход по SSH-ключу (`BatchMode=yes`). Prometheus, Grafana, открытые порты и отдельные демоны не требуются.

## Что проверяет

| Категория | Метрики |
|---|---|
| **Ресурсы** | Общий CPU и по ядрам, RAM, swap, основной диск, свободные GiB, uptime, hostname, датчики температуры |
| **Сеть и HTTP** | Приём/отдача сети, ping и потери пакетов, HTTP-коды, задержка ответа, срок TLS-сертификата |
| **Процессы** | PM2 и `systemd` (CPU/RAM с дочерними процессами через `/proc`, перезапуски, всплески ошибок в логах) |
| **Панель** | Табличное rich-меню обновляется на месте раз в минуту; PNG-карточка раз в 5 минут или сразу при переключении вида |
| **Алерты и действия** | Пороги с выдержкой (CPU 85% / 3 мин, RAM 90%, диск 85%, swap 70%, потери 50%), перезагрузки и недоступность SSH, разбор очищенного лога через Groq, запуск по подтверждению |
| **Доступ** | Владелец меняет пороги и перезапускает сервисы; `viewers` работают в режиме чтения |

## Карточки

<table>
  <tr>
    <td align="center" width="50%">
      <img src="m3/preview-detail.png" alt="Детальная карточка сервера с графиком за 24 часа" />
      <br /><sub>Детальный вид: график CPU/RAM за 24ч, ядра, сеть и проверки сайтов</sub>
    </td>
    <td align="center" width="50%">
      <img src="m3/preview-peaks.png" alt="Пиковые нагрузки за 24 часа" />
      <br /><sub>Пики за 24 часа: максимумы и время по каждому серверу</sub>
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

    subgraph VPS2["Второй VPS (SSH-ключ)"]
        SSH["BatchMode SSH<br/>сборщик на stdlib"]
    end

    TG["Telegram<br/>Владелец и зрители"]
    GROQ["Groq API (опционально)<br/>разбор очищенных логов"]

    COL --> DB
    BOT <--> DB
    BOT --> CAN
    BOT <--> TG
    COL -->|опрос по SSH раз в мин| SSH
    BOT -.->|анализ по кнопке| GROQ
```

## Команды

| Команда | Действие |
|---|---|
| `/start` | Живая панель серверов (обновляется на месте) |
| `/servers` | Текстовое состояние всех хостов |
| `/stats` | Сводка и пики за 24 часа |
| `/limits` | Максимумы за сутки и время пиков |
| `/projects` | PM2, службы systemd и проверки сайтов |
| `/events` | Последние алерты, перезапуски, восстановления |
| `/cards` | Отправить свежие PNG-карточки Material 3 |
| `/settings` | Текущие пороги и время сводки |
| `/set ram 92` | Изменить порог на лету |
| `/set daily 12:00` | Изменить время ежедневной сводки (МСК) |

В уведомлениях о сбоях есть кнопки: разобрать очищенный фрагмент лога через Groq, запустить остановленный PM2-процесс или разрешённый `restart_systemd` сервис (после подтверждения) и очистить просмотренные события.

## Быстрый старт

С PM2 (рекомендуется):

```bash
cd m3
bash install.sh
```

С systemd (без PM2):

```bash
cd m3
bash install-systemd.sh
```

Локальный рендер демо-карточек без Telegram:

```bash
cd m3
bash install.sh --preview
```

Разовая проверка реальных серверов без запуска бота:

```bash
PYTHONPATH="$PWD/.vendor" python3 bot.py --config config.json --check
```

Пример конфига: [m3/config.example.json](m3/config.example.json) и подробности в [m3/README.md](m3/README.md).

## Тесты

```bash
pip install "Pillow>=10.4,<13" ruff
ruff check m3 classic
(cd m3 && python -m unittest -v test_monitor.py)
(cd classic && python -m unittest -v test_monitor.py)
```

29 тестов (12 в `m3` и 17 в `classic`) прогоняются в [GitHub Actions](.github/workflows/ci.yml).

## Структура

```text
m3/                              Многосерверная редакция Material 3 (12 тестов)
  bot.py                         Цикл опроса, Telegram Bot API, кнопки действий
  canvas.py                      Рендер PNG на Pillow (обзор, детали, пики)
  metrics.py, remote_collector.py Локальный и SSH-сборщики на stdlib
  transport.py                   Запуск команд по SSH в BatchMode
  state.py                       SQLite-хранилище метрик, порогов и событий
  project_actions.py             Очистка секретов в логах, Groq, безопасный рестарт
  rich.py                        Премиум-эмодзи TgAndroidIcons и inline-кнопки
  demo.py, preview.html          Офлайн-генератор демо-карточек
  install.sh, install-systemd.sh Установщики PM2 и systemd
classic/                         Односерверная редакция Ubuntu + PM2 (17 тестов)
pyproject.toml                   Метаданные и конфиг ruff
```

## Лицензия

[MIT](LICENSE)
