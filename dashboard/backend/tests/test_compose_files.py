"""compose.coolify.yml (what Coolify deploys) must keep the same health checks and
`init` as dashboard/docker-compose.yml. A fix made in only one file once never
reached the live containers."""

from pathlib import Path

import yaml

ROOT = Path(__file__).resolve().parents[3]


def _services(name: str) -> dict:
    return yaml.safe_load((ROOT / name).read_text())["services"]


def test_coolify_compose_matches_on_health_checks_and_init():
    local = _services("dashboard/docker-compose.yml")
    coolify = _services("compose.coolify.yml")
    assert set(local) == set(coolify)
    for name in local:
        assert local[name].get("healthcheck") == coolify[name].get("healthcheck"), name
        assert local[name].get("init") == coolify[name].get("init"), name


def test_python_services_check_health_without_starting_python():
    for name in ("backend", "bot-api"):
        svc = _services("compose.coolify.yml")[name]
        assert svc.get("init") is True, name
        test = svc.get("healthcheck", {}).get("test")
        assert test is None or test[1] == "bash", name
