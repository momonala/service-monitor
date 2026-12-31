# Service Monitor

Web dashboard for monitoring and managing systemd services on a Raspberry Pi.

## Screenshot

![Service Monitor Dashboard](static/screenshot.png)

## Architecture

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

**Data Flow:**
1. Flask queries systemd for services matching `projects_*` pattern
2. Parses status output for uptime, memory, CPU, errors
3. Renders dashboard; sidebar details loaded async via `/api/services/sidebar-details`
4. Live logs streamed via SSE at `/logs/stream` (journalctl -f)
5. Restart commands sent via `sudo systemctl restart`
6. Background scheduler checks health every 5 minutes; failed services push an alert to Hub via `send_service_failure_alert` (rate-limited per service: `hourly` / `daily` / `muted`)
7. Other apps can POST custom Markdown alerts to `/api/alert` (always sends; no auth)
8. Dashboard home polls `/api/system-info` every 10s for host vitals (temp, CPU, memory, disk, uptime), plus host identity (model, OS, kernel, Python) and health flags (`vcgencmd get_throttled`, `/var/run/reboot-required`, pending apt upgrades, NTP sync, `cloudflared` status). The scheduler refreshes health every minute; the apt count only runs when you click Check in the sidebar (`POST /api/apt-updates`, `host_info.py`)
9. A background sampler (`system_metrics.py`) polls host vitals at 1Hz and, on each 30s flush, also samples per-service RAM/CPU (anonymous memory from each unit's cgroup `memory.stat`, CPU from `systemctl show CPUUsageNSec`). Both are stored as one tick per 30s via `metrics_store.py`, buffered in memory and written to `data/system_metrics.db` every 5 minutes (7-day retention). The dashboard history chart reads host series from `/api/system-info/history`; the service-detail view reads per-service series from `/api/services/history`

## Prerequisites

- Python 3.12+
- uv (Python package manager)
- systemd (Linux)
- `sudo` access for service restarts
- Service user in the `video` group (for `vcgencmd`)
- Cloudflared (for external access)

## Installation

1. Clone and enter the repo:
   ```bash
   cd ~/service-monitor
   ```

2. Copy and fill out the env file:
   ```bash
   cp .env.example .env
   # Edit .env with your credentials (gitignored)
   ```

3. Run the install script:
   ```bash
   cd install
   ./install.sh
   ```

4. Configure sudoers (required for restart functionality):
   ```bash
   # Add to /etc/sudoers.d/service-monitor
   mnalavadi ALL=(ALL) NOPASSWD: /usr/bin/systemctl restart projects_*
   ```

## Running

**Via systemd (production):**
```bash
sudo systemctl start projects_service-monitor.service
```

**Manual (development):**
```bash
uv run src/app.py
```

**Default URL:** `http://localhost:5001`
**External URL:** `https://service-monitor.mnalavadi.org` (via Cloudflared)

## Project Structure

```
service-monitor/
├── src/
│   ├── app.py          # Flask app — all routes and request handling
│   ├── services.py     # systemd querying, ServiceStatus parsing, CI status
│   ├── scheduler.py    # Background health check + per-service alert frequency; starts the metrics sampler
│   ├── system_metrics.py # 1Hz host + 30s per-service metric sampler; history queries and payloads
│   ├── metrics_store.py  # buffered, time-keyed SQLite storage for the sampler's ticks
│   ├── backup_status.py # Per-project cloud-backup freshness, read from the R2 db backup's manifest
│   ├── r2_usage.py     # Cloudflare R2 usage for the current billing month, vs. the free tier
│   ├── push.py         # Alerts to the Hub iPhone app through Apple push (APNs)
│   ├── canned_info.py  # Static website links + canned ServiceStatus fixtures for dev/testing
│   ├── env.py          # Loads secrets and host paths from .env
│   └── config.py       # CLI tool that reads pyproject.toml config values
├── templates/
│   └── index.html      # Main dashboard template (Jinja2)
├── static/
│   ├── app.css         # Full stylesheet (custom CSS, design tokens)
│   ├── transitions.css # Motion tokens and t-* transition primitives
│   ├── main.js         # Module bootstrap
│   ├── transitions.js  # Toasts, accordions, sliding pills, skeletons, digit pop-in
│   ├── ui-shell.js     # Sidebar open/close, hamburger, keyboard nav
│   ├── services-list.js # Service list: search, auto-refresh, project colors
│   ├── log-stream.js   # SSE log streaming, filtering (time/count/severity/text), spike chart, traceback grouping + highlight
│   ├── sidebar-details.js # Async sidebar status/CI enrichment + alert frequency UI
│   ├── metric-grid.js  # Shared metric-tile grid rendering (system, service, R2 panels)
│   ├── system-info.js  # Dashboard home: polls /api/system-info, renders vitals grid
│   ├── service-info.js # Service detail: polls /api/services/current, renders CPU/mem tiles
│   ├── r2-usage.js     # Dashboard home: Cloudflare R2 usage against the free tier
│   ├── chart-utils.js  # Shared chart scaffolding: theme, scales, tooltip, pills, polling
│   ├── system-metrics-chart.js  # Dashboard-home host history chart (4 series, /api/system-info/history)
│   ├── service-metrics-chart.js # Service-detail per-service RAM/CPU chart (/api/services/history)
│   └── notifications.js # ARIA live region announcements
├── tests/
│   ├── test_app.py
│   ├── test_scheduler.py
│   ├── test_push.py
│   ├── test_services.py
│   ├── test_system_metrics.py
│   ├── test_backup_status.py
│   ├── test_r2_usage.py
│   └── test_config.py
├── install/
│   ├── install.sh
│   └── projects_service-monitor.service
├── alert_settings.json # Persisted per-service alert frequencies (created at runtime)
├── data/
│   └── system_metrics.db # SQLite time series for host + per-service metrics (created at runtime)
├── pyproject.toml
└── cloudflared/
    └── config.yml
```

## Secrets

Secrets and host paths live in `.env` (gitignored), loaded by `src/env.py`. Copy `.env.example` and fill in:

| Variable | Required | Description |
|---|---|---|
| `APNS_KEY` | Yes | Apple push signing key (.p8 contents), the same one wordle-alarm uses |
| `APNS_KEY_ID` | Yes | ID of that key |
| `APNS_TEAM_ID` | Yes | Apple developer team ID |
| `GITHUB_TOKEN` | No | GitHub PAT for CI status; unauthenticated rate limit applies if empty |
| `INSPECTOR_DETECTOR_UV_PATH` | No | Path to `uv` binary on the Pi |
| `INSPECTOR_DETECTOR_CWD` | No | Working directory for the inspector-detector check |
| `CLOUDFLARE_ACCOUNT_ID` | No | Cloudflare account ID for R2 usage reporting; `/api/r2-usage` returns nulls if empty |
| `CF_API_TOKEN` | No | Cloudflare API token for R2 usage reporting, read from the environment or `~/.config/cloudflare/creds.env`; `/api/r2-usage` returns nulls if empty |

## API Endpoints

| Endpoint | Method | Description |
|---|---|---|
| `/` | GET | Dashboard view, lists all `projects_*` services |
| `/?service=<name>` | GET | Dashboard with status header + live log stream for selected service |
| `/restart` | POST | Restart a service (validated against known services) |
| `/logs/stream` | GET (SSE) | Server-sent events stream of journalctl output for a service |
| `/api/services/sidebar-details` | GET | JSON: enriched status + CI for all services (loaded async after first paint) |
| `/api/services/backup-status` | GET | JSON: per-project cloud-backup status (`green`/`red` + stale flag), loaded separately since it costs an R2 round-trip per project |
| `/api/r2-usage` | GET | JSON: this month's Cloudflare R2 usage vs. the free tier; nulls if no Cloudflare token configured |
| `/api/r2-usage/by-project/<metric>` | GET | JSON: one R2 metric (`storage`, `class_a`, `class_b`) per project bucket, largest first, with the total |
| `/api/system-info` | GET | JSON: host (Pi) vitals — temperature, CPU, memory, disk, uptime |
| `/api/system-info/history` | GET | JSON: windowed host vitals time series for the dashboard chart (`window` param) |
| `/api/services/current` | GET | JSON: one service's most recent CPU/memory reading, for the live tiles on its detail view (`service` param) |
| `/api/services/history` | GET | JSON: one service's RAM/CPU time series for the detail-view chart (`service`, `window` params) |
| `/api/alert` | POST | Push another project's alert to Hub (`message`, optional `app` and `item`; no auth/rate limit) |
| `/api/push-token` | POST | Store the phone's push token (`token`), replacing the previous one |
| `/api/services/restart` | POST | Restart a service, answering with JSON (`service`) |
| `/api/services/status` | GET | JSON: `systemctl status` header of one service (`service` param) |
| `/api/websites` | GET | JSON: project sites the tunnel serves (`name`, `project`, `url`) |
| `/api/alert-settings` | GET | Per-service alert frequencies (`hourly` / `daily` / `muted`) |
| `/api/alert-settings` | POST | Update one service’s alert frequency |
| `/inspector-detector/check` | POST | Run Inspector Detector inspection check (service-specific) |

### POST `/restart`

**Request:**
```
Content-Type: application/x-www-form-urlencoded
service=projects_example.service
```
**Validation:** Service name must exist in `systemctl list-units projects_*`. Returns 400 for unknown services.
**Response:** Redirects to `/?service=<name>` on success, 400/500 on error.

### GET `/logs/stream`

SSE stream. Each event is a JSON-encoded log line string:
```
data: "2026-05-04T14:52:57+0200 hostname service[pid]: log line here"
```
Client reconnects automatically on disconnect with exponential backoff.
**Validation:** Returns 400 for services not in `systemctl list-units projects_*`.

### GET `/api/services/sidebar-details`

Returns:
```json
{
  "services": [
    {
      "name": "projects_foo.service",
      "is_active": true,
      "is_failed": false,
      "uptime": "2d",
      "last_error": null,
      "ci_status": "success",
      "project_group": "foo",
      "cpu_percent": 4.2,
      "memory_used_pct": 8.5,
      "memory_used_mb": 330
    }
  ]
}
```

`cpu_percent`/`memory_used_pct`/`memory_used_mb` are each service's most recent sample from
`data/system_metrics.db` (same source as `/api/services/history`), fetched for all services in one
batched query (`latest_service_samples_payload`); `null` when a service has no recorded samples yet,
or when the unit is not active (a stopped oneshot/backup service would otherwise keep showing its
last-run reading forever). The sidebar row renders memory as `NNN MB N.N%` (the percent is dropped
under 640px, where the column is too narrow for both), hidden along with the rest of the row's detail
columns when the sidebar is collapsed.

### GET `/api/services/backup-status`

Returns:
```json
{
  "services": [
    {
      "name": "projects_foo.service",
      "backup_status": "green",
      "backup_stale_seconds": 1200,
      "backup_stale": false
    }
  ]
}
```
One entry per project (not per service — same suffix-less rule as `ci_status`), read via `backup_status.py`
from the manifest/R2 state written by `~/db-backup-services/cloudflare-r2-db-backup/backup.sh`. `backup_status` is `green`
(last uploaded backup is intact in R2) or `red` (missing/corrupted); `backup_stale` flags that the local
source has changed since that backup was taken. A project is omitted if it owns no tracked databases.

### GET `/api/r2-usage`

Returns this month's Cloudflare R2 usage against the free tier (storage, Class A/B requests):
```json
{
  "storage_bytes": 1073741824,
  "storage_pct": 10.0,
  "class_a_requests": 50000,
  "class_a_pct": 5.0,
  "class_b_requests": 200000,
  "class_b_pct": 2.0
}
```
All fields are `null` when `CLOUDFLARE_ACCOUNT_ID`/`CLOUDFLARE_API_TOKEN` are unset or the API call fails.

### GET `/api/system-info`

Host vitals read live from `/proc` and `/sys` (stdlib only, no extra deps). Polled by the
dashboard home view every 10s. Any field is `null` when its source is unavailable (e.g. running
off-Pi); in dev mode the route returns `canned_system_info`.

```json
{
  "hostname": "raspberrypi",
  "local_ip": "192.168.1.42",
  "uptime": "6d",
  "boot_time": "2026-09-09T09:12:00",
  "temperature_c": 52.6,
  "temperature_avg_24h": 51.2,
  "temperature_max_24h": 58.4,
  "cpu_percent": 12.4,
  "cpu_count": 4,
  "memory_used_mb": 1840,
  "memory_total_mb": 3886,
  "memory_used_pct": 47.3,
  "disk_used_pct": 38.0,
  "disk_used_gb": 44.7,
  "disk_total_gb": 117.6
}
```

Sources: `temperature_c` from `/sys/class/thermal/thermal_zone0/temp`; `cpu_percent` sampled over
~100ms from `/proc/stat`; `memory_*` from `/proc/meminfo`; `uptime`/`boot_time` from `/proc/uptime`;
`temperature_avg_24h`/`temperature_max_24h` from the stored metrics history; `cpu_count`, `disk_*`,
and `local_ip` via stdlib (`os`, `shutil`, `socket`), so they populate cross-platform.

### GET `/api/system-info/by-project/<metric>`

One metric summed per project (units grouped by `parse_service_name`), largest first, for the panel
that opens when you click a dashboard tile. Returns `{"metric", "total", "projects": [{"project", "value"}]}`.

- `cpu`: percent of the host, latest 30s tick. `memory`: MB, latest tick.
- `disk`: MB used by each project's unit `WorkingDirectory` (nested directories counted once), measured
  with `du` and cached for 30 minutes, so the first request can take several seconds.
- `writes`: MB written over the last 24h.
- `400` for any other metric (temperature has no per-project split).

### GET `/api/system-info/history`

Windowed host vitals time series for the dashboard-home chart. Read from the metrics store (buffered
ticks plus `data/system_metrics.db`). Off-Pi the route returns a synthetic `canned_history`.

- `window`: `1h` | `6h` | `24h` | `7d` (default `7d`). `400` for other values.
- Samples are averaged into fixed buckets per window: `1h` → 30s, `6h` → 2m, `24h` → 30m, `7d` → 1h (`WINDOW_ROLLUP_SECONDS`).

```json
{
  "window": "24h",
  "samples": [
    {"ts": 1720000000.0, "temperature_c": 52.6, "cpu_percent": 12.4, "memory_used_pct": 47.3, "disk_used_pct": 38.0,
     "temperature_c_max": 55.1, "cpu_percent_max": 40.2, "memory_used_pct_max": 49.0, "disk_used_pct_max": 38.1}
  ]
}
```

### GET `/api/services/history`

One service's RAM/CPU time series for the chart in the service-detail view (between the status header
and the live logs). Read from the metrics store's per-tick `services` JSON. Off-Pi the route returns synthetic data.

- `service` (required): full unit name; on Linux it must be a known `projects_*` unit (`400` otherwise).
- `window`: same values, default and bucket sizes as `/api/system-info/history`.

```json
{
  "service": "projects_foo.service",
  "window": "24h",
  "samples": [
    {"ts": 1720000000.0, "service": "projects_foo.service", "memory_used_pct": 6.1,
     "memory_used_mb": 237, "cpu_percent": 3.2}
  ]
}
```

Both stored values are a percent of the whole host (`memory_used_mb` is derived from the percent at
read time); the chart auto-scales its shared axis from 0 since a single service usually sits in the
low single digits. `memory_used_pct` is the cgroup's anonymous memory over `MemTotal`; `cpu_percent`
is the `CPUUsageNSec` delta over the sample interval, normalized by core count (100% = every core
saturated).
`cpu_percent` is `null` on a service's first sample (no prior counter to diff) and after a restart
(counter reset). `memory_used_pct` is `null` when the unit's cgroup memory stats are unavailable,
which happens when the kernel's memory cgroup controller is disabled — on Raspberry Pi OS that needs
`cgroup_enable=memory cgroup_memory=1` in `/boot/firmware/cmdline.txt`.

### POST `/api/alert`

Push an alert from another service to Hub. No auth; always sends (caller controls spam). The first line
of `message` becomes the title. `*` and backticks are removed, because notifications are plain text.

Tapping the alert opens Service Monitor in Hub, or the mini app whose id is in `app`. `item` is what that
mini app then opens. Both are optional.

**Request:**
```json
{
  "message": "Bike\nMoved 250 m",
  "app": "find-my",
  "item": "057B76E8"
}
```

**Response:**
```json
{"ok": true}
```
`400` if `message` is missing/empty, or `app` or `item` is not a non-empty string (`{"ok": false, "error": "..."}`); `502` if the push fails.

### GET/POST `/api/alert-settings`

Per-service alert frequency for the background health-check scheduler. Default for unknown services is
`hourly`. Frequencies: `muted` (never), `hourly` (at most once per hour), `daily` (once per reset window
starting at `ALERT_RESET_HOUR`, default 6 AM).

**GET response:**
```json
{
  "projects_foo.service": "hourly",
  "projects_bar.service": "muted"
}
```

**POST request:**
```json
{
  "service": "projects_foo.service",
  "frequency": "daily"
}
```

**POST response:** `{"ok": true}` on success; `400` for missing service or invalid frequency.

## Key Concepts

| Concept | Description |
|---|---|
| `projects_*` | Naming convention for monitored services; only services matching this pattern are displayed |
| `ServiceStatus` | Dataclass holding parsed service info: name, is_active, is_failed, uptime, memory, cpu, last_error, ci_status |
| Status indicators | Green = active (running), Red = failed, Gray = inactive |
| Mobile sidebar row | Under 640px the row's four status icons (unit, CI, alert bell, cloud backup) collapse to one rollup glyph: red X if the unit failed, CI failed, or the backup is red; gray pause if the unit is merely stopped; green check otherwise. A stale-backup dot or a CI badge in the error state counts as green. Rendered server-side from unit+CI state, refreshed by `sidebar-details.js` once backup status arrives |
| Sidebar collapse | The collapse toggle is available from 640px up (tablet included); state persists in `localStorage` under `servicemonitor:sidebar-collapsed`. Below 640px the sidebar is a drawer driven by the hamburger instead |
| Project groups | Services sharing the same base name (e.g. `projects_energy-monitor_*`) are visually grouped in the sidebar |
| CI status | Fetched from GitHub Actions API for services without a suffix; cached 60s per repo |
| Alerts | `src/push.py` sends them to the phone that last registered with `/api/push-token`. A failure alert that could not be sent is retried at the next check |
| Alert frequency | Per-service `muted` / `hourly` / `daily`; persisted in `alert_settings.json`; last-sent times kept in memory |
| Metrics sampler | One background thread (`system_metrics.py`): host vitals at 1Hz, flushed as a 30s avg+max row; per-service RAM/CPU sampled on the same 30s flush. Linux-only (no-op off-Pi). Started by `start_scheduler` |

## Data Models

```
ServiceStatus
├── name: str              # Full service name (e.g. "projects_foo.service")
├── state: ServiceState    # From the first "Active:" line of systemctl status (or systemctl is-active)
├── is_active: bool        # Property: state is ServiceState.ACTIVE
├── is_failed: bool        # Property: state is ServiceState.FAILED
├── uptime: str | None     # Parsed from "Active: ... since ...; X ago"
├── memory: str | None     # Parsed from "Memory: X"
├── cpu: str | None        # Parsed from "CPU: X"
├── last_error: str | None # Parsed from "Error: X"
├── full_status: str       # Raw systemctl status output
├── project_group: str     # Base name parsed from service name
├── suffix: str | None     # Sub-service suffix (e.g. "data-backup-scheduler")
└── ci_status: str | None  # "success" | "failure" | "error" | None
```

Metric time series persisted in `data/system_metrics.db` (SQLite, WAL, 7-day retention, pruned daily).
Ticks are buffered in memory and written in one transaction every 5 minutes, and on clean shutdown
(`SIGTERM` exits normally so the `atexit` flush runs). Reads merge the buffer with the table.

```
samples  (one row per 30s tick; host avg + max of the 1Hz ticks, plus every service's reading)
├── ts INTEGER PRIMARY KEY                                                         # epoch seconds
├── temperature_c / cpu_percent / memory_used_pct / disk_used_pct           REAL   # window average
├── temperature_c_max / cpu_percent_max / memory_used_pct_max / disk_used_pct_max  REAL   # window max
└── services TEXT   # JSON {"<unit>": [memory_used_pct, cpu_percent]}; either value may be null
```

## Storage / Persistence

- Live service state (status, CI) is read from systemd, not stored.
- Metric time series (host + per-service RAM/CPU) persisted in `data/system_metrics.db` (see Data Models); 7-day retention.
- Service list cached in-process for 5 seconds.
- CI status cached in-process for 60 seconds per repo.
- Alert frequencies persisted in `alert_settings.json` (written on change).
- Last-alert timestamps kept in-memory only (lost on restart); daily window resets at `ALERT_RESET_HOUR`.
- Custom `POST /api/alert` messages are not rate-limited or persisted.

## Configuration

| Variable | Location | Default | Description |
|---|---|---|---|
| `host` | `src/app.py` | `127.0.0.1` | Bind address (reached only via the local Cloudflare Tunnel) |
| `flask_port` | `pyproject.toml` `[tool.config]` | `5001` | HTTP port |
| Unit filter pattern | `src/services.py` (`_list_systemd_units`) | `projects_*` | Which systemd units are monitored |
| `DEFAULT_ALERT_FREQUENCY` | `src/scheduler.py` | `hourly` | Default frequency when a service has no saved setting |
| `ALERT_RESET_HOUR` | `src/scheduler.py` | `6` | Hour (local time) at which the daily alert window resets |
| Health-check interval | `src/scheduler.py` | 5 minutes | How often failed services are scanned for alerts |

## External Dependencies

| Service | Purpose | Auth |
|---|---|---|
| systemd | Service management | Local system |
| Cloudflared | HTTPS tunnel | Cloudflare account |
| Apple Push Notification service | Alerts to Hub | Signing key in `.env` |
| GitHub Actions API | CI status badges | PAT in `.env` (optional) |
| Cloudflare R2 API | Usage reporting | Account ID + API token in `.env` (optional) |
| rclone (`r2:` remote) | Cloud-backup freshness checks | rclone config on the Pi (optional) |
