import os
import sys

import clr
from mcp.server import MCPServer
from mcp.server.mcpserver.exceptions import ToolError

TEKLA_BIN = r"C:\Program Files\Tekla Structures\2026.0\bin"
sys.path += [TEKLA_BIN, os.path.join(TEKLA_BIN, "Net48Runtime")]
clr.AddReference("Tekla.Structures")
clr.AddReference("Tekla.Structures.Model")

from Tekla.Structures.Model import Model, Part

mcp = MCPServer("tekla")

def connect() -> Model:
    """Return the open model, or tell the AI why there isn't one."""
    model = Model()
    if not model.GetConnectionStatus():
        raise ToolError("Open a model in Tekla Structures first.")
    return model


@mcp.tool()
def ping() -> str:
    """Check that the server is alive."""
    return "pong"


@mcp.tool()
def get_model_info() -> dict[str, str]:
    """Get the name and folder of the model open in Tekla Structures."""
    info = connect().GetInfo()
    return {"name": info.ModelName, "folder": info.ModelPath}


@mcp.tool()
def list_parts(name: str = "", profile: str = "", limit: int = 20) -> dict:
    """List parts (beams, columns, plates) in the open Tekla model.

    Give name or profile to keep only parts containing that text.
    At most `limit` parts are returned; `total` counts every match.
    """
    model = connect()
    total = 0
    parts = []
    for obj in model.GetModelObjectSelector().GetAllObjects():
        if not isinstance(obj, Part):
            continue
        if name.lower() not in obj.Name.lower():
            continue
        if profile.lower() not in obj.Profile.ProfileString.lower():
            continue
        total += 1
        if len(parts) < limit:
            parts.append({
                "guid": model.GetGUIDByIdentifier(obj.Identifier),
                "name": obj.Name,
                "profile": obj.Profile.ProfileString,
                "material": obj.Material.MaterialString,
            })
    return {"total": total, "parts": parts}

if __name__ == "__main__":
    mcp.run()