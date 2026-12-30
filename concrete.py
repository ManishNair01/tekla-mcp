"""Reinforcement (rebars, groups, meshes, strands, splices, rebar sets) and pours.

Only official public Tekla Structures Open API classes are used.
"""
import math
from typing import Any, Dict, Optional

from errors import TeklaAPIError
from model_objects import all_or_nothing, find, find_all, insert, net_list, numbers
from model_objects import guid as _guid
from model_objects import point as _point

REBAR_KINDS = (
    "single_bar",
    "rebar_group",
    "rebar_mesh",
    "rebar_strand",
    "rebar_splice",
    "rebar_set",
)
LIST_REBAR_KINDS = ("single_bar", "rebar_group", "rebar_mesh", "rebar_strand", "rebar_set")
POUR_ACTIONS = (
    "status",
    "list_pours",
    "create_pour_break",
    "calculate_pour_units",
    "add_to_pour_unit",
    "remove_from_pour_unit",
)
SPACING_TYPES = {
    "exact_spacings": "SPACING_TYPE_EXACT_SPACINGS",
    "exact_number": "SPACING_TYPE_EXACT_NUMBER",
    "target_spacing": "SPACING_TYPE_TARGET_SPACE",
}
STIRRUP_TYPES = {
    "polygonal": "STIRRUP_TYPE_POLYGONAL",
    "spiral": "STIRRUP_TYPE_SPIRAL",
}


CLASS = 3    # Tekla refuses bars without one


def _polygon(tsm, tsg, pts, label: str = "points"):
    if not isinstance(pts, list) or len(pts) < 2:
        raise ValueError(f"{label} must contain at least 2 [x, y, z] points.")
    poly = tsm.Polygon()
    for p in pts:
        poly.Points.Add(_point(tsg, p, label))
    return poly


def _father_part(tekla, guid_str: Optional[str]):
    if guid_str:
        return find(tekla, guid_str, "father_guid", tekla.TSM.Part)
    return tekla._selected_parts()[0]


def _apply_common_rebar_props(rebar, father, args: Dict[str, Any]) -> None:
    rebar.Father = father
    rebar.Grade = str(args["grade"])
    if args.get("size") and hasattr(rebar, "Size"):    # a mesh has two sizes instead
        rebar.Size = str(args["size"])
    rebar.Name = str(args.get("name", "REBAR"))
    rebar.Class = int(args.get("class", CLASS))
    if args.get("from_plane_offset") is not None:
        rebar.FromPlaneOffset = float(args["from_plane_offset"])
    if args.get("radius_values"):
        for r in args["radius_values"]:
            rebar.RadiusValues.Add(float(r))
    if args.get("on_plane_offsets"):
        for off in args["on_plane_offsets"]:
            rebar.OnPlaneOffsets.Add(float(off))


def create_reinforcement(tekla, args: Dict[str, Any]) -> Dict[str, Any]:
    """Create reinforcement in a concrete part."""
    kind = str(args.get("kind", "")).strip().lower()
    if kind not in REBAR_KINDS:
        raise ValueError(f"Unknown kind: {kind!r}. Use one of: {', '.join(REBAR_KINDS)}.")

    tsm = tekla.TSM
    tsg = tekla.TSG

    if kind == "rebar_splice":
        groups = [find(tekla, args.get(name), name, tsm.RebarGroup)
                  for name in ("rebar_group1_guid", "rebar_group2_guid")]
        with all_or_nothing(tekla) as made:
            splice = tsm.RebarSplice(*groups)
            if args.get("lap_length") is not None:
                splice.LapLength = float(args["lap_length"])
            if args.get("clearance") is not None:
                splice.Clearance = float(args["clearance"])
            insert(made, splice, "rebar splice")
        return {"kind": kind, "guid": _guid(splice)}

    father = _father_part(tekla, args.get("father_guid"))
    args = {**args, **_from_catalog(tekla, kind, args)}
    rebar = BUILDERS[kind](tsm, tsg, father, args)
    with all_or_nothing(tekla) as made:
        insert(made, rebar, kind.replace("_", " "))
        tekla.model.CommitChanges()    # a rebar set has no bars before this
        bars = _bar_count(tekla, rebar, kind)
        if not bars:
            raise TeklaAPIError(
                f"Tekla made a {kind.replace('_', ' ')} with no bars it can build. Check the "
                "points, the size and grade (query_catalogs_and_settings lists the rebar "
                "catalog) and the bending radius. Nothing was kept.")
        inside = _inside(tekla, rebar, father, kind)
    result = {"kind": kind, "guid": _guid(rebar), "father_guid": _guid(father),
              "bar_count": bars, "inside_part": inside}
    if not inside:
        result["warning"] = ("Some of it sticks out of the part. The offsets go to one side of "
                             "the bar, so turn the order of the points round or change their sign.")
    return result


def _inside(tekla, rebar, father, kind: str) -> bool:
    """Whether the box round the bars is within the box round the part."""
    part = father.GetSolid()
    if part is None or part.MinimumPoint is None or part.MaximumPoint is None:
        return False
    bars = tekla._read_all(rebar.GetReinforcements()) if kind == "rebar_set" else [rebar]
    for solid in (bar.GetSolid() for bar in bars):
        if solid is None or solid.MinimumPoint is None or solid.MaximumPoint is None:
            return False
        for axis in "XYZ":
            if (getattr(solid.MinimumPoint, axis) < getattr(part.MinimumPoint, axis) - 1
                    or getattr(solid.MaximumPoint, axis) > getattr(part.MaximumPoint, axis) + 1):
                return False
    return True


def _from_catalog(tekla, kind: str, args: Dict[str, Any]) -> Dict[str, Any]:
    """The grade, size and bending radius, or ValueError if there are no such bars."""
    if kind == "rebar_mesh" and args.get("catalog_name"):
        return _catalog_mesh(tekla, str(args["catalog_name"]))
    grade, size = str(args.get("grade") or ""), str(args.get("size") or "12")
    items = tekla._read_all(tekla.TSC.CatalogHandler().GetRebarItems())
    grades = sorted({str(item.Grade) for item in items})
    grade = next((name for name in grades if name.casefold() == grade.casefold()), None)
    if grade is None:
        raise ValueError(f"grade must be one from the rebar catalog: {', '.join(grades)}.")
    if kind == "rebar_mesh":
        return {"grade": grade, "size": size}
    # The same bar is listed for stirrups and as a main bar, with a radius for each
    usage = "tie" if kind == "rebar_group" else "main"
    bars = sorted((item for item in items if item.Grade == grade and str(item.Size) == size),
                  key=lambda item: usage not in str(item.Usage))
    if not bars:
        sizes = dict.fromkeys(str(item.Size) for item in items if item.Grade == grade)
        raise ValueError(f"No {grade} bar of size {size}. Sizes: {', '.join(sizes)}.")
    return {"grade": grade, "size": size,
            "radius_values": args.get("radius_values") or [float(bars[0].BendRadius)]}


def _catalog_mesh(tekla, name: str) -> Dict[str, Any]:
    """What a mesh in the catalog is made of."""
    meshes = {str(item.Name): item
              for item in tekla._read_all(tekla.TSC.CatalogHandler().GetMeshItems())}
    item = meshes.get(name.strip().upper()) or meshes.get(name.strip())
    if item is None:
        raise ValueError(f"No mesh {name!r} in the catalog. There are: {', '.join(meshes)}.")
    return {"catalog_name": str(item.Name), "grade": str(item.Grade),
            "longitudinal_size": str(item.DiameterLongitudinal),
            "cross_size": str(item.DiameterCross),
            "longitudinal_distances": _distances(str(item.DistanceLongitudinal)),
            "cross_distances": _distances(str(item.DistanceCross))}


def _distances(text: str) -> list:
    """"100 2*200" as Tekla writes it is 100, 200, 200."""
    found = []
    for word in text.split():
        times, _, distance = word.rpartition("*")
        found += [float(distance)] * int(times or 1)
    return found


def _bar_count(tekla, rebar, kind: str) -> int:
    """How many bars there are, 0 if Tekla cannot build them."""
    if kind == "rebar_set":
        return sum(bars.GetNumberOfRebars()
                   for bars in tekla._read_all(rebar.GetReinforcements()))
    return rebar.GetNumberOfRebars() if rebar.IsGeometryValid() else 0


# These only describe the bars; nothing is inserted until create_reinforcement does it

def _single_bar(tsm, tsg, father, args: Dict[str, Any]):
    bar = tsm.SingleRebar()
    _apply_common_rebar_props(bar, father, args)
    bar.Polygon = _polygon(tsm, tsg, args.get("points"), "points")
    return bar


def _rebar_group(tsm, tsg, father, args: Dict[str, Any]):
    polygons = args.get("polygons")
    if not isinstance(polygons, list) or not polygons:
        raise ValueError("rebar_group requires polygons (list of point lists).")
    spacing_type = str(args.get("spacing_type", "exact_spacings")).strip().lower()
    if spacing_type not in SPACING_TYPES:
        raise ValueError(f"Unknown spacing_type: {spacing_type!r}.")
    stirrup_type = str(args.get("stirrup_type", "polygonal")).strip().lower()
    if stirrup_type not in STIRRUP_TYPES:
        raise ValueError(f"Unknown stirrup_type: {stirrup_type!r}.")

    group = tsm.RebarGroup()
    _apply_common_rebar_props(group, father, args)
    for points in polygons:
        group.Polygons.Add(_polygon(tsm, tsg, points, "polygons"))
    group.StartPoint = _point(tsg, args.get("start_point"), "start_point")
    group.EndPoint = _point(tsg, args.get("end_point"), "end_point")
    for spacing in args.get("spacings") or [200.0]:
        group.Spacings.Add(float(spacing))
    group.SpacingType = getattr(tsm.BaseRebarGroup.RebarGroupSpacingTypeEnum,
                                SPACING_TYPES[spacing_type])
    group.StirrupType = getattr(tsm.RebarGroup.RebarGroupStirrupTypeEnum,
                                STIRRUP_TYPES[stirrup_type])
    return group


def _rebar_mesh(tsm, tsg, father, args: Dict[str, Any]):
    points = args.get("polygon")
    if not isinstance(points, list) or len(points) < 3:
        raise ValueError("polygon must contain at least 3 [x, y, z] points.")
    parsed = [numbers(p, "polygon") for p in points]
    mesh = tsm.RebarMesh()
    # Tekla refuses a mesh without a name, an offset, a width or a length
    offsets = args.get("on_plane_offsets") or [25.0]
    _apply_common_rebar_props(mesh, father, {**args, "on_plane_offsets": offsets})
    mesh.MeshType = tsm.RebarMesh.RebarMeshTypeEnum.POLYGON_MESH
    mesh.Polygon = _polygon(tsm, tsg, parsed, "polygon")
    # The bars along the mesh run from the first point to the second
    mesh.StartPoint = _point(tsg, parsed[0], "polygon")
    mesh.EndPoint = _point(tsg, parsed[1], "polygon")
    mesh.Length = math.dist(parsed[0], parsed[1])
    mesh.Width = math.dist(parsed[1], parsed[2])
    mesh.CatalogName = str(args.get("catalog_name") or "MESH")
    mesh.LongitudinalSize = str(args.get("longitudinal_size") or args["size"])
    mesh.CrossSize = str(args.get("cross_size") or args["size"])
    long_dists, cross_dists = (
        [float(d) for d in (args.get(name) or [args.get("spacing", 200.0)])]
        for name in ("longitudinal_distances", "cross_distances"))
    if min(long_dists + cross_dists) <= 0:
        raise ValueError("Mesh spacings must be more than 0.")
    method_enum = tsm.RebarMesh.RebarMeshSpacingMethodEnum
    mesh.LongitudinalSpacingMethod = (
        method_enum.SPACING_TYPE_MULTIPLE_VARYING_DISTANCES
        if len(long_dists) > 1 or len(cross_dists) > 1
        else method_enum.SPACING_TYPE_SAME_DISTANCE
    )
    varying = len(long_dists) > 1 or len(cross_dists) > 1
    # The method holds for both ways, and with varying distances Tekla lays each one
    # once. So repeat a single distance; Tekla drops what falls past the edge.
    reach = max(math.dist(a, b) for a in parsed for b in parsed)
    for distances, wanted in ((long_dists, mesh.LongitudinalDistances),
                              (cross_dists, mesh.CrossDistances)):
        if varying and len(distances) == 1:
            distances = distances * math.ceil(reach / distances[0])
        for distance in distances:
            wanted.Add(distance)
    return mesh


def _rebar_strand(tsm, tsg, father, args: Dict[str, Any]):
    patterns = args.get("patterns")
    if not isinstance(patterns, list) or not patterns:
        raise ValueError("rebar_strand requires patterns (list of [x, y, z] positions).")
    strand = tsm.RebarStrand()
    _apply_common_rebar_props(strand, father, {**args, "on_plane_offsets": None})
    strand.StartPoint = _point(tsg, args.get("start_point"), "start_point")
    strand.EndPoint = _point(tsg, args.get("end_point"), "end_point")
    # Tekla wants the positions as the corners of one polygon in the cross-section
    pattern = tsm.Polygon()
    for position in patterns:
        pattern.Points.Add(_point(tsg, position, "patterns"))
    strand.Patterns.Add(pattern)
    if args.get("pull_per_strand") is not None:
        strand.PullPerStrand = float(args["pull_per_strand"])
    return strand


def _rebar_set(tsm, tsg, father, args: Dict[str, Any]):
    leg_faces, guide = args.get("leg_faces"), args.get("guideline_points")
    if not isinstance(leg_faces, list) or not leg_faces:
        raise ValueError("rebar_set requires leg_faces (list of polygon point lists).")
    if not isinstance(guide, list) or len(guide) < 2:
        raise ValueError("rebar_set requires guideline_points (at least 2 [x, y, z] points).")

    bars = tsm.RebarSet()
    bars.FatherPart = father
    bars.RebarProperties.Name = str(args.get("name", "REBAR_SET"))
    bars.RebarProperties.Grade = str(args["grade"])
    bars.RebarProperties.Size = str(args["size"])
    bars.RebarProperties.Class = int(args.get("class", CLASS))
    if args.get("radius_values"):
        bars.RebarProperties.BendingRadius = float(args["radius_values"][0])
    for points in leg_faces:
        if not isinstance(points, list) or len(points) < 3:
            raise ValueError("Each of leg_faces must have at least 3 [x, y, z] points.")
        face = tsm.RebarLegFace()
        for entry in points:
            face.Contour.AddContourPoint(tsm.ContourPoint(_point(tsg, entry, "leg_faces"), None))
        bars.LegFaces.Add(face)

    guideline = tsm.RebarGuideline()
    kind, offset = tsm.RebarSpacing.SpacingType, tsm.RebarSpacing.Offset
    guideline.Spacing = tsm.RebarSpacing.Create(kind.TARGET, offset(True, 0.0), offset(True, 0.0),
                                                float(args.get("spacing", 200.0)))
    for entry in guide:
        guideline.Curve.AddContourPoint(
            tsm.ContourPoint(_point(tsg, entry, "guideline_points"), None))
    bars.Guidelines.Add(guideline)
    return bars


BUILDERS = {"single_bar": _single_bar, "rebar_group": _rebar_group, "rebar_mesh": _rebar_mesh,
            "rebar_strand": _rebar_strand, "rebar_set": _rebar_set}


def _rebar_kind_name(obj, tsm) -> Optional[str]:
    if isinstance(obj, tsm.SingleRebar):
        return "single_bar"
    if isinstance(obj, tsm.RebarGroup):
        return "rebar_group"
    if isinstance(obj, tsm.RebarMesh):
        return "rebar_mesh"
    if isinstance(obj, tsm.RebarStrand):
        return "rebar_strand"
    if isinstance(obj, tsm.RebarSet):
        return "rebar_set"
    return None


def list_reinforcement(tekla, args: Dict[str, Any]) -> Dict[str, Any]:
    """List reinforcement objects in the model or attached to selected parts."""
    selected_only = bool(args.get("selected_only", False))
    kind_filter = args.get("kind")
    if kind_filter is not None:
        kind_filter = str(kind_filter).strip().lower()
        if kind_filter not in LIST_REBAR_KINDS:
            raise ValueError(
                f"Unknown kind: {kind_filter!r}. Use one of: {', '.join(LIST_REBAR_KINDS)}."
            )
    limit = int(args.get("limit", 100))
    tsm = tekla.TSM

    candidates = []
    if selected_only:
        for obj in tekla.get_selected_objects():
            if _rebar_kind_name(obj, tsm) is not None:
                candidates.append(obj)
            elif hasattr(obj, "GetReinforcements"):
                candidates.extend(tekla._read_all(obj.GetReinforcements()))
    else:
        enum = tsm.ModelObject.ModelObjectEnum
        selector = tekla.model.GetModelObjectSelector()
        for t_enum in (enum.SINGLEREBAR, enum.REBARGROUP, enum.REBARMESH, enum.REBARSTRAND, enum.REBAR_SET):
            found = selector.GetAllObjectsWithType(t_enum)
            if found is not None:
                candidates.extend(tekla._read_all(found))

    # Tekla lists the bars of a set as single bars as well; they belong to the set's row
    bars_of = {_guid(obj): tekla._read_all(obj.GetReinforcements())
               for obj in candidates if _rebar_kind_name(obj, tsm) == "rebar_set"}
    seen = {_guid(bar) for bars in bars_of.values() for bar in bars}
    rows = []
    for obj in candidates:
        k = _rebar_kind_name(obj, tsm)
        if k is None:
            continue
        obj_guid = _guid(obj)
        if obj_guid in seen:
            continue
        seen.add(obj_guid)
        if kind_filter and k != kind_filter:
            continue
        father = getattr(obj, "Father", None) or getattr(obj, "FatherPart", None)
        if k == "rebar_set":    # it has no weight of its own
            bars = bars_of[obj_guid]
            count = sum(bar.GetNumberOfRebars() for bar in bars)
            weight = sum(tekla._report(bar, "WEIGHT", 0.0) or 0.0 for bar in bars)
        else:
            weight = tekla._report(obj, "WEIGHT", 0.0)
            count = obj.GetNumberOfRebars() if hasattr(obj, "GetNumberOfRebars") else None
        props = getattr(obj, "RebarProperties", None)
        if k == "rebar_mesh":
            l_size = getattr(obj, "LongitudinalSize", None)
            c_size = getattr(obj, "CrossSize", None)
            if l_size and c_size:
                size = f"{l_size}/{c_size}"
            else:
                size = l_size or c_size or None
        else:
            size = getattr(props, "Size", None) if props else getattr(obj, "Size", None)
        rows.append({
            "guid": obj_guid,
            "kind": k,
            "name": getattr(props, "Name", None) if props else getattr(obj, "Name", None),
            "grade": getattr(props, "Grade", None) if props else getattr(obj, "Grade", None),
            "size": size,
            "class": getattr(props, "Class", None) if props else getattr(obj, "Class", None),
            "bar_count": count,
            "weight_kg": round(weight, 2) if weight is not None else None,
            "father_guid": _guid(father) if father is not None else None,
        })

    return {"total": len(rows), "reinforcement": rows[:limit]}


def manage_pours(tekla, args: Dict[str, Any]) -> Dict[str, Any]:
    """Inspect and manage Tekla pour objects, pour units and pour breaks."""
    action = str(args.get("action", "")).strip().lower()
    if action not in POUR_ACTIONS:
        raise ValueError(f"Unknown action: {action!r}. Use one of: {', '.join(POUR_ACTIONS)}.")

    tsm = tekla.TSM
    tsg = tekla.TSG
    tso = tekla.TSO.Operation

    if action == "status":
        return {"pour_management_enabled": bool(tekla.TS.TeklaStructuresSettings.IsPourEnabled())}

    if action == "list_pours":
        selector = tekla.model.GetModelObjectSelector()
        enum = tsm.ModelObject.ModelObjectEnum
        pour_objects = []
        for obj in tekla._read_all(selector.GetAllObjectsWithType(enum.POUR_OBJECT)):
            parts = tekla._read_all(obj.GetParts())
            pour_objects.append({
                "guid": _guid(obj),
                "pour_number": getattr(obj, "PourNumber", None),
                "pour_type": getattr(obj, "PourType", None),
                "concrete_mixture": getattr(obj, "ConcreteMixture", None),
                "class": getattr(obj, "Class", None),
                "part_count": len(parts),
            })
        pour_units = []
        for obj in tekla._read_all(selector.GetAllObjectsWithType(enum.POUR_UNIT)):
            objs = tekla._read_all(obj.GetObjects())
            pour_units.append({
                "guid": _guid(obj),
                "name": getattr(obj, "Name", None),
                "object_count": len(objs),
            })
        pour_breaks = [
            {"guid": _guid(obj)}
            for obj in tekla._read_all(selector.GetAllObjectsWithType(enum.POUR_BREAK))
        ]
        return {
            "pour_objects": pour_objects,
            "pour_units": pour_units,
            "pour_breaks": pour_breaks,
        }

    if not tekla.TS.TeklaStructuresSettings.IsPourEnabled():
        raise ValueError("Pour management is off in this model, so nothing was changed. Turn on "
                         "XS_ENABLE_POUR_MANAGEMENT in the advanced options first.")

    if action == "create_pour_break":
        points = args.get("points")
        if not isinstance(points, list) or len(points) < 3:
            raise ValueError("create_pour_break requires at least 3 [x, y, z] points.")
        pour_break = tsm.PourBreak()
        pour_break.Polymesh = _face(tsg, points)
        with all_or_nothing(tekla) as made:
            insert(made, pour_break, "pour break")
        return {"action": action, "guid": _guid(pour_break)}

    if action == "calculate_pour_units":
        ok = bool(tso.CalculatePourUnits())
        if not ok:
            raise TeklaAPIError("Tekla did not calculate pour units.")
        tekla.model.CommitChanges()
        return {"action": action, "ok": True}

    if args.get("object_guids"):
        objects = find_all(tekla, args["object_guids"], "object_guids", tsm.ModelObject)
    else:
        objects = tekla.get_selected_objects()
    if not objects:
        raise ValueError("Provide object_guids or select objects in Tekla first.")
    listed = net_list(tsm.ModelObject, objects)

    if action == "add_to_pour_unit":
        pour_unit = find(tekla, args.get("pour_unit_guid"), "pour_unit_guid", tsm.PourUnit)
        if not tso.AddToPourUnit(pour_unit, listed):
            raise TeklaAPIError("Tekla did not add the objects to the pour unit.")
        tekla.model.CommitChanges()
        return {"action": action, "pour_unit_guid": _guid(pour_unit), "count": len(objects)}

    # remove_from_pour_unit
    if not tso.RemoveFromPourUnit(listed):
        raise TeklaAPIError("Tekla did not remove the objects from their pour unit.")
    tekla.model.CommitChanges()
    return {"action": action, "count": len(objects)}


def _face(tsg, points):
    """One flat face through the points, as Tekla's solid geometry has it."""
    parsed = [numbers(entry, "points") for entry in points]
    import System
    from System.Collections.Generic import Dictionary
    corners = System.Array[tsg.Vector]([tsg.Vector(*entry) for entry in parsed])
    loop = System.Array[System.Int32](list(range(len(parsed))))
    holes = Dictionary[System.Int32, System.Array[System.Array[System.Int32]]]()
    return tsg.FacetedBrep(corners, System.Array[System.Array[System.Int32]]([loop]), holes)
