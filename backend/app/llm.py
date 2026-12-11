"""LLM transport for the natural-language assistant.

Talks to OpenAI-compatible chat/completions endpoints over the standard library
only (``urllib``), with no extra HTTP client dependency.

Only API keys live in environment variables or a local ``.env`` file. The
provider and model are normal application settings saved through the UI:

    GROQ_API_KEY             Groq API key
    OPENROUTER_API_KEY       OpenRouter API key
    MISTRAL_API_KEY          Mistral API key
    OPENCODE_API_KEY         OpenCode Zen API key
    CEREBRAS_API_KEY         Cerebras API key
    LMSTUDIO_API_KEY         optional local dummy key
    <PROVIDER>_BASE_URL      optional endpoint override, e.g. LMSTUDIO_BASE_URL
                             for a model server on another host
    LLM_REQUEST_TIMEOUT      optional request timeout in seconds
    LLM_RATE_LIMIT_COOLDOWN  optional minimum cooldown after a HTTP 429,
                             in seconds (defaults to 60)
    AGENT_PROVIDER           optional provider override for agent runs
    AGENT_MODEL              optional model override for agent runs
    LLM_TOOLS_API            ``responses`` sends requests that carry tools to
                             ``/responses`` instead of ``/chat/completions``,
                             for models that refuse tools there; default
                             ``chat``. Requests without tools are unaffected
    LLM_REPLAY               ``on`` answers every call from the workspace's
                             recorded calls and never opens a connection;
                             see :mod:`.llm_replay`

This module is a thin transport: it knows how to send a chat request (with
optional tool schemas) and hand back the raw assistant message. It never sees
a workspace or a frame; callers assemble bounded model context one layer up.
"""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass
import hashlib
import json
import re
import os
import base64
import ssl
import threading
import time
from typing import Any
import urllib.error
import urllib.request

from . import assistant_settings
from . import config  # noqa: F401  # load .env before reading os.environ
from . import debug_store
from . import llm_replay

DEFAULT_LMSTUDIO_API_KEY = "lm-studio"
USER_AGENT = "audit-workbench/0.1"
REQUEST_TIMEOUT = 60  # seconds
LOCAL_REQUEST_TIMEOUT = 300  # seconds
# The output ceiling asked of every provider. Sent to raise a floor, not to
# impose one: left unset, the limit is whatever the routed provider happens to
# default to, and for one model in use those defaults span 32,768 to 1,179,648
# — so an answer's room depends on routing luck rather than on anything this
# code decided. It is deliberately far above any legitimate output measured
# here (the largest across 446 calls was 7,293 tokens, and the largest matrix
# 6,389), because a ceiling that can truncate real work costs an entire run,
# while a degenerate call that runs to this limit costs a few cents. Loops and
# runaways are caught by the empty-completion check in the model gateway, which
# can tell them from a long answer; this number cannot, and is not asked to.
MAX_OUTPUT_TOKENS = 131_072
# The keys a provider may carry chain-of-thought under. Collected for the debug
# record and stripped from what `chat` returns: reasoning is a diagnostic, not
# an answer, and a runaway's trace is half a megabyte no caller reads.
REASONING_KEYS = ("reasoning", "reasoning_content", "reasoning_details")
MAX_REQUEST_ATTEMPTS = 3
MAX_RETRY_DELAY = 2.0
DEFAULT_RATE_LIMIT_COOLDOWN = 60.0  # seconds
RETRYABLE_HTTP_CODES = {408, 429, 500, 502, 503, 504}
# Symbolic equivalents of the codes above, as used by providers that report an
# upstream failure inside an HTTP 200 body rather than as an HTTP status. These
# name the condition, so they are trusted without reading the message.
RETRYABLE_PROVIDER_CODES = frozenset(
    {
        "internal_server_error",
        "overloaded",
        "overloaded_error",
        "rate_limit_exceeded",
        "resource_exhausted",
        "server_error",
        "service_unavailable",
        "timeout",
        "unavailable",
    }
)
# An in-band numeric code is ambiguous — an aggregator returns 502 both for a
# saturated upstream and for a request the upstream rejected outright — so the
# message has to corroborate it. These are the phrases that describe something
# that may clear on its own; a schema or validation complaint will not match.
TRANSIENT_PROVIDER_MARKERS = (
    "capacity",
    "connection reset",
    "internal server error",
    "overload",
    "please retry",
    "rate limit",
    "rate-limit",
    "ratelimit",
    "request limit reached",
    "resource exhausted",
    "resourceexhausted",
    "temporarily",
    "timed out",
    "timeout",
    "too many requests",
    "try again",
    "unavailable",
)


# A rate limit is shared by the provider account, not by an individual
# workflow unit. Keep one process-wide gate here so every LLM entry point
# (assistant, report generation, and agent workflows) observes it before
# opening a connection.
_rate_limit_gate_lock = threading.Lock()
_rate_limit_not_before = 0.0


class LLMError(RuntimeError):
    """A user-facing problem talking to the LLM (not configured, API error)."""


class LLMUnreachableError(LLMError):
    """The provider could not be reached at all, after every transport attempt.

    A network fault rather than a request fault: no response came back, so
    nothing about the request is wrong and nothing about it would change the
    outcome. Kept distinct so a durable run can pause and wait for the
    connection instead of failing every remaining unit against a dead link —
    one outage once failed 34 units in a minute and left a report drafted from
    nothing. Callers that cannot wait still see an :class:`LLMError`.
    """


class LLMCancelledError(LLMError):
    """Raised when a caller's cancel event aborts an in-flight streamed call."""


@dataclass(frozen=True)
class LLMSettings:
    backend: str
    api_key: str
    model: str
    base_url: str
    extra_headers: dict[str, str]
    timeout: int
    profile_name: str = "assistant"
    capabilities: tuple[str, ...] = ()
    profile_hash: str = ""
    configuration_source: str = "assistant_settings"


@dataclass(frozen=True)
class ResolvedModelProfile:
    """Non-secret, hash-identified model selection used by durable runs."""

    name: str
    provider: str
    model: str
    capabilities: tuple[str, ...]
    configuration_source: str
    configured: bool
    base_url: str
    profile_hash: str
    unavailability_reason: str | None = None

    def to_dict(self) -> dict:
        return {
            "name": self.name,
            "provider": self.provider,
            "model": self.model,
            "capabilities": list(self.capabilities),
            "configuration_source": self.configuration_source,
            "configured": self.configured,
            "base_url": self.base_url,
            "profile_hash": self.profile_hash,
            "unavailability_reason": self.unavailability_reason,
        }


def _env(name: str) -> str:
    return (os.environ.get(name) or "").strip()


REPLAY_API_KEY = "replay"


def _api_key(provider: str) -> str:
    """The key a provider is called with, or empty when it cannot be.

    Under replay no provider is called, so a provider without a key is still
    configured: the placeholder is what makes every readiness check agree that
    the agent can run, and :func:`chat` answers before anything would send it.
    """
    meta = assistant_settings.PROVIDERS[provider]
    key = _env(str(meta["api_key_env"]))
    if provider == "lmstudio" and not key:
        key = DEFAULT_LMSTUDIO_API_KEY
    if not key and llm_replay.enabled():
        key = REPLAY_API_KEY
    return key


def _request_timeout(default: int) -> int:
    configured = _env("LLM_REQUEST_TIMEOUT")
    if not configured:
        return default
    try:
        timeout = int(configured)
    except ValueError as error:
        raise LLMError("LLM_REQUEST_TIMEOUT must be a positive integer.") from error
    if timeout <= 0:
        raise LLMError("LLM_REQUEST_TIMEOUT must be a positive integer.")
    return timeout


def _max_output_tokens() -> int:
    configured = _env("LLM_MAX_OUTPUT_TOKENS")
    if not configured:
        return MAX_OUTPUT_TOKENS
    try:
        limit = int(configured)
    except ValueError as error:
        raise LLMError("LLM_MAX_OUTPUT_TOKENS must be a positive integer.") from error
    if limit <= 0:
        raise LLMError("LLM_MAX_OUTPUT_TOKENS must be a positive integer.")
    return limit


#: What each effort name is worth, in reasoning tokens. Absolute budgets rather
#: than the provider's own effort levels, which are a *share of the output
#: ceiling* — and this codebase sets that ceiling enormously high on purpose so
#: a long answer can never be truncated. "medium" against it authorised tens of
#: thousands of reasoning tokens, and one test-generation call spent 160,880 of
#: them and returned an empty string. Naming the budget here keeps the ceiling
#: protecting the answer instead of funding the deliberation that crowds it out.
#:
#: Sent as ``reasoning.max_tokens``. The two cannot be combined: a request
#: carrying both ``effort`` and ``max_tokens`` is refused outright.
REASONING_EFFORT_TOKENS = {
    "minimal": 1_024,
    "low": 2_048,
    "medium": 8_192,
    "high": 24_576,
}
#: Deliberation budgets addressable by name, cheapest first.
REASONING_EFFORTS = tuple(REASONING_EFFORT_TOKENS)


def _reasoning_parameters(override: str | int | None = None) -> dict:
    """What to send about reasoning, per ``LLM_REASONING`` and the caller.

    ``override`` is a per-call deliberation budget, named or numeric, and it
    wins over a configured ``on`` or effort level: how much a turn is worth
    thinking about is a property of the prompt, not of the deployment. The one
    setting it cannot beat is ``off``. An operator who turned deliberation off
    turned it off — a caller asking for a budget anyway would spend tokens the
    operator declined to spend, on a model they chose for not spending them.

    Default ``on``: reasoning tokens are billed whether or not they are
    returned, so the only thing not asking for them buys is a blind spot.
    Without it, a completion that spent its whole budget deliberating arrives
    as an empty string with no way to see what it was deliberating about — and
    that is precisely the call worth reading. Debug record only.

    ``off`` asks a hybrid model to answer without deliberating at all, which is
    a different request from hiding the trace: OpenRouter maps
    ``reasoning.enabled: false`` onto the model's non-thinking mode, and the
    tokens are neither spent nor billed.

    An effort name — one of :data:`REASONING_EFFORTS` — buys a bounded amount
    of it instead. That middle ground is worth having because the two ends are
    both wrong for exercising a pipeline: full deliberation is slow enough to
    discourage running the thing at all, and none at all costs correctness in
    the place it is least affordable. A model told not to think holds a
    response schema less reliably, and structured extraction is the most
    schema-demanding call here — an observed run lost two of eight documents
    to malformed JSON, not to anything the pipeline did.
    """
    configured = _env("LLM_REASONING").lower()
    if configured in {"off", "0", "false", "no"}:
        return {"reasoning": {"enabled": False}}
    # Read even where an override will win it, so a misspelled setting is
    # reported on every call rather than on whichever ones happen not to name
    # a budget of their own.
    budget = None
    if configured and configured not in {"on", "1", "true", "yes"}:
        budget = _reasoning_budget(configured)
        if budget is None:
            raise LLMError(
                "LLM_REASONING must be 'on', 'off', a number of reasoning "
                "tokens, or one of " + ", ".join(REASONING_EFFORTS) + "."
            )
    if override is not None:
        budget = _reasoning_budget(str(override).lower())
        if budget is None:
            raise LLMError(
                "A reasoning override must be a number of reasoning tokens or "
                "one of " + ", ".join(REASONING_EFFORTS) + "."
            )
    if budget:
        # A budget implies reasoning is on, so the trace comes back for the
        # debug record without asking for it a second way.
        return {"reasoning": {"max_tokens": budget}}
    return {"include_reasoning": True}


def _reasoning_budget(value: str) -> int | None:
    """Resolve an effort name or a token count to a budget, or ``None``."""
    budget = REASONING_EFFORT_TOKENS.get(value)
    if budget is None and value.isdigit():
        budget = int(value)
    return budget or None


def configured_temperature() -> float | None:
    """The sampling temperature to send, or ``None`` to send none at all.

    Omitting the parameter is a distinct request from sending a number: a
    provider forwards an absent parameter as absent, so the model samples at
    its own vendor's default rather than at whatever this code guessed. That
    matters because the guess was wrong — every call here used to be sent at
    temperature 0 while the vendor of one model in use recommends 1.0, and
    greedy decoding is where a repair returns the response it was correcting
    byte for byte.
    """
    return assistant_settings.load_temperature()


def _rate_limit_cooldown() -> float:
    """Return the configured minimum pause after a provider rate limit."""
    configured = _env("LLM_RATE_LIMIT_COOLDOWN")
    if not configured:
        return DEFAULT_RATE_LIMIT_COOLDOWN
    try:
        cooldown = float(configured)
    except ValueError as error:
        raise LLMError("LLM_RATE_LIMIT_COOLDOWN must be a non-negative number.") from error
    if cooldown < 0:
        raise LLMError("LLM_RATE_LIMIT_COOLDOWN must be a non-negative number.")
    return cooldown


def _rate_limit_delay(retry_after: str | None = None) -> float:
    """Use the configured minute by default, respecting a longer provider hint."""
    delay = _rate_limit_cooldown()
    if retry_after:
        try:
            delay = max(delay, float(retry_after))
        except ValueError:
            pass
    return delay


def _pause_all_llm_requests(retry_after: str | None = None) -> float:
    """Extend the shared 429 pause and return the delay that was installed."""
    global _rate_limit_not_before
    delay = _rate_limit_delay(retry_after)
    with _rate_limit_gate_lock:
        _rate_limit_not_before = max(
            _rate_limit_not_before,
            time.monotonic() + delay,
        )
    return delay


def _wait_for_rate_limit_cooldown() -> float:
    """Block this request until the process-wide 429 pause has elapsed."""
    waited = 0.0
    while True:
        with _rate_limit_gate_lock:
            remaining = _rate_limit_not_before - time.monotonic()
        if remaining <= 0:
            return waited
        time.sleep(remaining)
        waited += remaining


def _reset_rate_limit_cooldown_for_tests() -> None:
    """Clear process-wide transport state between isolated test cases."""
    global _rate_limit_not_before
    with _rate_limit_gate_lock:
        _rate_limit_not_before = 0.0


def _profile_hash(
    name: str,
    provider: str,
    model: str,
    capabilities: tuple[str, ...],
    configuration_source: str,
) -> str:
    material = {
        "name": name,
        "provider": provider,
        "model": model,
        "capabilities": list(capabilities),
        "configuration_source": configuration_source,
    }
    encoded = json.dumps(
        material, sort_keys=True, separators=(",", ":"), ensure_ascii=False
    ).encode("utf-8")
    return f"sha256:{hashlib.sha256(encoded).hexdigest()}"


def _declared_capabilities(name: str) -> tuple[str, ...] | None:
    raw = _env(f"{name.upper()}_CAPABILITIES")
    if not raw:
        return None
    capabilities = tuple(
        sorted({item.strip().lower() for item in raw.split(",") if item.strip()})
    )
    unknown = [item for item in capabilities if item not in {"vision"}]
    if unknown:
        raise LLMError(f"Unknown {name.upper()} capability '{unknown[0]}'.")
    return capabilities


def _model_capabilities(provider: str, model: str) -> tuple[str, ...] | None:
    catalog = assistant_settings.PROVIDERS[provider].get("model_capabilities") or {}
    if model not in catalog:
        return None
    return tuple(sorted(str(item) for item in catalog[model]))


def resolve_model_profile(profile: str = "agent") -> ResolvedModelProfile:
    """Resolve one model-level profile without probing a provider."""

    if profile not in {"agent", "vision"}:
        raise LLMError("Model profile must be 'agent' or 'vision'.")
    saved = assistant_settings.load()
    provider = saved["provider"]
    model = saved["model"]
    source = "assistant_settings"
    explicit_capabilities: tuple[str, ...] | None = None

    prefix = "AGENT_VISION" if profile == "vision" else "AGENT"
    override_provider = (_env(f"{prefix}_PROVIDER") or _env(f"{prefix}_BACKEND")).lower()
    override_model = _env(f"{prefix}_MODEL")
    declared = _declared_capabilities(prefix)
    if override_provider:
        if override_provider not in assistant_settings.PROVIDERS:
            supported = ", ".join(assistant_settings.PROVIDERS)
            raise LLMError(
                f"Unsupported {prefix}_PROVIDER '{override_provider}'. "
                f"Use one of: {supported}."
            )
        provider = override_provider
        provider_meta = assistant_settings.PROVIDERS[provider]
        model = override_model or str(
            (provider_meta.get("vision_model") or provider_meta["default_model"])
            if profile == "vision"
            else provider_meta["default_model"]
        )
        source = "environment"
        explicit_capabilities = declared
    elif override_model:
        model = override_model
        source = "environment"
        explicit_capabilities = declared
    elif profile == "vision":
        persisted = assistant_settings.load_agent_vision_profile()
        if persisted is not None:
            provider = str(persisted["provider"])
            model = str(persisted["model"])
            explicit_capabilities = tuple(persisted["capabilities"])
            source = "settings.agent_vision"
        else:
            model = str(
                assistant_settings.PROVIDERS[provider].get("vision_model") or model
            )
            source = "model_catalog"

    catalog_capabilities = _model_capabilities(provider, model)
    capabilities = (
        explicit_capabilities
        if explicit_capabilities is not None
        else catalog_capabilities or ()
    )
    capabilities = tuple(sorted(set(capabilities)))
    provider_meta = assistant_settings.PROVIDERS[provider]
    api_key = _api_key(provider)
    configured = bool(api_key)
    reason = None
    if not configured:
        reason = (
            "Start LM Studio's local server."
            if provider == "lmstudio"
            else f"Set {provider_meta['api_key_env']}."
        )
    elif profile == "vision" and "vision" not in capabilities:
        reason = (
            f"Model '{model}' is not declared vision-capable. Choose a known "
            "vision model or explicitly declare the vision capability."
        )
    return ResolvedModelProfile(
        name=profile,
        provider=provider,
        model=model,
        capabilities=capabilities,
        configuration_source=source,
        configured=configured,
        base_url=assistant_settings.base_url(provider),
        profile_hash=_profile_hash(
            profile, provider, model, capabilities, source
        ),
        unavailability_reason=reason,
    )


def model_profile_snapshot() -> dict[str, dict]:
    """Snapshot both durable agent profiles for a newly created run."""

    text = resolve_model_profile("agent")
    vision = resolve_model_profile("vision")
    return {"text": text.to_dict(), "vision": vision.to_dict()}


def _settings(profile: str | dict = "assistant") -> LLMSettings:
    if isinstance(profile, dict):
        provider_name = str(profile.get("provider") or "")
        model_name = str(profile.get("model") or "")
        if provider_name not in assistant_settings.PROVIDERS or not model_name:
            raise LLMError("Persisted model profile snapshot is invalid.")
        provider_meta = assistant_settings.PROVIDERS[provider_name]
        api_key = _api_key(provider_name)
        return LLMSettings(
            backend=provider_name,
            api_key=api_key,
            model=model_name,
            base_url=assistant_settings.base_url(provider_name),
            extra_headers={},
            timeout=_request_timeout(
                LOCAL_REQUEST_TIMEOUT if provider_meta["local"] else REQUEST_TIMEOUT
            ),
            profile_name=str(profile.get("name") or "agent"),
            capabilities=tuple(
                sorted(str(item) for item in profile.get("capabilities") or [])
            ),
            profile_hash=str(profile.get("profile_hash") or ""),
            configuration_source=str(
                profile.get("configuration_source") or "run_snapshot"
            ),
        )
    saved = assistant_settings.load()
    backend = saved["provider"]
    model = saved["model"]
    if profile in ("agent", "vision"):
        resolved = resolve_model_profile(profile)
        backend = resolved.provider
        model = resolved.model
    provider = assistant_settings.PROVIDERS[backend]
    api_key = _api_key(backend)
    return LLMSettings(
        backend=backend,
        api_key=api_key,
        model=model,
        base_url=assistant_settings.base_url(backend),
        extra_headers={},
        timeout=_request_timeout(
            LOCAL_REQUEST_TIMEOUT if provider["local"] else REQUEST_TIMEOUT
        ),
        profile_name=str(profile),
        capabilities=(
            resolve_model_profile(profile).capabilities
            if profile in {"agent", "vision"}
            else ()
        ),
        profile_hash=(
            resolve_model_profile(profile).profile_hash
            if profile in {"agent", "vision"}
            else ""
        ),
        configuration_source=(
            resolve_model_profile(profile).configuration_source
            if profile in {"agent", "vision"}
            else "assistant_settings"
        ),
    )


def is_configured() -> bool:
    try:
        return bool(_settings().api_key)
    except (LLMError, assistant_settings.SettingsError):
        return False


def _configured_visual_page_limit() -> int:
    from . import document_media

    try:
        return max(
            1,
            int(
                os.environ.get("DOCUMENT_VISUAL_PAGE_LIMIT")
                or document_media.DEFAULT_VISUAL_PAGE_LIMIT
            ),
        )
    except ValueError:
        return document_media.DEFAULT_VISUAL_PAGE_LIMIT


def _vision_status_fields() -> dict:
    limit = _configured_visual_page_limit()
    try:
        vision_profile = resolve_model_profile("vision")
        configured = bool(
            vision_profile.configured and "vision" in vision_profile.capabilities
        )
        return {
            "vision_configured": configured,
            "vision_provider": vision_profile.provider,
            "vision_model": vision_profile.model,
            "vision_profile": vision_profile.to_dict(),
            "vision_unavailability_reason": (
                None if configured else vision_profile.unavailability_reason
            ),
            "visual_page_limit": limit,
        }
    except (LLMError, assistant_settings.SettingsError) as error:
        return {
            "vision_configured": False,
            "vision_unavailability_reason": str(error),
            "visual_page_limit": limit,
        }


def _web_research_status_fields() -> dict:
    from . import web_research

    info = web_research.status()
    return {
        "web_research_enabled": info["enabled"],
        "web_research_active": info["active"],
        "web_research_provider": info["provider"],
        "single_agent_chat": assistant_settings.load_single_agent_chat(),
    }


def status() -> dict:
    """What the frontend needs to decide whether to offer the assistant."""
    try:
        settings = _settings()
    except (LLMError, assistant_settings.SettingsError) as error:
        return {
            "configured": False,
            "backend": assistant_settings.DEFAULT_PROVIDER,
            "provider": assistant_settings.DEFAULT_PROVIDER,
            "model": "",
            "base_url": "",
            "providers": assistant_settings.provider_options(),
            "error": str(error),
            **_vision_status_fields(),
            **_web_research_status_fields(),
        }
    return {
        "configured": bool(settings.api_key),
        "replay": llm_replay.enabled(),
        "backend": settings.backend,
        "provider": settings.backend,
        "model": settings.model,
        "base_url": settings.base_url,
        "providers": assistant_settings.provider_options(),
        **_vision_status_fields(),
        **_web_research_status_fields(),
    }


def update_settings(payload: dict) -> dict:
    assistant_settings.save(payload)
    return status()


def agent_status() -> dict:
    """Like :func:`status`, but for the agent profile (env overrides applied)."""
    try:
        settings = _settings("agent")
    except (LLMError, assistant_settings.SettingsError) as error:
        return {
            "configured": False,
            "vision_configured": False,
            "vision_unavailability_reason": str(error),
            "backend": "",
            "provider": "",
            "model": "",
            "base_url": "",
            "error": str(error),
        }
    text_profile = resolve_model_profile("agent")
    return {
        "configured": bool(settings.api_key),
        "replay": llm_replay.enabled(),
        "backend": settings.backend,
        "provider": settings.backend,
        "model": settings.model,
        "base_url": settings.base_url,
        "text_profile": text_profile.to_dict(),
        **_vision_status_fields(),
    }


# --------------------------------------------------------------------------- #
# Tool calls over the Responses API (``LLM_TOOLS_API=responses``)
#
# Some reasoning models refuse function tools on chat/completions altogether —
# a model that always deliberates and accepts no ``reasoning_effort: none``
# cannot call a tool there at any setting — and serve them only on
# ``/responses``. Every caller builds a chat-shaped request and reads a
# chat-shaped reply, so the switch is made here and nowhere else: the request
# is rewritten just before it is sent and the reply rewritten as soon as it
# arrives. Only requests carrying tools move. Tool requests never stream and
# never carry ``response_format``, so neither needs a second form.
#
# The chat-shaped body stays the call's recorded ``request`` and the
# chat-shaped reply its ``raw_response``, which is what replay matches and
# answers from; the wire forms are kept beside them under ``wire``.

#: Where a turn's Responses reasoning items travel until the next turn sends
#: them back. The loop and the chat rebuild an assistant turn from ``content``
#: and ``tool_calls`` alone and keep each tool call verbatim, so the first call
#: is the one place an item survives the round trip. Never sent on
#: chat/completions.
RESPONSES_REASONING_KEY = "responses_reasoning"


def _tools_api() -> str:
    """Which API a request carrying tools is sent to, per ``LLM_TOOLS_API``."""
    configured = _env("LLM_TOOLS_API").lower()
    if configured in {"", "chat", "chat_completions", "completions"}:
        return "chat"
    if configured == "responses":
        return "responses"
    raise LLMError("LLM_TOOLS_API must be 'chat' or 'responses'.")


def _without_reasoning_items(messages: list[dict]) -> list[dict]:
    """``messages`` with any carried Responses reasoning removed.

    Returns the list itself when nothing carries any — the overwhelmingly
    common case — so a chat request is byte-for-byte what it always was and
    its recorded hash still matches.
    """

    def carries(message: object) -> bool:
        calls = message.get("tool_calls") if isinstance(message, dict) else None
        return isinstance(calls, list) and any(
            isinstance(call, dict) and RESPONSES_REASONING_KEY in call for call in calls
        )

    if not any(carries(message) for message in messages):
        return messages
    cleaned: list[dict] = []
    for message in messages:
        if carries(message):
            message = {
                **message,
                "tool_calls": [
                    {key: value for key, value in call.items() if key != RESPONSES_REASONING_KEY}
                    if isinstance(call, dict) else call
                    for call in message["tool_calls"]
                ],
            }
        cleaned.append(message)
    return cleaned


def _message_text(content: object) -> str:
    if isinstance(content, str):
        return content
    if isinstance(content, list):
        return "".join(
            str(part.get("text") or "")
            for part in content
            if isinstance(part, dict) and part.get("type") in {"text", "input_text", "output_text"}
        )
    return ""


def _responses_user_content(content: object) -> list[dict]:
    if not isinstance(content, list):
        return [{"type": "input_text", "text": _message_text(content)}]
    parts: list[dict] = []
    for part in content:
        if not isinstance(part, dict):
            continue
        kind = part.get("type")
        if kind == "text":
            parts.append({"type": "input_text", "text": str(part.get("text") or "")})
        elif kind == "image_url":
            image = part.get("image_url")
            url = image.get("url") if isinstance(image, dict) else image
            converted = {"type": "input_image", "image_url": str(url or "")}
            if isinstance(image, dict) and image.get("detail"):
                converted["detail"] = image["detail"]
            parts.append(converted)
        else:
            parts.append(part)
    return parts


def _responses_input(messages: list[dict]) -> list[dict]:
    """Chat ``messages`` as Responses ``input`` items, in the same order."""
    items: list[dict] = []
    for message in messages:
        if not isinstance(message, dict):
            continue
        role = message.get("role")
        content = message.get("content")
        if role == "tool":
            items.append({
                "type": "function_call_output",
                "call_id": str(message.get("tool_call_id") or ""),
                "output": content if isinstance(content, str) else json.dumps(content, default=str),
            })
        elif role == "assistant":
            calls = [call for call in (message.get("tool_calls") or []) if isinstance(call, dict)]
            # Reasoning first, as the model produced it: it precedes the calls
            # it led to, and a call sent back without it is read as a call the
            # model never reasoned towards.
            for call in calls:
                for item in call.get(RESPONSES_REASONING_KEY) or []:
                    if isinstance(item, dict):
                        items.append(item)
            text = _message_text(content)
            if text:
                items.append({"role": "assistant", "content": [{"type": "output_text", "text": text}]})
            for call in calls:
                function = call.get("function") if isinstance(call.get("function"), dict) else {}
                arguments = function.get("arguments")
                items.append({
                    "type": "function_call",
                    "call_id": str(call.get("id") or ""),
                    "name": str(function.get("name") or ""),
                    "arguments": arguments if isinstance(arguments, str) else json.dumps(arguments or {}),
                })
        elif role in {"system", "developer"}:
            items.append({"role": role, "content": _message_text(content)})
        else:
            items.append({"role": "user", "content": _responses_user_content(content)})
    return items


def _responses_tools(tools: list[dict]) -> list[dict]:
    converted: list[dict] = []
    for tool in tools:
        function = tool.get("function") if isinstance(tool, dict) else None
        if not (isinstance(tool, dict) and tool.get("type") == "function" and isinstance(function, dict)):
            converted.append(tool)
            continue
        item = {
            "type": "function",
            "name": function.get("name"),
            "parameters": function.get("parameters") or {"type": "object", "properties": {}},
            # Responses treats a function as strict unless told otherwise, and
            # strict refuses any schema with an optional property. Chat never
            # did, and no schema here was written for it.
            "strict": bool(function.get("strict", False)),
        }
        if function.get("description"):
            item["description"] = function["description"]
        converted.append(item)
    return converted


def _responses_tool_choice(choice: object) -> object:
    if isinstance(choice, dict):
        function = choice.get("function")
        if isinstance(function, dict) and function.get("name"):
            return {"type": "function", "name": function["name"]}
    return choice


def _responses_reasoning(body: dict) -> dict | None:
    """The chat body's reasoning request as a Responses effort level.

    Responses takes no token budget, only an effort, so a budget is read as the
    smallest named level that covers it. ``include_reasoning`` alone asks for
    nothing: the model deliberates at its own default.
    """
    reasoning = body.get("reasoning")
    if not isinstance(reasoning, dict):
        return None
    if reasoning.get("enabled") is False:
        return {"effort": "none"}
    budget = reasoning.get("max_tokens")
    if isinstance(budget, int) and budget > 0:
        for name in ("low", "medium"):
            if budget <= REASONING_EFFORT_TOKENS[name]:
                return {"effort": name}
        return {"effort": "high"}
    return None


def _responses_request(body: dict) -> dict:
    """A chat/completions request body rewritten for ``/responses``."""
    request: dict = {
        "model": body.get("model"),
        "input": _responses_input(body.get("messages") or []),
        # Stateless: nothing is kept server-side between turns, so the
        # reasoning a turn needs is carried back in the request itself.
        "store": False,
        "include": ["reasoning.encrypted_content"],
    }
    if body.get("max_tokens"):
        request["max_output_tokens"] = body["max_tokens"]
    if "temperature" in body:
        request["temperature"] = body["temperature"]
    if body.get("tools"):
        request["tools"] = _responses_tools(body["tools"])
        request["tool_choice"] = _responses_tool_choice(body.get("tool_choice") or "auto")
    effort = _responses_reasoning(body)
    if effort:
        request["reasoning"] = effort
    return request


def _rejects_encrypted_reasoning(detail: str) -> bool:
    """True when a 400 refuses the request for asking for encrypted reasoning.

    A model that does not reason has no reasoning to encrypt, and some
    providers refuse the ask rather than ignore it. The request is then resent
    without it: the only thing lost is a trace there was never going to be.
    """
    text = detail.lower()
    return "encrypted" in text or ("include" in text and "reasoning" in text)


def _chat_usage(usage: object) -> dict | None:
    if not isinstance(usage, dict):
        return None
    renames = {
        "input_tokens": "prompt_tokens",
        "output_tokens": "completion_tokens",
        "input_tokens_details": "prompt_tokens_details",
        "output_tokens_details": "completion_tokens_details",
    }
    return {renames.get(key, key): value for key, value in usage.items()}


def _chat_payload_from_responses(payload: object) -> object:
    """A ``/responses`` reply in the shape a chat/completions reply has.

    Everything downstream — in-band error detection, the debug record, replay,
    usage accounting, the caller — reads that shape and nothing else. A failed
    response becomes a top-level ``error``; a successful one, whose ``error``
    is ``null``, must not, or the in-band check would read it as a failure.
    """
    if not isinstance(payload, dict):
        return payload
    if payload.get("error"):
        return {"error": payload["error"]}
    if payload.get("status") == "failed":
        return {"error": {"message": "The provider reported the response as failed."}}
    text: list[str] = []
    thoughts: list[str] = []
    calls: list[dict] = []
    reasoning_items: list[dict] = []
    for item in payload.get("output") or []:
        if not isinstance(item, dict):
            continue
        kind = item.get("type")
        if kind == "message":
            for part in item.get("content") or []:
                if not isinstance(part, dict):
                    continue
                if part.get("type") in {"output_text", "text"}:
                    text.append(str(part.get("text") or ""))
                elif part.get("type") == "refusal":
                    text.append(str(part.get("refusal") or ""))
        elif kind == "reasoning":
            reasoning_items.append(item)
            for part in [*(item.get("summary") or []), *(item.get("content") or [])]:
                if isinstance(part, dict) and part.get("text"):
                    thoughts.append(str(part["text"]))
        elif kind == "function_call":
            calls.append({
                "id": str(item.get("call_id") or item.get("id") or ""),
                "type": "function",
                "function": {
                    "name": str(item.get("name") or ""),
                    "arguments": item.get("arguments") or "{}",
                },
            })
    if calls and reasoning_items:
        calls[0][RESPONSES_REASONING_KEY] = reasoning_items
    answer = "".join(text)
    message: dict = {"role": "assistant", "content": answer if answer or not calls else None}
    if calls:
        message["tool_calls"] = calls
    if thoughts:
        message["reasoning"] = "\n".join(thoughts)
    incomplete = None
    if payload.get("status") == "incomplete":
        details = payload.get("incomplete_details")
        reason = details.get("reason") if isinstance(details, dict) else None
        incomplete = str(reason or "incomplete")
    if incomplete == "max_output_tokens":
        finish_reason = "length"
    elif incomplete:
        finish_reason = incomplete
    elif calls:
        finish_reason = "tool_calls"
    else:
        finish_reason = "stop"
    converted: dict = {
        "id": payload.get("id"),
        "model": payload.get("model"),
        "choices": [{"index": 0, "finish_reason": finish_reason, "message": message}],
    }
    usage = _chat_usage(payload.get("usage"))
    if usage:
        converted["usage"] = usage
    return converted


def image_part(content: bytes, mime: str) -> dict:
    """Build an OpenAI-compatible inline image content part."""
    if not str(mime or "").startswith("image/"):
        raise LLMError("Vision content must use an image MIME type.")
    encoded = base64.b64encode(content).decode("ascii")
    return {"type": "image_url", "image_url": {"url": f"data:{mime};base64,{encoded}"}}


def chat(
    messages: list[dict],
    tools: list[dict] | None = None,
    temperature: float | None = None,
    profile: str | dict = "assistant",
    tool_choice: str | dict | None = None,
    on_delta: Callable[[str], None] | None = None,
    response_format: dict | None = None,
    reasoning: str | int | None = None,
    stream_tools: bool = False,
    stream_argument: tuple[str, str] | None = None,
    cancel_event: threading.Event | None = None,
) -> dict:
    """One chat/completions round-trip. Returns the assistant message dict.

    The returned message may contain ``content`` and/or ``tool_calls``; the
    caller drives the tool loop. Raises :class:`LLMError` for any transport or
    API failure, with a message safe to show the user. ``profile`` selects the
    backend/model pair: 'assistant' (saved settings), 'agent' (agent overrides),
    or 'vision' (vision-capable profile overrides).

    Passing ``on_delta`` requests a streamed response and calls it with each
    text fragment as it arrives. The return value is unchanged, so a caller that
    only wants progress reporting needs no other adjustment. A request carrying
    ``tools`` streams only with ``stream_tools``, on either API: its prose
    reaches ``on_delta`` and a partial tool call never does — except the one
    string argument ``stream_argument`` names as ``(tool, field)``, for an
    agent that says its answer as a tool argument.

    ``temperature`` left as ``None`` defers to the configured setting, and to
    the model's own default where nothing is configured — the parameter is then
    not sent at all. A caller passes a number only to override both.

    ``reasoning`` is this call's deliberation budget — an effort name or a
    token count — and overrides ``LLM_REASONING`` except where that is ``off``.
    """
    use_responses = bool(tools) and _tools_api() == "responses"
    streaming = on_delta is not None and (not tools or stream_tools)
    call_started = time.monotonic()
    try:
        settings = _settings(profile)
    except Exception as error:
        # Invalid non-secret configuration is itself useful telemetry. Use a
        # minimal settings-shaped object so the failed call is still durable.
        from types import SimpleNamespace
        fallback = SimpleNamespace(backend=None, model=None, base_url="", timeout=None)
        call_id, _ = debug_store.start_call(
            {"messages": messages, "tools": tools, "temperature": temperature},
            fallback, extra={"profile": profile if isinstance(profile, str) else profile.get("name")},
        )
        context = debug_store.current_context()
        if call_id:
            debug_store.finish_call(
                str(context["workspace_id"]), call_id, error=str(error),
                started_monotonic=call_started,
            )
        raise

    if temperature is None:
        temperature = configured_temperature()
    body: dict = {
        "model": settings.model,
        "messages": messages if use_responses else _without_reasoning_items(messages),
        "max_tokens": _max_output_tokens(),
        **_reasoning_parameters(reasoning),
    }
    if temperature is not None:
        body["temperature"] = temperature
    if tools:
        body["tools"] = tools
        body["tool_choice"] = tool_choice or "auto"
    elif response_format is not None:
        # Constrained decoding, not a stronger request. A model asked in prose
        # for JSON can still emit a bare token where a value belongs or a
        # stray colon between two keys — both observed here, and both fatal to
        # a response the repair loop then spends its whole allowance on. Not
        # sent alongside tools: a tool call is already a structured return, and
        # providers reject the pair.
        body["response_format"] = response_format
    if streaming:
        body["stream"] = True
        # Ask for usage on the terminal chunk. Providers that ignore this simply
        # report no usage, which the budget ledger already tolerates.
        body["stream_options"] = {"include_usage": True}
    call_id, _ = debug_store.start_call(
        body, settings, extra={"profile": settings.profile_name}
    )
    trace = debug_store.current_context()
    trace_workspace_id = str(trace.get("workspace_id") or "")

    if llm_replay.enabled():
        return _replay(
            body, trace, call_id, call_started,
            on_delta=on_delta if streaming else None,
        )

    if not settings.api_key:
        provider = assistant_settings.PROVIDERS[settings.backend]
        if settings.backend == "lmstudio":
            hint = "Start LM Studio's local server"
        else:
            hint = f"Set {provider['api_key_env']}"
        error = LLMError(
            f"The assistant is not configured for {settings.backend}. {hint} "
            "in .env or the environment; choose provider/model in Assistant settings."
        )
        if call_id:
            debug_store.finish_call(
                trace_workspace_id, call_id, error=str(error), started_monotonic=call_started,
            )
        raise error

    endpoint = f"{settings.base_url}/{'responses' if use_responses else 'chat/completions'}"
    wire_body = _responses_request(body) if use_responses else body
    if use_responses and streaming:
        wire_body["stream"] = True

    def build_request(payload: dict) -> tuple[bytes, urllib.request.Request]:
        data = json.dumps(payload).encode("utf-8")
        return data, urllib.request.Request(
            endpoint,
            data=data,
            headers={
                "Authorization": f"Bearer {settings.api_key}",
                "Content-Type": "application/json",
                "User-Agent": USER_AGENT,
                **settings.extra_headers,
            },
            method="POST",
        )

    def record_wire(**fields: object) -> None:
        if not call_id:
            return

        def update(record: dict) -> None:
            record["endpoint"] = endpoint
            wire = record.setdefault("wire", {"api": "responses"})
            wire.update({key: debug_store.sanitize(value) for key, value in fields.items()})

        debug_store.update_call(trace_workspace_id, call_id, update)

    request_bytes, request = build_request(wire_body)
    if call_id:
        def actual_request_metrics(record: dict) -> None:
            record["request_size_bytes"] = len(request_bytes)
            record["request_sha256"] = hashlib.sha256(request_bytes).hexdigest()
        debug_store.update_call(trace_workspace_id, call_id, actual_request_metrics)
    if use_responses:
        record_wire(request=wire_body)

    for attempt in range(MAX_REQUEST_ATTEMPTS):
        cooldown_wait = _wait_for_rate_limit_cooldown()
        attempt_started_wall = debug_store.utcnow()
        attempt_started = time.monotonic()
        attempt_record: dict = {"number": attempt + 1, "started_at": attempt_started_wall}
        if cooldown_wait:
            attempt_record["rate_limit_wait_ms"] = round(cooldown_wait * 1000, 3)
        payload = None
        response_headers = None
        raw_body = b""
        try:
            if cancel_event is not None and cancel_event.is_set():
                raise LLMCancelledError("LLM request cancelled.")
            with urllib.request.urlopen(request, timeout=settings.timeout) as response:
                headers_at = time.monotonic()
                response_headers = getattr(response, "headers", {})
                if streaming:
                    assert on_delta is not None
                    reader = _read_responses_stream if use_responses else _read_stream
                    payload, raw_body = reader(
                        response,
                        on_delta,
                        cancel_event=cancel_event,
                        argument_stream=(
                            _ArgumentStream(*stream_argument, on_delta)
                            if stream_argument and tools
                            else None
                        ),
                    )
                else:
                    raw_body = response.read()
                body_at = time.monotonic()
                attempt_record.update({
                    "http_status": getattr(response, "status", 200),
                    "response_headers": debug_store.safe_headers(response_headers),
                    "time_to_headers_ms": round((headers_at - attempt_started) * 1000, 3),
                    "body_read_ms": round((body_at - headers_at) * 1000, 3),
                    "response_size_bytes": len(raw_body),
                    "response_sha256": hashlib.sha256(raw_body).hexdigest(),
                })
                try:
                    if not streaming:
                        payload = json.loads(raw_body.decode("utf-8"))
                finally:
                    parsed_at = time.monotonic()
                    attempt_record["parse_ms"] = round((parsed_at - body_at) * 1000, 3)
        except LLMCancelledError as error:
            attempt_record["error"] = str(error)
            _finish_attempt(attempt_record, attempt_started)
            if call_id:
                debug_store.add_attempt(trace_workspace_id, call_id, attempt_record)
                debug_store.finish_call(
                    trace_workspace_id, call_id, error=str(error),
                    started_monotonic=call_started,
                )
            raise
        except urllib.error.HTTPError as error:
            raw_error, error_payload, detail = _read_http_error(error)
            hint = _http_error_hint(settings, error, detail, endpoint=endpoint)
            if hint:
                detail = f"{detail} {hint}"
            attempt_record.update({
                "http_status": error.code,
                "response_headers": debug_store.safe_headers(error.headers),
                "error": detail,
                "error_response": debug_store.sanitize(error_payload),
                "response_size_bytes": len(raw_error),
                "response_sha256": hashlib.sha256(raw_error).hexdigest(),
            })
            if (
                use_responses
                and error.code == 400
                and "include" in wire_body
                and _rejects_encrypted_reasoning(detail)
                and attempt + 1 < MAX_REQUEST_ATTEMPTS
            ):
                wire_body = {key: value for key, value in wire_body.items() if key != "include"}
                request_bytes, request = build_request(wire_body)
                attempt_record["resent_without"] = "include: reasoning.encrypted_content"
                _finish_attempt(attempt_record, attempt_started)
                if call_id:
                    debug_store.add_attempt(trace_workspace_id, call_id, attempt_record)
                record_wire(request=wire_body)
                continue
            if error.code == 429:
                delay = _pause_all_llm_requests(
                    error.headers.get("Retry-After") if error.headers else None
                )
                attempt_record["rate_limit_cooldown_ms"] = round(delay * 1000, 3)
                if attempt + 1 < MAX_REQUEST_ATTEMPTS:
                    attempt_record["retry_delay_ms"] = round(delay * 1000, 3)
                    _finish_attempt(attempt_record, attempt_started)
                    if call_id:
                        debug_store.add_attempt(trace_workspace_id, call_id, attempt_record)
                    continue
            elif error.code in RETRYABLE_HTTP_CODES and attempt + 1 < MAX_REQUEST_ATTEMPTS:
                delay = _wait_before_retry(
                    attempt, error.headers.get("Retry-After") if error.headers else None
                )
                attempt_record["retry_delay_ms"] = round(delay * 1000, 3)
                _finish_attempt(attempt_record, attempt_started)
                if call_id: debug_store.add_attempt(trace_workspace_id, call_id, attempt_record)
                continue
            terminal = LLMError(f"LLM request failed ({error.code}): {detail}")
            _finish_attempt(attempt_record, attempt_started)
            if call_id:
                debug_store.add_attempt(trace_workspace_id, call_id, attempt_record)
                debug_store.finish_call(trace_workspace_id, call_id, payload=error_payload,
                                        error=str(terminal), headers=error.headers,
                                        started_monotonic=call_started)
            raise terminal from error
        except urllib.error.URLError as error:
            attempt_record["error"] = f"{error.reason}"
            if attempt + 1 < MAX_REQUEST_ATTEMPTS:
                delay = _wait_before_retry(attempt)
                attempt_record["retry_delay_ms"] = round(delay * 1000, 3)
                _finish_attempt(attempt_record, attempt_started)
                if call_id: debug_store.add_attempt(trace_workspace_id, call_id, attempt_record)
                continue
            # A certificate the client refuses is configuration, not an
            # outage: waiting for it to come back would wait forever.
            terminal = (
                LLMError(f"Could not reach the LLM endpoint: {error.reason}")
                if isinstance(error.reason, ssl.SSLCertVerificationError)
                else LLMUnreachableError(
                    f"Could not reach the LLM endpoint: {error.reason}"
                )
            )
            _finish_attempt(attempt_record, attempt_started)
            if call_id:
                debug_store.add_attempt(trace_workspace_id, call_id, attempt_record)
                debug_store.finish_call(trace_workspace_id, call_id, error=str(terminal), started_monotonic=call_started)
            raise terminal from error
        # ``urllib`` normally wraps socket failures in URLError, but
        # http.client.RemoteDisconnected and related connection failures can
        # escape directly when an upstream closes before sending a response.
        except (TimeoutError, ConnectionError, json.JSONDecodeError) as error:
            attempt_record["error"] = str(error)
            if isinstance(error, json.JSONDecodeError) and raw_body:
                attempt_record["error_response"] = debug_store.sanitize(
                    {"unparseable_body": raw_body.decode("utf-8", errors="replace")}
                )
            if attempt + 1 < MAX_REQUEST_ATTEMPTS:
                delay = _wait_before_retry(attempt)
                attempt_record["retry_delay_ms"] = round(delay * 1000, 3)
                _finish_attempt(attempt_record, attempt_started)
                if call_id: debug_store.add_attempt(trace_workspace_id, call_id, attempt_record)
                continue
            # A dropped connection is the network; a read timeout or an
            # unparseable body may be this request, so only the first is
            # reported as the provider being unreachable.
            terminal = (
                LLMUnreachableError(f"Could not reach the LLM endpoint: {error}")
                if isinstance(error, ConnectionError)
                else LLMError(f"LLM request failed: {error}")
            )
            _finish_attempt(attempt_record, attempt_started)
            if call_id:
                debug_store.add_attempt(trace_workspace_id, call_id, attempt_record)
                debug_store.finish_call(trace_workspace_id, call_id, payload=payload or attempt_record.get("error_response"),
                                        error=str(terminal), headers=response_headers,
                                        started_monotonic=call_started)
            raise terminal from error

        if use_responses:
            record_wire(response=payload)
            payload = _chat_payload_from_responses(payload)
        provider_error = _response_error(payload)
        if provider_error is not None:
            error_code, detail = provider_error
            attempt_record["error"] = detail
            attempt_record["error_response"] = debug_store.sanitize(payload)
            # An aggregator such as OpenRouter reports an upstream failure in
            # the body of an HTTP 200, so the transport-level retry above never
            # sees it. A transient upstream code must exhaust the same ladder
            # here or a rate-limited provider kills the unit — and, because a
            # failed unit folds the whole run to failed, the run with it.
            if _is_rate_limit_error(error_code):
                delay = _pause_all_llm_requests(_retry_after_header(response_headers))
                attempt_record["rate_limit_cooldown_ms"] = round(delay * 1000, 3)
                if attempt + 1 < MAX_REQUEST_ATTEMPTS:
                    attempt_record["retry_delay_ms"] = round(delay * 1000, 3)
                    _finish_attempt(attempt_record, attempt_started)
                    if call_id:
                        debug_store.add_attempt(trace_workspace_id, call_id, attempt_record)
                    continue
            elif (
                _retryable_provider_error(error_code, detail)
                and attempt + 1 < MAX_REQUEST_ATTEMPTS
            ):
                delay = _wait_before_retry(
                    attempt, _retry_after_header(response_headers)
                )
                attempt_record["retry_delay_ms"] = round(delay * 1000, 3)
                _finish_attempt(attempt_record, attempt_started)
                if call_id:
                    debug_store.add_attempt(trace_workspace_id, call_id, attempt_record)
                continue
            terminal = LLMError(
                f"LLM request failed ({error_code}): {detail}"
                if error_code is not None
                else f"LLM request failed: {detail}"
            )
            _finish_attempt(attempt_record, attempt_started)
            if call_id:
                debug_store.add_attempt(trace_workspace_id, call_id, attempt_record)
                debug_store.finish_call(
                    trace_workspace_id,
                    call_id,
                    payload=payload,
                    error=str(terminal),
                    headers=response_headers,
                    started_monotonic=call_started,
                )
            raise terminal

        _finish_attempt(attempt_record, attempt_started)
        if call_id: debug_store.add_attempt(trace_workspace_id, call_id, attempt_record)
        choices = (payload.get("choices") or []) if isinstance(payload, dict) else []
        if choices:
            message = choices[0].get("message") or {}
            if call_id:
                debug_store.finish_call(trace_workspace_id, call_id, payload=payload,
                                        message=message, headers=response_headers,
                                        started_monotonic=call_started)
            # Usage is a sibling of `choices`, not a field of the message. The
            # budget ledger reads it off the returned message, so without this
            # it saw no usage on any call and fell back silently — metering the
            # provider's own prompt count as the local estimate and every
            # completion as zero, which left `max_completion_tokens` checked
            # against a total that could never grow. Attached on return rather
            # than before the trace so the debug record keeps the raw message.
            usage = payload.get("usage")
            # `finish_reason` is a sibling too, and it is the only thing that
            # separates a model that had nothing to say from one that was cut
            # off before it started. A caller that cannot tell them apart reads
            # a truncated completion as malformed output and asks the model to
            # correct text it never sent — which is how one RCM run spent both
            # of its attempts, and $0.09, on an empty string.
            finish_reason = choices[0].get("finish_reason")
            # Stripped from the return value alone: ``finish_call`` above was
            # handed the message whole, so the trace stays durable in the debug
            # record while nothing downstream carries it into run state.
            return {
                **{
                    key: value
                    for key, value in message.items()
                    if key not in REASONING_KEYS
                },
                **({"usage": usage} if isinstance(usage, dict) else {}),
                **({"finish_reason": str(finish_reason)} if finish_reason else {}),
            }
        if attempt + 1 < MAX_REQUEST_ATTEMPTS:
            delay = _wait_before_retry(attempt)
            if call_id:
                def add_delay(record: dict) -> None:
                    record["attempts"][-1]["retry_delay_ms"] = round(delay * 1000, 3)
                debug_store.update_call(trace_workspace_id, call_id, add_delay)
            continue
        terminal = LLMError(f"LLM returned no choices after {MAX_REQUEST_ATTEMPTS} attempts.")
        if call_id:
            debug_store.finish_call(trace_workspace_id, call_id, payload=payload,
                                    error=str(terminal), headers=response_headers,
                                    started_monotonic=call_started)
        raise terminal
    raise LLMError("LLM request failed after retrying.")


def _replay(
    body: dict,
    trace: dict,
    call_id: str | None,
    call_started: float,
    *,
    on_delta: Callable[[str], None] | None = None,
) -> dict:
    """Answer one call from the workspace's recordings; see :mod:`.llm_replay`."""
    workspace_id = str(trace.get("workspace_id") or "")
    try:
        recording = llm_replay.find(body, trace)
    except Exception as error:  # an unreadable recording is a miss, said plainly
        recording = None
        detail = f" ({error})"
    else:
        detail = ""
    if recording is None:
        stage = str(trace.get("stage") or "this step")
        error = LLMError(
            f"Replay mode has no recorded model response for {stage}{detail}. "
            "Only steps performed once with a live model can be replayed."
        )
        if call_id:
            debug_store.finish_call(
                workspace_id, call_id, error=str(error), started_monotonic=call_started,
            )
        raise error
    if call_id:
        request_bytes = json.dumps(body).encode("utf-8")

        def mark(record: dict) -> None:
            record["request_size_bytes"] = len(request_bytes)
            record["request_sha256"] = hashlib.sha256(request_bytes).hexdigest()
            record["endpoint"] = "replay"
            # The console lists a call as "provider / model"; a replayed call
            # must not read there as a call the provider just answered.
            record["provider"] = f"replayed · {record.get('provider') or 'recording'}"
            record["replay"] = {
                "call_id": recording.call_id,
                "match": recording.match,
                # Rejected answers skipped on the way to the one the run kept.
                "skipped": list(recording.superseded),
                # Identifiers in the answer rewritten to this workspace's own.
                "translated": recording.translated,
            }
        debug_store.update_call(workspace_id, call_id, mark)
        debug_store.finish_call(
            workspace_id, call_id, payload=recording.payload, message=recording.message,
            started_monotonic=call_started,
        )
    message = recording.message
    if on_delta is not None and isinstance(message.get("content"), str) and message["content"]:
        on_delta(message["content"])
    choices = (recording.payload or {}).get("choices") or []
    usage = (recording.payload or {}).get("usage")
    finish_reason = choices[0].get("finish_reason") if choices else None
    return {
        **{key: value for key, value in message.items() if key not in REASONING_KEYS},
        **({"usage": usage} if isinstance(usage, dict) else {}),
        **({"finish_reason": str(finish_reason)} if finish_reason else {}),
    }


def _response_error(payload: object) -> tuple[object | None, str] | None:
    """Extract an in-band provider error from an HTTP-success response."""
    if not isinstance(payload, dict) or "error" not in payload:
        return None
    error = payload.get("error")
    if isinstance(error, dict):
        code = error.get("code")
        message = str(error.get("message") or "unknown provider error")
        metadata = error.get("metadata")
        error_type = (
            metadata.get("error_type") if isinstance(metadata, dict) else None
        )
        detail = f"{message} ({error_type})" if error_type else message
        return code, detail
    return None, str(error or "unknown provider error")


class _ArgumentStream:
    """Reports one string argument of one tool as its call streams in.

    A conversational agent often says its answer as a tool argument — the
    steering loop's ``finish(summary=…)`` — rather than as prose, so a reader
    following a streamed turn would otherwise see nothing until it ended. The
    arguments arrive as JSON fragments; this decodes the named string field's
    prefix as far as it has arrived and passes only what is new to ``on_delta``.
    Only the first call to the tool is followed.
    """

    def __init__(self, tool: str, field: str, on_delta: Callable[[str], None]):
        self.tool = tool
        self.on_delta = on_delta
        self._opening = re.compile(r'"%s"\s*:\s*"' % re.escape(field))
        self._key: object = None
        self._sent = 0

    def update(self, key: object, name: str, arguments: str) -> None:
        if name != self.tool or (self._key is not None and key != self._key):
            return
        self._key = key
        value = self._prefix(arguments)
        if value is not None and len(value) > self._sent:
            self.on_delta(value[self._sent:])
            self._sent = len(value)

    def _prefix(self, arguments: str) -> str | None:
        match = self._opening.search(arguments)
        if match is None:
            return None
        out: list[str] = []
        index = match.end()
        while index < len(arguments):
            character = arguments[index]
            if character == '"':
                break
            if character != "\\":
                out.append(character)
                index += 1
                continue
            if index + 1 >= len(arguments):
                break  # an escape cut in half: wait for the rest
            escaped = arguments[index + 1]
            if escaped == "u":
                digits = arguments[index + 2:index + 6]
                if len(digits) < 4:
                    break
                try:
                    out.append(chr(int(digits, 16)))
                except ValueError:
                    break
                index += 6
                continue
            out.append(_JSON_ESCAPES.get(escaped, escaped))
            index += 2
        return "".join(out)


_JSON_ESCAPES = {"n": "\n", "t": "\t", "r": "\r", "b": "\b", "f": "\f"}


def _read_responses_stream(
    response: Any,
    on_delta: Callable[[str], None],
    *,
    cancel_event: threading.Event | None = None,
    argument_stream: _ArgumentStream | None = None,
) -> tuple[dict, bytes]:
    """Consume a streamed ``/responses`` reply, reporting text as it arrives.

    The Responses API streams typed events. Only ``response.output_text.delta``
    carries prose a reader can follow; tool calls and reasoning arrive whole in
    the terminal event (``response.completed``, ``.incomplete`` or ``.failed``),
    whose ``response`` is exactly what a non-streamed call returns — so the
    caller converts it with ``_chat_payload_from_responses`` as before. An
    ``error`` event becomes an ``{"error": …}`` payload for the in-band error
    path. A malformed frame is skipped, as in ``_read_stream``.
    """
    transcript: list[str] = []
    final: dict | None = None
    calls: dict[str, dict] = {}
    for raw_line in response:
        if cancel_event is not None and cancel_event.is_set():
            raise LLMCancelledError("LLM request cancelled.")
        line = raw_line.decode("utf-8", errors="replace").strip()
        if not line.startswith("data:"):
            continue
        data = line[5:].strip()
        if data == "[DONE]":
            break
        try:
            event = json.loads(data)
        except json.JSONDecodeError:
            continue
        if not isinstance(event, dict):
            continue
        kind = str(event.get("type") or "")
        if kind == "response.output_text.delta":
            piece = event.get("delta")
            if isinstance(piece, str) and piece:
                transcript.append(piece)
                on_delta(piece)
        elif kind == "response.output_item.added" and argument_stream is not None:
            item = event.get("item") if isinstance(event.get("item"), dict) else {}
            if item.get("type") == "function_call":
                calls[str(item.get("id") or event.get("output_index"))] = {
                    "name": str(item.get("name") or ""),
                    "arguments": str(item.get("arguments") or ""),
                }
        elif kind == "response.function_call_arguments.delta" and argument_stream is not None:
            key = str(event.get("item_id") or event.get("output_index"))
            call = calls.setdefault(key, {"name": "", "arguments": ""})
            call["arguments"] += str(event.get("delta") or "")
            argument_stream.update(key, call["name"], call["arguments"])
        elif kind in {"response.completed", "response.incomplete", "response.failed"}:
            if isinstance(event.get("response"), dict):
                final = event["response"]
        elif kind == "error":
            final = {"error": {
                key: event[key] for key in ("message", "code", "param") if event.get(key)
            } or {"message": "The provider reported an error mid-stream."}}
    if final is None:
        raise json.JSONDecodeError("The /responses stream ended without a final response.", "", 0)
    raw_body = json.dumps(final).encode("utf-8")
    return final, raw_body


def _read_stream(
    response: Any,
    on_delta: Callable[[str], None],
    *,
    cancel_event: threading.Event | None = None,
    argument_stream: _ArgumentStream | None = None,
) -> tuple[dict, bytes]:
    """Consume a streamed completion, reporting text as it arrives.

    Returns a payload in the same shape a non-streamed call produces, so every
    caller downstream — provider-error detection, usage accounting, choice
    extraction — is unchanged. ``raw_body`` is the reassembled transcript, kept
    for the response hash and size that telemetry records.

    A malformed chunk is skipped rather than raised: the stream is a progress
    channel, and one unparseable frame must not discard a completion that is
    otherwise arriving normally. An in-band ``error`` frame is returned as the
    payload so the existing provider-error path handles it.
    """
    content: list[str] = []
    reasoning: list[str] = []
    tool_calls_by_index: dict[int, dict] = {}
    next_tool_index = 0
    last_tool_index: int | None = None
    finish_reason = None
    usage = None
    role = "assistant"
    for raw_line in response:
        if cancel_event is not None and cancel_event.is_set():
            raise LLMCancelledError("LLM request cancelled.")
        line = raw_line.decode("utf-8", errors="replace").strip()
        if not line or line.startswith(":"):
            continue
        if not line.startswith("data:"):
            continue
        data = line[5:].strip()
        if data == "[DONE]":
            break
        try:
            chunk = json.loads(data)
        except json.JSONDecodeError:
            continue
        if not isinstance(chunk, dict):
            continue
        if "error" in chunk:
            return chunk, "".join(content).encode("utf-8")
        if chunk.get("usage"):
            usage = chunk["usage"]
        for choice in chunk.get("choices") or []:
            delta = choice.get("delta") or {}
            if delta.get("role"):
                role = str(delta["role"])
            piece = delta.get("content")
            if piece:
                content.append(str(piece))
                on_delta(str(piece))
            for tc in delta.get("tool_calls") or []:
                if not isinstance(tc, dict):
                    continue
                raw_idx = tc.get("index")
                if raw_idx is not None:
                    idx = int(raw_idx)
                    next_tool_index = max(next_tool_index, idx + 1)
                else:
                    tc_id = str(tc.get("id") or "")
                    if tc_id and (
                        last_tool_index is None
                        or tool_calls_by_index.get(last_tool_index, {}).get("id") not in ("", tc_id)
                    ):
                        idx = next_tool_index
                        next_tool_index += 1
                    elif last_tool_index is not None:
                        idx = last_tool_index
                    else:
                        idx = next_tool_index
                        next_tool_index += 1
                last_tool_index = idx
                entry = tool_calls_by_index.setdefault(
                    idx,
                    {
                        "id": "",
                        "type": "function",
                        "function": {"name": "", "arguments": ""},
                    },
                )
                if tc.get("id"):
                    entry["id"] = str(tc["id"])
                if tc.get("type"):
                    entry["type"] = str(tc["type"])
                fn = tc.get("function") if isinstance(tc.get("function"), dict) else {}
                if fn.get("name"):
                    name_piece = str(fn["name"])
                    existing_name = entry["function"]["name"]
                    if not existing_name:
                        entry["function"]["name"] = name_piece
                    elif name_piece != existing_name:
                        entry["function"]["name"] += name_piece
                if fn.get("arguments"):
                    entry["function"]["arguments"] += str(fn["arguments"])
                if argument_stream is not None:
                    argument_stream.update(
                        idx, entry["function"]["name"], entry["function"]["arguments"]
                    )
            # Reasoning streams on its own delta field. Kept apart from the text
            # twice over: it never reaches ``on_delta``, because a reader
            # following the turn is owed the answer and not the deliberation;
            # and it never joins ``content``, because an empty completion is how
            # a runaway is recognised, and folding its thinking into the text
            # would make every runaway look like a model that answered at length.
            for key in REASONING_KEYS:
                thought = delta.get(key)
                if isinstance(thought, str) and thought:
                    reasoning.append(thought)
            if choice.get("finish_reason"):
                finish_reason = choice["finish_reason"]
    text = "".join(content)
    message: dict = {"role": role, "content": text}
    if tool_calls_by_index:
        message["tool_calls"] = [
            tool_calls_by_index[idx] for idx in sorted(tool_calls_by_index)
        ]
    if reasoning:
        message["reasoning"] = "".join(reasoning)
    payload: dict = {
        "choices": [
            {
                "index": 0,
                "finish_reason": finish_reason,
                "message": message,
            }
        ]
    }
    if usage:
        payload["usage"] = usage
    return payload, text.encode("utf-8")


def _retryable_provider_error(code: object, detail: str) -> bool:
    """True when an in-band provider error is worth another attempt.

    An aggregator reports an upstream failure inside an HTTP 200 body, and its
    numeric code is not a reliable signal on its own: the same ``502`` covers
    both "the upstream is momentarily out of capacity" and "your request is
    invalid", and retrying the latter burns the budget three times for an
    identical answer. So a numeric code additionally has to read as transient,
    while a symbolic code is specific enough to trust by itself.
    """
    if isinstance(code, bool):
        return False
    text = str(code or "").strip().lower()
    if isinstance(code, int) or text.isdigit():
        numeric = code if isinstance(code, int) else int(text)
        return numeric in RETRYABLE_HTTP_CODES and _transient_provider_detail(detail)
    return bool(text) and text in RETRYABLE_PROVIDER_CODES


def _is_rate_limit_error(code: object) -> bool:
    """Recognize both HTTP-style and aggregator rate-limit error codes."""
    if isinstance(code, bool):
        return False
    text = str(code or "").strip().lower()
    return text == "429" or text in {"rate_limit_exceeded", "rate_limited"}


def _transient_provider_detail(detail: str) -> bool:
    """True when an error message describes a condition that may clear."""
    text = str(detail or "").lower()
    return any(marker in text for marker in TRANSIENT_PROVIDER_MARKERS)


def _retry_after_header(headers: object) -> str | None:
    """Read ``Retry-After`` off a successful response that carried an error."""
    getter = getattr(headers, "get", None)
    if getter is None:
        return None
    try:
        value = getter("Retry-After")
    except Exception:
        return None
    return str(value) if value else None


def _finish_attempt(attempt: dict, started: float) -> None:
    attempt["finished_at"] = debug_store.utcnow()
    attempt["duration_ms"] = max(0, round((time.monotonic() - started) * 1000, 3))


def _wait_before_retry(attempt: int, retry_after: str | None = None) -> float:
    delay = min(0.25 * (2 ** attempt), MAX_RETRY_DELAY)
    if retry_after:
        try:
            delay = min(max(delay, float(retry_after)), MAX_RETRY_DELAY)
        except ValueError:
            pass
    time.sleep(delay)
    return delay


def _read_http_error(error: urllib.error.HTTPError) -> tuple[bytes, object, str]:
    try:
        raw = error.read()
    except Exception:
        raw = b""
    text = raw.decode("utf-8", errors="replace")
    try:
        body: object = json.loads(text) if text else {}
    except json.JSONDecodeError:
        body = {"text": text}
    error_body = body.get("error", {}) if isinstance(body, dict) else {}
    message = error_body.get("message") if isinstance(error_body, dict) else None
    error_type = ((error_body.get("metadata") or {}).get("error_type")
                  if isinstance(error_body, dict) else None)
    detail = f"{message} ({error_type})" if message and error_type else str(message or text.strip() or error.reason or "unknown error")
    return raw, body, detail


def _error_detail(error: urllib.error.HTTPError) -> str:
    try:
        text = error.read().decode("utf-8")
        body = json.loads(text)
        error_body = body.get("error", {})
        message = error_body.get("message")
        error_type = (error_body.get("metadata") or {}).get("error_type")
        if message:
            if error_type:
                return f"{message} ({error_type})"
            return str(message)
    except json.JSONDecodeError:
        if text.strip():
            return text.strip()
    except Exception:  # pragma: no cover - best-effort error extraction
        pass
    return error.reason or "unknown error"


#: Phrases an OpenAI-compatible server uses when the model it was asked for is
#: the problem. The LM Studio hint below is offered only when one is present:
#: offered on every 400, it once told an auditor a model "was not accepted"
#: when the model had answered and refused one parameter, and on a 404 when the
#: route, not the model, was missing.
MODEL_REJECTION_MARKERS = (
    "model not found",
    "not loaded",
    "no models",
    "does not exist",
    "unknown model",
    "invalid model",
)


def _names_model_problem(detail: str) -> bool:
    text = detail.lower()
    return "model" in text and any(marker in text for marker in MODEL_REJECTION_MARKERS)


def _http_error_hint(
    settings: LLMSettings,
    error: urllib.error.HTTPError,
    detail: str = "",
    *,
    endpoint: str = "",
) -> str:
    if endpoint.endswith("/responses") and error.code in {404, 405}:
        return (
            f"The endpoint {settings.base_url} does not serve /responses, where "
            "LLM_TOOLS_API=responses sends requests that use tools. Use an "
            "endpoint that serves it, or set LLM_TOOLS_API=chat."
        )
    if (
        settings.backend == "lmstudio"
        and error.code in {400, 404, 503}
        and _names_model_problem(detail)
    ):
        return (
            f"LM Studio is running at {settings.base_url}, but model "
            f"'{settings.model or '<blank>'}' was not accepted. Choose the "
            "model identifier shown by LM Studio in Assistant settings, or "
            "load the model in the local server."
        )

    if settings.backend != "openrouter":
        return ""

    if error.code == 429:
        retry_after = error.headers.get("Retry-After") if error.headers else None
        retry = f" Retry after {retry_after} seconds." if retry_after else ""
        return (
            f"OpenRouter is rate limiting model '{settings.model}'.{retry} "
            "Try again later, choose a different model in Assistant settings, "
            "or check the key's credits/rate limits at "
            "https://openrouter.ai/settings/keys."
        )
    if error.code == 402:
        return (
            "OpenRouter reports insufficient credits for this key. Add credits "
            "or use a key/model with available quota."
        )
    if error.code == 503:
        return (
            f"OpenRouter could not find an available provider for '{settings.model}'. "
            "Try again later or choose a different model in Assistant settings."
        )
    return ""
