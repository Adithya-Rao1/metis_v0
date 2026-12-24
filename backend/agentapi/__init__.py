"""Hosted MCP endpoint (POST /mcp): JSON-RPC tools that call the public API with the caller's own bearer token."""

from backend.agentapi.router import router

__all__ = ["router"]
