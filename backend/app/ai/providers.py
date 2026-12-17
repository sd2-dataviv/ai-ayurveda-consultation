"""OpenAI-compatible chat client with tool calling. Works with Groq, OpenAI, the INSTAVIV LLM API, Ollama (/v1) and
vLLM."""
import asyncio
import logging

import httpx

from app.config import get_settings

log = logging.getLogger(__name__)


class LLMError(Exception):
    pass


class LLMRefused(LLMError):
    """The provider won't serve this key or model: retrying can't help."""


def system_as_user(messages: list[dict]) -> list[dict]:
    """The INSTAVIV LLM API silently drops system messages and uses its own, so the app's instructions (never diagnose,
    answer as JSON, ...) would not reach the model. Send them as the opening user message instead."""
    system = "\n\n".join(m["content"] for m in messages if m["role"] == "system")
    if not system:
        return messages
    return [{"role": "user", "content": "INSTRUCTIONS from the clinic app. Follow them for the whole conversation:\n" + system},
            {"role": "assistant", "content": "Understood. I will follow these instructions exactly."},
            *(m for m in messages if m["role"] != "system")]


class ChatProvider:
    def __init__(self, name: str, base_url: str, api_key: str, model: str, timeout: float):
        self.name = name
        self.base_url = base_url.rstrip("/")
        self.api_key = api_key
        self.model = model
        self.timeout = timeout

    async def chat(self, messages: list[dict], tools: list[dict] | None = None, temperature: float = 0.3) -> dict:
        s = get_settings()
        body: dict = {"model": self.model, "messages": messages, "temperature": temperature}
        if self.name == "instaviv":
            # Its guide documents max_tokens (default 512, at most 2048). Hidden reasoning counts towards it, so the
            # default could cut off the answer.
            body["max_tokens"] = min(s.llm_max_completion_tokens, 2048)
            body["messages"] = system_as_user(messages)
        else:
            body["max_completion_tokens"] = s.llm_max_completion_tokens
            if s.llm_reasoning_effort and "gpt-oss" in self.model:  # INSTAVIV answers 422 to this setting
                body["reasoning_effort"] = s.llm_reasoning_effort
        if tools:
            body["tools"] = tools
            body["tool_choice"] = "auto"
        headers = {"Authorization": f"Bearer {self.api_key}", "Content-Type": "application/json"}
        last: Exception | None = None
        for attempt in range(3):  # bounded retries (NFR-07)
            try:
                async with httpx.AsyncClient(timeout=self.timeout) as c:
                    r = await c.post(f"{self.base_url}/chat/completions", json=body, headers=headers)
                if r.status_code == 429:
                    # Rate limited (e.g. Groq tokens-per-minute). Wait as told if it's short; otherwise give up
                    # quickly and let the scripted agent answer this turn.
                    try:
                        wait = float(r.headers.get("retry-after", "2"))
                    except ValueError:
                        wait = 2.0
                    log.warning("LLM rate limited: retry after %.1fs", wait)
                    if wait > 8 or attempt == 2:
                        raise LLMError(f"{self.name} rate limited")
                    await asyncio.sleep(wait)
                    continue
                if r.status_code >= 500:
                    log.warning("LLM provider failing: HTTP %s", r.status_code)
                    raise LLMError(f"{self.name} HTTP {r.status_code}")
                if r.status_code >= 400:
                    try:
                        data = r.json()
                    except ValueError:
                        data = {}
                    err = data.get("error") if isinstance(data, dict) else None
                    if not isinstance(err, dict):  # INSTAVIV: {"title": "Unauthorized", "detail": "..."}
                        err = {"code": data.get("title"), "message": data.get("detail")} if isinstance(data, dict) else {}
                    # Log the provider's error code only; messages can echo conversation content.
                    log.warning("LLM rejected request: HTTP %s %s", r.status_code, err.get("code") or err.get("type"))
                    message = f"{self.name} HTTP {r.status_code}: {err.get('code')}: {str(err.get('message'))[:300]}"
                    if r.status_code in (401, 402, 403, 404):  # key, credits, model name: the same on every retry
                        raise LLMRefused(message)
                    raise LLMError(message)
                msg = r.json()["choices"][0]["message"]
                return {k: v for k, v in msg.items() if k in ("role", "content", "tool_calls")}
            except LLMRefused:
                raise
            except (httpx.HTTPError, LLMError, KeyError) as e:
                last = e
                log.warning("LLM call failed (attempt %d): %s %s", attempt + 1, type(e).__name__,
                            "" if isinstance(e, LLMError) else str(e)[:120])
                if isinstance(e, httpx.TimeoutException):
                    # A model that didn't answer within the timeout won't answer faster on a retry; the patient has
                    # already waited, so give up now and let code's wording answer this turn.
                    break
                await asyncio.sleep(0.5 * (attempt + 1))
        raise LLMError(str(last))


def get_provider() -> ChatProvider | None:
    s = get_settings()
    name, base, key, model = s.resolved_llm
    if name == "scripted":
        return None
    return ChatProvider(name, base, key, model, s.llm_timeout_s)
