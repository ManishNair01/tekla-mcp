from mcp.server import MCPServer

mcp = MCPServer("tekla")


@mcp.tool()
def ping() -> str:
    """Check that the server is alive."""
    return "pong"


if __name__ == "__main__":
    mcp.run()