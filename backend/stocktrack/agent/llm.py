"""One small client for OpenAI-compatible chat endpoints, with a chain of providers.

Free tiers fail in different ways (Groq: tokens-per-minute limits; Gemini: busy
models and slow responses), so a call walks a chain and moves on at the first
rate limit, overload or timeout instead of failing the conversation.

  text  : OpenRouter (Claude Haiku 5.5) → Groq Qwen 3.8 → Gemini 2.5 Flash → Groq GPT-OSS 120B
  images: OpenRouter (Claude Haiku 5.5) → Gemini 2.5 Flash → Groq Qwen 3.8

Only providers with a key are used. AGENT_MODEL / GEMINI_MODEL override models.
With no key at all, callers fall back to the rule parser.
"""
import os
import time

import httpx

TIMEOUT = 25
RETRYABLE = {408, 429, 500, 502, 503, 504}


class LLMUnavailable(RuntimeError):
    pass


def _links() -> dict[str, dict]:
    links = {}
    if key := os.getenv("OPENROUTER_API_KEY"):
        links["claude"] = {"name": "openrouter", "url": "https://openrouter.ai/api/v1", "key": key,
                           "model": os.getenv("AGENT_MODEL", "anthropic/claude-haiku-5.5"), "vision": True}
    if key := os.getenv("GROQ_API_KEY"):
        links["qwen"] = {"name": "groq", "url": "https://api.groq.com/openai/v1", "key": key,
                         "model": os.getenv("GROQ_MODEL", "qwen/qwen3.8-27b"), "vision": True}
        links["gptoss"] = {"name": "groq", "url": "https://api.groq.com/openai/v1", "key": key,
                           "model": "openai/gpt-oss-120b", "vision": False}
    if key := os.getenv("GEMINI_API_KEY"):
        links["gemini"] = {"name": "gemini", "url": "https://generativelanguage.googleapis.com/v1beta/openai",
                           "key": key, "model": os.getenv("GEMINI_MODEL", "gemini-2.5-flash"), "vision": True}
    return links


def chain(images: bool = False) -> list[dict]:
    order = ["claude", "gemini", "qwen"] if images else ["claude", "qwen", "gemini", "gptoss"]
    links = _links()
    return [links[k] for k in order if k in links and (links[k]["vision"] or not images)]


def provider() -> dict | None:
    """The first link of the text chain (for status display)."""
    c = chain()
    return c[0] if c else None


def available() -> bool:
    return bool(chain())


def chat(messages: list[dict], tools: list[dict] | None = None, max_tokens: int = 900,
         json_mode: bool = False) -> dict:
    """Returns the assistant message dict (content and/or tool_calls) from the first link that answers."""
    images = any(isinstance(m.get("content"), list) for m in messages)
    links = chain(images)
    if not links:
        raise LLMUnavailable("no model key configured")
    body: dict = {"messages": messages, "max_tokens": max_tokens, "temperature": 0.2}
    if tools:
        body["tools"] = tools
    if json_mode:
        body["response_format"] = {"type": "json_object"}
    failures = []
    for link in links:
        try:
            r = httpx.post(f"{link['url']}/chat/completions", json={**body, "model": link["model"]},
                           timeout=TIMEOUT,
                           headers={"Authorization": f"Bearer {link['key']}", "X-Title": "StockTrack"})
        except httpx.HTTPError as e:  # timeouts and network errors: try the next link
            failures.append(f"{link['model']}: {type(e).__name__}")
            continue
        if r.status_code in RETRYABLE:
            failures.append(f"{link['model']}: HTTP {r.status_code}")
            continue
        if r.status_code >= 400:
            failures.append(f"{link['model']}: HTTP {r.status_code} {r.text[:160]}")
            continue
        data = r.json()
        if isinstance(data, list):  # some gateways wrap the response
            data = data[0]
        choice = (data.get("choices") or [{}])[0]
        message = choice.get("message")
        if message is None:
            failures.append(f"{link['model']}: empty response")
            continue
        message["_model"] = link["model"]
        return message
    raise LLMUnavailable("all models failed: " + "; ".join(failures))


def transcribe(audio: bytes, filename: str) -> str:
    """Voice note to text with Whisper on Groq."""
    key = os.getenv("GROQ_API_KEY")
    if not key:
        raise LLMUnavailable("voice notes need GROQ_API_KEY")
    last: Exception | None = None
    for attempt in range(2):
        try:
            r = httpx.post("https://api.groq.com/openai/v1/audio/transcriptions", timeout=TIMEOUT,
                           headers={"Authorization": f"Bearer {key}"},
                           data={"model": "whisper-large-v3", "language": "en"},
                           files={"file": (filename, audio)})
            if r.status_code == 429 and attempt == 0:
                time.sleep(min(float(r.headers.get("retry-after", 3)), 8))
                continue
            r.raise_for_status()
            return r.json()["text"].strip()
        except httpx.HTTPError as e:
            last = e
    raise LLMUnavailable(f"transcription failed: {last}")
