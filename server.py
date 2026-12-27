import math
import os
import sys

import clr
from mcp.server import MCPServer
from mcp.server.mcpserver.exceptions import ToolError

TEKLA_BIN = r"C:\Program Files\Tekla Structures\2026.0\bin"
sys.path += [TEKLA_BIN, os.path.join(TEKLA_BIN, "Net48Runtime")]
clr.AddReference("Tekla.Structures")
clr.AddReference("Tekla.Structures.Model")
clr.AddReference("Tekla.Structures.Catalogs")

from Tekla.Structures.Catalogs import LibraryProfileItem, MaterialItem
from Tekla.Structures.Geometry3d import Point
from Tekla.Structures.Model import Beam, Model, Part, TransformationPlane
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

@mcp.tool()
def create_beam(
    start: list[float],
    end: list[float],
    profile: str,
    material: str = "S355JR",
    confirm: bool = False,
) -> dict:
    """Create a steel beam between two points [x, y, z], in millimetres.

    Without confirm=true nothing is created and you get a preview.
    Show the preview to the user, and confirm only after they agree.
    """
    model = connect()
    if len(start) != 3 or len(end) != 3:
        raise ToolError("start and end each need three numbers: x, y, z.")
    length = math.dist(start, end)
    if length == 0:
        raise ToolError("start and end are the same point.")
    if not LibraryProfileItem().Select(profile):
        raise ToolError(f"No profile {profile} in the catalogue. Names look like ISMB300.")
    if not MaterialItem().Select(material):
        raise ToolError(f"No material {material} in the catalogue.")

    plan = {"profile": profile, "material": material,
            "start": start, "end": end, "length_mm": round(length, 1)}
    if not confirm:
        return {"created": False, "preview": plan}

    # Tekla reads points in the current work plane, so switch to global first
    planes = model.GetWorkPlaneHandler()
    previous = planes.GetCurrentTransformationPlane()
    planes.SetCurrentTransformationPlane(TransformationPlane())
    try:
        beam = Beam()
        beam.StartPoint = Point(*start)
        beam.EndPoint = Point(*end)
        beam.Profile.ProfileString = profile
        beam.Material.MaterialString = material
        beam.Name = "BEAM"
        beam.Class = "2"
        if not beam.Insert():
            raise ToolError("Tekla did not create the beam.")
        model.CommitChanges()
    finally:
        planes.SetCurrentTransformationPlane(previous)
    return {"created": True, "guid": model.GetGUIDByIdentifier(beam.Identifier), **plan}

if __name__ == "__main__":
    mcp.run()