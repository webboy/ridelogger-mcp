"""Deterministic totals for vehicle-log list tool results.

ChatGPT and other MCP clients must quote these figures instead of summing
rows. Fuel consumption matches the User PWA: exclude liters of the newest
fill, then divide by mileage span × 100.
"""

from __future__ import annotations

from decimal import ROUND_HALF_UP, Decimal, InvalidOperation
from typing import Any

_TWOPLACES = Decimal("0.01")
_LOG_ROW_KEYS = (
    "converted_total",
    "log_type",
    "fuel_type_id",
    "service_type_id",
    "expense_type_id",
    "charge_type_id",
    "unit",
    "energy",
)


def _to_decimal(value: Any) -> Decimal | None:
    if value is None or value == "":
        return None
    try:
        return Decimal(str(value))
    except (InvalidOperation, ValueError, TypeError):
        return None


def _money(value: Decimal) -> str:
    return str(value.quantize(_TWOPLACES, rounding=ROUND_HALF_UP))


def _maybe_int(value: Decimal) -> int | str:
    if value == value.to_integral_value():
        return int(value)
    return _money(value)


def _looks_like_log_row(row: dict[str, Any]) -> bool:
    return any(key in row for key in _LOG_ROW_KEYS)


def _is_fuel_row(row: dict[str, Any]) -> bool:
    log_type = row.get("log_type")
    if log_type is not None:
        return str(log_type) == "fuel"
    if row.get("energy") is not None and row.get("unit") is None:
        return False
    return row.get("unit") is not None or row.get("fuel_type_id") is not None


def _is_charge_row(row: dict[str, Any]) -> bool:
    log_type = row.get("log_type")
    if log_type is not None:
        return str(log_type) == "charge"
    return row.get("energy") is not None or row.get("charge_type_id") is not None


def _row_sort_key(row: dict[str, Any]) -> tuple[str, int]:
    date = str(row.get("date") or "")
    try:
        row_id = int(row.get("id") or 0)
    except (TypeError, ValueError):
        row_id = 0
    return (date, row_id)


def _pagination_complete(pagination: Any, count: int) -> bool:
    if not isinstance(pagination, dict):
        return True
    total = pagination.get("total")
    try:
        return int(total) <= count
    except (TypeError, ValueError):
        pass
    try:
        return int(pagination.get("total_pages")) <= 1
    except (TypeError, ValueError):
        return True


def _empty_bucket() -> dict[str, Any]:
    return {
        "count": 0,
        "converted_total_sum": Decimal("0"),
        "converted_total_missing": 0,
        "liters": Decimal("0"),
        "has_liters": False,
        "energy": Decimal("0"),
        "has_energy": False,
    }


def _add_money(bucket: dict[str, Any], converted: Decimal | None) -> None:
    bucket["count"] += 1
    if converted is None:
        bucket["converted_total_missing"] += 1
    else:
        bucket["converted_total_sum"] += converted


def _finalize_bucket(bucket: dict[str, Any]) -> dict[str, Any]:
    out: dict[str, Any] = {
        "count": bucket["count"],
        "converted_total_sum": _money(bucket["converted_total_sum"]),
        "converted_total_missing": bucket["converted_total_missing"],
    }
    if bucket["has_liters"]:
        out["liters"] = _money(bucket["liters"])
    if bucket["has_energy"]:
        out["energy"] = _money(bucket["energy"])
    return out


def _pwa_consumption(fuel_rows: list[dict[str, Any]]) -> str | None:
    if len(fuel_rows) < 2:
        return None
    mileages: list[Decimal] = []
    for row in fuel_rows:
        mileage = _to_decimal(row.get("mileage"))
        if mileage is not None:
            mileages.append(mileage)
    if len(mileages) < 2:
        return None
    span = max(mileages) - min(mileages)
    if span <= 0:
        return None
    newest = max(fuel_rows, key=_row_sort_key)
    liters = Decimal("0")
    for row in fuel_rows:
        if row is newest:
            continue
        unit = _to_decimal(row.get("unit"))
        if unit is not None:
            liters += unit
    return _money((liters / span) * Decimal("100"))


def build_list_totals(
    items: list[Any],
    *,
    pagination: Any = None,
) -> dict[str, Any]:
    """Return deterministic totals for the rows the list tool actually returned."""
    rows = [item for item in items if isinstance(item, dict)]
    converted_sum = Decimal("0")
    missing = 0
    liters = Decimal("0")
    energy = Decimal("0")
    has_liters = False
    has_energy = False
    mileages: list[Decimal] = []
    fuel_rows: list[dict[str, Any]] = []
    by_log_type: dict[str, dict[str, Any]] = {}
    by_year: dict[str, dict[str, Any]] = {}

    for row in rows:
        converted = _to_decimal(row.get("converted_total"))
        if converted is None:
            missing += 1
        else:
            converted_sum += converted

        year = str(row.get("date") or "")[:4]
        if len(year) == 4 and year.isdigit():
            year_bucket = by_year.setdefault(year, _empty_bucket())
            _add_money(year_bucket, converted)

        log_type = row.get("log_type")
        type_bucket = None
        if log_type:
            type_bucket = by_log_type.setdefault(str(log_type), _empty_bucket())
            _add_money(type_bucket, converted)

        mileage = _to_decimal(row.get("mileage"))
        if mileage is not None:
            mileages.append(mileage)

        if _is_fuel_row(row):
            fuel_rows.append(row)
            unit = _to_decimal(row.get("unit"))
            if unit is not None:
                liters += unit
                has_liters = True
                if type_bucket is not None:
                    type_bucket["liters"] += unit
                    type_bucket["has_liters"] = True
                if year in by_year:
                    by_year[year]["liters"] += unit
                    by_year[year]["has_liters"] = True

        if _is_charge_row(row):
            energy_val = _to_decimal(row.get("energy"))
            if energy_val is not None:
                energy += energy_val
                has_energy = True
                if type_bucket is not None:
                    type_bucket["energy"] += energy_val
                    type_bucket["has_energy"] = True
                if year in by_year:
                    by_year[year]["energy"] += energy_val
                    by_year[year]["has_energy"] = True

    totals: dict[str, Any] = {
        "count": len(rows),
        "complete": _pagination_complete(pagination, len(rows)),
        "converted_total_sum": _money(converted_sum),
        "converted_total_missing": missing,
    }
    if has_liters:
        totals["liters"] = _money(liters)
    if has_energy:
        totals["energy"] = _money(energy)
    if mileages:
        mileage_min = min(mileages)
        mileage_max = max(mileages)
        totals["mileage_min"] = _maybe_int(mileage_min)
        totals["mileage_max"] = _maybe_int(mileage_max)
        totals["mileage_span"] = _maybe_int(mileage_max - mileage_min)

    consumption = _pwa_consumption(fuel_rows)
    if consumption is not None:
        totals["consumption_per_100"] = consumption
        totals["consumption_method"] = "exclude_newest_fill"

    if by_log_type:
        totals["by_log_type"] = {
            name: _finalize_bucket(bucket) for name, bucket in sorted(by_log_type.items())
        }
    if by_year:
        totals["by_year"] = {
            year: _finalize_bucket(bucket) for year, bucket in sorted(by_year.items())
        }
    return totals


def attach_list_totals(payload: Any, *, force: bool = False) -> Any:
    """Add ``_totals`` next to a log list without removing rows."""
    if not isinstance(payload, dict):
        return payload
    items = payload.get("data")
    if not isinstance(items, list):
        return payload
    dict_items = [item for item in items if isinstance(item, dict)]
    looks_like_logs = any(_looks_like_log_row(item) for item in dict_items)
    empty_paginated = (not items) and isinstance(payload.get("pagination"), dict)
    if not (force or looks_like_logs or empty_paginated):
        return payload
    payload["_totals"] = build_list_totals(items, pagination=payload.get("pagination"))
    return payload
