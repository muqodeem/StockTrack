"""One small client for any OpenAI-compatible chat endpoint.

Provider order: OpenRouter (Claude Haiku 5.5) if OPENROUTER_API_KEY is set,
else Groq (Qwen 3.8 27B, which handles tools and images). AGENT_MODEL overrides
the model. With no key at all, callers fall back to the rule parser.
"""
import os
import time

import httpx

TIMEOUT = 60


class LLMUnavailable(RuntimeError):
    pass


def provider() -> dict | None:
    if key := os.getenv("OPENROUTER_API_KEY"):
        return {"name": "openrouter", "url": "https://openrouter.ai/api/v1", "key": key,
                "model": os.getenv("AGENT_MODEL", "anthropic/claude-haiku-5.5")}
    if key := os.getenv("GROQ_API_KEY"):
        return {"name": "groq", "url": "https://api.groq.com/openai/v1", "key": key,
                "model": os.getenv("AGENT_MODEL", "qwen/qwen3.8-27b"),
                # Free-tier limits are per model, so a second model doubles the headroom.
                "fallback": os.getenv("AGENT_FALLBACK_MODEL", "openai/gpt-oss-120b")}
    return None


def available() -> bool:
    return provider() is not None


def chat(messages: list[dict], tools: list[dict] | None = None, max_tokens: int = 900,
         json_mode: bool = False) -> dict:
    """Returns the assistant message dict (content and/or tool_calls)."""
    p = provider()
    if p is None:
        raise LLMUnavailable("no model key configured")
    body: dict = {"model": p["model"], "messages": messages, "max_tokens": max_tokens, "temperature": 0.2}
    if tools:
        body["tools"] = tools
    if json_mode:
        body["response_format"] = {"type": "json_object"}
    has_image = any(isinstance(m.get("content"), list) for m in messages)
    models = [p["model"]] + ([p["fallback"]] if p.get("fallback") and not has_image else [])
    last: Exception | None = None
    for attempt in range(3):
        body["model"] = models[min(attempt, len(models) - 1)]
        try:
            r = httpx.post(f"{p['url']}/chat/completions", json=body, timeout=TIMEOUT,
                           headers={"Authorization": f"Bearer {p['key']}", "X-Title": "StockTrack"})
            if r.status_code == 429:
                last = httpx.HTTPStatusError("rate limited", request=r.request, response=r)
                if len(models) == 1 or attempt >= 1:
                    time.sleep(min(float(r.headers.get("retry-after", 4)), 12))
                continue
            r.raise_for_status()
            return r.json()["choices"][0]["message"]
        except httpx.HTTPError as e:
            last = e
            break
    raise LLMUnavailable(f"model call failed: {last}") from last


def transcribe(audio: bytes, filename: str) -> str:
    """Voice note to text with Whisper on Groq."""
    key = os.getenv("GROQ_API_KEY")
    if not key:
        raise LLMUnavailable("voice notes need GROQ_API_KEY")
    try:
        r = httpx.post("https://api.groq.com/openai/v1/audio/transcriptions", timeout=TIMEOUT,
                       headers={"Authorization": f"Bearer {key}"},
                       data={"model": "whisper-large-v3", "language": "en"},
                       files={"file": (filename, audio)})
        r.raise_for_status()
    except httpx.HTTPError as e:
        raise LLMUnavailable(f"transcription failed: {e}") from e
    return r.json()["text"].strip()
