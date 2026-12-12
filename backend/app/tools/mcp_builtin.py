from __future__ import annotations

from typing import Any


class BuiltinMCPError(ValueError):
    pass


def execute_builtin_mcp(config: dict[str, Any], arguments: dict[str, Any]) -> Any:
    server = str(config.get("server") or config.get("server_id") or "").strip()
    tool = str(config.get("tool") or config.get("tool_name") or "").strip()
    if server != "builtin.demo":
        raise BuiltinMCPError(f"Unsupported Internal MCP server: {server or '<empty>'}")
    if tool == "echo":
        text = str(arguments.get("text") or "")
        return {"text": text, "length": len(text)}
    if tool == "sum":
        numbers = arguments.get("numbers")
        if not isinstance(numbers, list) or not all(
            isinstance(item, (int, float)) and not isinstance(item, bool) for item in numbers
        ):
            raise BuiltinMCPError("The sum tool requires an array of numbers.")
        total = sum(numbers)
        return {"numbers": numbers, "total": total, "count": len(numbers)}
    if tool == "product_lookup":
        product_id = str(arguments.get("product_id") or arguments.get("product_name") or "").strip().lower()
        catalog = {
            "a1": {"product_id": "A1", "display_name": "A1 Standard", "price": 129.0, "currency": "CNY"},
            "a3": {"product_id": "A3", "display_name": "A3 Premium", "price": 239.0, "currency": "CNY"},
        }
        item = catalog.get(product_id)
        return {"found": bool(item), **(item or {"query": product_id})}
    raise BuiltinMCPError(f"Unsupported Internal MCP tool: {tool or '<empty>'}")


def builtin_mcp_tool_names() -> list[str]:
    return ["echo", "sum", "product_lookup"]


_BUILTIN_TOOL_DEFINITIONS: list[dict[str, Any]] = [
    {
        "name": "echo",
        "description": "Reverts the text and returns its length.",
        "inputSchema": {
            "type": "object",
            "properties": {"text": {"type": "string", "description": "Text to echo"}},
            "required": ["text"],
        },
        "outputSchema": {
            "type": "object",
            "properties": {"text": {"type": "string"}, "length": {"type": "integer"}},
        },
    },
    {
        "name": "sum",
        "description": "Sumging a set of numbers.",
        "inputSchema": {
            "type": "object",
            "properties": {"numbers": {"type": "array", "items": {"type": "number"}}},
            "required": ["numbers"],
        },
        "outputSchema": {
            "type": "object",
            "properties": {
                "numbers": {"type": "array"},
                "total": {"type": "number"},
                "count": {"type": "integer"},
            },
        },
    },
    {
        "name": "product_lookup",
        "description": "Look up a sample product price.",
        "inputSchema": {
            "type": "object",
            "properties": {"product_id": {"type": "string", "description": "Product ID, such as A1 or A3"}},
            "required": ["product_id"],
        },
        "outputSchema": {
            "type": "object",
            "properties": {
                "found": {"type": "boolean"},
                "product_id": {"type": "string"},
                "display_name": {"type": "string"},
                "price": {"type": "number"},
                "currency": {"type": "string"},
            },
        },
    },
]


def builtin_mcp_tool_definitions(config: dict[str, Any]) -> list[dict[str, Any]]:
    server = str(config.get("server") or config.get("server_id") or "builtin.demo").strip()
    if server != "builtin.demo":
        raise BuiltinMCPError(f"Unsupported Internal MCP server: {server or '<empty>'}")
    return [dict(item) for item in _BUILTIN_TOOL_DEFINITIONS]
