"""LHTech fork: a hosted instance answers to one public hostname
(SELLBIRD_PUBLIC_HOST) over HTTPS, behind the reverse proxy. Without the
variable, everything stays loopback-only (tests/test_dashboard_auth.py)."""

import pytest
from fastapi.testclient import TestClient

import sellbird.dashboard as dash
from sellbird import dashboard_auth as auth

PUBLIC = "acme.sales.lukehoefs.tech"


@pytest.fixture
def env(tmp_path, monkeypatch):
    (tmp_path / "data").mkdir()
    monkeypatch.setattr(dash, "ENV_FILE", tmp_path / ".env")
    monkeypatch.setattr(dash, "DB_PATH", tmp_path / "data" / "sellbird.db")
    monkeypatch.setattr(dash, "PID_FILE", tmp_path / "data" / "sellbird.pid")
    monkeypatch.setattr(dash, "LOG_FILE", tmp_path / "data" / "sellbird.log")
    dash.token_store.configure(tmp_path / "data" / "dashboard-token")
    return {"dir": tmp_path, "token": dash.token_store.get()}


@pytest.fixture
def hosted(env, monkeypatch):
    monkeypatch.setenv("SELLBIRD_PUBLIC_HOST", PUBLIC)
    return env


def _get(env, host, origin=None, token=True):
    headers = {"Host": host}
    if token:
        headers["Authorization"] = f"Bearer {env['token']}"
    if origin:
        headers.update({"Origin": origin, "Sec-Fetch-Site": "same-origin", "Sec-Fetch-Mode": "cors"})
    with TestClient(dash.app, base_url=f"https://{PUBLIC}") as c:
        return c.get("/api/companies", headers=headers)


def test_public_host_is_refused_without_the_variable(env, monkeypatch):
    monkeypatch.delenv("SELLBIRD_PUBLIC_HOST", raising=False)
    assert _get(env, PUBLIC).status_code == 400


def test_public_host_is_accepted_when_configured(hosted):
    assert _get(hosted, PUBLIC).status_code == 200
    assert _get(hosted, PUBLIC.upper()).status_code == 200


@pytest.mark.parametrize("host", ["evil.example", f"x.{PUBLIC}", f"{PUBLIC}.evil.example",
                                  "other.sales.lukehoefs.tech"])
def test_other_hosts_stay_refused(hosted, host):
    assert _get(hosted, host).status_code == 400


def test_loopback_still_works_when_hosted(hosted):
    assert _get(hosted, "127.0.0.1:5555").status_code == 200


def test_the_token_is_still_required(hosted):
    assert _get(hosted, PUBLIC, token=False).status_code == 401


def test_https_same_origin_is_accepted(hosted):
    assert _get(hosted, PUBLIC, origin=f"https://{PUBLIC}").status_code == 200


@pytest.mark.parametrize("origin", [f"http://{PUBLIC}", "https://evil.example",
                                    "https://other.sales.lukehoefs.tech"])
def test_other_origins_are_refused(hosted, origin):
    assert _get(hosted, PUBLIC, origin=origin).status_code == 403


@pytest.mark.parametrize("value", ["", "localhost", "127.0.0.1", "bad host", "a:b:c"])
def test_unusable_values_mean_not_hosted(monkeypatch, value):
    monkeypatch.setenv("SELLBIRD_PUBLIC_HOST", value)
    assert auth.public_host() == ""


def test_any_address_bind_needs_the_variable(env, monkeypatch):
    import uvicorn
    monkeypatch.delenv("SELLBIRD_PUBLIC_HOST", raising=False)
    monkeypatch.setattr(uvicorn, "run", lambda *a, **k: pytest.fail("must not start"))
    with pytest.raises(dash.DashboardSetupError):
        dash.start_dashboard(host="0.0.0.0", port=5555)


def test_hosted_bind_prints_the_public_link(hosted, monkeypatch, capsys):
    import uvicorn
    calls = []
    monkeypatch.setattr(uvicorn, "run", lambda app, **k: calls.append(k))
    dash.start_dashboard(host="0.0.0.0", port=5555)
    assert f"https://{PUBLIC}/#token={hosted['token']}" in capsys.readouterr().out
    assert calls[0]["host"] == "0.0.0.0"
