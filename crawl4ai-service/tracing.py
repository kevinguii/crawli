"""Langfuse tracing that is a no-op unless configured.

Enabled only when LANGFUSE_PUBLIC_KEY and LANGFUSE_SECRET_KEY are set AND the
langfuse package is installed (LANGFUSE_BASE_URL picks the region). Otherwise
every helper here does nothing, so tests, CI and the archived prod image never
depend on it, and a tracing error can never break extraction.

The decision is made per call, not at import: main.py loads .env after its
imports, so an import-time check would see no keys and stay off forever.

Environments: production traces use LANGFUSE_TRACING_ENVIRONMENT (default
"default"); evals/run.py sets environment="eval" per trace, so eval traffic
stays out of production cost/latency views.
"""
from __future__ import annotations

import contextlib
import functools
import inspect
import logging
import os
from typing import Any, Optional

log = logging.getLogger("crawl4ai-sidecar")

_client = None


def enabled() -> bool:
    if not (os.environ.get("LANGFUSE_PUBLIC_KEY") and os.environ.get("LANGFUSE_SECRET_KEY")):
        return False
    try:
        import langfuse  # noqa: F401
    except ImportError:
        return False
    return True


def client():
    global _client
    if _client is None:
        from langfuse import get_client

        _client = get_client()
    return _client


def observe(name: str, *, as_type: Optional[str] = None, capture_input: bool = True, capture_output: bool = True):
    """Decorator: a Langfuse observation when enabled, the plain function otherwise."""

    def deco(fn):
        traced = None

        def pick():
            nonlocal traced
            if not enabled():
                return fn
            if traced is None:
                from langfuse import observe as lf_observe

                traced = lf_observe(name=name, as_type=as_type,
                                    capture_input=capture_input, capture_output=capture_output)(fn)
            return traced

        if inspect.iscoroutinefunction(fn):
            @functools.wraps(fn)
            async def async_wrapper(*args, **kwargs):
                return await pick()(*args, **kwargs)
            return async_wrapper

        @functools.wraps(fn)
        def wrapper(*args, **kwargs):
            return pick()(*args, **kwargs)
        return wrapper

    return deco


def _safe(method: str, **kwargs) -> None:
    if not enabled():
        return
    try:
        getattr(client(), method)(**kwargs)
    except Exception as exc:  # noqa: BLE001 — tracing must never break the request
        log.debug("[tracing] %s failed: %s", method, exc)


def update_span(**kwargs) -> None:
    """input / output / metadata / level / status_message of the current span."""
    _safe("update_current_span", **kwargs)


def update_generation(**kwargs) -> None:
    """Same, plus model / usage_details / cost_details, for an LLM-call observation."""
    _safe("update_current_generation", **kwargs)


def trace_attributes(**kwargs):
    """Context manager tagging every observation created inside it (tags,
    metadata, session_id, environment, trace_name, version)."""
    if not enabled():
        return contextlib.nullcontext()
    try:
        from langfuse import propagate_attributes

        return propagate_attributes(**kwargs)
    except Exception as exc:  # noqa: BLE001
        log.debug("[tracing] propagate_attributes failed: %s", exc)
        return contextlib.nullcontext()


def current_trace_id() -> Optional[str]:
    if not enabled():
        return None
    try:
        return client().get_current_trace_id()
    except Exception:  # noqa: BLE001
        return None


def trace_url(trace_id: Optional[str]) -> Optional[str]:
    if not trace_id or not enabled():
        return None
    try:
        return client().get_trace_url(trace_id=trace_id)
    except Exception:  # noqa: BLE001
        return None


def score(trace_id: Optional[str], name: str, value: float, comment: Any = None) -> None:
    """Attach a numeric score (e.g. eval pass=1/fail=0) to a trace."""
    if trace_id:
        _safe("create_score", trace_id=trace_id, name=name, value=value, comment=comment)


def flush() -> None:
    """Send buffered spans. Call before a short-lived process exits."""
    _safe("flush")
