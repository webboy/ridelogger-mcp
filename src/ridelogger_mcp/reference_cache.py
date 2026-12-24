"""Startup + TTL reference data cache (public GET endpoints)."""

from __future__ import annotations

import asyncio
import logging
from datetime import UTC, datetime
from typing import Any

from ridelogger_mcp.api_client import ApiClient
from ridelogger_mcp.config import Settings
from ridelogger_mcp.reference_paths import REFERENCE_PATHS

logger = logging.getLogger(__name__)

_ROW_SEARCH_KEYS = ("name", "label", "slug", "code", "short_name")

# Catalog names from the API are localized (often Serbian). ChatGPT tool examples
# use English tokens such as diesel / combine, so q matching also tries aliases.
_DATASET_QUERY_ALIASES: dict[str, dict[str, tuple[str, ...]]] = {
    "fuel_types": {
        "diesel": ("dizel",),
        "dizel": ("diesel",),
        "petrol": ("benzin",),
        "gasoline": ("benzin",),
        "benzin": ("petrol", "gasoline"),
        "lpg": ("plin",),
        "plin": ("lpg",),
        "cng": ("metan",),
        "methane": ("metan",),
        "metan": ("methane", "cng"),
        "electric": ("električno", "bev"),
        "bev": ("električno", "electric"),
    },
    "vehicle_types": {
        "car": ("automobil",),
        "automobile": ("automobil",),
        "automobil": ("car",),
        "motorcycle": ("motor",),
        "motorbike": ("motor",),
        "truck": ("kamion",),
        "lorry": ("kamion",),
        "kamion": ("truck",),
        "tractor": ("traktor",),
        "traktor": ("tractor",),
        "combine": ("kombajn",),
        "harvester": ("kombajn",),
        "kombajn": ("combine", "harvester"),
        "trailer": ("prikolica",),
        "attachment": ("priključak", "prikolica"),
        "work_machine": ("radna mašina",),
        "work machine": ("radna mašina",),
    },
    "powertrain_types": {
        "ice": ("sus", "motor"),
        "hybrid": ("hibrid", "hev"),
        "hev": ("hibrid",),
        "phev": ("plug-in",),
        "electric": ("električno", "bev"),
        "bev": ("električno",),
    },
}


def _dict_rows(mapping: dict[str, Any]) -> list[dict[str, Any]]:
    rows = [row for row in mapping.values() if isinstance(row, dict)]
    if rows and all("id" in row for row in rows):
        def sort_key(row: dict[str, Any]) -> tuple[int, int | str]:
            raw = row.get("id")
            try:
                return (0, int(raw))
            except (TypeError, ValueError):
                return (1, str(raw))

        rows.sort(key=sort_key)
    return rows


def _rows_from_payload(payload: Any) -> list[dict[str, Any]]:
    """Flatten a cached API payload to row dicts.

    List catalogs (`vehicle_makes`, `vehicle_models`) use ``{"data": [ ... ]}``.
    NonDb catalogs (`fuel_types`, `vehicle_types`, …) use ``{"data": {"1": {id, name}, ...}}``.
    """
    if payload is None:
        return []
    if isinstance(payload, list):
        return [row for row in payload if isinstance(row, dict)]
    if not isinstance(payload, dict):
        return []

    inner = payload.get("data", payload)
    if isinstance(inner, list):
        return [row for row in inner if isinstance(row, dict)]
    if isinstance(inner, dict):
        nested = inner.get("data")
        if isinstance(nested, list):
            return [row for row in nested if isinstance(row, dict)]
        if isinstance(nested, dict):
            return _dict_rows(nested)
        # Envelope keys such as time/code/version are scalars; catalog maps are dict rows.
        if inner and all(isinstance(value, dict) for value in inner.values()):
            return _dict_rows(inner)
    return []


def _query_needles(query: str, dataset: str | None) -> list[str]:
    needle = query.casefold().strip()
    if not needle:
        return []
    needles = [needle]
    aliases = _DATASET_QUERY_ALIASES.get(dataset or "", {})
    for alias in aliases.get(needle, ()):
        folded = alias.casefold()
        if folded not in needles:
            needles.append(folded)
    return needles


def row_matches_query(row: dict[str, Any], query: str, dataset: str | None = None) -> bool:
    needles = _query_needles(query, dataset)
    if not needles:
        return True
    for key in _ROW_SEARCH_KEYS:
        value = row.get(key)
        if not isinstance(value, str):
            continue
        haystack = value.casefold()
        if any(needle in haystack for needle in needles):
            return True
    return False


def _row_int_field(row: dict[str, Any], field: str) -> int | None:
    try:
        return int(row.get(field))
    except (TypeError, ValueError):
        return None


def filter_reference_rows(
    rows: list[dict[str, Any]],
    *,
    dataset: str,
    q: str | None = None,
    vehicle_make_id: int | None = None,
    vehicle_type_id: int | None = None,
) -> list[dict[str, Any]]:
    """Apply catalog lookup filters used by `reference_data_get`."""
    filtered = rows
    if dataset == "vehicle_models":
        if vehicle_make_id is not None:
            want_make = int(vehicle_make_id)
            filtered = [row for row in filtered if _row_int_field(row, "vehicle_make_id") == want_make]
        if vehicle_type_id is not None:
            want_type = int(vehicle_type_id)
            filtered = [row for row in filtered if _row_int_field(row, "vehicle_type_id") == want_type]
    if q and str(q).strip():
        filtered = [row for row in filtered if row_matches_query(row, str(q), dataset=dataset)]
    return filtered


class ReferenceCache:
    def __init__(self, settings: Settings, client: ApiClient) -> None:
        self._settings = settings
        self._client = client
        self._data: dict[str, Any] = {}
        self._meta: dict[str, dict[str, Any]] = {}

    async def refresh(self) -> None:
        async def fetch_one(name: str, path: str) -> tuple[str, Any, dict[str, Any]]:
            data = await self._client.get_public_json(path)
            ep = f"{self._settings.api_base}{path}" if path.startswith("/") else f"{self._settings.api_base}/{path}"
            meta = {
                "fetched_at": datetime.now(UTC).isoformat(),
                "source_endpoint": ep,
            }
            return name, data, meta

        tasks = [fetch_one(n, p) for n, p in REFERENCE_PATHS.items()]
        results = await asyncio.gather(*tasks, return_exceptions=True)
        for res in results:
            if isinstance(res, Exception):
                logger.exception("Reference fetch failed: %s", res)
                continue
            name, data, meta = res
            self._data[name] = data
            self._meta[name] = meta
        logger.info("Reference cache loaded: %s datasets", len(self._data))

    def envelope(self, name: str) -> dict[str, Any]:
        if name not in REFERENCE_PATHS:
            raise KeyError(f"Unknown reference dataset: {name}")
        path = REFERENCE_PATHS[name]
        ep = f"{self._settings.api_base}{path}"
        return {
            "data": self._data.get(name),
            "fetched_at": self._meta.get(name, {}).get("fetched_at"),
            "ttl_seconds": self._settings.reference_cache_ttl_seconds,
            "source_endpoint": self._meta.get(name, {}).get("source_endpoint", ep),
        }

    def loaded_dataset_names(self) -> list[str]:
        return sorted(self._data.keys())

    def rows(self, name: str) -> list[dict[str, Any]]:
        """Flatten a cached dataset to a list of row dicts."""
        if name not in REFERENCE_PATHS:
            raise KeyError(f"Unknown reference dataset: {name}")
        return _rows_from_payload(self._data.get(name))

    async def refresh_loop(self) -> None:
        while True:
            try:
                await asyncio.sleep(
                    float(self._settings.reference_cache_ttl_seconds),
                )
                await self.refresh()
            except asyncio.CancelledError:
                break
            except Exception:
                logger.exception("Periodic reference refresh failed")
