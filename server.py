import argparse
import csv
import math
import os
import sys

import clr
from mcp.server.mcpserver.exceptions import ToolError

# The Claude Desktop extension sets TEKLA_BIN for installs elsewhere
TEKLA_BIN = os.environ.get("TEKLA_BIN") or r"C:\Program Files\Tekla Structures\2026.0\bin"
if not os.path.isdir(TEKLA_BIN):
    sys.exit(f"Tekla Structures was not found in {TEKLA_BIN}. Set TEKLA_BIN to its bin folder.")
sys.path += [TEKLA_BIN, os.path.join(TEKLA_BIN, "Net48Runtime")]
clr.AddReference("Tekla.Structures")
clr.AddReference("Tekla.Structures.Model")
clr.AddReference("Tekla.Structures.Catalogs")

import connection
import remote
from tools import ServerWithTools
from Tekla.Structures.Catalogs import LibraryProfileItem, MaterialItem
from Tekla.Structures.Geometry3d import Point
from Tekla.Structures.Model import Beam, Model, Part, TransformationPlane
mcp = ServerWithTools("tekla", TEKLA_BIN)
mcp.before_call = connection.check

def connect() -> Model:
    """Return the open model, or tell the AI why there isn't one."""
    model = Model()
    if not model.GetConnectionStatus():
        raise ToolError("Open a model in Tekla Structures first.")
    return model

def find_parts(model: Model, name: str, profile: str):
    """Yield the parts whose name and profile contain the given text."""
    for obj in model.GetModelObjectSelector().GetAllObjects():
        if (isinstance(obj, Part)
                and name.lower() in obj.Name.lower()
                and profile.lower() in obj.Profile.ProfileString.lower()):
            yield obj


def describe(model: Model, part: Part) -> dict:
    """Turn a Tekla part into plain data."""
    found, weight = part.GetReportProperty("WEIGHT", 0.0)
    return {
        "guid": model.GetGUIDByIdentifier(part.Identifier),
        "name": part.Name,
        "profile": part.Profile.ProfileString,
        "material": part.Material.MaterialString,
        "weight_kg": round(weight, 2) if found else None,
    }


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
    parts = list(find_parts(model, name, profile))
    return {"total": len(parts), "parts": [describe(model, p) for p in parts[:limit]]}

@mcp.tool()
def create_beam(
    start: list[float],
    end: list[float],
    profile: str,
    material: str = "S355JR",
    confirm: bool = False,
    check_only: bool = False,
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
    if check_only or not confirm:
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

@mcp.tool()
def export_csv(filename: str = "parts.csv", name: str = "", profile: str = "") -> dict:
    """Save a parts list with weights to a CSV file in the model's Exports folder.

    Give name or profile to include only parts containing that text.
    """
    model = connect()
    rows = [describe(model, p) for p in find_parts(model, name, profile)]
    if not rows:
        raise ToolError("No parts match, so no file was written.")

    folder = os.path.join(model.GetInfo().ModelPath, "Exports")
    os.makedirs(folder, exist_ok=True)
    # basename drops any folders in the name, so files can't land elsewhere
    path = os.path.join(folder, os.path.basename(filename))
    try:
        with open(path, "x", newline="", encoding="utf-8") as file:
            writer = csv.DictWriter(file, fieldnames=rows[0])
            writer.writeheader()
            writer.writerows(rows)
    except FileExistsError:
        raise ToolError(f"{path} already exists. Choose another filename.")

    total_weight = sum(row["weight_kg"] or 0 for row in rows)
    return {"path": path, "parts": len(rows), "total_weight_kg": round(total_weight, 2)}

def main():
    parser = argparse.ArgumentParser(description="Tekla Structures MCP server")
    parser.add_argument("--http", action="store_true",
                        help="serve over HTTP with an access key, instead of stdio")
    parser.add_argument("--port", type=int, default=8000, help="port for --http")
    parser.add_argument("--public-host", action="append", default=[],
                        help="host name of your tunnel or proxy (may be repeated)")
    parser.add_argument("--allow-redirect", action="append", default=[],
                        help="another site apps may return to after sign-in (may be repeated)")
    args = parser.parse_args()
    if args.http:
        remote.serve(mcp, args.port, args.public_host, args.allow_redirect)
    else:
        mcp.run()


if __name__ == "__main__":
    main()