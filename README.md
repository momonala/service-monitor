# Service Monitor

[![CI](https://github.com/momonala/service-monitor/actions/workflows/ci.yml/badge.svg)](https://github.com/momonala/service-monitor/actions/workflows/ci.yml)

Web dashboard for the Raspberry Pi that runs my projects: service status, live logs, restarts, host metrics and backup
state. It also sends every project's alerts to Hub, the iPhone app.

![Service status and system metrics](static/img/screenshot.png)

## Quick start

```bash
git clone git@github.com:momonala/service-monitor.git
cd service-monitor
uv sync
cp .env.example .env
uv run app
```

Open [http://localhost:5001](http://localhost:5001). Off the Pi it shows made-up services and metrics, since there is no
systemd to read.

`./pre-commit.sh` runs pytest, the JS tests (needs Node), `ruff format --check` and `ruff check`, as does CI.

In production it runs as `projects_service-monitor`, at `service-monitor.mnalavadi.org`. Deploy with `deploy code pull`.

## How it works

```mermaid
flowchart LR
    subgraph RaspberryPi
        subgraph systemd
            SVC1[projects_*.service]
        end
        subgraph App
            Flask[Flask :5001]
            Sched[Health-check scheduler]
        end
    end
    subgraph External
        CF[Cloudflared Tunnel]
        Browser[Browser]
        Other[Other services]
        Hub[Hub iPhone app]
    end

    SVC1 -->|systemctl status/list-units| Flask
    Flask -->|systemctl restart| SVC1
    Flask <-->|HTTP| CF
    CF <-->|HTTPS| Browser
    Sched -->|every 5 min| SVC1
    Sched -->|failure alert via APNs| Hub
    Other -->|POST /api/alert| Flask
    Flask -->|project alert via APNs| Hub
    Hub -->|JSON API| CF
```

- **Services:** every `projects_*` systemd service and timer is listed. Status comes from `systemctl`, logs from
  `journalctl -f`. `projects_<project>_<suffix>` units are grouped under `<project>`.
- **CI status:** the latest `ci.yml` run on GitHub for `momonala/<project>`, for units without a suffix.
- **Health check:** every 5 minutes, failed services push an alert to Hub.
- **Metrics:** a background thread samples the host every second and each service every 30 seconds, see
  [Metrics](#metrics).
- **Host health:** every minute it checks undervoltage and throttling, a pending reboot, clock sync and the
  `cloudflared` service. The count of pending apt updates runs only when asked, because it takes seconds of CPU.
- **Website links:** built from the live `/etc/cloudflared/config.yml`, showing only hostnames whose port a project is
  listening on.
- **Backup status:** compares the manifest written by `db-backup-services` with what is in R2, Cloudflare's file storage.

The app has no login of its own. Anyone who can reach it can restart services, read logs and send alerts.

## Pi setup

General Pi setup is in the `deploy` skill (`~/.claude/skills/deploy/pi-admin.md`). This app also needs:

1. Allow restarts without a password, in `/etc/sudoers.d/service-monitor`:
   ```
   mnalavadi ALL=(ALL) NOPASSWD: /usr/bin/systemctl restart projects_*
   ```
2. Add the service user to the `video` group, which `vcgencmd` needs to read throttling flags.
3. Turn on the kernel's memory accounting, or per-service memory stays empty. Add
   `cgroup_enable=memory cgroup_memory=1` to the line in `/boot/firmware/cmdline.txt` and reboot.
4. For backup status, set up an rclone remote named `r2`.
5. Open Hub once, so it sends its push token. Alerts fail until then.

## Configuration

Secrets and host paths are in `.env`, loaded by `src/env.py`:

| Variable | Needed for |
|---|---|
| `APNS_KEY`, `APNS_KEY_ID`, `APNS_TEAM_ID` | Alerts. Apple push signing key (.p8 contents), its id, and the developer team id. The same key wordle-alarm uses |
| `GITHUB_TOKEN` | Optional. Raises GitHub's rate limit for CI status |
| `CLOUDFLARE_ACCOUNT_ID`, `CF_API_TOKEN` | Optional. R2 usage. The token is also read from `~/.config/cloudflare/creds.env` |
| `INSPECTOR_DETECTOR_UV_PATH`, `INSPECTOR_DETECTOR_CWD` | The inspector-detector check button: path to `uv`, and that project's directory |

Everything else is a constant in the code:

| Setting | Where | Value |
|---|---|---|
| Port | `[tool.config]` in `pyproject.toml` | 5001 |
| Default alert frequency, daily reset hour | `src/scheduler.py` | `hourly`, 6 AM |
| Metrics retention, disk flush interval | `src/metrics_store.py` | 7 days, 5 minutes |

State written at runtime:

- `data/system_metrics.db`: metrics history
- `data/push_device_token`: Hub's push token
- `alert_settings.json`: alert frequency per service

## Alerts

Each service has an alert frequency: `hourly` (at most one an hour, the default), `daily` (one per day, counted from
6 AM) or `muted`. When a service recovers, its next failure alerts straight away. An alert that could not be sent is
retried at the next check. The time of the last alert is kept in memory, so a restart of this app can repeat one.

Other projects on the Pi send alerts through `POST /api/alert`, so only this app needs the push key:

```bash
curl -X POST http://localhost:5001/api/alert \
  -H "Content-Type: application/json" \
  -d '{"message": "Bike\nMoved 250 m", "app": "find-my", "item": "057B76E8"}'
```

- The first line of `message` is the title, cut at 100 characters. The rest is the body, cut at 800. `*` and backticks
  are removed, because notifications are plain text.
- Tapping the alert opens the Hub mini app named in `app`, at `item`. Without `app` it opens Service Monitor.
- There is no rate limit, so the caller must avoid repeats.
- It returns 400 for a bad request and 502 if the push fails.

`src/push.py` uses Apple's sandbox push host, which only works for development-signed builds of Hub. A TestFlight build
needs `api.push.apple.com`.

## API

`service` is always the full unit name, such as `projects_foo.service`. Unknown names get a 400 on the Pi. `window` is
`1h`, `6h`, `24h` or `7d` (default).

| Endpoint | Method | Description |
|---|---|---|
| `/` | GET | Dashboard. `?service=` opens one service with its live logs |
| `/restart` | POST | Restart from the web page (form field `service`), then redirect back |
| `/logs/stream` | GET | Server-sent events: the last 500 log lines, then new ones, each a JSON string (`service`) |
| `/api/services/sidebar-details` | GET | Status, uptime, CI and memory of every service |
| `/api/services/backup-status` | GET | Backup status per project. Slow: one R2 listing per project |
| `/api/services/status` | GET | `systemctl status` header (`service`) |
| `/api/services/current` | GET | Latest CPU and memory, and disk writes over 24 hours (`service`) |
| `/api/services/history` | GET | CPU and memory over time (`service`, `window`) |
| `/api/services/restart` | POST | Restart, answering in JSON: `{"service": "..."}` |
| `/api/system-info` | GET | Host vitals, identity (`host`) and warnings (`health`). Any field is `null` if it can't be read |
| `/api/system-info/history` | GET | Host vitals over time (`window`) |
| `/api/system-info/by-project/<metric>` | GET | `cpu`, `memory`, `disk` or `writes` per project, largest first |
| `/api/apt-updates` | POST | Count pending apt updates now |
| `/api/r2-usage` | GET | This month's R2 usage against the free tier. All `null` if not configured or unreachable |
| `/api/r2-usage/by-project/<metric>` | GET | `storage`, `class_a` or `class_b` per bucket, largest first |
| `/api/websites` | GET | Project sites served by the tunnel: `name`, `project`, `url` |
| `/api/alert` | POST | Send an alert to Hub, see [Alerts](#alerts) |
| `/api/alert-settings` | GET | Alert frequency of every service |
| `/api/alert-settings` | POST | Set one: `{"service": "...", "frequency": "daily"}` |
| `/api/push-token` | POST | Store Hub's push token, replacing the last one: `{"token": "<hex>"}` |
| `/inspector-detector/check` | POST | Run inspector-detector's inspection check |

### Backup status

One entry per project that has databases in the backup manifest, for its main unit only:

- `backup_status`: `green` if the last upload is intact in R2, `red` if it is missing or doesn't match.
- `backup_stale`: the local database has changed since that upload. This is normal between backup runs.
- `backup_stale_seconds`: age of the last upload.

A project with several databases reports the worst one.

### R2 usage

The free tier is 10 GB of storage, 1 million Class A requests (writes and listings) and 10 million Class B requests
(reads) per calendar month. All buckets are in Cloudflare's EU jurisdiction, and the API returns an empty list without
the `cf-r2-jurisdiction: eu` header. Results are cached for 5 minutes.

## Metrics

Each 30-second row holds the average and the maximum of the one-second host readings, plus every service's values. Rows
are buffered in memory and written every 5 minutes and on a clean shutdown, to spare the SD card. A crash loses up to 5
minutes. History requests average the rows into buckets: 30 seconds for `1h`, 2 minutes for `6h`, 30 minutes for `24h`
and 1 hour for `7d`.

What the numbers mean:

- **CPU and memory per service** are a percent of the whole host, so 100% CPU is every core busy. Memory excludes the
  file cache. CPU is `null` on a service's first sample, and after a restart.
- **Disk per project** is the size of its working directory, measured with `du` and cached for 30 minutes. The first
  request can take several seconds.
- **Writes per project** cover the last 24 hours. They split into `direct` and `logs`, the project's share of the
  system log's writes, estimated from how many lines it logged. `other` lists writes from outside any project. Those
  are estimates, because the counters measure at different layers.

`data/system_metrics.db` has one table, `samples`, keyed by `ts` (epoch seconds). Host values are columns. The `services`
column is JSON: `{"<unit>": [memory_used_pct, cpu_percent, written_kb, log_entries]}`, where any value can be `null`.

## Pi maintenance scripts

These are about the Pi rather than this app:

- `scripts/update-upgrade-pi.sh`: update the OS, firmware and uv. Run on the Pi.
- `scripts/rename_project_local.sh <old> <new>`: rename a project's service files and references. Run on the Mac, from
  that project's root.
- `scripts/rename_service_pi.sh <old> <new>`: swap the systemd unit to the new name. Run on the Pi, from that project's
  root, after pulling the rename.
- `cloudflared/config.yml`: a reference copy of the tunnel config. The live one is `/etc/cloudflared/config.yml` on the
  Pi, and editing this copy changes nothing.

## Project structure

```
service-monitor/
├── src/
│   ├── app.py             # Flask app and all routes
│   ├── services.py        # Reads systemd, /proc, journalctl and GitHub CI status
│   ├── scheduler.py       # Health check and alert frequency
│   ├── system_metrics.py  # Metrics sampler, history and per-project totals
│   ├── metrics_store.py   # Buffered SQLite storage for the samples
│   ├── host_info.py       # Host identity and warnings
│   ├── websites.py        # Links from the tunnel config
│   ├── backup_status.py, r2_usage.py  # Cloudflare R2 backups and usage
│   ├── push.py            # Alerts to Hub through Apple push
│   └── canned_info.py     # Made-up data for running off the Pi
├── templates/index.html   # The one page
├── static/                # CSS and plain JS, no build step
├── tests/                 # pytest, plus node tests in tests/js/
├── scripts/               # Pi maintenance
├── cloudflared/           # Reference copy of the tunnel config
└── install/               # systemd unit and one-time Pi setup
```
