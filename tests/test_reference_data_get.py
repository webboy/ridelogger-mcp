"""reference_data_get filters cached catalog rows for ChatGPT ID lookup."""

from __future__ import annotations

from typing import get_args

from ridelogger_mcp.reference_cache import (
    _rows_from_payload,
    filter_reference_rows,
    row_matches_query,
)
from ridelogger_mcp.reference_paths import REFERENCE_PATHS
from ridelogger_mcp.tools.reference import ReferenceDataset


def test_reference_dataset_literal_matches_paths() -> None:
    assert set(get_args(ReferenceDataset)) == set(REFERENCE_PATHS)
    assert "vehicle_models" in REFERENCE_PATHS


def test_rows_from_payload_unwraps_data_envelope() -> None:
    payload = {"data": [{"id": 1, "name": "Claas"}, {"id": 2, "name": "John Deere"}]}
    rows = _rows_from_payload(payload)
    assert [r["name"] for r in rows] == ["Claas", "John Deere"]


def test_rows_from_payload_unwraps_id_keyed_catalog() -> None:
    payload = {
        "data": {
            "2": {"id": 2, "name": "Dizel"},
            "1": {"id": 1, "name": "Benzin"},
        },
        "time": 1,
        "code": 200,
        "version": "1.35.0",
    }
    rows = _rows_from_payload(payload)
    assert [r["name"] for r in rows] == ["Benzin", "Dizel"]


def test_rows_from_payload_unwraps_nested_id_keyed_catalog() -> None:
    payload = {"data": {"data": {"1": {"id": 1, "name": "Automobil"}}}}
    rows = _rows_from_payload(payload)
    assert rows == [{"id": 1, "name": "Automobil"}]


def test_row_matches_query_on_name() -> None:
    row = {"id": 10, "name": "Claas"}
    assert row_matches_query(row, "claas")
    assert row_matches_query(row, "CLAA")
    assert not row_matches_query(row, "Fendt")


def test_row_matches_query_english_aliases_for_localized_catalogs() -> None:
    diesel = {"id": 2, "name": "Dizel"}
    combine = {"id": 5, "name": "Kombajn"}
    car = {"id": 1, "name": "Automobil"}
    assert row_matches_query(diesel, "diesel", dataset="fuel_types")
    assert row_matches_query(combine, "combine", dataset="vehicle_types")
    assert row_matches_query(car, "car", dataset="vehicle_types")
    assert not row_matches_query(diesel, "diesel")
    assert not row_matches_query(diesel, "petrol", dataset="fuel_types")


def test_cache_rows_filters_makes() -> None:
    from ridelogger_mcp.reference_cache import ReferenceCache

    cache = object.__new__(ReferenceCache)
    cache._data = {
        "vehicle_makes": {
            "data": [
                {"id": 1, "name": "Toyota"},
                {"id": 2, "name": "Claas"},
            ]
        }
    }
    rows = [r for r in cache.rows("vehicle_makes") if row_matches_query(r, "Claas")]
    assert rows == [{"id": 2, "name": "Claas"}]


def test_cache_rows_unwraps_fuel_types_dict() -> None:
    from ridelogger_mcp.reference_cache import ReferenceCache

    cache = object.__new__(ReferenceCache)
    cache._data = {
        "fuel_types": {
            "data": {
                "1": {"id": 1, "name": "Benzin"},
                "2": {"id": 2, "name": "Dizel"},
            }
        }
    }
    rows = cache.rows("fuel_types")
    assert [r["id"] for r in rows] == [1, 2]


def test_filter_vehicle_models_by_make_and_query() -> None:
    rows = [
        {"id": 2630, "name": "Corsa", "vehicle_make_id": 101, "vehicle_type_id": 1},
        {"id": 10, "name": "Corsa", "vehicle_make_id": 9, "vehicle_type_id": 1},
        {"id": 3723, "name": "Adam", "vehicle_make_id": 101, "vehicle_type_id": 1},
        {"id": 99, "name": "Corsa Van", "vehicle_make_id": 101, "vehicle_type_id": 3},
    ]
    matched = filter_reference_rows(
        rows,
        dataset="vehicle_models",
        q="Corsa",
        vehicle_make_id=101,
        vehicle_type_id=1,
    )
    assert matched == [{"id": 2630, "name": "Corsa", "vehicle_make_id": 101, "vehicle_type_id": 1}]


def test_cache_rows_unknown_dataset_raises() -> None:
    from ridelogger_mcp.reference_cache import ReferenceCache

    cache = object.__new__(ReferenceCache)
    cache._data = {}
    try:
        cache.rows("not_a_dataset")
        raise AssertionError("expected KeyError")
    except KeyError as exc:
        assert "Unknown reference dataset" in str(exc)
