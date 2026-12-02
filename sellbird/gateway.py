"""The ``gateway`` brain provider: model calls over an OpenAI-compatible API.

For a server that runs one Sellbird per client (LHTech Sales): each instance
gets its own key on the LHTech AI gateway (ai.lthops.tech), so usage is
metered per client there and no personal Claude or ChatGPT login is needed.

It plugs into ``Brain`` through the existing ``transport`` seam, so the
Claude and Codex paths are untouched.

Environment (read once, when the Brain is built):
    SELLBIRD_GATEWAY_URL    base URL ending in /v1, e.g. https://ai.lthops.tech/v1
    SELLBIRD_GATEWAY_KEY    this instance's key
    SELLBIRD_GATEWAY_MODEL  model id when ``brain.model`` is empty
"""

from __future__ import annotations

import logging
import os
import time

import httpx

logger = logging.getLogger("sellbird.gateway")

DEFAULT_MODEL = "claude-sonnet-5-5"
# Shown in the dashboard and `sellbird status` while calls are skipped.
NOT_CONFIGURED = ("AI gateway not configured: set SELLBIRD_GATEWAY_URL and "
                  "SELLBIRD_GATEWAY_KEY for this instance.")
KEY_REFUSED = ("AI gateway refused this instance's key (HTTP {status}). "
               "Check SELLBIRD_GATEWAY_KEY, then restart Sellbird.")
SYSTEM_JSON = "Reply with a single JSON value only: no prose, no code fences."


class GatewayError(RuntimeError):
    """A failed call. Brain logs it and treats the call as empty."""


class GatewayTransport:
    """``async transport(prompt, *, agent, task, timeout, expect_json) -> str``.

    ``paused_reason`` is non-empty while calls must not be sent: no
    configuration, or a key the gateway refused (an operator has to act, so
    retrying every heartbeat would only spam the gateway).
    """

    def __init__(self, url: str, key: str, model: str, state=None,
                 client: httpx.AsyncClient | None = None):
        self.url = (url or "").strip().rstrip("/")
        self.key = (key or "").strip()
        self.model = (model or "").strip() or DEFAULT_MODEL
        self.state = state
        self._client = client
        self.paused_reason = "" if (self.url and self.key) else NOT_CONFIGURED

    @classmethod
    def from_env(cls, model: str = "", state=None) -> "GatewayTransport":
        return cls(
            url=os.getenv("SELLBIRD_GATEWAY_URL", ""),
            key=os.getenv("SELLBIRD_GATEWAY_KEY", ""),
            model=model or os.getenv("SELLBIRD_GATEWAY_MODEL", ""),
            state=state,
        )

    async def __call__(self, prompt: str, *, agent: str = "", task: str = "",
                       timeout: float = 300.0, expect_json: bool = False) -> str:
        if self.paused_reason:
            return ""
        messages = [{"role": "user", "content": prompt}]
        if expect_json:
            messages.insert(0, {"role": "system", "content": SYSTEM_JSON})
        body = {"model": self.model, "messages": messages}
        started = time.monotonic()
        client = self._client or httpx.AsyncClient(timeout=timeout)
        try:
            response = await client.post(
                f"{self.url}/chat/completions", json=body,
                headers={"Authorization": f"Bearer {self.key}"}, timeout=timeout)
        except httpx.HTTPError as e:
            raise GatewayError(f"gateway unreachable: {type(e).__name__}") from e
        finally:
            if self._client is None:
                await client.aclose()

        if response.status_code in (401, 403):
            self.paused_reason = KEY_REFUSED.format(status=response.status_code)
            logger.error(self.paused_reason)
            return ""
        if response.status_code >= 400:
            raise GatewayError(f"gateway HTTP {response.status_code}: {response.text[:200]}")
        try:
            data = response.json()
            text = data["choices"][0]["message"]["content"] or ""
        except (ValueError, KeyError, IndexError, TypeError) as e:
            raise GatewayError(f"unexpected gateway reply: {type(e).__name__}") from e

        await self._record(data, agent=agent, task=task,
                           duration_ms=int((time.monotonic() - started) * 1000))
        return str(text).strip()

    async def _record(self, data: dict, *, agent: str, task: str, duration_ms: int):
        """One usage_events row per call. Never breaks the response path."""
        if self.state is None:
            return
        usage = data.get("usage") or {}
        try:
            await self.state.record_usage_event(
                agent=agent, task=task, model=str(data.get("model") or self.model),
                input_tokens=int(usage.get("prompt_tokens") or 0),
                output_tokens=int(usage.get("completion_tokens") or 0),
                duration_ms=duration_ms, source="gateway", provider="gateway",
            )
        except Exception as e:
            logger.warning(f"Failed to record gateway usage: {e}")
