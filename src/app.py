import json
import logging
import queue
import signal
import subprocess
import sys
import threading
from collections.abc import Callable
from concurrent.futures import ThreadPoolExecutor
from dataclasses import asdict, fields
from pathlib import Path

from flask import Flask, Response, jsonify, redirect, render_template, request, stream_with_context, url_for

from src.backup_status import backup_statuses_for_groups
from src.canned_info import (
    canned_host_health,
    canned_host_identity,
    canned_service_statuses,
    canned_system_info,
    canned_websites,
)
from src.config import FLASK_PORT
from src.env import INSPECTOR_DETECTOR_CWD, INSPECTOR_DETECTOR_UV_PATH
from src.host_info import check_apt_updates, get_host_health, get_host_identity
from src.push import PushError, save_device_token, send_markdown_alert
from src.r2_usage import R2_BREAKDOWNS, R2UsageSummary, fetch_r2_usage_summary, r2_breakdown_payload
from src.scheduler import (
    DEFAULT_ALERT_FREQUENCY,
    VALID_FREQUENCIES,
    get_all_alert_settings,
    set_alert_frequency,
    start_scheduler,
)
from src.services import (
    ServiceStatus,
    get_info_for_service,
    get_service_health,
    get_service_status,
    get_services,
    get_system_info,
    is_linux,
    parse_service_name,
)
from src.system_metrics import (
    BREAKDOWN_METRICS,
    DEFAULT_WINDOW,
    WINDOWS,
    history_payload,
    host_writes_payload,
    latest_service_sample_payload,
    latest_service_samples_payload,
    project_breakdown_payload,
    service_history_payload,
    temperature_window_stats,
)
from src.websites import get_websites

logging.basicConfig(level=logging.INFO)
logger = logging.getLogger(__name__)
logging.getLogger("werkzeug").setLevel(logging.WARNING)

_base = Path(__file__).parent.parent
app = Flask(__name__, template_folder=str(_base / "templates"), static_folder=str(_base / "static"))
MAX_STATUS_WORKERS = 8


def _collect_statuses(
    services: list[str], read_status: Callable[[str], ServiceStatus]
) -> list[ServiceStatus]:
    """Fetch service statuses in parallel while preserving service order."""
    if not services:
        return []
    with ThreadPoolExecutor(max_workers=min(MAX_STATUS_WORKERS, len(services))) as pool:
        return list(pool.map(read_status, services))


def _is_known_service(service: str) -> bool:
    known = get_services() if is_linux() else [status.name for status in canned_service_statuses]
    return service in known


def _validate_window(window: str) -> str | None:
    """Return an error message for an unknown history window, or None when it is valid."""
    if window not in WINDOWS:
        return f"window must be one of: {', '.join(WINDOWS)}"
    return None


def _trigger_restart(service: str) -> None:
    """Start the restart without waiting for it. Needs a sudoers rule for the running user."""
    subprocess.Popen(
        ["sudo", "systemctl", "restart", service],
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
        text=True,
    )
    logger.info("Triggered restart for service %s", service)


@app.route("/restart", methods=["POST"])
def restart_service():
    """Trigger a service restart and immediately redirect back to the index view."""
    service = request.form.get("service", "")
    if not service:
        return "service parameter required", 400

    if is_linux():
        known = get_services()
        if service not in known:
            logger.warning("Restart requested for unknown service: %s", service)
            return "Unknown service", 400

    try:
        _trigger_restart(service)
    except OSError as exc:
        logger.error("Failed to trigger restart for %s: %s", service, exc)
        return f"Failed to trigger restart for {service}", 500

    # `done` is consumed (and stripped from the URL) by the front-end toast.
    return redirect(url_for("index", service=service, done="restart"))


@app.route("/api/services/restart", methods=["POST"])
def restart_service_json():
    """Trigger a service restart. Expects JSON {service}."""
    service = (request.get_json(silent=True) or {}).get("service", "")
    if not _is_known_service(service):
        return jsonify({"error": "Unknown service"}), 400
    try:
        _trigger_restart(service)
    except OSError:
        logger.exception("Failed to trigger restart for %s", service)
        return jsonify({"error": "Restart failed"}), 500
    return jsonify({"ok": True})


@app.route("/api/services/status")
def service_status_text():
    """Return the `systemctl status` header of one service."""
    service = request.args.get("service", "")
    if not _is_known_service(service):
        return jsonify({"error": "Unknown service"}), 400
    return jsonify({"status": get_info_for_service(service).strip() if is_linux() else ""})


@app.route("/api/websites")
def websites():
    """Return the project sites the Cloudflare Tunnel serves, as [{name, project, url}]."""
    return jsonify({"websites": get_websites(own_port=FLASK_PORT) if is_linux() else canned_websites})


@app.route("/api/apt-updates", methods=["POST"])
def apt_updates():
    """Count pending apt upgrades now and return {"apt_updates": n}; n is null if apt failed."""
    if not is_linux():
        return jsonify({"apt_updates": canned_host_health.apt_updates})
    return jsonify({"apt_updates": check_apt_updates()})


@app.route("/inspector-detector/check", methods=["POST"])
def inspector_detector_check():
    """Run the Inspector Detector inspections check command."""
    service = request.form.get("service", "")
    cmd = [INSPECTOR_DETECTOR_UV_PATH, "run", "-m", "scripts.check_inspections"]

    try:
        result = subprocess.run(cmd, check=True, text=True, capture_output=True, cwd=INSPECTOR_DETECTOR_CWD)
        logger.info("inspector-detector check completed. stdout: %s", (result.stdout or "").strip())
        if result.stderr:
            logger.warning("inspector-detector check stderr: %s", result.stderr.strip())
    except subprocess.CalledProcessError as exc:
        logger.error("inspector-detector check failed: %s", exc.stderr)
        return (exc.stderr or "inspector-detector check failed"), 500

    return redirect(url_for("index", service=service, done="check"))


@app.route("/logs/stream")
def stream_logs():
    """SSE endpoint that tails journalctl for a given service."""
    service = request.args.get("service", "")
    if not service:
        return "service parameter required", 400
    if not _is_known_service(service):
        return "Unknown service", 400

    def generate():
        if not is_linux():
            yield "data: [Log streaming is only available on Linux]\n\n"
            return

        proc = subprocess.Popen(
            ["journalctl", "-u", service, "-f", "-n", "500", "--no-pager", "--output=short-iso"],
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            text=True,
        )
        line_queue: queue.Queue[str | None] = queue.Queue()

        def _reader():
            try:
                for line in proc.stdout:
                    line_queue.put(line)
            finally:
                line_queue.put(None)

        threading.Thread(target=_reader, daemon=True).start()
        try:
            while True:
                try:
                    line = line_queue.get(timeout=15)
                except queue.Empty:
                    yield ": heartbeat\n\n"
                    continue
                if line is None:
                    break
                yield f"data: {json.dumps(line.rstrip())}\n\n"
        except GeneratorExit:
            pass
        finally:
            proc.terminate()
            proc.wait()

    return Response(
        stream_with_context(generate()),
        mimetype="text/event-stream",
        headers={
            "Cache-Control": "no-cache",
            "X-Accel-Buffering": "no",
        },
    )


@app.route("/api/alert", methods=["POST"])
def send_alert():
    """Push another project's alert to Hub.

    Expects JSON {message, app?, item?}. The message's first line is the title, and tapping the alert
    opens `item` in the mini app `app`, or Service Monitor without one.
    """
    data = request.get_json(silent=True) or {}
    message = data.get("message", "")
    if not isinstance(message, str) or not message.strip():
        return jsonify({"ok": False, "error": "message parameter required"}), 400

    target = {key: data[key] for key in ("app", "item") if key in data}
    if not all(isinstance(value, str) and value for value in target.values()):
        return jsonify({"ok": False, "error": "app and item must be non-empty strings"}), 400

    try:
        send_markdown_alert(message, **target)
    except PushError:
        logger.exception("Failed to push custom alert")
        return jsonify({"ok": False, "error": "failed to send alert"}), 502

    return jsonify({"ok": True})


@app.route("/api/push-token", methods=["POST"])
def push_token():
    """Store the phone's push token. Expects JSON {token}."""
    try:
        save_device_token(request.get_json()["token"])
    except (KeyError, TypeError, ValueError):
        return jsonify({"error": "token must be a hex string"}), 400
    return jsonify({"ok": True})


@app.route("/api/alert-settings")
def get_alert_settings():
    """Return alert frequency settings for all known services."""
    services = get_services() if is_linux() else []
    settings = get_all_alert_settings()
    return jsonify({svc: settings.get(svc, DEFAULT_ALERT_FREQUENCY) for svc in services})


@app.route("/api/alert-settings", methods=["POST"])
def update_alert_setting():
    """Update the alert frequency for a single service. Expects JSON {service, frequency}."""
    data = request.get_json(silent=True) or {}
    service = data.get("service", "")
    frequency = data.get("frequency", "")
    if not service or frequency not in VALID_FREQUENCIES or not _is_known_service(service):
        return "Invalid request", 400
    set_alert_frequency(service, frequency)
    return jsonify({"ok": True})


@app.route("/api/services/sidebar-details")
def sidebar_details():
    """Return enriched service details for sidebar rendering after first paint.

    Excludes backup status: that requires an `rclone lsjson` round-trip to R2 per project and
    can be noticeably slow, so it's served separately by `/api/services/backup-status` and the
    frontend fills in the backup icons whenever that resolves instead of blocking on it here.
    """
    if not is_linux():
        return jsonify({"services": []})

    services = get_services()
    detailed_statuses = _collect_statuses(services, get_service_status)
    latest_metrics = latest_service_samples_payload(services)
    payload = [
        {
            "name": status.name,
            "is_active": status.is_active,
            "is_failed": status.is_failed,
            "uptime": status.uptime,
            "ci_status": status.ci_status,
            "project_group": status.project_group,
            # Stored samples are only refreshed while a unit is running, so a stopped
            # oneshot/backup service would otherwise keep showing its last-run reading forever.
            "memory_used_pct": (
                latest_metrics.get(status.name, {}).get("memory_used_pct") if status.is_active else None
            ),
            "memory_used_mb": (
                latest_metrics.get(status.name, {}).get("memory_used_mb") if status.is_active else None
            ),
        }
        for status in detailed_statuses
    ]
    return jsonify({"services": payload})


@app.route("/api/services/backup-status")
def services_backup_status():
    """Return per-project cloud-backup status, fetched separately from sidebar-details since
    it costs an `rclone lsjson` round-trip to R2 per project and shouldn't block the rest of
    the sidebar from rendering."""
    if not is_linux():
        return jsonify({"services": []})

    # One backup icon per project, attached to the primary unit (suffix-less, non-timer) —
    # same rule as ci_status. Everything needed here derives from the unit name alone.
    primary_by_group: dict[str, str] = {}
    for service in get_services():
        project_group, suffix = parse_service_name(service)
        if suffix is None and not service.endswith(".timer"):
            primary_by_group.setdefault(project_group, service)

    try:
        backup_by_group = backup_statuses_for_groups(sorted(primary_by_group))
    except Exception:
        logger.exception("Failed to compute backup status")
        backup_by_group = {}

    payload = [
        {
            "name": service,
            "backup_status": backup.status,
            "backup_stale_seconds": backup.stale_seconds,
            "backup_stale": backup.stale,
        }
        for group, service in primary_by_group.items()
        if (backup := backup_by_group.get(group)) is not None
    ]
    return jsonify({"services": payload})


@app.route("/api/r2-usage")
def r2_usage():
    """Return this month's Cloudflare R2 usage (storage, Class A/B requests) against the free tier.

    `null` fields mean usage is unavailable (no Cloudflare token configured, or the API call
    failed) — the dashboard hides the row rather than showing a wrong number.
    """
    try:
        summary = fetch_r2_usage_summary()
    except Exception:
        logger.exception("Failed to fetch R2 usage")
        summary = None

    if summary is None:
        return jsonify({field.name: None for field in fields(R2UsageSummary)})
    return jsonify(asdict(summary))


@app.route("/api/r2-usage/by-project/<metric>")
def r2_usage_by_project(metric: str):
    """Return one R2 metric (storage, class_a, class_b) per project bucket, largest first, with the total."""
    if metric not in R2_BREAKDOWNS:
        return jsonify({"error": f"Invalid metric: {metric}"}), 400
    try:
        payload = r2_breakdown_payload(metric)
    except Exception:
        logger.exception("Failed to compute R2 %s by project", metric)
        payload = None
    if payload is None:
        return jsonify({"error": "R2 usage unavailable"}), 503
    return jsonify(payload)


@app.route("/api/system-info")
def system_info():
    """Return host (Raspberry Pi) vitals as JSON: temperature, CPU, memory, disk, uptime, identity, health."""
    try:
        if is_linux():
            info, identity, health = get_system_info(), get_host_identity(), get_host_health()
        else:
            info, identity, health = canned_system_info, canned_host_identity, canned_host_health
    except Exception:
        logger.exception("Failed to collect system info")
        return jsonify({"error": "failed to collect system info"}), 500
    payload = asdict(info)
    payload["host"] = asdict(identity)
    payload["health"] = asdict(health) if health else None
    try:
        avg_24h, max_24h = temperature_window_stats(window="24h")
        payload["temperature_avg_24h"] = avg_24h
        payload["temperature_max_24h"] = max_24h
    except Exception:
        logger.exception("Failed to compute 24h temperature stats")
        payload["temperature_avg_24h"] = None
        payload["temperature_max_24h"] = None
    try:
        payload.update(host_writes_payload())
    except Exception:
        logger.exception("Failed to compute 24h disk writes")
        payload.update(disk_written_mb=None, disk_written_hours=None)
    return jsonify(payload)


@app.route("/api/system-info/by-project/<metric>")
def system_info_by_project(metric: str):
    """Return one metric (cpu, memory, disk, writes) per project, largest first, with the total."""
    if metric not in BREAKDOWN_METRICS:
        return jsonify({"error": f"Invalid metric: {metric}"}), 400
    try:
        return jsonify(project_breakdown_payload(metric))
    except Exception:
        logger.exception("Failed to compute %s by project", metric)
        return jsonify({"error": f"failed to compute {metric} by project"}), 500


@app.route("/api/system-info/history")
def system_info_history():
    """Return windowed host vitals time series for the dashboard chart."""
    window = request.args.get("window", DEFAULT_WINDOW)
    error = _validate_window(window)
    if error:
        return jsonify({"error": error}), 400
    try:
        return jsonify(history_payload(window=window))
    except Exception:
        logger.exception("Failed to load system metrics history")
        return jsonify({"error": "failed to load system metrics history"}), 500


@app.route("/api/services/current")
def service_current():
    """Return one service's most recent CPU/memory reading for the live tiles on its detail view."""
    service = request.args.get("service", "").strip()
    if not service:
        return jsonify({"error": "service is required"}), 400
    if is_linux() and service not in get_services():
        return jsonify({"error": f"unknown service: {service}"}), 400
    try:
        payload = latest_service_sample_payload(service)
        if is_linux() and not get_service_health(service).is_active:
            payload["cpu_percent"] = None
            payload["memory_used_pct"] = None
            payload["memory_used_mb"] = None
        return jsonify(payload)
    except Exception:
        logger.exception("Failed to load current service metrics")
        return jsonify({"error": "failed to load current service metrics"}), 500


@app.route("/api/services/history")
def service_history():
    """Return one service's RAM/CPU time series for the per-service detail chart."""
    service = request.args.get("service", "").strip()
    window = request.args.get("window", DEFAULT_WINDOW)
    if not service:
        return jsonify({"error": "service is required"}), 400
    if is_linux() and service not in get_services():
        return jsonify({"error": f"unknown service: {service}"}), 400
    error = _validate_window(window)
    if error:
        return jsonify({"error": error}), 400
    try:
        return jsonify(service_history_payload(service, window=window))
    except Exception:
        logger.exception("Failed to load service metrics history")
        return jsonify({"error": "failed to load service metrics history"}), 500


@app.route("/")
def index():
    service = request.args.get("service")
    if service and not _is_known_service(service):
        return "Unknown service", 400
    if is_linux():
        services = get_services()
        service_statuses = _collect_statuses(services, get_service_health)
        websites = get_websites(own_port=FLASK_PORT)
    else:
        service_statuses = canned_service_statuses
        websites = canned_websites

    selected_service_info = get_info_for_service(service) if (service and is_linux()) else ""

    return render_template(
        "index.html",
        services=service_statuses,
        current=service,
        selected_service_info=selected_service_info,
        websites=websites,
    )


def _exit_on_sigterm(_signum: int, _frame: object) -> None:
    # SIGTERM skips atexit, so exit normally to let buffered metrics flush. uv and systemd both deliver
    # SIGTERM, and a second SystemExit raised mid-flush would abort it, so ignore any repeats.
    signal.signal(signal.SIGTERM, signal.SIG_IGN)
    sys.exit(0)


def main() -> None:
    signal.signal(signal.SIGTERM, _exit_on_sigterm)
    start_scheduler()
    app.run(host="127.0.0.1", port=FLASK_PORT, debug=False)


if __name__ == "__main__":
    main()
