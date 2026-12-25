"""Deterministic _totals on MCP log list responses."""

from ridelogger_mcp.list_totals import build_list_totals
from ridelogger_mcp.tools.common import MONEY_LOGS_HINT, tool_success


def test_money_hint_points_at_converted_total_and_list_totals():
    assert "converted_total" in MONEY_LOGS_HINT
    assert "_totals" in MONEY_LOGS_HINT
    assert "auth_me" not in MONEY_LOGS_HINT
    assert "exchange `value`" not in MONEY_LOGS_HINT


def test_tool_success_attaches_totals_to_fuel_list():
    payload = {
        "data": [
            {
                "id": 3,
                "date": "2026-12-01",
                "converted_total": "50.00",
                "unit": "31.51",
                "mileage": 14817,
                "fuel_type_id": 1,
                "email": "hidden@example.com",
            },
            {
                "id": 2,
                "date": "2026-06-01",
                "converted_total": "60.00",
                "unit": "40.00",
                "mileage": 12000,
                "fuel_type_id": 1,
            },
            {
                "id": 1,
                "date": "2026-01-01",
                "converted_total": "40.00",
                "unit": "35.00",
                "mileage": 10000,
                "fuel_type_id": 1,
            },
        ],
        "pagination": {"total": 3, "count": 3, "total_pages": 1},
    }
    result = tool_success(payload)
    totals = result["data"]["_totals"]
    assert totals["liters"] == "106.51"
    assert totals["converted_total_sum"] == "150.00"
    assert totals["consumption_per_100"] == "1.56"
    assert "email" not in result["data"]["data"][0]


def test_tool_success_does_not_attach_totals_to_vehicle_list():
    result = tool_success(
        {
            "data": [
                {"id": 1, "display_name": "Golf", "vehicle_type_id": 1},
            ]
        }
    )
    assert "_totals" not in result["data"]


def test_service_year_split_matches_row_sum():
    totals = build_list_totals(
        [
            {"id": 1, "date": "2025-12-01", "converted_total": "10.00", "service_type_id": 1},
            {"id": 2, "date": "2026-01-01", "converted_total": "15.50", "service_type_id": 1},
        ]
    )
    assert totals["converted_total_sum"] == "25.50"
    assert totals["by_year"]["2025"]["converted_total_sum"] == "10.00"
    assert totals["by_year"]["2026"]["converted_total_sum"] == "15.50"
