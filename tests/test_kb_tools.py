from __future__ import annotations

import asyncio
from typing import Any
from unittest.mock import AsyncMock

import pytest

from ridelogger_mcp.app import mcp
from ridelogger_mcp.config import Settings
from ridelogger_mcp.errors import UpstreamApiError
import ridelogger_mcp.state as state_mod
import ridelogger_mcp.tools.kb as kb_mod


def _settings() -> Settings:
    return Settings.model_validate(
        {
            "SK_API_URL": "http://api.test",
            "RAG_BASE_URL": "http://rag.test",
            "RAG_SIGNING_KEY_ID": "kid",
            "RAG_SIGNING_SECRET": "secret",
        }
    )


def _structured(payload: Any) -> dict[str, Any]:
    if isinstance(payload, dict):
        content = payload.get("structured_content")
        if isinstance(content, dict):
            return content
        return payload
    dumped = payload.model_dump()
    content = dumped.get("structured_content")
    return content if isinstance(content, dict) else dumped


@pytest.fixture
def kb_state(monkeypatch: pytest.MonkeyPatch):
    monkeypatch.setattr(
        "ridelogger_mcp.bearer_auth.get_http_bearer_token",
        lambda: "__stub-token__",
    )

    async def request_json(method: str, path: str, **_: Any) -> dict[str, Any]:
        if path == "/auth/me":
            return {"data": {"id": 7}}
        if path == "/vehicles/1":
            return {
                "data": {
                    "id": 1,
                    "vehicle_type_id": 1,
                    "production_year": 2019,
                    "make": {"name": "Opel"},
                    "model": {"name": "Corsa"},
                }
            }
        raise UpstreamApiError(404, "not found")

    client = AsyncMock()
    client.request_json.side_effect = request_json
    previous = getattr(state_mod, "app_state", None)
    state_mod.app_state = type("S", (), {"client": client, "settings": _settings(), "cache": None})()
    yield client
    state_mod.app_state = previous


def test_cabinet_search_uses_owned_vehicle_and_returns_snippets(kb_state, monkeypatch):
    captured: dict[str, Any] = {}

    async def fake_post(settings, path, payload):
        captured["path"] = path
        captured["payload"] = payload
        return {
            "hits": [
                {
                    "score": 0.91,
                    "text": "AU bestanden 2026-10-14",
                    "citation": "Nachweis.png",
                    "source_ref_id": 44,
                    "source_type": "vehicle_cabinet_document",
                }
            ]
        }

    monkeypatch.setattr(kb_mod, "rag_post", fake_post)
    result = _structured(
        asyncio.run(mcp.call_tool("kb_cabinet_search", {"vehicle_id": 1, "query": "AU rezultat"}))
    )
    assert result["ok"] is True
    data = result["data"]
    assert data["count"] == 1
    assert "bestanden" in data["snippets_markdown"]
    assert captured["path"] == "/retrieval/search"
    assert captured["payload"]["vehicle_id"] == 1
    assert captured["payload"]["user_id"] == 7
    assert captured["payload"]["source_types"] == ["vehicle_cabinet_document"]
    assert captured["payload"]["model_make"] == "Opel"


def test_cabinet_search_rejects_foreign_vehicle(kb_state, monkeypatch):
    called = {"rag": False}

    async def fake_post(*_args, **_kwargs):
        called["rag"] = True
        return {"hits": []}

    monkeypatch.setattr(kb_mod, "rag_post", fake_post)
    result = _structured(
        asyncio.run(mcp.call_tool("kb_cabinet_search", {"vehicle_id": 99, "query": "AU"}))
    )
    assert result["ok"] is False
    assert called["rag"] is False


def test_empty_query_does_not_call_rag(kb_state, monkeypatch):
    called = {"rag": False}

    async def fake_post(*_args, **_kwargs):
        called["rag"] = True
        return {"hits": []}

    monkeypatch.setattr(kb_mod, "rag_post", fake_post)
    result = _structured(
        asyncio.run(mcp.call_tool("kb_cabinet_search", {"vehicle_id": 1, "query": "  "}))
    )
    assert result["ok"] is False
    assert result["error"]["code"] == "query_required"
    assert called["rag"] is False


def test_model_search_loads_scope_from_vehicle(kb_state, monkeypatch):
    captured: dict[str, Any] = {}

    async def fake_post(settings, path, payload):
        captured["payload"] = payload
        return {"hits": []}

    monkeypatch.setattr(kb_mod, "rag_post", fake_post)
    result = _structured(
        asyncio.run(mcp.call_tool("kb_model_search", {"vehicle_id": 1, "query": "pritisak guma"}))
    )
    assert result["ok"] is True
    assert captured["payload"]["domains"] == ["model_knowledge"]
    assert captured["payload"]["vehicle_production_year"] == 2019
    assert captured["payload"]["model_name"] == "Corsa"


def test_rag_unavailable_does_not_call_api(kb_state):
    kb_state.request_json.side_effect = AssertionError("API should not be called")
    state_mod.app_state.settings = Settings.model_validate({"SK_API_URL": "http://api.test"})
    result = _structured(
        asyncio.run(mcp.call_tool("kb_cabinet_search", {"vehicle_id": 1, "query": "AU"}))
    )
    assert result["ok"] is False
    assert result["error"]["code"] == "rag_unavailable"


def test_facts_lookup_uses_vehicle_scope(kb_state, monkeypatch):
    captured: dict[str, Any] = {}

    async def fake_post(settings, path, payload):
        captured["path"] = path
        captured["payload"] = payload
        return {
            "facts": [
                {
                    "concept_key": "fuel.tank.total_liters",
                    "value_number": 60,
                    "unit": "L",
                    "page_number": 12,
                    "citation": "manual",
                }
            ]
        }

    monkeypatch.setattr(kb_mod, "rag_post", fake_post)
    result = _structured(
        asyncio.run(
            mcp.call_tool(
                "kb_facts_lookup",
                {"vehicle_id": 1, "query": "kapacitet rezervoara"},
            )
        )
    )
    assert result["ok"] is True
    assert captured["path"] == "/facts/search"
    assert captured["payload"]["user_id"] == 7
    assert captured["payload"]["kind"] == "vehicle_spec"
    assert "60" in result["data"]["snippets_markdown"]


def test_service_history_and_general_search_payloads(kb_state, monkeypatch):
    captured: list[dict[str, Any]] = []

    async def fake_post(settings, path, payload):
        captured.append({"path": path, "payload": payload})
        return {"hits": []}

    monkeypatch.setattr(kb_mod, "rag_post", fake_post)
    service = _structured(
        asyncio.run(
            mcp.call_tool(
                "kb_service_history_search",
                {"vehicle_id": 1, "query": "diskovi"},
            )
        )
    )
    general = _structured(
        asyncio.run(mcp.call_tool("kb_general_search", {"query": "ulje viskoznost"}))
    )
    assert service["ok"] is True
    assert general["ok"] is True
    assert captured[0]["payload"]["source_types"] == ["service_log_note"]
    assert captured[0]["payload"]["user_id"] == 7
    assert captured[1]["payload"]["domains"] == ["general_knowledge"]
    assert "user_id" not in captured[1]["payload"]


def test_cabinet_tool_description_routes_by_intent():
    tools = asyncio.run(mcp.list_tools())
    cabinet = next(tool for tool in tools if tool.name == "kb_cabinet_search")
    description = cabinet.description or ""
    assert "intent" in description
    assert "Empty service_logs_list is not a reason to skip this tool" in description
    assert "before telling the user that no such record exists" in description
    assert "not a keyword list" in description
    assert "vehicle_cabinet_list" in description
