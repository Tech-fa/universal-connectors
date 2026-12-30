"""The MCP endpoint: read tools for AI agents that speak the Model Context Protocol."""

from app.mcp_server.server import install_mcp, running_mcp

__all__ = ["install_mcp", "running_mcp"]
