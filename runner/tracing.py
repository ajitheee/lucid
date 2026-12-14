"""traceroot tracing (plan 4.5). Every run is one trace; every step, model call and guard check a span.

traceroot is OpenTelemetry-based: spans opened here with its tracer go to traceroot, and the
OpenAI integration adds the model's input and output as LLM spans under each step. Failed runs
are tagged "failed:<check>" so traces group by failure type.

With no TRACEROOT_API_KEY everything here does nothing, and runs link to their local record.
"""
from __future__ import annotations

import asyncio
import json
import os
import urllib.error
import urllib.request
from contextlib import contextmanager
from typing import Any, Iterable, Iterator, Optional

from opentelemetry import trace as otel

DEFAULT_HOST = "https://app.traceroot.ai"
_state: dict[str, Any] = {"enabled": False}


def init() -> bool:
    """Start tracing if TRACEROOT_API_KEY is set. Safe to call more than once."""
    if _state["enabled"]:
        return True
    if not os.environ.get("TRACEROOT_API_KEY", "").strip():
        return False
    import traceroot
    from traceroot import Integration

    traceroot.initialize(integrations=[Integration.OPENAI])
    _state["enabled"] = True
    return True


def enabled() -> bool:
    return _state["enabled"]


@contextmanager
def span(name: str, kind: str = "span", *, input: Any = None, **metadata: Any) -> Iterator[Optional[otel.Span]]:
    """A span under the current one. kind: "agent", "tool", "llm" or "span" (traceroot's span types)."""
    if not _state["enabled"]:
        yield None
        return
    from traceroot import update_current_span
    from traceroot.constants import TRACEROOT_TRACER_NAME
    from traceroot.span_attributes import SpanAttributes

    with otel.get_tracer(TRACEROOT_TRACER_NAME).start_as_current_span(name) as current:
        current.set_attribute(SpanAttributes.SPAN_TYPE, kind)
        if input is not None or metadata:
            update_current_span(input=input, metadata=metadata or None)
        yield current


def record(*, output: Any = None, **metadata: Any) -> None:
    """Add output or metadata to the current span."""
    if _state["enabled"]:
        from traceroot import update_current_span

        update_current_span(output=output, metadata=metadata or None)


def mark_failed(reason: str) -> None:
    if _state["enabled"]:
        otel.get_current_span().set_status(otel.Status(otel.StatusCode.ERROR, reason))


def tag_trace(tags: Iterable[str], **metadata: Any) -> None:
    if _state["enabled"]:
        from traceroot import update_current_trace

        update_current_trace(tags=list(tags), metadata=metadata or None)


def current_trace_id() -> Optional[str]:
    if not _state["enabled"]:
        return None
    from traceroot import get_current_trace_id

    return get_current_trace_id()


def flush() -> None:
    if _state["enabled"]:
        import traceroot

        traceroot.flush()


# --- links ------------------------------------------------------------------------------------


def _get(path: str) -> dict:
    host = os.environ.get("TRACEROOT_HOST_URL", DEFAULT_HOST).rstrip("/")
    request = urllib.request.Request(host + path, headers={"Authorization": f"Bearer {os.environ['TRACEROOT_API_KEY']}"})
    with urllib.request.urlopen(request, timeout=20) as response:
        return json.loads(response.read())


def step_pages(trace_id: str) -> dict[int, str]:
    """step number -> the page the agent saw at that step, read back from the run's trace."""
    if not os.environ.get("TRACEROOT_API_KEY", "").strip() or not trace_id:
        return {}
    try:
        found = _get(f"/api/v1/public/traces/{trace_id}?fields=full")
    except (urllib.error.URLError, OSError, ValueError):
        return {}
    pages: dict[int, str] = {}
    for item in found.get("spans") or []:
        name = item.get("name") or ""
        if not name.startswith("step ") or not name[5:].split(":")[0].isdigit():
            continue
        metadata = item.get("metadata") or {}
        if isinstance(metadata, str):
            try:
                metadata = json.loads(metadata)
            except ValueError:
                continue
        if isinstance(metadata, dict) and metadata.get("page"):
            pages[int(name[5:].split(":")[0])] = metadata["page"]
    return pages


def _link_from_project(trace_id: str) -> Optional[str]:
    """The link built from the project id, in the form traceroot's trace_url fields take."""
    try:
        who = _state.get("whoami") or _get("/api/v1/public/whoami")
    except (urllib.error.URLError, OSError, ValueError):
        return None
    _state["whoami"] = who
    return f"{who['ui_base_url'].rstrip('/')}/projects/{who['project_id']}/traces?traceId={trace_id}"


async def trace_links(trace_ids: Iterable[str], wait_s: float = 30.0) -> dict[str, str]:
    """trace id -> link in traceroot's web app. Call flush() first. Traces show up a few seconds
    after flushing, so each one is asked for until it appears or wait_s runs out."""
    if not _state["enabled"]:
        return {}
    pending = [t for t in dict.fromkeys(trace_ids) if t]
    links: dict[str, str] = {}
    loop = asyncio.get_running_loop()
    deadline = loop.time() + wait_s
    while pending and loop.time() < deadline:
        await asyncio.sleep(2)
        for trace_id in list(pending):
            try:
                found = await asyncio.to_thread(_get, f"/api/v1/public/traces/{trace_id}?fields=core")
            except urllib.error.HTTPError as e:
                if e.code == 404:
                    continue  # not ingested yet
                break
            except (urllib.error.URLError, OSError, ValueError):
                break
            if found.get("trace_url"):
                links[trace_id] = found["trace_url"]
                pending.remove(trace_id)
    for trace_id in pending:  # not visible yet: link it anyway, it opens once ingested
        link = await asyncio.to_thread(_link_from_project, trace_id)
        if link:
            links[trace_id] = link
    return links
