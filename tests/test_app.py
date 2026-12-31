"""Tests for app.py Flask application."""

import subprocess
from unittest.mock import patch

import pytest

from src.app import app
from src.env import INSPECTOR_DETECTOR_CWD, INSPECTOR_DETECTOR_UV_PATH
from src.push import PushError
from src.services import ServiceState, ServiceStatus


@pytest.fixture
def client():
    """Flask test client."""
    app.config["TESTING"] = True
    with app.test_client() as client:
        yield client


def _active_status(name: str) -> ServiceStatus:
    return ServiceStatus(
        name=name,
        state=ServiceState.ACTIVE,
        uptime="1 day",
        memory="100M",
        cpu="50ms",
        last_error=None,
        full_status="",
        project_group=name.removeprefix("projects_").removesuffix(".service"),
        suffix=None,
        ci_status="success",
    )


@patch("src.app.is_linux", return_value=True)
@patch("src.app.get_websites", return_value=[])
@patch("src.app.get_services", return_value=["projects_alpha.service", "projects_beta.service"])
@patch("src.app.get_service_health", side_effect=_active_status)
@patch("src.app.get_info_for_service", return_value="Detailed service info")
def test_index_lists_every_service_and_shows_the_selected_ones_status(
    mock_get_info, mock_get_health, mock_get_services, mock_websites, mock_is_linux, client
):
    home = client.get("/").get_data(as_text=True)
    assert "alpha" in home and "beta" in home
    assert "Detailed service info" not in home

    detail = client.get("/?service=projects_alpha.service").get_data(as_text=True)
    assert "Detailed service info" in detail


@patch("src.app.is_linux", return_value=True)
@patch("src.app.get_services", return_value=["projects_test.service"])
@patch("src.app.subprocess.Popen")
def test_restart_service(mock_popen, mock_get_services, mock_is_linux, client):
    """Restart service triggers systemctl and redirects without waiting."""
    response = client.post("/restart", data={"service": "projects_test.service"}, follow_redirects=False)
    assert response.status_code == 302
    mock_popen.assert_called_once_with(
        ["sudo", "systemctl", "restart", "projects_test.service"],
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
        text=True,
    )

    mock_popen.side_effect = OSError("spawn failed")
    response = client.post("/restart", data={"service": "projects_test.service"})
    assert response.status_code == 500
    assert b"Failed to trigger restart for projects_test.service" in response.data

    response = client.post("/restart", data={})
    assert response.status_code == 400
    assert b"service parameter required" in response.data


@patch("src.app.is_linux", return_value=True)
@patch("src.app.get_services", return_value=["projects_test.service"])
@patch("src.app.subprocess.Popen")
def test_json_restart_answers_without_redirecting(mock_popen, mock_get_services, mock_is_linux, client):
    response = client.post("/api/services/restart", json={"service": "projects_test.service"})
    assert (response.status_code, response.get_json()) == (200, {"ok": True})
    assert mock_popen.call_args.args[0] == ["sudo", "systemctl", "restart", "projects_test.service"]

    mock_popen.side_effect = OSError("spawn failed")
    response = client.post("/api/services/restart", json={"service": "projects_test.service"})
    assert (response.status_code, response.get_json()) == (500, {"error": "Restart failed"})


@patch("src.app.is_linux", return_value=True)
@patch("src.app.get_services", return_value=["projects_test.service"])
@patch("src.app.subprocess.Popen")
@patch("src.app.get_info_for_service", return_value="Active: active (running)\n")
def test_json_service_routes_reject_unknown_services(
    mock_info, mock_popen, mock_get_services, mock_is_linux, client
):
    assert client.post("/api/services/restart", json={"service": "ssh.service"}).status_code == 400
    assert client.get("/api/services/status?service=--help").status_code == 400
    mock_popen.assert_not_called()
    mock_info.assert_not_called()

    response = client.get("/api/services/status?service=projects_test.service")
    assert response.get_json() == {"status": "Active: active (running)"}


@patch("src.app.is_linux", return_value=True)
@patch("src.app.get_websites", return_value=[{"name": "foo", "project": "foo", "url": "https://foo.example"}])
def test_websites_lists_the_tunnel_sites(mock_websites, mock_is_linux, client):
    assert client.get("/api/websites").get_json() == {
        "websites": [{"name": "foo", "project": "foo", "url": "https://foo.example"}]
    }


def test_push_token_is_stored_only_when_it_is_hex(client, tmp_path, monkeypatch):
    path = tmp_path / "push_device_token"
    monkeypatch.setattr("src.push.DEVICE_TOKEN_PATH", path)

    assert client.post("/api/push-token", json={"token": "../etc"}).status_code == 400
    assert client.post("/api/push-token", json={}).status_code == 400
    assert not path.exists()

    assert client.post("/api/push-token", json={"token": "ab12"}).status_code == 200
    assert path.read_text() == "ab12"


@patch("src.app.subprocess.run")
def test_inspector_detector_check(mock_run, client):
    """Inspector Detector check runs command and redirects on success or returns error."""
    mock_run.return_value.returncode = 0
    mock_run.return_value.stdout = "Check completed"
    mock_run.return_value.stderr = ""

    response = client.post(
        "/inspector-detector/check", data={"service": "projects_train.service"}, follow_redirects=False
    )
    assert response.status_code == 302
    mock_run.assert_called_once_with(
        [INSPECTOR_DETECTOR_UV_PATH, "run", "-m", "scripts.check_inspections"],
        check=True,
        text=True,
        capture_output=True,
        cwd=INSPECTOR_DETECTOR_CWD,
    )

    mock_run.side_effect = subprocess.CalledProcessError(1, "uv", stderr="Script failed")
    response = client.post("/inspector-detector/check", data={"service": "projects_train.service"})
    assert response.status_code == 500
    assert b"Script failed" in response.data


@patch("src.app.backup_statuses_for_groups")
@patch("src.app.is_linux", return_value=True)
@patch(
    "src.app.get_services",
    return_value=[
        "projects_energy-monitor.service",
        "projects_energy-monitor_mqtt.service",
        "projects_energy-monitor_ping.timer",
    ],
)
def test_backup_status_only_on_primary_service(
    mock_get_services, mock_is_linux, mock_backup_statuses, client
):
    """A project with sub-services (e.g. energy-monitor + its mqtt bridge and a timer) shows one
    backup icon, on the primary unit only — same rule as the CI badge — not one per service."""
    from src.backup_status import BackupStatus

    mock_backup_statuses.return_value = {
        "energy-monitor": BackupStatus(status="green", stale_seconds=60.0, stale=False)
    }

    response = client.get("/api/services/backup-status")
    payload = {s["name"]: s for s in response.get_json()["services"]}

    mock_backup_statuses.assert_called_once_with(["energy-monitor"])
    assert payload["projects_energy-monitor.service"]["backup_status"] == "green"
    assert payload["projects_energy-monitor.service"]["backup_stale"] is False
    assert "projects_energy-monitor_mqtt.service" not in payload
    assert "projects_energy-monitor_ping.timer" not in payload


@patch("src.app.latest_service_samples_payload")
@patch("src.app.is_linux", return_value=True)
@patch("src.app.get_services", return_value=["projects_backup.service"])
@patch("src.app.get_service_status")
def test_sidebar_details_inactive_service_hides_stale_metrics(
    mock_get_status, mock_get_services, mock_is_linux, mock_latest_metrics, client
):
    """A oneshot/backup service that finished running is inactive, but its last sample from
    when it was active is still in the DB. The sidebar must not surface that stale reading."""
    mock_get_status.return_value = ServiceStatus(
        name="projects_backup.service",
        state=ServiceState.INACTIVE,
        uptime=None,
        memory=None,
        cpu=None,
        last_error=None,
        full_status="",
        project_group="backup",
        suffix=None,
        ci_status=None,
    )
    mock_latest_metrics.return_value = {
        "projects_backup.service": {"memory_used_pct": 8.5, "memory_used_mb": 120}
    }

    response = client.get("/api/services/sidebar-details")
    payload = response.get_json()
    assert payload["services"][0]["memory_used_pct"] is None
    assert payload["services"][0]["memory_used_mb"] is None


@patch("src.app.latest_service_sample_payload")
@patch("src.app.get_service_health")
@patch("src.app.is_linux", return_value=True)
@patch("src.app.get_services", return_value=["projects_backup.service"])
def test_service_current_inactive_service_hides_stale_metrics(
    mock_get_services, mock_is_linux, mock_get_health, mock_payload, client
):
    """Same staleness fix as the sidebar, for the per-service detail view's live tiles."""
    mock_get_health.return_value = ServiceStatus(
        name="projects_backup.service",
        state=ServiceState.INACTIVE,
        uptime=None,
        memory=None,
        cpu=None,
        last_error=None,
        full_status="",
        project_group="backup",
        suffix=None,
        ci_status=None,
    )
    mock_payload.return_value = {
        "service": "projects_backup.service",
        "cpu_percent": 4.2,
        "memory_used_pct": 8.5,
        "memory_used_mb": 120,
        "memory_total_mb": 4096,
    }

    response = client.get("/api/services/current", query_string={"service": "projects_backup.service"})
    payload = response.get_json()
    assert payload["cpu_percent"] is None
    assert payload["memory_used_pct"] is None
    assert payload["memory_used_mb"] is None
    assert payload["memory_total_mb"] == 4096


@patch("src.app.is_linux", return_value=True)
@patch("src.app.get_services", return_value=["projects_test1.service"])
def test_alert_settings_get(mock_get_services, mock_is_linux, client):
    """GET /api/alert-settings returns per-service frequencies, defaulting to hourly."""
    import src.scheduler as sched

    sched._alert_settings.clear()
    response = client.get("/api/alert-settings")
    assert response.status_code == 200
    data = response.get_json()
    assert data["projects_test1.service"] == "hourly"


@patch("src.app.is_linux", return_value=True)
@patch("src.app.get_services", return_value=["projects_test1.service"])
def test_alert_settings_post_mute(mock_get_services, mock_is_linux, client, tmp_path, monkeypatch):
    """POST /api/alert-settings saves frequency and GET reflects it."""
    import src.scheduler as sched

    sched._alert_settings.clear()
    monkeypatch.setattr(sched, "_SETTINGS_FILE", tmp_path / "alert_settings.json")

    response = client.post(
        "/api/alert-settings",
        json={"service": "projects_test1.service", "frequency": "muted"},
    )
    assert response.status_code == 200
    assert response.get_json() == {"ok": True}
    assert sched._alert_settings.get("projects_test1.service") == "muted"

    response = client.get("/api/alert-settings")
    assert response.get_json()["projects_test1.service"] == "muted"


@patch("src.app.is_linux", return_value=True)
@patch("src.app.get_services", return_value=["projects_test1.service"])
def test_unknown_service_rejected(mock_get_services, mock_is_linux, client):
    """Routes taking a service name reject anything not in get_services()."""
    assert client.get("/logs/stream?service=*").status_code == 400
    assert client.get("/?service=--help").status_code == 400
    response = client.post("/api/alert-settings", json={"service": "ssh.service", "frequency": "muted"})
    assert response.status_code == 400


def test_alert_settings_post_invalid(client):
    """POST /api/alert-settings rejects missing or invalid inputs."""
    response = client.post("/api/alert-settings", json={"service": "", "frequency": "muted"})
    assert response.status_code == 400

    response = client.post(
        "/api/alert-settings", json={"service": "projects_test1.service", "frequency": "never"}
    )
    assert response.status_code == 400

    response = client.post("/api/alert-settings", data="not json", content_type="text/plain")
    assert response.status_code == 400


@patch("src.app.send_markdown_alert")
def test_send_alert_success(mock_send, client):
    """POST /api/alert pushes the message."""
    response = client.post("/api/alert", json={"message": "*Alert:* `disk full`"})
    assert response.status_code == 200
    assert response.get_json() == {"ok": True}
    mock_send.assert_called_once_with("*Alert:* `disk full`")


@patch("src.app.send_markdown_alert")
def test_send_alert_passes_on_what_to_open(mock_send, client):
    response = client.post("/api/alert", json={"message": "Bike\nMoved", "app": "find-my", "item": "a/b="})
    assert response.status_code == 200
    mock_send.assert_called_once_with("Bike\nMoved", app="find-my", item="a/b=")


@pytest.mark.parametrize(
    "payload",
    [
        {"message": "   "},
        {"message": 123},
        {"message": "Bike", "app": ""},
        {"message": "Bike", "app": "find-my", "item": 5},
    ],
)
def test_send_alert_rejects_invalid_payload(payload, client):
    """POST /api/alert requires a non-empty string message, and names what to open with non-empty strings."""
    response = client.post("/api/alert", json=payload)
    assert response.status_code == 400
    assert response.get_json()["ok"] is False


@patch("src.app.send_markdown_alert", side_effect=PushError("apple down"))
def test_send_alert_push_failure(mock_send, client):
    """POST /api/alert returns 502 when the push fails."""
    response = client.post("/api/alert", json={"message": "something broke"})
    assert response.status_code == 502
    assert response.get_json() == {"ok": False, "error": "failed to send alert"}
    mock_send.assert_called_once()


@patch("src.app.is_linux", return_value=False)
@patch("src.system_metrics.is_linux", return_value=False)
def test_system_info_nests_temperature_stats_host_and_health(mock_metrics_linux, mock_app_linux, client):
    payload = client.get("/api/system-info").get_json()
    assert {"temperature_c", "temperature_avg_24h", "temperature_max_24h", "host", "health"} <= payload.keys()
    assert payload["host"]["model"]
    assert "apt_updates" in payload["health"]


@patch("src.app.check_apt_updates", return_value=7)
@patch("src.app.is_linux", return_value=True)
def test_apt_updates_runs_check_on_demand(mock_linux, mock_check, client):
    """POST /api/apt-updates runs the apt count and returns it."""
    response = client.post("/api/apt-updates")
    assert response.get_json() == {"apt_updates": 7}
    mock_check.assert_called_once()


@patch("src.system_metrics.is_linux", return_value=False)
def test_system_info_history_dev_mode(mock_is_linux, client):
    """GET /api/system-info/history returns avg and max columns per sample."""
    response = client.get("/api/system-info/history?window=1h")
    assert response.status_code == 200
    payload = response.get_json()
    assert payload["window"] == "1h"
    assert {"ts", "temperature_c", "cpu_percent", "temperature_c_max", "cpu_percent_max"} <= payload[
        "samples"
    ][0].keys()


def test_system_info_history_rejects_bad_window(client):
    response = client.get("/api/system-info/history?window=2h")
    assert response.status_code == 400
    assert "window" in response.get_json()["error"]


@patch("src.app.is_linux", return_value=False)
@patch("src.system_metrics.is_linux", return_value=False)
def test_service_history_dev_mode(mock_metrics_linux, mock_app_linux, client):
    """GET /api/services/history returns per-service samples."""
    response = client.get("/api/services/history?service=projects_foo.service&window=6h")
    assert response.status_code == 200
    payload = response.get_json()
    assert (payload["service"], payload["window"]) == ("projects_foo.service", "6h")
    assert {"ts", "memory_used_pct", "cpu_percent"} <= payload["samples"][0].keys()


def test_service_history_requires_service(client):
    response = client.get("/api/services/history")
    assert response.status_code == 400
    assert "service" in response.get_json()["error"]


@patch("src.app.is_linux", return_value=True)
@patch("src.app.get_services", return_value=["projects_foo.service"])
def test_service_history_rejects_unknown_service(mock_services, mock_is_linux, client):
    response = client.get("/api/services/history?service=projects_unknown.service")
    assert response.status_code == 400
    assert "unknown service" in response.get_json()["error"]


def test_system_info_by_project_returns_ranked_projects(client, monkeypatch):
    """GET /api/system-info/by-project/<metric> returns per-project values and a total off-Pi."""
    metric = "cpu"
    monkeypatch.setattr("src.system_metrics.is_linux", lambda: False)
    monkeypatch.setattr("src.system_metrics._project_sizes_cache", None)
    monkeypatch.setattr(
        "src.system_metrics.get_services", lambda: ["projects_alpha.service", "projects_beta_worker.service"]
    )
    response = client.get(f"/api/system-info/by-project/{metric}")
    assert response.status_code == 200
    data = response.get_json()
    assert data["metric"] == metric
    values = [p["value"] for p in data["projects"]]
    assert values == sorted(values, reverse=True)
    assert data["total"] == pytest.approx(sum(values), abs=0.1 * max(1, len(values)))


def test_system_info_by_project_rejects_temperature(client):
    response = client.get("/api/system-info/by-project/temperature")
    assert response.status_code == 400


def test_r2_usage_by_project_rejects_unknown_metric(client):
    assert client.get("/api/r2-usage/by-project/egress").status_code == 400


@patch("src.app.r2_breakdown_payload", return_value=None)
def test_r2_usage_by_project_unavailable(mock_payload, client):
    assert client.get("/api/r2-usage/by-project/storage").status_code == 503
