import os
import sys

import clr
from mcp.server import MCPServer
from mcp.server.mcpserver.exceptions import ToolError

TEKLA_BIN = r"C:\Program Files\Tekla Structures\2026.0\bin"
sys.path += [TEKLA_BIN, os.path.join(TEKLA_BIN, "Net48Runtime")]
clr.AddReference("Tekla.Structures")
clr.AddReference("Tekla.Structures.Model")

from Tekla.Structures.Model import Model

mcp = MCPServer("tekla")


@mcp.tool()
def ping() -> str:
    """Check that the server is alive."""
    return "pong"


@mcp.tool()
def get_model_info() -> dict[str, str]:
    """Get the name and folder of the model open in Tekla Structures."""
    model = Model()
    if not model.GetConnectionStatus():
        raise ToolError("Open a model in Tekla Structures first.")
    info = model.GetInfo()
    return {"name": info.ModelName, "folder": info.ModelPath}


if __name__ == "__main__":
    mcp.run()