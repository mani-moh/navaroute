from __future__ import annotations

# TODO (naming standardisation, Phase 2): rename this module to
# src/discovery/discovery_client.py and NemotronClient to DiscoveryClient.
# The class name is a leftover: the scheduled provider is NVIDIA-direct
# (nvidia/nemotron-3.5-super-vl-120b-a12b), not a Nemotron-only client,
# and OpenRouter is the fallback. The rename needs every import and test
# updated in the same PR (src/discovery/agent.py, tests/test_discovery.py,
# tests/test_discovery_provider.py, tests/test_nemotron_default.py —
# including patch() target strings); docs already use the canonical name
# "Daily Extended Discovery" (see docs/NAMING.md). Do not rename the
# model IDs (nvidia/nemotron-*) — those are upstream model names.


import base64
import hashlib
import json
import logging
import math
import os
import re
import threading
import time
from typing import Any, Optional

from src.discovery.state_manager import approved_public_url, bounded_image_results
from src.network import NetworkError, fetch_bytes
from src.models import SourceConfig
from src.parsers import extract_nodes_from_content

logger = logging.getLogger(__name__)

TRACE_MAX_STR = 4096
TRACE_MAX_RESPONSE_TEXT = 16384


def _write_trace_line(path: str, record: dict) -> None:
    """Append one JSONL trace record locally. Caller guarantees failures never escape."""
    payload = json.dumps(record, ensure_ascii=False, separators=(",", ":")) + "\n"
    flags = os.O_WRONLY | os.O_CREAT | os.O_APPEND
    fd = os.open(path, flags, 0o600)
    try:
        try:
            os.chmod(path, 0o600)
        except OSError:
            pass
        os.write(fd, payload.encode("utf-8"))
    finally:
        os.close(fd)


def _network_error_token(exc: NetworkError) -> str:
    """Fixed-token descriptor for logs: class names and errno ints only, never message text."""
    def part(e: BaseException) -> str:
        code = getattr(e, "errno", None)
        return f"{type(e).__name__}:{code}" if isinstance(code, int) else type(e).__name__
    token = part(exc)
    cause = exc.__cause__
    if cause is not None:
        token += ">" + part(cause)
    return token


def _redact_for_trace(value: Any) -> Any:
    """Bound every field so a trace line cannot carry unbounded payloads or credentials."""
    if isinstance(value, dict):
        return {key: _redact_for_trace(item) for key, item in value.items()}
    if isinstance(value, list):
        return [_redact_for_trace(item) for item in value]
    if isinstance(value, str):
        if len(value) > TRACE_MAX_STR:
            digest = hashlib.sha256(value.encode("utf-8", "replace")).hexdigest()
            return f"<truncated {len(value)} chars sha256={digest}>"
        return value
    if isinstance(value, (int, float, bool)) or value is None:
        return value
    return f"<{type(value).__name__}>"

DEFAULT_NVIDIA_BASE_URL = "https://integrate.api.nvidia.com/v1"
DEFAULT_OPENROUTER_BASE_URL = "https://openrouter.ai/api/v1"
DEFAULT_NEMOTRON_MODEL = "stepfun-ai/step-5-preview"
# OpenRouter is OpenAI-compatible at the same /chat/completions path.
# Default OpenRouter model, picked 2026-11-13 by the deterministic daily
# selector (workspace scripts/select_openrouter_model.py; code ranks, the
# AI only reviews the pick): NVIDIA Nemotron 3.5 Super VL (free) — $0 per
# token, 1M context, text+image+video input, structured outputs, and
# verified answering plain API calls 7/7 days (independent daily tracker).
# It covers all four discovery jobs (text extraction, judging, queries,
# vision/OCR) in one model. Free-tier limits: 20 req/min, 1,000 req/day
# on this account ($10+ credits bought). stepfun-ai/step-5-preview is
# NVIDIA-only and is never sent to OpenRouter.
DEFAULT_OPENROUTER_MODEL = "nvidia/nemotron-3.5-super-vl:free"
# OpenRouter's free router: picks an available free model for the request
# (and filters for features the request needs, e.g. image understanding).
# It is the first fallback for both text and vision calls, with NVIDIA
# :free models after it (see below). It is NOT gated the way
# thinkingmachines/* :free models are (agentic harnesses only).
OPENROUTER_FREE_ROUTER = "openrouter/free"
APPROVED_BASE_URLS = {
    "nvidia": DEFAULT_NVIDIA_BASE_URL,
    "openrouter": DEFAULT_OPENROUTER_BASE_URL,
}
# NVIDIA :free fallbacks, tried after the free router, best to worst.
# Super VL first per John's call (2026-12-11): it is the fallback when
# the MiniMax primary drops. It is a vision-language model, so it
# heads both chains. On OpenRouter it is also the default primary, so
# the chain dedupe drops it there and those chains are unchanged.
# Ranked 2026-11-14 with the deterministic daily selector's own scoring
# (workspace scripts/select_openrouter_model.py) over the live OpenRouter
# catalog + the independent tracker (all three answered 7/7 days):
#   text jobs (no vision bonus): Ultra 550B 109.4 > Nano Omni 85.0 >
#   Lightning 76.0 — Ultra first (reasoning_effort, 1M context), then
#   Nano Omni (30B, fastest at 0.8s median), then Lightning (1M context).
# Vision jobs: Super VL and Nano Omni take image input. The router
# stays first in both lists: it filters for the features the request
# needs (e.g. image understanding, structured outputs).
NVIDIA_TEXT_FALLBACK_MODELS = [
    "nvidia/nemotron-3.5-super-vl:free",
    "nvidia/nemotron-3-ultra-550b-a55b:free",
    "nvidia/nemotron-3-nano-omni-30b-a3b-reasoning:free",
    "nvidia/nemotron-3.5-lightning:free",
]
NVIDIA_VISION_FALLBACK_MODELS = [
    "nvidia/nemotron-3.5-super-vl:free",
    "nvidia/nemotron-3-nano-omni-30b-a3b-reasoning:free",
]
VISION_FALLBACK_MODELS = [
    OPENROUTER_FREE_ROUTER,
    *NVIDIA_VISION_FALLBACK_MODELS,
]
TEXT_FALLBACK_MODELS = [
    OPENROUTER_FREE_ROUTER,
    *NVIDIA_TEXT_FALLBACK_MODELS,
]
# Every NVIDIA fallback model, for payload shaping in _call_api_on_provider.
_NVIDIA_FALLBACK_MODELS = frozenset(NVIDIA_TEXT_FALLBACK_MODELS) | frozenset(NVIDIA_VISION_FALLBACK_MODELS)
# OpenRouter model IDs mapped to their NVIDIA direct
# (integrate.api.nvidia.com) IDs, for the cross-provider fallback in
# _call_api. Verified 2026-11-15 against NVIDIA's own LLM API docs
# (docs.api.nvidia.com/nim/reference/llm-apis, updated 2026-10-23) and an
# independent free-tier probe (2026-11-12): the OpenRouter :free suffix is
# dropped, and Lightning gains its 30b-a3b size tag. Super VL
# (nvidia/nemotron-3.5-super-vl-120b-a12b) is a vision-language model
# (text, image and video in, text out), so the vision chain maps too.
# openrouter/free has no NVIDIA-direct equivalent and is skipped when
# mapping. step-5-preview is already a NVIDIA-direct ID and maps to
# itself. A stale ID here costs one 404 per model at most: a 404 is
# fallback-worthy and the chain moves on to the next mapped model.
OPENROUTER_TO_NVIDIA_DIRECT_MODELS = {
    "nvidia/nemotron-3.5-super-vl:free": "nvidia/nemotron-3.5-super-vl-120b-a12b",
    "nvidia/nemotron-3-ultra-550b-a55b:free": "nvidia/nemotron-3-ultra-550b-a55b",
    "nvidia/nemotron-3-nano-omni-30b-a3b-reasoning:free": "nvidia/nemotron-3-nano-omni-30b-a3b-reasoning",
    "nvidia/nemotron-3.5-lightning:free": "nvidia/nemotron-3.5-lightning-30b-a3b",
    "stepfun-ai/step-5-preview": "stepfun-ai/step-5-preview",
}


def _map_models_to_nvidia_direct(models: list[str]) -> list[str]:
    """Map OpenRouter model IDs to NVIDIA-direct IDs, preserving order.

    Unmapped IDs (the free router, or an explicit model override with no
    NVIDIA-direct twin) are dropped. IDs that are already NVIDIA-direct
    pass through unchanged, so an already-mapped chain can be mapped
    again safely. Returns [] when nothing maps, in which case the
    caller must not attempt a cross-provider fallback.
    """
    direct_ids = frozenset(OPENROUTER_TO_NVIDIA_DIRECT_MODELS.values())
    mapped: list[str] = []
    for model in models:
        nvidia_id = OPENROUTER_TO_NVIDIA_DIRECT_MODELS.get(model)
        if nvidia_id is None and model in direct_ids:
            nvidia_id = model
        if nvidia_id is not None and nvidia_id not in mapped:
            mapped.append(nvidia_id)
    return mapped


def _download_image_as_data_uri(image_url: str, timeout: float = 12, deadline: float | None = None) -> str:
    """Only checked, complete image bytes may be sent to NIM, never a remote fallback."""
    try:
        image_url = approved_public_url(image_url)
        if not image_url.startswith(("http://", "https://")):
            return ""
        status, raw = fetch_bytes(image_url, timeout=timeout, max_bytes=2 * 1024 * 1024,
                                  deadline=deadline, headers={"User-Agent": "NavaRoute-Discovery"})
        if not 200 <= status < 300:
            return ""
        if raw.startswith(b"\x89PNG\r\n\x1a\n"):
            mime = "image/png"
        elif raw.startswith(b"\xff\xd8\xff"):
            mime = "image/jpeg"
        elif raw.startswith(b"RIFF") and b"WEBP" in raw[:16]:
            mime = "image/webp"
        else:
            return ""

        b64 = base64.b64encode(raw).decode("ascii")
        return f"data:{mime};base64,{b64}"
    except (NetworkError, ValueError):
        return ""


def _extract_text_content(res: Any) -> Optional[str]:
    """Best-effort assistant text from a chat-completions response dict.

    Returns None when the response carries no usable text: no choices, a
    choice without a message, null/non-string content, or a content parts
    list with no text parts. A parts list (OpenAI-compatible shape) is
    joined from its text parts. An empty string is returned as-is; callers
    decide whether blank text counts as usable.
    """
    if not isinstance(res, dict):
        return None
    choices = res.get("choices")
    if not isinstance(choices, list) or not choices:
        return None
    choice = choices[0]
    if not isinstance(choice, dict):
        return None
    message = choice.get("message")
    if not isinstance(message, dict):
        return None
    content = message.get("content")
    if isinstance(content, str):
        return content
    if isinstance(content, list):
        parts = [
            part.get("text")
            for part in content
            if isinstance(part, dict) and part.get("type") == "text" and isinstance(part.get("text"), str)
        ]
        return "".join(parts)
    return None


def _has_usable_text(res: Any) -> bool:
    """True when a response dict carries assistant text, even an empty string.

    An empty string is a valid "no result" answer, not a failed attempt:
    the image-analysis test pins that completion("") returns "" without
    burning retries. Only missing/null/non-text content is unusable — that
    is the Nov 13 run 43469835592 failure (HTTP 200, content null).
    """
    return _extract_text_content(res) is not None


def _parse_sse_completion(body: bytes) -> Optional[dict[str, Any]]:
    """Assemble a chat-completions result dict from an SSE stream body.

    Discovery requests stream (see _call_api_on_provider): NVIDIA's edge
    proxy drops non-streaming reasoning requests that flush no bytes for
    ~60s, and the old 45s client timeout killed the rest mid-generation,
    surfacing as a synthetic HTTP 503 BrokenPipe. Streaming keeps bytes
    flowing while the model reasons. Returns None when the body is not a
    usable stream (no data chunks, or an error chunk).
    """
    try:
        text = body.decode("utf-8")
    except UnicodeError:
        return None
    content_parts: list[str] = []
    finish_reason: Any = None
    saw_chunk = False
    for line in text.splitlines():
        line = line.strip()
        if not line.startswith("data:"):
            continue
        data = line[5:].strip()
        if data == "[DONE]":
            break
        try:
            chunk = json.loads(data)
        except (ValueError, RecursionError):
            continue
        if not isinstance(chunk, dict):
            continue
        if chunk.get("error"):
            return None
        choices = chunk.get("choices")
        if not isinstance(choices, list) or not choices:
            continue
        choice = choices[0]
        if not isinstance(choice, dict):
            continue
        saw_chunk = True
        if choice.get("finish_reason") is not None:
            finish_reason = choice["finish_reason"]
        delta = choice.get("delta")
        if not isinstance(delta, dict):
            delta = choice.get("message")
        if not isinstance(delta, dict):
            continue
        content = delta.get("content")
        if isinstance(content, str):
            content_parts.append(content)
        elif isinstance(content, list):
            content_parts.extend(
                part["text"] for part in content
                if isinstance(part, dict) and part.get("type") == "text"
                and isinstance(part.get("text"), str)
            )
    if not saw_chunk:
        return None
    content: Optional[str] = "".join(content_parts)
    # Reasoning spent the whole token budget: mirror the non-streaming
    # null-content reply so the attempt retries/falls back instead of
    # returning an empty answer (Nov 13 empty-200 handling).
    if not content and finish_reason == "length":
        content = None
    return {"choices": [{"message": {"content": content},
                          "finish_reason": finish_reason}]}


def _parse_completion_body(body: bytes) -> Optional[dict[str, Any]]:
    """JSON completion dict, or an SSE stream assembled into one."""
    try:
        result = json.loads(body)
    except (ValueError, UnicodeError, RecursionError):
        result = None
    if isinstance(result, dict) and isinstance(result.get("choices"), list):
        return result
    return _parse_sse_completion(body)


class DiscoveryBudgetExceeded(RuntimeError):
    """Normal cycle stop; callers checkpoint unfinished work, not a failed source."""


class DiscoveryAPIError(RuntimeError):
    """All permitted API attempts failed; CLI/workflow callers must report failure."""


class NemotronClient:
    """Client for NVIDIA NIM / OpenRouter LLM API (OpenAI-compatible).

    Provider selection, in order: explicit ``provider`` argument, the
    ``DISCOVERY_PROVIDER`` env var (``nvidia`` / ``openrouter`` / ``auto``),
    otherwise ``auto`` — OpenRouter is the default when its key is present,
    otherwise NVIDIA. When both keys are present the other provider is kept
    as an automatic fallback: if the primary provider fails (transport,
    503 BrokenPipe, or a 404 for a model), _call_api retries once on the
    fallback provider before giving up. From OpenRouter the fallback maps
    the model list to NVIDIA-direct IDs (OPENROUTER_TO_NVIDIA_DIRECT_MODELS):
    the :free IDs do not exist on the NVIDIA direct provider, so they are
    translated first and the free router (which has no direct twin) is
    skipped. No other origin is ever accepted.
    """

    def __init__(
        self,
        api_key: Optional[str] = None,
        model: Optional[str] = None,
        base_url: Optional[str] = None,
        # Per-request ceiling, sized for the maximum token budget
        # below: 65536 tokens at the ~117 tok/s MiniMax showed in
        # run #53 is ~560s of generation, plus queueing. The old 45s
        # cap killed attempts mid-generation (deadline-timer shutdown
        # -> BrokenPipe, logged as a synthetic HTTP 503) in Dec 2026.
        # The cycle deadline still bounds total discovery time.
        timeout: int = 900,
        min_request_interval: float = 0.0,
        provider: Optional[str] = None,
    ) -> None:
        requested = (provider or os.environ.get("DISCOVERY_PROVIDER", "")).strip().lower()
        if requested not in ("", "auto", "nvidia", "openrouter"):
            raise ValueError("Invalid discovery provider")
        nvidia_key = os.environ.get("NVIDIA_API_KEY", "").strip()
        openrouter_key = os.environ.get("OPENROUTER_API_KEY", "").strip()
        if requested in ("nvidia", "openrouter"):
            self.provider = requested
        elif openrouter_key:
            self.provider = "openrouter"
        else:
            self.provider = "nvidia"
        self.fallback_provider = "openrouter" if self.provider == "nvidia" else "nvidia"
        self._provider_keys = {"nvidia": nvidia_key, "openrouter": openrouter_key}
        self.api_key = api_key if api_key is not None else self._provider_keys[self.provider]
        self.fallback_api_key = self._provider_keys[self.fallback_provider]
        if self.provider == "openrouter":
            default_model = os.environ.get("OPENROUTER_MODEL", DEFAULT_OPENROUTER_MODEL).strip() or DEFAULT_OPENROUTER_MODEL
            default_base = os.environ.get("OPENROUTER_BASE_URL", DEFAULT_OPENROUTER_BASE_URL).rstrip("/") or DEFAULT_OPENROUTER_BASE_URL
        else:
            default_model = os.environ.get("NVIDIA_MODEL", DEFAULT_NEMOTRON_MODEL).strip() or DEFAULT_NEMOTRON_MODEL
            default_base = os.environ.get("NVIDIA_BASE_URL", DEFAULT_NVIDIA_BASE_URL).rstrip("/") or DEFAULT_NVIDIA_BASE_URL
        # An explicit model stays explicit, even across a provider fallback;
        # the fallback then only runs if that model is in its fallback list.
        self.model = model if model is not None else default_model
        self.base_url = base_url.rstrip("/") if base_url is not None else default_base
        self.fallback_base_url = APPROVED_BASE_URLS[self.fallback_provider]
        if self.base_url not in APPROVED_BASE_URLS.values() or self.base_url != APPROVED_BASE_URLS[self.provider]:
            raise ValueError("Unapproved discovery API origin")
        self.timeout = timeout
        self.min_request_interval = min_request_interval
        if (isinstance(timeout, bool) or not isinstance(timeout, (int, float)) or not math.isfinite(timeout) or timeout <= 0
                or isinstance(min_request_interval, bool) or not isinstance(min_request_interval, (int, float)) or not math.isfinite(min_request_interval) or min_request_interval < 0):
            raise ValueError("Invalid NVIDIA request timing")
        self.api_requests_count = 0
        self._last_request_ts: float | None = None
        self._cycle_start_requests = 0
        self._max_attempts = 500
        self.deadline: float | None = None
        self.image_results: dict[str, str] = {}
        self._lock = threading.Lock()
        self.last_image_outcome = "retryable"

    def configure_cycle(self, *, max_attempts: int, deadline: float) -> None:
        if type(max_attempts) is not int or max_attempts <= 0 or not isinstance(deadline, (int, float)) or not math.isfinite(deadline):
            raise ValueError("Invalid discovery budget")
        self._max_attempts = max_attempts
        self._cycle_start_requests = self.api_requests_count
        self.deadline = deadline
        self._last_request_ts = None

    def _budget_remaining_unlocked(self) -> bool:
        return (self.api_requests_count - self._cycle_start_requests < self._max_attempts
                and (self.deadline is None or time.monotonic() < self.deadline))

    def budget_remaining(self) -> bool:
        with self._lock:
            return self._budget_remaining_unlocked()

    def _wait(self, seconds: float) -> None:
        if not self.budget_remaining() or (self.deadline is not None and seconds >= self.deadline - time.monotonic()):
            raise DiscoveryBudgetExceeded("Discovery budget exhausted")
        if seconds > 0:
            time.sleep(seconds)
        if not self.budget_remaining():
            raise DiscoveryBudgetExceeded("Discovery budget exhausted")

    def is_available(self) -> bool:
        """Returns True if an API key is configured for the primary provider."""
        return bool(self.api_key and self.api_key.strip())

    def _call_api_on_provider(
        self,
        provider: str,
        base_url: str,
        api_key: str,
        payload: dict[str, Any],
        max_retries: int = 3,
        fallback_models: Optional[list[str]] = None,
    ) -> Optional[dict[str, Any]]:
        """One provider's attempts. Returns a result, or raises DiscoveryAPIError.

        Sets ``self._last_failure_transport_only`` so _call_api knows whether
        a provider fallback (different host, different DNS) is worth trying.
        """
        if self.deadline is None:
            self.configure_cycle(max_attempts=500, deadline=time.monotonic() + self.timeout)
        url = f"{base_url}/chat/completions"
        headers = {
            "Authorization": f"Bearer {api_key}",
            "Content-Type": "application/json",
            "Accept": "text/event-stream",
            "User-Agent": "NavaRoute-Discovery/1.0",
        }
        if provider == "openrouter":
            headers["HTTP-Referer"] = "https://github.com/mani-moh/navaroute"
            headers["X-Title"] = "NavaRoute-Discovery"

        primary_model = payload.get("model", self.model)
        if provider == "nvidia":
            # The fallback lists are OpenRouter-shaped (openrouter/free,
            # :free IDs). Sent to NVIDIA direct unmapped they 404 in
            # ~85ms each (run #53, 2026-12-11: MiniMax primary emptied,
            # then every fallback 404'd). Map them to NVIDIA-direct IDs
            # here too, not only on the OpenRouter -> NVIDIA cross-over
            # in _call_api; the free router has no twin and is skipped.
            primary_model = OPENROUTER_TO_NVIDIA_DIRECT_MODELS.get(primary_model, primary_model)
            fallback_models = _map_models_to_nvidia_direct(list(fallback_models or []))
        models_to_try = [primary_model]
        for fm in (fallback_models or []):
            if fm not in models_to_try:
                models_to_try.append(fm)
        # Only stepfun-ai/step-5-preview is NVIDIA-only; never send it to
        # OpenRouter. (An earlier version also dropped every nvidia/* id,
        # which wrongly excluded OpenRouter-hosted Nemotron :free models —
        # including the default model itself.)
        if provider == "openrouter":
            models_to_try = [m for m in models_to_try if m != DEFAULT_NEMOTRON_MODEL]
            if not models_to_try:
                models_to_try = [DEFAULT_OPENROUTER_MODEL]

        attempted = False
        # The last HTTP 200 that carried no usable text, and whether every
        # failed attempt was that kind of empty reply. A run of only empty
        # replies degrades to an empty answer (skipped prompt) instead of
        # killing the pipeline; any real transport/HTTP failure keeps the
        # loud DiscoveryAPIError below.
        empty_result: Optional[dict[str, Any]] = None
        empty_only = True
        # Fallback-worthy unless the request itself was malformed (400).
        # Real Nov 13 log: 6x HTTP 503 BrokenPipe + 1x HTTP 404, no DNS line
        # at all. A 404 for one model must not block trying the other
        # provider, whose catalogue differs; only a 400 is provider-independent.
        fallback_worthy = False
        transport_only = True
        for cur_model in models_to_try:
            cur_payload = dict(payload)
            cur_payload["model"] = cur_model
            # reasoning_effort=high is verified only for Step 5 Preview on NVIDIA;
            # never send it to other models or to OpenRouter.
            if provider == "nvidia" and cur_model == DEFAULT_NEMOTRON_MODEL:
                cur_payload["reasoning_effort"] = "high"
            else:
                cur_payload.pop("reasoning_effort", None)
            # The free router picks a model at request time; a routed model
            # may not support the reasoning object, and a 400 there is not
            # fallback-worthy, so never send reasoning to the router.
            if cur_model == OPENROUTER_FREE_ROUTER:
                cur_payload.pop("reasoning", None)
            # The free NVIDIA models do not advertise structured_outputs,
            # so a response_format request would 400 and burn the attempt;
            # they return plain JSON text instead, which complete_json
            # already parses. Reasoning stays: they all support it.
            # Super VL is both the OpenRouter primary and the first
            # fallback; as primary it keeps response_format (the Dec 7
            # passing behaviour), stripping applies to true fallbacks.
            if (
                cur_model in _NVIDIA_FALLBACK_MODELS
                or (
                    provider == "nvidia"
                    and cur_model in OPENROUTER_TO_NVIDIA_DIRECT_MODELS.values()
                )
            ) and not (provider == "openrouter" and cur_model == primary_model):
                cur_payload.pop("response_format", None)
                if provider == "nvidia":
                    # OpenRouter-shaped reasoning object; NVIDIA direct
                    # does not take it.
                    cur_payload.pop("reasoning", None)
            # Stream every attempt: NVIDIA's edge proxy drops
            # non-streaming requests that flush no bytes while a
            # reasoning model generates (~60s idle), and a long
            # generation outlives any short client timeout. SSE chunks
            # keep the connection alive; _parse_completion_body
            # reassembles the reply. This is the Dec 2026 fix for the
            # HTTP 503 BrokenPipe discovery failures.
            cur_payload["stream"] = True
            data = json.dumps(cur_payload).encode("utf-8")
            transport_error = ""
            long_transport_failure = False
            dns_rejected = False
            for attempt in range(1, max_retries + 1):
                with self._lock:
                    wait_s = max(0, self.min_request_interval - (time.monotonic() - self._last_request_ts)) if self._last_request_ts is not None else 0
                try:
                    self._wait(wait_s)
                except DiscoveryBudgetExceeded:
                    if attempted:
                        raise DiscoveryAPIError("Discovery API attempts failed within budget") from None
                    raise
                timeout = min(self.timeout, self.deadline - time.monotonic())
                if timeout <= 0:
                    if attempted:
                        raise DiscoveryAPIError("Discovery API attempts failed within budget")
                    raise DiscoveryBudgetExceeded("Discovery budget exhausted")
                with self._lock:
                    self._last_request_ts = time.monotonic()
                    self.api_requests_count += 1
                attempted = True
                request_started = time.monotonic()
                try:
                    status, body = fetch_bytes(url, timeout=timeout,
                                               max_bytes=2 * 1024 * 1024, deadline=self.deadline,
                                               headers=headers, data=data, method="POST", authenticated=True)
                except NetworkError as exc:
                    status, body = 503, b""
                    transport_error = _network_error_token(exc)
                except ValueError as exc:
                    # fetch_bytes raises ValueError when DNS answers
                    # contain a non-public address (run #57, 2026-12-12:
                    # the fallback attempt after MiniMax's 400s silence
                    # re-resolved integrate.api.nvidia.com, got a
                    # rejected answer, and the uncaught ValueError killed
                    # the pipeline before any fallback model ran). The
                    # origin here is the approved API host, not an
                    # untrusted URL, so treat it as a transport failure
                    # and fall through: the next model re-resolves (a
                    # rejected answer is never cached), which may get a
                    # clean answer. Never retry the same model in a loop.
                    status, body = 503, b""
                    transport_error = _network_error_token(exc)
                    dns_rejected = True
                else:
                    transport_error = ""
                result: Any = None
                empty_reply = False
                if 200 <= status < 300:
                    result = _parse_completion_body(body)
                    status = 200 if result is not None else 502
                    # A 200 with no usable assistant text is a failed
                    # attempt, not a successful call. Real Nov 13 log:
                    # run 43469835592 died at _response_text:456 because
                    # OpenRouter returned HTTP 200 with null content (the
                    # model spent its token budget on reasoning and returned
                    # nothing). That raise sat outside every retry loop and
                    # killed the whole pipeline, discarding the run's work.
                    # Downgrade it to a 502 so the attempt retries with
                    # backoff and then falls back to the next model, exactly
                    # like any other bad-gateway-style failure.
                    if status == 200 and isinstance(result, dict) and not _has_usable_text(result):
                        logger.warning("Discovery API returned no usable text content (provider=%s, model=%s)", provider, cur_model)
                        empty_reply = True
                        empty_result = result
                        status = 502
                if not empty_reply:
                    empty_only = False
                trace_path = os.environ.get("NAVAROUTE_AI_TRACE_PATH", "").strip()
                if trace_path:
                    response_text = body.decode("utf-8", "replace")
                    truncated = len(response_text) > TRACE_MAX_RESPONSE_TEXT
                    record = {
                        "ts": round(time.time(), 3),
                        "request_index": self.api_requests_count,
                        "model": cur_model,
                        "attempt": attempt,
                        "status": status,
                        "duration_ms": round((time.monotonic() - request_started) * 1000.0, 1),
                        "request_bytes": len(data),
                        "response_bytes": len(body),
                        "request_sha256": hashlib.sha256(data).hexdigest(),
                        "response_sha256": hashlib.sha256(body).hexdigest(),
                        "request": _redact_for_trace(cur_payload),
                        "response_text": response_text[:TRACE_MAX_RESPONSE_TEXT] + ("<truncated>" if truncated else ""),
                    }
                    try:
                        _write_trace_line(trace_path, record)
                    except OSError:
                        logger.warning("AI trace record could not be written")
                if 200 <= status < 300 and isinstance(result, dict):
                    return result
                if not transport_error:
                    transport_only = False
                if status != 400:
                    fallback_worthy = True
                attempt_duration = time.monotonic() - request_started
                logger.warning("Discovery API attempt failed (provider=%s, HTTP %d, response_bytes=%d, request_bytes=%d, duration_ms=%d, transport_error=%s)", provider, status, len(body), len(data), round(attempt_duration * 1000.0), transport_error or "-")
                # A transport failure after a long silence is per-model,
                # not per-host: run #54 (2026-12-11) MiniMax at the
                # 65536 cap generated for ~450s with zero bytes flushed
                # (NVIDIA buffers its reasoning instead of streaming
                # it) until the edge killed the idle connection, three
                # times, and the chain aborted before any fallback got
                # a turn. Retrying the same model repeats the same
                # ~450s burn, so stop this model and fall through to
                # the next one, which may stream fine.
                if transport_error and (attempt_duration >= 60 or dns_rejected):
                    long_transport_failure = True
                    break
                if status not in (429, 500, 502, 503, 504) or attempt == max_retries:
                    break
                try:
                    self._wait(attempt * (6 if status == 429 else 2))
                except DiscoveryBudgetExceeded:
                    raise DiscoveryAPIError("Discovery API attempts failed within budget") from None
            # A fast transport failure (DNS, connect, TLS) is per-host,
            # not per-model: trying the next model on the same dead host
            # wastes budget and time. Stop this provider and let
            # _call_api try the fallback host. A long-silence transport
            # failure is per-model (see above): fall through to the
            # next model on this provider instead.
            if transport_error and not long_transport_failure:
                break
        self._last_failure_transport_only = transport_only and attempted
        self._last_failure_fallback_worthy = fallback_worthy and attempted
        if empty_only and empty_result is not None:
            # Every attempt returned HTTP 200 with no usable text. Hand the
            # empty reply back so complete()/analyze_image() degrade it to
            # an empty answer (skipped prompt) instead of failing the run.
            return empty_result
        raise DiscoveryAPIError("Discovery API attempts failed")

    def _call_api(
        self,
        payload: dict[str, Any],
        max_retries: int = 3,
        fallback_models: Optional[list[str]] = None,
    ) -> Optional[dict[str, Any]]:
        """Primary provider first, then the other provider on provider failure.

        The Nov 13 log was 6x HTTP 503 BrokenPipe + 1x HTTP 404 on NVIDIA,
        with no DNS line at all. A different host fixes both: OpenRouter
        resolves, routes and catalogues independently. Fallback runs only when
        its key is configured, only when the failure was not a malformed
        request (400), and still counts against the same API budget.
        The cross-provider fallback FROM OpenRouter maps the model list to
        NVIDIA-direct IDs (OPENROUTER_TO_NVIDIA_DIRECT_MODELS, skipping the
        free router, which has no direct twin) and strips the
        OpenRouter-shaped ``reasoning`` object and ``response_format`` from
        the payload — the NVIDIA API does not take them, and complete_json
        parses plain JSON text. If nothing in the list maps, there is no
        fallback: the primary failure stands. Added 2026-11-15 after run
        43696446561: OpenRouter returned 503 BrokenPipe + empty 200s for
        43 minutes, and the model-level fallbacks cannot help a dead host.
        """
        if not self.is_available():
            logger.warning("NemotronClient: no discovery API key is configured.")
            return None
        self._last_failure_transport_only = False
        self._last_failure_fallback_worthy = False
        try:
            return self._call_api_on_provider(
                self.provider, self.base_url, self.api_key,
                payload, max_retries=max_retries, fallback_models=fallback_models,
            )
        except DiscoveryAPIError:
            if not getattr(self, "_last_failure_fallback_worthy", False):
                raise
            if not self.fallback_api_key or not self.fallback_api_key.strip():
                raise
            if not self.budget_remaining():
                raise
            # Cross-provider fallback FROM OpenRouter to NVIDIA direct:
            # the model list is mapped to NVIDIA-direct IDs first (the
            # :free IDs do not exist there), the free router is skipped,
            # and OpenRouter-shaped fields are stripped. If nothing maps,
            # there is no fallback: the primary failure stands.
            if self.provider == "openrouter":
                mapped_models = _map_models_to_nvidia_direct(
                    [payload.get("model", self.model), *(fallback_models or [])]
                )
                if not mapped_models:
                    raise
                logger.warning("Discovery primary provider failed; trying NVIDIA direct with mapped models")
                fallback_payload = dict(payload)
                fallback_payload["model"] = mapped_models[0]
                fallback_payload.pop("reasoning", None)
                fallback_payload.pop("response_format", None)
                return self._call_api_on_provider(
                    self.fallback_provider, self.fallback_base_url, self.fallback_api_key,
                    fallback_payload, max_retries=max_retries,
                    fallback_models=mapped_models[1:],
                )
            logger.warning("Discovery primary provider failed; trying fallback provider")
            fallback_payload = dict(payload)
            if self.fallback_provider == "openrouter" and fallback_payload.get("model") == DEFAULT_NEMOTRON_MODEL:
                fallback_payload["model"] = DEFAULT_OPENROUTER_MODEL
            return self._call_api_on_provider(
                self.fallback_provider, self.fallback_base_url, self.fallback_api_key,
                fallback_payload, max_retries=max_retries, fallback_models=fallback_models,
            )

    def complete(
        self,
        prompt: str,
        system_prompt: str = "You are an autonomous intelligence agent specialized in proxy configurations, network circumvention, and Telegram subscription discovery.",
        temperature: float = 0.6,
        max_tokens: int = 2048,
        json_mode: bool = False,
    ) -> str:
        """Sends a text completion request and returns the assistant's text response."""
        if not self.is_available():
            return ""

        # Reasoning tokens share the max_tokens budget, so a reasoning
        # model needs headroom for the answer itself. NVIDIA documents
        # for Nemotron 3.5 Super VL that it can spend more than 2,048
        # tokens reasoning and then return empty content (finish_reason
        # "length"); 8192 was their recommended minimum and fixed the
        # Dec 4-5 empty-200 failures, but MiniMax M3.1 Flash spent all
        # 8192 reasoning with zero content in run #53 (2026-12-11).
        # John's call: do not restrict the agent's thinking — use the
        # maximum budget NVIDIA's API allows (65536 for MiniMax).
        # Streaming + the 900s timeout make a long generation
        # survivable; the cycle deadline bounds the total. A fallback
        # model with a lower cap 400s and the chain moves on.
        if self.provider == "openrouter":
            max_tokens = max(max_tokens, 4096)
        if self.provider == "nvidia":
            max_tokens = max(max_tokens, 65536)
        payload = {
            "model": self.model,
            "messages": [
                {"role": "system", "content": system_prompt},
                {"role": "user", "content": prompt},
            ],
            "temperature": temperature,
            "max_tokens": max_tokens,
        }
        if self.provider == "openrouter" and self.model == DEFAULT_OPENROUTER_MODEL:
            # Best reasoning: high effort on the vetted default model only.
            # (An env/explicit model override gets no reasoning object, so
            # a model without reasoning support cannot 400 here. Never sent
            # to the free router either — see _call_api_on_provider — and
            # never to NVIDIA, which uses reasoning_effort instead.)
            payload["reasoning"] = {"effort": "high"}
        if json_mode and self.provider == "openrouter" and self.model == DEFAULT_OPENROUTER_MODEL:
            # Structured output on the vetted default model only: the
            # model advertises structured_outputs, and a guaranteed JSON
            # object means a request is never burned on a malformed reply.
            # Never sent to the free router (a routed model may reject it).
            payload["response_format"] = {"type": "json_object"}

        res = self._call_api(payload, fallback_models=TEXT_FALLBACK_MODELS)
        try:
            return self._response_text(res)
        except DiscoveryAPIError:
            # _call_api already retried and fell back to the next model; a
            # reply that stays empty is a skipped prompt, not a reason to
            # kill the run. Provider outages still raise from _call_api
            # above and fail loudly, as designed.
            return ""

    @staticmethod
    def _response_text(res: Any) -> str:
        text = _extract_text_content(res)
        if text is None:
            raise DiscoveryAPIError("Invalid NVIDIA API response")
        return text.strip()

    def complete_json(
        self,
        prompt: str,
        system_prompt: str = "You are a JSON-only response agent. You must respond with valid JSON enclosed in ```json ... ``` or directly as a valid JSON object.",
        temperature: float = 0.3,
        max_tokens: int = 2048,
    ) -> Optional[Any]:
        """Sends a prompt and parses the returned JSON structure."""
        # No fallback retry here: a second attempt would burn a second
        # budget request and convert a hard API failure into a budget
        # exhaustion, which callers treat as a normal stop. Structured
        # output is only sent to the vetted default model, which
        # advertises structured_outputs, so a failure here is real.
        raw_text = self.complete(
            prompt=prompt,
            system_prompt=system_prompt,
            temperature=temperature,
            max_tokens=max_tokens,
            json_mode=True,
        )
        if not raw_text:
            return None

        # Clean markdown codeblocks
        clean_text = raw_text.strip()
        if "```json" in clean_text:
            match = re.search(r"```json\s*(.*?)\s*```", clean_text, re.DOTALL)
            if match:
                clean_text = match.group(1).strip()
        elif "```" in clean_text:
            match = re.search(r"```\s*(.*?)\s*```", clean_text, re.DOTALL)
            if match:
                clean_text = match.group(1).strip()

        try:
            return json.loads(clean_text)
        except (ValueError, RecursionError):
            # Fallback: find outer {...} or [...]
            m = re.search(r"(\{|\[).+(\}|\])", clean_text, re.DOTALL)
            if m:
                try:
                    return json.loads(m.group(0))
                except (ValueError, RecursionError):
                    pass
            logger.warning("Invalid NVIDIA JSON output")
            return None

    def analyze_image(
        self,
        image_url: str,
        prompt: str = "Extract all proxy configs (vless, vmess, trojan, ss, hysteria2) or subscription URLs visible in this image.",
        system_prompt: str = "You are a high-accuracy vision analysis agent for network configurations and QR codes.",
        # Maximum budget, same reasoning as complete(): do not
        # restrict the agent's thinking (run #53, 2026-12-11).
        max_tokens: int = 65536,
    ) -> str:
        """Sends an image (downloaded to base64 data URI when possible) to Nemotron 3.5 Super VL."""
        self.last_image_outcome = "retryable"
        if not self.is_available():
            return ""

        # Check the cache by URL before downloading: the old code fetched
        # up to 2MB and only then discovered the result was already known.
        # The content hash is still checked after the download, so the
        # same image served under a different URL reuses the result too.
        url_hash = hashlib.sha256(image_url.encode("utf-8")).hexdigest()
        if url_hash in self.image_results:
            self.last_image_outcome = "success"
            return self.image_results[url_hash]

        self._wait(0)
        prepared_url = _download_image_as_data_uri(image_url, deadline=self.deadline)
        if not prepared_url:
            return ""
        self._wait(0)
        image_hash = hashlib.sha256(prepared_url.encode("ascii")).hexdigest()
        if image_hash in self.image_results:
            # Legacy entries were keyed by the downloaded bytes; migrate
            # the hit onto the URL key so the next run skips the download.
            self.image_results[url_hash] = self.image_results[image_hash]
            self.last_image_outcome = "success"
            return self.image_results[image_hash]

        payload = {
            "model": self.model,
            "messages": [
                {"role": "system", "content": system_prompt},
                {
                    "role": "user",
                    "content": [
                        {"type": "text", "text": prompt},
                        {"type": "image_url", "image_url": {"url": prepared_url}},
                    ],
                },
            ],
            "max_tokens": max_tokens,
        }

        res = self._call_api(payload, fallback_models=VISION_FALLBACK_MODELS)
        try:
            text = self._response_text(res)
        except DiscoveryAPIError:
            # Same as complete(): a reply that stays empty after retries
            # and fallback is a skipped image, not a dead run. The outcome
            # stays "retryable" so the agent moves on from this channel.
            return ""
        if text and len(text.encode("utf-8")) <= 65536:
            self.last_image_outcome = "success"
            nodes, _ = extract_nodes_from_content(text, SourceConfig("ocr", "Public OCR", image_url))
            # Persist only canonical public configs, not raw model output.
            result_text = "\n".join(n.to_uri(include_formatted_remark=False) for n in nodes[:400])
            self.image_results[url_hash] = result_text
            self.image_results[image_hash] = result_text
            self.image_results = bounded_image_results(self.image_results)
        return text
