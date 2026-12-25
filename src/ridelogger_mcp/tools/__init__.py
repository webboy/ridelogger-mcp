"""Register all MCP tools."""

from __future__ import annotations

from fastmcp import FastMCP

from ridelogger_mcp.tools import (
    auth,
    charge_logs,
    expense_logs,
    fuel_logs,
    images,
    kb,
    plates,
    reference,
    reminders,
    service_logs,
    user,
    vehicle_cabinet,
    vehicle_logs,
    vehicles,
)


def register_all(mcp: FastMCP) -> None:
    auth.register(mcp)
    user.register(mcp)
    vehicles.register(mcp)
    plates.register(mcp)
    images.register(mcp)
    vehicle_cabinet.register(mcp)
    fuel_logs.register(mcp)
    charge_logs.register(mcp)
    service_logs.register(mcp)
    expense_logs.register(mcp)
    vehicle_logs.register(mcp)
    kb.register(mcp)
    reference.register(mcp)
    reminders.register(mcp)
