"""Groq primary LLM with HuggingFace fallback (Phase B0/B4 interim stack).

Key management: every configured key (GROQ_API_KEY..4) gets its own client.
Calls rotate round-robin across healthy keys; a key that 401s is retired for
the process lifetime, and any key that errors is skipped for the rest of the
call, so rate limits and revoked keys degrade instead of failing. Only after
every key is exhausted (or none is configured) does the request fall to HF.
"""
import asyncio
import itertools
import logging
import threading
import time
from typing import Optional

import httpx
from groq import AsyncGroq
from app.config import get_settings

settings = get_settings()
logger = logging.getLogger(__name__)

# HuggingFace retired api-inference.huggingface.co; the current serverless
# inference surface is the OpenAI-compatible router. The old endpoint no longer
# resolves from Render (DNS failure) and turned the last-resort fallback into a
# 30s dead end.
HF_API_URL = "https://router.huggingface.co/v1/chat/completions"

_clients: dict[str, AsyncGroq] = {}
_key_cycle: Optional[itertools.cycle] = None
_cycle_lock = threading.Lock()
_bad_keys: set[str] = set()

# JSON-transport circuit breaker: some model deployments reject
# response_format=json_object (400 json_validate_failed) AND return empty
# completions on the plain retry for the same prompt. Rotating keys and
# re-sending response_format cannot fix a model-level incapability — it only
# burns latency (3 attempts x keys + backoff sleeps) before the inevitable
# fallback. Once a model trips it, skip response_format for that model for a
# cooldown. Prompts already demand "JSON only" in prose and extract_json()
# recovers prose-wrapped JSON, so plain mode stays parseable.
_no_json_transport: dict[str, float] = {}
_JSON_TRANSPORT_COOLDOWN_S = 600.0

# Models confirmed to support Groq's strict json_schema structured outputs
# (constrained decoding — 100% schema adherence). Confirm against
# https://console.groq.com/docs/structured-outputs before adding a model;
# an unlisted model silently falls back to json_object below, never errors.
_STRICT_SCHEMA_MODELS = {"openai/gpt-oss-20b", "openai/gpt-oss-120b"}


def _to_strict_schema(pydantic_model) -> dict:
    """Convert a Pydantic v2 model's JSON schema into Groq strict-mode shape.

    Groq's `strict: true` mode requires every object to set
    `additionalProperties: false` and list every property as `required`
    (Optional fields stay present-but-nullable, not absent). Pydantic v2's
    raw `model_json_schema()` output does not guarantee either, so walk the
    generated schema (including nested `$defs`) and force both. One helper,
    reused by every structured call site (judge / narration / rewriter).
    """
    raw = pydantic_model.model_json_schema()

    def _fix(node) -> None:
        if isinstance(node, dict):
            props = node.get("properties")
            if isinstance(props, dict):
                node["additionalProperties"] = False
                node["required"] = sorted(props.keys())
            for value in node.values():
                _fix(value)
        elif isinstance(node, list):
            for item in node:
                _fix(item)

    _fix(raw)
    return raw


def _reset_key_state() -> None:
    """Test seam: drop cached clients/rotation so settings overrides apply."""
    global _key_cycle
    _clients.clear()
    _bad_keys.clear()
    _no_json_transport.clear()
    _key_cycle = None


def _json_transport_disabled(model: str) -> bool:
    return _no_json_transport.get(model, 0.0) > time.monotonic()


def _disable_json_transport(model: str) -> None:
    _no_json_transport[model] = time.monotonic() + _JSON_TRANSPORT_COOLDOWN_S
    logger.warning(
        "JSON response_format disabled for model=%s for %ds "
        "(json_validate_failed); using prose-JSON mode.",
        model,
        int(_JSON_TRANSPORT_COOLDOWN_S),
    )


def _healthy_keys() -> list[str]:
    keys = [key for key in settings.groq_api_keys if key not in _bad_keys]
    return keys or [key for key in settings.groq_api_keys]


# Key rotation already handles failures. SDK retries can otherwise wait a
# full Retry-After interval on each key before the next one gets a turn.
def _next_client() -> tuple[AsyncGroq, str]:
    """Round-robin client across healthy keys. Returns (client, key)."""
    global _key_cycle
    keys = _healthy_keys()
    with _cycle_lock:
        if _key_cycle is None:
            _key_cycle = itertools.cycle(range(10**9))
        position = next(_key_cycle)
    key = keys[position % len(keys)]
    if key not in _clients:
        _clients[key] = AsyncGroq(api_key=key, max_retries=0, timeout=20.0)
    return _clients[key], key


async def hf_fallback(prompt: str, system_prompt: str) -> dict:
    logger.warning("Groq failed - switching to HuggingFace fallback")
    if not settings.HF_API_KEY:
        raise RuntimeError("All LLM services failed: no HuggingFace key configured")
    try:
        async with httpx.AsyncClient(timeout=15) as http:
            response = await http.post(
                HF_API_URL,
                headers={"Authorization": f"Bearer {settings.HF_API_KEY}"},
                json={
                    "model": settings.HF_MODEL,
                    "messages": [
                        {"role": "system", "content": system_prompt},
                        {"role": "user", "content": prompt},
                    ],
                    "max_tokens": 512,
                    "temperature": 0.3,
                },
            )
            response.raise_for_status()
            data = response.json()
            content = data["choices"][0]["message"]["content"] or ""
            content = content.strip()
            if not content:
                raise RuntimeError("HuggingFace returned an empty completion")
            return {"content": content, "usage": None, "source": "huggingface"}
    except Exception as e:
        logger.error(f"HuggingFace fallback also failed: {e}")
        raise RuntimeError("All LLM services failed") from e


def _classify_key_error(exc: Exception) -> str:
    """Best-effort status bucket for rotation decisions (SDK-agnostic)."""
    status = getattr(exc, "status_code", None)
    if status is None and getattr(exc, "response", None) is not None:
        status = getattr(exc.response, "status_code", None)
    if status == 401:
        return "unauthorized"
    if status == 429:
        return "rate_limited"
    if status == 404 or "model" in str(exc).lower() and "not exist" in str(exc).lower():
        return "model_not_found"
    return "error"


def _error_detail(exc: Exception) -> str:
    """Keep provider validation details visible without exposing API keys."""
    status = getattr(exc, "status_code", None)
    detail = str(exc)
    response = getattr(exc, "response", None)
    if response is not None:
        try:
            detail = response.text or detail
        except Exception:
            pass
    return f"status={status or 'unknown'} detail={detail[:400]}"


# Groq's current production lineup is reasoning-heavy (openai/gpt-oss-*,
# qwen3, deepseek-r1). Reasoning tokens count against max_tokens, so a small
# structured call can return HTTP 200 with `content=None` after spending the
# whole budget thinking. Keep small calls above that cliff, ask gpt-oss for
# low effort on them, and rescue an empty completion once with more headroom
# before rotating keys. This is model-capability logic, not a prompt fix.
_REASONING_MODEL_MARKERS = ("gpt-oss", "qwen3", "deepseek-r1")
_REASONING_MIN_TOKENS = 1024
_REASONING_RESCUE_TOKENS = 2048


def _is_reasoning_model(model: str) -> bool:
    name = (model or "").lower()
    return any(marker in name for marker in _REASONING_MODEL_MARKERS)


def _reasoning_effort(model: str, max_tokens: int) -> Optional[str]:
    """Groq accepts reasoning_effort for gpt-oss models. Low effort is enough
    for routing/rewrite/compression JSON; larger prose calls keep the default
    medium effort."""
    if "gpt-oss" not in (model or "").lower():
        return None
    return "low" if max_tokens <= _REASONING_MIN_TOKENS else "medium"


def _effective_max_tokens(model: str, max_tokens: int) -> int:
    if _is_reasoning_model(model):
        return max(max_tokens, _REASONING_MIN_TOKENS)
    return max_tokens


async def _rescue_empty_reasoning_completion(
    client: AsyncGroq,
    *,
    model: str,
    messages: list[dict],
    temperature: float,
    max_tokens: int,
    extra: dict,
    response,
) -> tuple[Optional[str], object]:
    """One larger-budget retry when a reasoning model returns no visible text.

    Returns (content, response). On failure content is None and the original
    response is returned so the caller's normal key-rotation path continues.
    """
    if not _is_reasoning_model(model):
        return None, response
    finish_reason = None
    try:
        finish_reason = response.choices[0].finish_reason
    except (AttributeError, IndexError):
        pass
    rescue_tokens = max(max_tokens * 2, _REASONING_RESCUE_TOKENS)
    logger.warning(
        "Groq returned empty content (model=%s, finish_reason=%s, "
        "max_tokens=%d); retrying with max_tokens=%d and low reasoning effort.",
        model,
        finish_reason,
        max_tokens,
        rescue_tokens,
    )
    kwargs = dict(
        model=model,
        messages=messages,
        temperature=temperature,
        max_tokens=rescue_tokens,
        **extra,
    )
    if "gpt-oss" in (model or "").lower():
        kwargs["reasoning_effort"] = "low"
    try:
        rescued = await client.chat.completions.create(**kwargs)
    except Exception as exc:
        logger.warning(
            "Groq reasoning rescue failed (model=%s): %s",
            model,
            _error_detail(exc),
        )
        return None, response
    content = rescued.choices[0].message.content
    if content and content.strip():
        return content, rescued
    return None, rescued


async def generate_response(
    prompt: str,
    system_prompt: str = "You are a helpful AI assistant.",
    model: Optional[str] = None,
    temperature: float = 0.3,
    max_tokens: int = 512,
    json_mode: bool = False,
    json_schema: Optional[dict] = None,   # NEW: {"name": ..., "schema": {...}}
) -> dict:
    """Plain-text by default; `json_mode=True` forces Groq's JSON-object mode
    for structured calls (judge/narration/rewriter). Pass `json_schema` for
    Groq's schema-constrained decoding (`json_schema`/`strict: true`) on models
    in `_STRICT_SCHEMA_MODELS`; any other model silently falls back to
    `json_object` (when `json_mode` is also set) or plain text. The HF fallback
    takes no such flag and simply answers, so JSON callers must still
    validate/parse defensively. Requires the word "JSON" in the messages (all
    our JSON prompts have it)."""
    selected_model = model or settings.GROQ_MODEL

    if not settings.groq_api_keys:
        return await hf_fallback(prompt, system_prompt)

    use_strict_schema = (
        bool(json_schema)
        and selected_model in _STRICT_SCHEMA_MODELS
        and not _json_transport_disabled(selected_model)
    )
    use_json_transport = bool(json_mode) and not _json_transport_disabled(
        selected_model
    )
    extra: dict = {}
    if use_strict_schema:
        extra["response_format"] = {
            "type": "json_schema",
            "json_schema": {
                "name": json_schema["name"],
                "strict": True,
                "schema": json_schema["schema"],
            },
        }
    elif use_json_transport:
        extra["response_format"] = {"type": "json_object"}

    messages = [
        {"role": "system", "content": system_prompt},
        {"role": "user", "content": prompt},
    ]
    effective_max_tokens = _effective_max_tokens(selected_model, max_tokens)
    effort = _reasoning_effort(selected_model, max_tokens)
    reasoning_kwargs = {"reasoning_effort": effort} if effort else {}

    last_error: Optional[Exception] = None
    for attempt in range(3):
        tried_this_round = 0
        for _ in range(len(_healthy_keys()) or 1):
            client, key = _next_client()
            try:
                response = await client.chat.completions.create(
                    model=selected_model,
                    messages=messages,
                    temperature=temperature,
                    max_tokens=effective_max_tokens,
                    **extra,
                    **reasoning_kwargs,
                )
                content = response.choices[0].message.content
                if not content or not content.strip():
                    content, response = await _rescue_empty_reasoning_completion(
                        client,
                        model=selected_model,
                        messages=messages,
                        temperature=temperature,
                        max_tokens=effective_max_tokens,
                        extra=extra,
                        response=response,
                    )
                if not content or not content.strip():
                    raise RuntimeError("Groq returned an empty completion")
                usage = response.usage if hasattr(response, "usage") else None
                return {"content": content, "usage": usage, "source": "groq"}
            except Exception as e:
                last_error = e
                tried_this_round += 1
                kind = _classify_key_error(e)
                # Some Groq model deployments reject JSON response_format for
                # particular prompts even though they can return JSON when
                # instructed in the prompt. Retry the same key without that
                # optional transport constraint before rotating credentials.
                # A 400 on the JSON transport also trips the circuit breaker
                # so later calls skip the doomed attempt outright. The same
                # breaker gates strict-schema mode (use_strict_schema checks
                # _json_transport_disabled too) — no second mechanism.
                if (
                    kind == "error"
                    and (json_mode or use_strict_schema)
                    and getattr(e, "status_code", None) == 400
                ):
                    _disable_json_transport(selected_model)
                if kind == "error" and (use_json_transport or use_strict_schema) and getattr(e, "status_code", None) == 400:
                    try:
                        response = await client.chat.completions.create(
                            model=selected_model,
                            messages=messages,
                            temperature=temperature,
                            max_tokens=effective_max_tokens,
                            **reasoning_kwargs,
                        )
                        content = response.choices[0].message.content
                        if not content or not content.strip():
                            content, response = await _rescue_empty_reasoning_completion(
                                client,
                                model=selected_model,
                                messages=messages,
                                temperature=temperature,
                                max_tokens=effective_max_tokens,
                                extra={},
                                response=response,
                            )
                        if content and content.strip():
                            usage = response.usage if hasattr(response, "usage") else None
                            return {"content": content, "usage": usage, "source": "groq"}
                        logger.warning(
                            "Groq plain-text retry returned empty content "
                            "(model=%s); rotating.",
                            selected_model,
                        )
                    except Exception as retry_error:
                        last_error = retry_error
                        logger.warning(
                            "Groq plain-text retry failed (model=%s): %s",
                            selected_model,
                            _error_detail(retry_error),
                        )
                logger.warning(
                    "Groq request failed (%s, model=%s, json_mode=%s): %s",
                    kind,
                    selected_model,
                    json_mode,
                    _error_detail(e),
                )
                if kind == "model_not_found":
                    raise RuntimeError(
                        f"Configured Groq model '{selected_model}' was not found or is unavailable. "
                        "Update GROQ_MODEL in Backend/.env."
                    ) from e
                if kind == "unauthorized":
                    _bad_keys.add(key)
        if tried_this_round == 0:
            break
        await asyncio.sleep(1 * (attempt + 1))

    logger.warning(f"All Groq keys exhausted, last error: {last_error}")
    return await hf_fallback(prompt, system_prompt)


async def stream_response(
    prompt: str,
    system_prompt: str = "You are a helpful AI assistant.",
    model: Optional[str] = None,
    temperature: float = 0.3,
    max_tokens: int = 512,
):
    """Yield raw content deltas (`str`) as the model generates them.

    Streaming transport for answer prose (e.g. narration): callers accumulate
    the chunks and parse/validate the complete text exactly as they would a
    non-streamed reply, so the final contract is identical — only the
    perceived latency changes. Deliberately sends no `response_format`
    (prose-JSON mode): prompts already demand JSON-only and `extract_json()`
    recovers prose-wrapped JSON, which keeps this working on any model,
    strict-schema or not. Tries each healthy key once in rotation order;
    raises the last error when every key fails (callers fall back to the
    non-streamed `generate_response` path). The HF fallback does not stream.
    """
    selected_model = model or settings.GROQ_MODEL

    if not settings.groq_api_keys:
        raise RuntimeError("No Groq keys configured for streaming")

    effective_max_tokens = _effective_max_tokens(selected_model, max_tokens)
    effort = _reasoning_effort(selected_model, max_tokens)
    stream_kwargs = {"reasoning_effort": effort} if effort else {}

    last_error: Optional[Exception] = None
    for key in _healthy_keys():
        try:
            client = _clients.get(key)
            if client is None:
                # Module-global AsyncGroq (not a local import) so tests can
                # patch groq_service.AsyncGroq at the _install seam.
                client = AsyncGroq(api_key=key, max_retries=0, timeout=20.0)
                _clients[key] = client
            stream = await client.chat.completions.create(
                model=selected_model,
                messages=[
                    {"role": "system", "content": system_prompt},
                    {"role": "user", "content": prompt},
                ],
                temperature=temperature,
                max_tokens=effective_max_tokens,
                stream=True,
                **stream_kwargs,
            )
            yielded_any = False
            async for chunk in stream:
                try:
                    delta = chunk.choices[0].delta.content
                except (AttributeError, IndexError):
                    continue
                if delta:
                    yielded_any = True
                    yield delta
            if not yielded_any:
                raise RuntimeError("Groq stream returned no content")
            return
        except Exception as e:
            last_error = e
            kind = _classify_key_error(e)
            logger.warning(
                "Groq stream failed (%s, model=%s): %s",
                kind,
                selected_model,
                _error_detail(e),
            )
            if kind == "model_not_found":
                raise RuntimeError(
                    f"Configured Groq model '{selected_model}' was not found or is unavailable. "
                    "Update GROQ_MODEL in Backend/.env."
                ) from e
            if kind == "unauthorized":
                _bad_keys.add(key)
            continue

    raise RuntimeError(f"All Groq keys exhausted for streaming: {last_error}")
