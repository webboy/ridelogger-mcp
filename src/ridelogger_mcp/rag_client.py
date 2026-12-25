"""HMAC client for ridelogger-rag search and facts.

MCP is the only caller that should use consumer ``mcp``. The model never
supplies user_id; callers pass the id taken from ``GET /auth/me``.
"""

from __future__ import annotations

import hashlib
import hmac
import json
import logging
import time
import uuid
from typing import Any

import httpx

from ridelogger_mcp.config import Settings

logger = logging.getLogger(__name__)

_SIG_VERSION = "v1"


def rag_configured(settings: Settings) -> bool:
    return bool(
        settings.rag_base_url.strip()
        and settings.rag_signing_key_id.strip()
        and settings.rag_signing_secret.strip()
    )


def _sign_headers(settings: Settings, *, method: str, path: str, raw_body: str) -> dict[str, str]:
    ts = str(int(time.time()))
    nonce = str(uuid.uuid4())
    content_sha = hashlib.sha256(raw_body.encode("utf-8")).hexdigest().lower()
    canonical = "\n".join(
        [method.upper(), path, ts, nonce, content_sha]
    ).encode("utf-8")
    secret = settings.rag_signing_secret.strip().encode("utf-8")
    sig_hex = hmac.new(secret, canonical, hashlib.sha256).hexdigest()
    code = settings.rag_signing_consumer.strip() or "mcp"
    return {
        "X-Api-Consumer": code,
        "X-Api-Key-Id": settings.rag_signing_key_id.strip(),
        "X-Api-Timestamp": ts,
        "X-Api-Nonce": nonce,
        "X-Api-Content-SHA256": content_sha,
        "X-Api-Signature": f"{_SIG_VERSION}={sig_hex}",
        "Accept": "application/json",
        "Content-Type": "application/json",
    }


async def rag_post(settings: Settings, path: str, payload: dict[str, Any]) -> dict[str, Any] | None:
    if not rag_configured(settings):
        return None
    raw = json.dumps(payload, ensure_ascii=False)
    headers = _sign_headers(settings, method="POST", path=path, raw_body=raw)
    url = f"{settings.rag_base_url.strip().rstrip('/')}{path}"
    try:
        async with httpx.AsyncClient(timeout=90.0) as client:
            resp = await client.post(url, content=raw.encode("utf-8"), headers=headers)
        if resp.status_code >= 400:
            logger.warning("RAG HTTP error path=%s status=%s body=%s", path, resp.status_code, resp.text[:300])
            return None
        parsed = resp.json()
        return parsed if isinstance(parsed, dict) else None
    except Exception as exc:
        logger.warning("RAG request failed path=%s err=%s", path, str(exc)[:200])
        return None


def clamp_top_k(top_k: int | None, *, default: int = 8, lo: int = 1, hi: int = 24) -> int:
    if top_k is None:
        return default
    try:
        value = int(top_k)
    except (TypeError, ValueError):
        return default
    return max(lo, min(hi, value))


def format_hits(hits: list[dict[str, Any]]) -> tuple[str, list[dict[str, Any]]]:
    lines: list[str] = []
    citations: list[dict[str, Any]] = []
    for index, hit in enumerate(hits, 1):
        excerpt = str(hit.get("text") or "").strip()
        if not excerpt:
            continue
        cite = str(hit.get("citation") or "knowledge base")
        score = hit.get("score")
        lines.append(f"{index}. ({cite}, score={score}) {excerpt[:500]}")
        citations.append(
            {
                "citation": cite,
                "score": score,
                "excerpt": excerpt[:800],
                "source_ref_id": hit.get("source_ref_id"),
                "source_type": hit.get("source_type"),
            }
        )
    body = "\n".join(lines)
    return body, citations


def format_facts(facts: list[dict[str, Any]]) -> tuple[str, list[dict[str, Any]]]:
    lines: list[str] = []
    citations: list[dict[str, Any]] = []
    for index, fact in enumerate(facts, 1):
        concept = str(fact.get("concept_key") or "")
        number = fact.get("value_number")
        text = str(fact.get("value_text") or "").strip()
        unit = str(fact.get("unit") or "").strip()
        page = fact.get("page_number")
        parts: list[str] = []
        if number is not None:
            parts.append(str(number))
        elif text:
            parts.append(text)
        if unit:
            parts.append(unit)
        value = " ".join(parts).strip() or text or "(see quote)"
        line = f"{index}. **{concept}** — {value}"
        if page is not None:
            line += f" (page {page})"
        lines.append(line)
        citations.append(
            {
                "citation": str(fact.get("citation") or concept),
                "score": None,
                "excerpt": f"{concept}: {value}" + (f" [p.{page}]" if page is not None else ""),
                "concept_key": concept,
                "page_number": page,
            }
        )
    return "\n".join(lines), citations
