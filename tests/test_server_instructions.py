"""MCP server instructions tell the model to quote converted totals."""

from ridelogger_mcp.app import mcp


def test_server_instructions_quote_converted_totals():
    text = mcp.instructions or ""
    assert "converted_total" in text
    assert "_totals" in text
    assert "convert amounts to one currency before summing" not in text
    assert "kb_cabinet_search" in text
