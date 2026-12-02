"""LHTech fork: the ``gateway`` brain provider (sellbird/gateway.py)."""

import json

import httpx
import pytest

from sellbird.brain import Brain
from sellbird.config import BrainConfig
from sellbird.gateway import NOT_CONFIGURED, GatewayError, GatewayTransport


def _client(handler):
    return httpx.AsyncClient(transport=httpx.MockTransport(handler))


def _ok(content="hello", usage=None):
    def handler(request):
        handler.requests.append(request)
        return httpx.Response(200, json={
            "model": "test-model",
            "choices": [{"message": {"content": content}}],
            "usage": usage or {"prompt_tokens": 12, "completion_tokens": 3},
        })
    handler.requests = []
    return handler


class FakeState:
    def __init__(self):
        self.events = []

    async def record_usage_event(self, **kw):
        self.events.append(kw)
        return True


def test_gateway_is_a_valid_provider():
    assert BrainConfig(provider="gateway").provider == "gateway"


def test_missing_env_pauses_instead_of_calling(monkeypatch):
    monkeypatch.delenv("SELLBIRD_GATEWAY_URL", raising=False)
    monkeypatch.delenv("SELLBIRD_GATEWAY_KEY", raising=False)
    brain = Brain(state=None, brain_config=BrainConfig(provider="gateway"))
    assert brain.paused_reason == NOT_CONFIGURED


@pytest.mark.asyncio
async def test_preflight_reports_the_pause(monkeypatch):
    monkeypatch.delenv("SELLBIRD_GATEWAY_KEY", raising=False)
    brain = Brain(state=None, brain_config=BrainConfig(provider="gateway"))
    assert await brain.preflight() == NOT_CONFIGURED


def test_env_configures_the_brain(monkeypatch):
    monkeypatch.setenv("SELLBIRD_GATEWAY_URL", "https://gw.test/v1/")
    monkeypatch.setenv("SELLBIRD_GATEWAY_KEY", "k")
    monkeypatch.setenv("SELLBIRD_GATEWAY_MODEL", "env-model")
    brain = Brain(state=None, brain_config=BrainConfig(provider="gateway"))
    t = brain.transport
    assert isinstance(t, GatewayTransport)
    assert (t.url, t.model, brain.paused_reason) == ("https://gw.test/v1", "env-model", "")
    assert brain.provider_label == "AI gateway"


def test_brain_model_wins_over_env(monkeypatch):
    monkeypatch.setenv("SELLBIRD_GATEWAY_MODEL", "env-model")
    brain = Brain(state=None, brain_config=BrainConfig(provider="gateway", model="cfg-model"))
    assert brain.transport.model == "cfg-model"


@pytest.mark.asyncio
async def test_call_sends_chat_completion_and_records_usage():
    handler, state = _ok("hi there"), FakeState()
    t = GatewayTransport("https://gw.test/v1", "secret", "m1", state=state,
                         client=_client(handler))
    assert await t("write it", agent="writer", task="email") == "hi there"
    req = handler.requests[0]
    assert str(req.url) == "https://gw.test/v1/chat/completions"
    assert req.headers["authorization"] == "Bearer secret"
    body = json.loads(req.content)
    assert body["model"] == "m1" and body["messages"] == [{"role": "user", "content": "write it"}]
    ev = state.events[0]
    assert (ev["provider"], ev["agent"], ev["task"], ev["input_tokens"], ev["output_tokens"]) == \
        ("gateway", "writer", "email", 12, 3)


@pytest.mark.asyncio
async def test_expect_json_adds_a_system_instruction():
    handler = _ok('{"a": 1}')
    t = GatewayTransport("https://gw.test/v1", "k", "m", client=_client(handler))
    await t("x", expect_json=True)
    assert json.loads(handler.requests[0].content)["messages"][0]["role"] == "system"


@pytest.mark.asyncio
async def test_think_json_works_end_to_end():
    t = GatewayTransport("https://gw.test/v1", "k", "m", client=_client(_ok('{"subject": "s"}')))
    brain = Brain(state=None, brain_config=BrainConfig(provider="gateway"), transport=t)
    assert await brain.think_json("write", agent="writer") == {"subject": "s"}


@pytest.mark.asyncio
async def test_refused_key_pauses_until_restart():
    calls = []

    def handler(request):
        calls.append(request)
        return httpx.Response(401, json={"error": "bad key"})
    t = GatewayTransport("https://gw.test/v1", "bad", "m", client=_client(handler))
    assert await t("x") == ""
    assert "refused" in t.paused_reason
    assert await t("y") == "" and len(calls) == 1


@pytest.mark.asyncio
async def test_server_error_raises_so_brain_treats_it_as_transient():
    t = GatewayTransport("https://gw.test/v1", "k", "m",
                         client=_client(lambda r: httpx.Response(502, text="bad gateway")))
    with pytest.raises(GatewayError):
        await t("x")
    assert t.paused_reason == ""
    brain = Brain(state=None, brain_config=BrainConfig(provider="gateway"), transport=t)
    assert await brain.think("x") == ""


@pytest.mark.asyncio
async def test_usage_today_counts_gateway_events(tmp_path):
    from sellbird.state import StateManager
    state = StateManager(str(tmp_path / "s.db"))
    await state.init_db()
    await state.record_usage_event(agent="writer", provider="gateway", model="m")
    await state.record_usage_event(agent="writer", provider="gateway", model="m")
    assert await state.get_usage_today(provider="gateway") == 2
    assert await state.get_usage_today(provider="claude") == 0


def test_env_pins_the_provider_over_config(monkeypatch):
    monkeypatch.setenv("SELLBIRD_BRAIN_PROVIDER", "gateway")
    assert BrainConfig().provider == "gateway"
    assert BrainConfig(provider="claude").provider == "gateway"


def test_without_the_env_config_decides(monkeypatch):
    monkeypatch.delenv("SELLBIRD_BRAIN_PROVIDER", raising=False)
    assert BrainConfig().provider == "claude"
    assert BrainConfig(provider="codex").provider == "codex"


def test_load_brain_config_honours_the_env(monkeypatch, tmp_path):
    from sellbird.config import load_brain_config
    cfg = tmp_path / "sellbird.yaml"
    cfg.write_text("brain:\n  provider: claude\n", encoding="utf-8")
    monkeypatch.setenv("SELLBIRD_BRAIN_PROVIDER", "gateway")
    assert load_brain_config(str(cfg)).provider == "gateway"
