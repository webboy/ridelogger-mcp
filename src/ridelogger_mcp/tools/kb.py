"""Semantic knowledge-base tools backed by ridelogger-rag.

The model supplies a query and, for vehicle-scoped tools, a vehicle_id.
user_id and model scope come from the API using the caller's JWT.
"""

from __future__ import annotations

from typing import Annotated, Any

from fastmcp import FastMCP
from pydantic import Field

from ridelogger_mcp.errors import UpstreamApiError
from ridelogger_mcp.rag_client import (
    clamp_top_k,
    format_facts,
    format_hits,
    rag_configured,
    rag_post,
)
from ridelogger_mcp.state import get_state
from ridelogger_mcp.tool_semantics import get_annotations
from ridelogger_mcp.tools.common import tool_error, tool_success, ToolToken

_ADMIN_SOURCE_TYPES = ["admin_corpus", "admin_document"]

VehicleId = Annotated[
    int,
    Field(description="Vehicle id from vehicles_list. The caller must be able to read this vehicle."),
]
SearchQuery = Annotated[
    str,
    Field(
        description=(
            "The fact to find, not a tool name. Use the user's language; add the document language "
            "when papers are likely foreign (e.g. German Nachweis / HU protocol)."
        )
    ),
]
TopK = Annotated[
    int | None,
    Field(description="Optional max snippets to return (default 8; clamped server-side)."),
]


def _unwrap(payload: Any) -> dict[str, Any]:
    if isinstance(payload, dict) and isinstance(payload.get("data"), dict):
        return payload["data"]
    if isinstance(payload, dict):
        return payload
    return {}


def _name(value: Any) -> str | None:
    if isinstance(value, dict):
        name = str(value.get("name") or "").strip()
        return name or None
    if isinstance(value, str) and value.strip():
        return value.strip()
    return None


def _failure(error: str, message: str) -> dict[str, Any]:
    return {
        "ok": False,
        "error": {"type": "knowledge_search", "code": error, "message": message},
        "data": {
            "hits": [],
            "facts": [],
            "count": 0,
            "snippets_markdown": message,
            "rag_citations": [],
            "complete": False,
        },
    }


async def _user_id(token: str) -> int:
    raw = await get_state().client.request_json("GET", "/auth/me", token=token)
    user = _unwrap(raw)
    try:
        return int(user["id"])
    except (KeyError, TypeError, ValueError) as exc:
        raise ValueError("Authenticated user id is missing.") from exc


async def _vehicle_scope(token: str, vehicle_id: int) -> dict[str, Any]:
    try:
        raw = await get_state().client.request_json(
            "GET",
            f"/vehicles/{int(vehicle_id)}",
            token=token,
        )
    except UpstreamApiError as exc:
        if exc.status_code in {403, 404}:
            raise ValueError("Vehicle is not available to this user.") from exc
        raise
    vehicle = _unwrap(raw)
    try:
        loaded_id = int(vehicle.get("id"))
    except (TypeError, ValueError):
        loaded_id = 0
    if loaded_id != int(vehicle_id):
        raise ValueError("Vehicle is not available to this user.")
    make = _name(vehicle.get("make")) or _name(vehicle.get("vehicle_make_info"))
    model = (
        _name(vehicle.get("model"))
        or _name(vehicle.get("vehicle_model_info"))
        or (str(vehicle.get("vehicle_model_label") or "").strip() or None)
    )
    type_id = vehicle.get("vehicle_type_id")
    year = vehicle.get("production_year")
    return {
        "vehicle_id": loaded_id,
        "user_id": await _user_id(token),
        "model_make": make,
        "model_name": model,
        "vehicle_type_id": int(type_id) if type_id is not None else None,
        "vehicle_production_year": int(year) if year is not None else None,
    }


def _scope_payload(scope: dict[str, Any]) -> dict[str, Any]:
    payload: dict[str, Any] = {
        "vehicle_id": scope["vehicle_id"],
        "user_id": scope["user_id"],
    }
    if scope.get("model_make"):
        payload["model_make"] = scope["model_make"]
    if scope.get("model_name"):
        payload["model_name"] = scope["model_name"]
    if scope.get("vehicle_type_id") is not None:
        payload["vehicle_type_id"] = scope["vehicle_type_id"]
    if scope.get("vehicle_production_year") is not None:
        payload["vehicle_production_year"] = scope["vehicle_production_year"]
    return payload


def _search_result(raw: dict[str, Any] | None, *, empty_message: str) -> dict[str, Any]:
    if raw is None:
        return _failure(
            "rag_unavailable",
            "Knowledge search is temporarily unavailable. Use list/get tools for structured records.",
        )
    hits = [item for item in (raw.get("hits") or []) if isinstance(item, dict)]
    markdown, citations = format_hits(hits)
    return tool_success(
        {
            "hits": hits,
            "count": len(citations),
            "snippets_markdown": markdown or empty_message,
            "rag_citations": citations,
            "complete": True,
        }
    )


def register(mcp: FastMCP) -> None:
    @mcp.tool(
        name="kb_general_search",
        annotations=get_annotations("kb_general_search"),
        description=(
            "[READ] Semantic search over global curated automotive reference text. "
            "Use for generic maintenance concepts when a vehicle-specific manual is not needed. "
            "Prefer kb_model_search when a vehicle is selected. "
            "Pass query in the user's language. Do not call for greetings or off-topic chat. "
            "Requires OAuth/Bearer authorization."
        ),
    )
    async def kb_general_search(
        query: SearchQuery,
        top_k: TopK = None,
        token: str = ToolToken,
    ) -> dict[str, Any]:
        del token
        text = (query or "").strip()
        if not text:
            return _failure("query_required", "query is required.")
        if not rag_configured(get_state().settings):
            return _failure("rag_unavailable", "Knowledge search is not configured.")
        raw = await rag_post(
            get_state().settings,
            "/retrieval/search",
            {
                "query": text,
                "domains": ["general_knowledge"],
                "source_types": _ADMIN_SOURCE_TYPES,
                "top_k": clamp_top_k(top_k),
            },
        )
        return _search_result(raw, empty_message="No matching general snippets were found.")

    @mcp.tool(
        name="kb_facts_lookup",
        annotations=get_annotations("kb_facts_lookup"),
        description=(
            "[READ] Structured facts extracted from indexed OEM manuals (vehicle_spec) and "
            "cabinet finance contracts (cabinet_finance): numeric capacities, pressures, torques, "
            "fluid specs, loan/installment amounts and dates when present. "
            "Call FIRST for quantitative handbook or finance-contract questions, before "
            "kb_model_search or kb_cabinet_search. Provide concept_keys when you know canonical keys; "
            "otherwise pass a precise query with units and topic. When facts exist, cite value + unit + page. "
            "Make/model/year come from the vehicle the user can access. "
            "Requires OAuth/Bearer authorization."
        ),
    )
    async def kb_facts_lookup(
        vehicle_id: VehicleId,
        query: Annotated[
            str | None,
            Field(
                description=(
                    "Natural-language lookup when you do not have canonical keys "
                    "(e.g. fuel tank capacity liters, cold tire pressure kPa)."
                )
            ),
        ] = None,
        concept_keys: Annotated[
            list[str] | None,
            Field(
                description=(
                    "Optional explicit taxonomy keys (e.g. fuel.tank.total_liters, "
                    "loan.last_installment.amount)."
                )
            ),
        ] = None,
        kind: Annotated[
            str,
            Field(
                description=(
                    "vehicle_spec — OEM manual numeric specs for this vehicle profile; "
                    "cabinet_finance — finance facts from this vehicle's cabinet PDFs."
                )
            ),
        ] = "vehicle_spec",
        top_k: Annotated[
            int | None,
            Field(description="Optional max rows (default 12; clamped server-side)."),
        ] = None,
        token: str = ToolToken,
    ) -> dict[str, Any]:
        try:
            keys = [str(item).strip() for item in (concept_keys or []) if str(item).strip()]
            text = (query or "").strip()
            if not text and not keys:
                return _failure("query_or_keys_required", "query or concept_keys is required.")
            if kind not in {"vehicle_spec", "cabinet_finance"}:
                return _failure("invalid_kind", "kind must be vehicle_spec or cabinet_finance.")
            if not rag_configured(get_state().settings):
                return _failure("rag_unavailable", "Knowledge search is not configured.")
            scope = await _vehicle_scope(token, vehicle_id)
            payload = _scope_payload(scope)
            payload.update(
                {
                    "kind": kind,
                    "limit": clamp_top_k(top_k, default=12, lo=1, hi=32),
                }
            )
            if keys:
                payload["concept_keys"] = keys
            elif text:
                payload["free_query"] = text
            raw = await rag_post(get_state().settings, "/facts/search", payload)
            if raw is None:
                return _failure("rag_unavailable", "Facts lookup is temporarily unavailable.")
            facts = [item for item in (raw.get("facts") or []) if isinstance(item, dict)]
            markdown, citations = format_facts(facts)
            return tool_success(
                {
                    "facts": facts,
                    "count": len(citations),
                    "snippets_markdown": markdown or "No matching structured facts were found.",
                    "rag_citations": citations,
                    "complete": True,
                }
            )
        except Exception as exc:
            return tool_error(exc)

    @mcp.tool(
        name="kb_model_search",
        annotations=get_annotations("kb_model_search"),
        description=(
            "[READ] Semantic search over model-specific manuals and curated reference scoped to "
            "this vehicle (make, model, type, production year are loaded from the vehicle, not guessed). "
            "Use for OEM specs: capacities, tire pressures, fluids, torque, procedures printed for this model. "
            "Pass query in the user's language; include tire sizes or engine codes when known. "
            "Do not use this for the user's uploaded cabinet papers, scans, certificates, or contracts — "
            "those live in kb_cabinet_search. Handbook text is not proof that THIS vehicle passed an inspection. "
            "Requires OAuth/Bearer authorization."
        ),
    )
    async def kb_model_search(
        vehicle_id: VehicleId,
        query: SearchQuery,
        top_k: TopK = None,
        token: str = ToolToken,
    ) -> dict[str, Any]:
        try:
            text = (query or "").strip()
            if not text:
                return _failure("query_required", "query is required.")
            if not rag_configured(get_state().settings):
                return _failure("rag_unavailable", "Knowledge search is not configured.")
            scope = await _vehicle_scope(token, vehicle_id)
            payload = _scope_payload(scope)
            payload.update(
                {
                    "query": text,
                    "domains": ["model_knowledge"],
                    "source_types": _ADMIN_SOURCE_TYPES,
                    "top_k": clamp_top_k(top_k),
                }
            )
            raw = await rag_post(get_state().settings, "/retrieval/search", payload)
            return _search_result(raw, empty_message="No matching manual snippets were found.")
        except Exception as exc:
            return tool_error(exc)

    @mcp.tool(
        name="kb_cabinet_search",
        annotations=get_annotations("kb_cabinet_search"),
        description=(
            "[READ] Semantic search over the indexed text of this vehicle's cabinet: "
            "user-uploaded PDFs, photos/scans, and other stored files. "
            "Use this for evidence that lives in documents, not in workshop log rows.\n"
            "Call when the user's intent is about this vehicle's stored papers or proofs, for example: "
            "whether a check was done and what the result was; what a certificate, scan, or photo says; "
            "whether proof, a date, a workshop name, a policy, a contract clause, or a registration detail exists. "
            "Illustrative intents (not a keyword list): technical inspection, exhaust/emission test, "
            "registration papers, insurance, purchase/sale papers, loan/installment contract, "
            "invoices kept in the cabinet, any uploaded scan.\n"
            "Empty service_logs_list is not a reason to skip this tool. "
            "Workshop logs and cabinet files are different stores. A missing service row does not mean "
            "the cabinet has no matching document. Call this before telling the user that no such record exists.\n"
            "Do not use this for: OEM handbook specs → kb_model_search / kb_facts_lookup; "
            "notes already written on service-log entries → kb_service_history_search; "
            "structured workshop visits/costs entered as service logs → service_logs_list / service_logs_get; "
            "filenames/titles only → vehicle_cabinet_list.\n"
            "Write query as the fact you need. If snippets are incomplete, search again with a sharper query. "
            "If search returns nothing, call vehicle_cabinet_list before saying nothing is stored. "
            "Use vehicle_cabinet_get for exact metadata. Never invent document contents. "
            "Requires OAuth/Bearer authorization."
        ),
    )
    async def kb_cabinet_search(
        vehicle_id: VehicleId,
        query: SearchQuery,
        top_k: TopK = None,
        token: str = ToolToken,
    ) -> dict[str, Any]:
        try:
            text = (query or "").strip()
            if not text:
                return _failure("query_required", "query is required.")
            if not rag_configured(get_state().settings):
                return _failure("rag_unavailable", "Knowledge search is not configured.")
            scope = await _vehicle_scope(token, vehicle_id)
            payload = _scope_payload(scope)
            payload.update(
                {
                    "query": text,
                    "domains": ["vehicle_knowledge"],
                    "source_types": ["vehicle_cabinet_document"],
                    "top_k": clamp_top_k(top_k),
                }
            )
            raw = await rag_post(get_state().settings, "/retrieval/search", payload)
            return _search_result(
                raw,
                empty_message="No matching cabinet snippets were found. Call vehicle_cabinet_list before saying nothing is stored.",
            )
        except Exception as exc:
            return tool_error(exc)

    @mcp.tool(
        name="kb_service_history_search",
        annotations=get_annotations("kb_service_history_search"),
        description=(
            "[READ] Semantic search over indexed workshop notes from this user's service logs "
            "for this vehicle (free-text note field). "
            "Use when you need fuzzy recall across past visits (parts wording, mechanic comments). "
            "For structured dates, costs, and IDs prefer service_logs_list / service_logs_get. "
            "Do not use this for cabinet PDFs, scans, or certificates — those are kb_cabinet_search. "
            "Empty service-log notes do not prove the cabinet has no matching document. "
            "Requires OAuth/Bearer authorization."
        ),
    )
    async def kb_service_history_search(
        vehicle_id: VehicleId,
        query: SearchQuery,
        top_k: TopK = None,
        token: str = ToolToken,
    ) -> dict[str, Any]:
        try:
            text = (query or "").strip()
            if not text:
                return _failure("query_required", "query is required.")
            if not rag_configured(get_state().settings):
                return _failure("rag_unavailable", "Knowledge search is not configured.")
            scope = await _vehicle_scope(token, vehicle_id)
            payload = _scope_payload(scope)
            payload.update(
                {
                    "query": text,
                    "domains": ["vehicle_knowledge"],
                    "source_types": ["service_log_note"],
                    "top_k": clamp_top_k(top_k, default=10),
                }
            )
            raw = await rag_post(get_state().settings, "/retrieval/search", payload)
            return _search_result(raw, empty_message="No matching service-note snippets were found.")
        except Exception as exc:
            return tool_error(exc)
