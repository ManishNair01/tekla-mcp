"""Detailing, advanced parts, construction objects and assembly management.

All geometry is interpreted in global model millimetres. What a tool inserts is
checked, and taken out again if Tekla could not build it.
"""
from typing import Any, Dict

from errors import TeklaAPIError
from model_objects import (across, all_or_nothing, catalog_names, check_body, find, find_all,
                           insert, numbers)
from model_objects import guid as _guid
from model_objects import point as _point
from model_objects import vector as _vector

WELD_TYPES = {
    "none": "WELD_TYPE_NONE",
    "fillet": "WELD_TYPE_FILLET",
    "square_butt": "WELD_TYPE_SQUARE_GROOVE_SQUARE_BUTT",
    "single_v_butt": "WELD_TYPE_BEVEL_GROOVE_SINGLE_V_BUTT",
    "single_bevel_butt": "WELD_TYPE_BEVEL_GROOVE_SINGLE_BEVEL_BUTT",
    "u_butt": "WELD_TYPE_U_GROOVE_SINGLE_U_BUTT",
    "j_butt": "WELD_TYPE_J_GROOVE_J_BUTT",
    "plug": "WELD_TYPE_PLUG",
    "spot": "WELD_TYPE_SPOT",
    "seam": "WELD_TYPE_SEAM",
    "slot": "WELD_TYPE_SLOT",
    "edge": "WELD_TYPE_EDGE",
}

INTERMITTENT_TYPES = {
    "continuous": "CONTINUOUS",
    "chain": "CHAIN_INTERMITTENT",
    "staggered": "STAGGERED_INTERMITTENT",
}

HOLE_TYPES = {
    "oversized": "HOLE_TYPE_OVERSIZED",
    "slotted": "HOLE_TYPE_SLOTTED",
    "none": "HOLE_TYPE_NO_HOLE",
    "tapped": "HOLE_TYPE_TAPPED",
}

CHAMFER_TYPES = {
    "none": "CHAMFER_NONE",
    "line": "CHAMFER_LINE",
    "round": "CHAMFER_ROUNDING",
    "arc": "CHAMFER_ARC",
    "arc_point": "CHAMFER_ARC_POINT",
    "square": "CHAMFER_SQUARE",
}

# Which way the bolts point, seen along the line from the first to the second position
ROTATIONS = ("front", "top", "back", "below")
BOLT_TYPES = ("array", "circle", "xy_list")
DETAIL_OPERATIONS = (
    "fitting",
    "cut_plane",
    "edge_chamfer",
    "surface_treatment",
    "combine",
    "split",
    "convert_to_item",
)
ADVANCED_PART_KINDS = (
    "spiral_beam",
    "bent_plate",
    "lofted_plate",
    "brep_item",
    "construction_line",
    "construction_plane",
    "construction_circle",
    "construction_arc",
    "construction_point",
)
ASSEMBLY_ACTIONS = (
    "inspect",
    "add_parts",
    "remove_parts",
    "set_main_part",
    "add_sub_assembly",
    "set_cast_unit_type",
)


def _resolve_enum(enum_cls, mapping: Dict[str, str], key: str, label: str):
    normalized = str(key).strip().lower()
    if normalized not in mapping:
        raise ValueError(f"Unknown {label}: {key!r}. Use one of: {', '.join(mapping)}.")
    return getattr(enum_cls, mapping[normalized])


def _part(tekla, text, label: str = "part_guid"):
    return find(tekla, text, label, tekla.TSM.Part)


def _plane(tekla, args: Dict[str, Any]):
    """The plane given by origin, axis_x and axis_y."""
    axis_x, axis_y = args.get("axis_x") or [1, 0, 0], args.get("axis_y") or [0, 1, 0]
    if not across(numbers(axis_x, "axis_x"), numbers(axis_y, "axis_y")):
        raise ValueError("axis_x and axis_y must point in different directions.")
    plane = tekla.TSM.Plane()
    plane.Origin = _point(tekla.TSG, args.get("origin"), "origin")
    plane.AxisX = _vector(tekla.TSG, axis_x, "axis_x")
    plane.AxisY = _vector(tekla.TSG, axis_y, "axis_y")
    return plane


def _polygon(tekla, points, label: str, least: int):
    if not isinstance(points, list) or len(points) < least:
        raise ValueError(f"{label} must contain at least {least} [x, y, z] points.")
    polygon = tekla.TSM.Polygon()
    for entry in points:
        polygon.Points.Add(_point(tekla.TSG, entry, label))
    return polygon


def _contour(tekla, points, label: str):
    if not isinstance(points, list) or len(points) < 3:
        raise ValueError(f"{label} must contain at least 3 [x, y, z] points.")
    contour = tekla.TSM.Contour()
    for entry in points:
        contour.AddContourPoint(
            tekla.TSM.ContourPoint(_point(tekla.TSG, entry, label), None))
    return contour


def create_bolts(tekla, args: Dict[str, Any]) -> Dict[str, Any]:
    """Create a BoltArray, BoltCircle or BoltXYList between parts."""
    bolt_type = str(args.get("bolt_type", "array")).strip().lower()
    if bolt_type not in BOLT_TYPES:
        raise ValueError(f"Unknown bolt_type: {bolt_type!r}. Use one of: {', '.join(BOLT_TYPES)}.")
    rotation = str(args.get("rotation", "front")).strip().lower()
    if rotation not in ROTATIONS:
        raise ValueError(f"Unknown rotation: {rotation!r}. Use one of: {', '.join(ROTATIONS)}.")

    main_part = _part(tekla, args.get("main_part_guid"), "main_part_guid")
    secondary_guids = args.get("secondary_part_guids") or []
    secondary_parts = [_part(tekla, g, "secondary_part_guids") for g in secondary_guids]

    first_pos = _point(tekla.TSG, args.get("first_position"), "first_position")
    second_pos = _point(tekla.TSG, args.get("second_position"), "second_position")
    if list(args["first_position"]) == list(args["second_position"]):
        raise ValueError("first_position and second_position are the same point.")

    site_or_workshop = str(args.get("site_or_workshop", "site")).strip().lower()
    if site_or_workshop not in ("site", "workshop"):
        raise ValueError("site_or_workshop must be 'site' or 'workshop'.")

    hole_type_key = args.get("hole_type")
    if hole_type_key is not None and str(hole_type_key).strip().lower() not in HOLE_TYPES:
        raise ValueError(f"Unknown hole_type: {hole_type_key!r}. Use one of: {', '.join(HOLE_TYPES)}.")

    dist_x = [float(v) for v in (args.get("dist_x") or [])]
    dist_y = [float(v) for v in (args.get("dist_y") or [])]
    if bolt_type in ("array", "xy_list") and (not dist_x or not dist_y):
        raise ValueError(f"{bolt_type} bolts require non-empty dist_x and dist_y lists.")
    if bolt_type == "xy_list" and len(dist_x) != len(dist_y):
        raise ValueError("xy_list bolts require dist_x and dist_y to have the same length.")

    diameter = args.get("diameter")
    num_bolts = args.get("number_of_bolts")
    if bolt_type == "circle":
        if diameter is None or float(diameter) <= 0:
            raise ValueError("circle bolts require a positive diameter (mm).")
        if num_bolts is None or int(num_bolts) < 1:
            raise ValueError("circle bolts require number_of_bolts >= 1.")

    size = float(args.get("bolt_size", 20.0))
    standard = _bolt_standard(tekla, args.get("bolt_standard"), size)

    tsm = tekla.TSM
    with all_or_nothing(tekla) as made:
        if bolt_type == "circle":
            bolts = tsm.BoltCircle()
            bolts.Diameter = float(diameter)
            bolts.NumberOfBolts = int(num_bolts)
        else:
            bolts = tsm.BoltArray() if bolt_type == "array" else tsm.BoltXYList()
            for dx in dist_x:
                bolts.AddBoltDistX(dx)
            for dy in dist_y:
                bolts.AddBoltDistY(dy)

        bolts.PartToBoltTo = main_part
        if secondary_parts:
            bolts.PartToBeBolted = secondary_parts[0]
            for extra in secondary_parts[1:]:
                bolts.AddOtherPartToBolt(extra)
        else:
            bolts.PartToBeBolted = main_part

        bolts.FirstPosition = first_pos
        bolts.SecondPosition = second_pos
        bolts.Position.Depth = tsm.Position.DepthEnum.MIDDLE
        bolts.Position.Plane = tsm.Position.PlaneEnum.MIDDLE
        bolts.Position.Rotation = getattr(tsm.Position.RotationEnum, rotation.upper())
        bolts.BoltSize = size
        bolts.BoltStandard = standard
        bolts.CutLength = float(args.get("cut_length", 100.0))
        bolts.Tolerance = float(args.get("tolerance", 2.0))
        bolts.Bolt = bool(args.get("bolt", True))
        bolts.BoltType = (
            tsm.BoltGroup.BoltTypeEnum.BOLT_TYPE_SITE
            if site_or_workshop == "site"
            else tsm.BoltGroup.BoltTypeEnum.BOLT_TYPE_WORKSHOP
        )
        if hole_type_key is not None:
            bolts.HoleType = _resolve_enum(
                tsm.BoltGroup.BoltHoleTypeEnum, HOLE_TYPES, hole_type_key, "hole_type"
            )
        if args.get("slotted_x") is not None:
            bolts.SlottedHoleX = float(args["slotted_x"])
        if args.get("slotted_y") is not None:
            bolts.SlottedHoleY = float(args["slotted_y"])

        insert(made, bolts, "bolt group")
        bolts.Select()    # until then the positions are empty
        count = len(list(bolts.BoltPositions))
        if not count:
            raise TeklaAPIError("Tekla made a bolt group with no bolts in it. Nothing was kept.")
        missed = _missed(tekla, bolts, [main_part] + secondary_parts)
        if missed:
            raise TeklaAPIError(
                f"The bolts do not go through {', '.join(missed)}. Check the positions, and try "
                f"another rotation than {rotation!r}, or a larger cut_length: it has to reach "
                "through the plates, half of it to each side. Nothing was kept.")

    return {
        "guid": _guid(bolts),
        "bolt_type": bolt_type,
        "bolt_size": size,
        "bolt_standard": standard,
        "bolt_count": count,
    }


def _bolt_standard(tekla, wanted, size: float) -> str:
    """The bolt standard as the catalog spells it, if it has bolts of this size."""
    sizes = {}
    for item in tekla._read_all(tekla.TSC.CatalogHandler().GetBoltItems()):
        sizes.setdefault(item.Standard, set()).add(round(float(item.Size), 2))
    fitting = sorted(name for name, found in sizes.items() if round(size, 2) in found)
    match = next((name for name in fitting
                  if name.casefold() == str(wanted or "").strip().casefold()), None)
    if match is None:
        some = ", ".join(fitting[:20]) or "none"
        raise ValueError(f"The bolt catalog has no {size:g} mm bolt of standard {wanted!r}. "
                         f"Standards with that size: {some}.")
    return match


def _missed(tekla, bolts, parts) -> list:
    """Names of the parts no bolt goes through, and how many bolts are in no part."""
    system = bolts.GetCoordinateSystem()
    axis = system.AxisX.Cross(system.AxisY)
    axis.Normalize()
    reach = abs(float(bolts.CutLength) or 100.0) / 2.0
    raw = tekla.TSM.Solid.SolidCreationTypeEnum.RAW
    spots = list(bolts.BoltPositions)
    missed, used = [], set()
    for part in {_guid(part): part for part in parts}.values():
        solid = part.GetSolid(raw)
        # In and out again: a bolt that runs along inside a plate does not count
        hits = {number for number, spot in enumerate(spots)
                if solid.Intersect(_along(tekla, spot, axis, -reach),
                                   _along(tekla, spot, axis, reach)).Count >= 2}
        used |= hits
        if not hits:
            missed.append(f"{part.Name} ({part.Profile.ProfileString})")
    if not missed and len(used) < len(spots):
        missed.append(f"any part with {len(spots) - len(used)} of the {len(spots)} bolts")
    return missed


def _along(tekla, spot, axis, distance: float):
    return tekla.TSG.Point(spot.X + axis.X * distance, spot.Y + axis.Y * distance,
                           spot.Z + axis.Z * distance)


def create_welds(tekla, args: Dict[str, Any]) -> Dict[str, Any]:
    """Create a Weld or PolygonWeld between two parts."""
    main_part = _part(tekla, args.get("main_part_guid"), "main_part_guid")
    secondary_part = _part(tekla, args.get("secondary_part_guid"), "secondary_part_guid")
    if _guid(main_part) == _guid(secondary_part):
        raise ValueError("The two parts to weld are the same part.")
    tsm = tekla.TSM
    type_above = _resolve_enum(
        tsm.BaseWeld.WeldTypeEnum, WELD_TYPES, args.get("type_above", "fillet"), "type_above"
    )
    type_below = _resolve_enum(
        tsm.BaseWeld.WeldTypeEnum, WELD_TYPES, args.get("type_below", "none"), "type_below"
    )
    polygon = None
    if args.get("polygon_points") is not None:
        polygon = _polygon(tekla, args["polygon_points"], "polygon_points", 2)

    with all_or_nothing(tekla) as made:
        kind = "weld" if polygon is None else "polygon_weld"
        if polygon is None:
            weld = tsm.Weld()
        else:
            weld = tsm.PolygonWeld()
            weld.Polygon = polygon

        weld.MainObject = main_part
        weld.SecondaryObject = secondary_part
        weld.SizeAbove = float(args.get("size_above", 6.0))
        weld.SizeBelow = float(args.get("size_below", 0.0))
        weld.TypeAbove = type_above
        weld.TypeBelow = type_below
        weld.ShopWeld = bool(args.get("shop_weld", True))
        weld.AroundWeld = bool(args.get("around_weld", False))
        if args.get("length_above") is not None:
            weld.LengthAbove = float(args["length_above"])
        if args.get("pitch_above") is not None:
            weld.PitchAbove = float(args["pitch_above"])
        if args.get("intermittent_type") is not None:
            weld.IntermittentType = _resolve_enum(
                tsm.BaseWeld.WeldIntermittentTypeEnum, INTERMITTENT_TYPES,
                args["intermittent_type"], "intermittent_type",
            )
        elif args.get("pitch_above"):    # a pitch is the step between separate welds
            weld.IntermittentType = tsm.BaseWeld.WeldIntermittentTypeEnum.CHAIN_INTERMITTENT
        insert(made, weld, kind.replace("_", " "))

    return {
        "guid": _guid(weld),
        "kind": kind,
        "size_above": float(args.get("size_above", 6.0)),
        "size_below": float(args.get("size_below", 0.0)),
        "shop_weld": bool(args.get("shop_weld", True)),
    }


def detail_parts(tekla, args: Dict[str, Any]) -> Dict[str, Any]:
    """Run detailing and boolean/geometry operations on parts."""
    op = str(args.get("operation", "")).strip().lower()
    if op not in DETAIL_OPERATIONS:
        raise ValueError(f"Unknown operation: {op!r}. Use one of: {', '.join(DETAIL_OPERATIONS)}.")

    tsm = tekla.TSM
    tsg = tekla.TSG
    tso = tekla.TSO.Operation

    if op in ("fitting", "cut_plane"):
        targets = ([_part(tekla, args["part_guid"])] if args.get("part_guid")
                   else tekla._selected_parts())
        with all_or_nothing(tekla) as made:
            for part in targets:
                obj = tsm.Fitting() if op == "fitting" else tsm.CutPlane()
                obj.Father = part
                obj.Plane = _plane(tekla, args)
                insert(made, obj, f"{op.replace('_', ' ')} on {part.Name} ({_guid(part)})")
                check_body(part, f"{part.Name} after the cut",
                           "The plane may face the wrong way, so that all of it was cut off.")
        return {"operation": op, "created": [_guid(obj) for obj in made], "count": len(made)}

    if op == "edge_chamfer":
        part = _part(tekla, args.get("part_guid"))
        first = _point(tsg, args.get("first_end"), "first_end")
        second = _point(tsg, args.get("second_end"), "second_end")
        ctype = _resolve_enum(tsm.Chamfer.ChamferTypeEnum, CHAMFER_TYPES,
                              args.get("chamfer_type", "line"), "chamfer_type")
        with all_or_nothing(tekla) as made:
            chamfer = tsm.EdgeChamfer(first, second)
            chamfer.Father = part
            chamfer.Chamfer = tsm.Chamfer(float(args.get("chamfer_x", 10.0)),
                                          float(args.get("chamfer_y", 10.0)), ctype)
            insert(made, chamfer, "edge chamfer")
            check_body(part, "part after the chamfer", "The chamfer may be too big.")
        return {"operation": op, "guid": _guid(chamfer)}

    if op == "surface_treatment":
        part = _part(tekla, args.get("part_guid"))
        points = args.get("points")
        contour = _contour(tekla, points, "points")
        material = catalog_names(tekla, None, args.get("material", "S355JR"))["material"]
        with all_or_nothing(tekla) as made:
            treatment = tsm.SurfaceTreatment()
            treatment.Father = part
            treatment.Polygon = contour
            treatment.StartPoint = _point(tsg, points[0], "points")
            treatment.EndPoint = _point(tsg, points[1], "points")
            treatment.Name = str(args.get("name", "SURFACE"))
            treatment.Material.MaterialString = material
            treatment.Thickness = float(args.get("thickness", 10.0))
            if args.get("type_name"):
                treatment.TypeName = str(args["type_name"])
            if args.get("class") is not None:
                treatment.Class = str(args["class"])
            insert(made, treatment, "surface treatment (its points must be on a face of the part)")
        return {"operation": op, "guid": _guid(treatment)}

    if op == "combine":
        part1 = find(tekla, args.get("part1_guid"), "part1_guid", tsm.Beam)
        part2 = find(tekla, args.get("part2_guid"), "part2_guid", tsm.Beam)
        if _guid(part1) == _guid(part2):
            raise ValueError("The two parts to combine are the same part.")
        with tekla._model_coordinates():
            combined = tso.Combine(part1, part2)
            if combined is None:
                raise TeklaAPIError("Tekla did not combine those parts. They must be beams of "
                                    "one profile, in line with each other.")
            tekla.model.CommitChanges()
        return {"operation": op, "guid": _guid(combined), "removed_guid": args["part2_guid"]}

    if op == "split":
        by_polygon = bool(args.get("polygon"))
        kinds = (tsm.ContourPlate,) if by_polygon else (tsm.Beam, tsm.PolyBeam, tsm.LoftedPlate)
        part = find(tekla, args.get("part_guid"), "part_guid", *kinds)
        where = (_polygon(tekla, args["polygon"], "polygon", 3) if by_polygon
                 else _point(tsg, args.get("point"), "point"))
        with tekla._model_coordinates():
            result = tso.Split(part, where)
            if result is None:
                raise TeklaAPIError("Tekla did not split the part. "
                                    + ("The polygon must go around the piece to split off."
                                       if by_polygon else "The point must be on the part."))
            tekla.model.CommitChanges()
        return {"operation": op, "original_guid": _guid(part), "new_guid": _guid(result)}

    # convert_to_item
    part = _part(tekla, args.get("part_guid"))
    original = _guid(part)
    with tekla._model_coordinates():
        converted, _, item = tso.ConvertPartToItem(part, None)    # .NET ref and out
        if not converted or item is None:
            raise TeklaAPIError("Tekla did not convert the part to an item.")
        tekla.model.CommitChanges()
    return {"operation": op, "original_guid": original, "item_guid": _guid(item),
            "shape": item.Profile.ProfileString}


def _finish_part(tekla, part, args: Dict[str, Any], names: Dict[str, str], default: str) -> None:
    part.Profile.ProfileString = names["profile"]
    part.Material.MaterialString = names["material"]
    part.Name = str(args.get("name", default))
    part.Class = str(args.get("class", "2"))


def create_advanced_parts(tekla, args: Dict[str, Any]) -> Dict[str, Any]:
    """Create advanced structural parts or construction objects."""
    kind = str(args.get("kind", "")).strip().lower()
    if kind not in ADVANCED_PART_KINDS:
        raise ValueError(f"Unknown kind: {kind!r}. Use one of: {', '.join(ADVANCED_PART_KINDS)}.")

    tsm = tekla.TSM
    tsg = tekla.TSG
    material = args.get("material", "S355JR")

    if kind == "spiral_beam":
        start = _point(tsg, args.get("start_point"), "start_point")
        axis_base = _point(tsg, args.get("axis_base_point"), "axis_base_point")
        axis_up = _point(tsg, args.get("axis_up_point"), "axis_up_point")
        shape = [start, axis_base, axis_up, float(args.get("total_rise", 0.0)),
                 float(args.get("rotation_angle", 90.0))]
        if args.get("twist_start") is not None or args.get("twist_end") is not None:
            shape += [float(args.get("twist_start") or 0.0), float(args.get("twist_end") or 0.0)]
        if not args.get("profile"):
            raise ValueError("spiral_beam requires a profile.")
        names = catalog_names(tekla, args["profile"], material)
        with all_or_nothing(tekla) as made:
            beam = tsm.SpiralBeam(*shape)
            _finish_part(tekla, beam, args, names, "SPIRAL_BEAM")
            insert(made, beam, "spiral beam")
            check_body(beam, "spiral beam", "The curve may be too tight for the profile.")
        return {"kind": kind, "guid": _guid(beam)}

    if kind == "bent_plate":
        part1 = _part(tekla, args.get("part1_guid"), "part1_guid")
        part2 = _part(tekla, args.get("part2_guid"), "part2_guid")
        radius = [float(args["radius"])] if args.get("radius") is not None else []
        with tekla._model_coordinates():
            plate = tekla.TSO.Operation.CreateBentPlateByParts(part1, part2, *radius)
            if plate is None:
                raise TeklaAPIError("Tekla did not create the bent plate. The two plates must "
                                    "have the same thickness and edges that can meet.")
            tekla.model.CommitChanges()
            built = plate.GetSolid().IsValid()
        return {"kind": kind, "guid": _guid(plate), "has_body": built}

    if kind == "lofted_plate":
        curves = args.get("curves")
        if not isinstance(curves, list) or len(curves) < 2:
            raise ValueError("lofted_plate requires at least 2 base curves.")
        profile = args.get("profile")
        if not profile:
            if args.get("thickness") is None:
                raise ValueError("lofted_plate requires profile or thickness.")
            profile = f"PL{float(args['thickness']):g}"
        lines = []
        for curve in curves:
            if not isinstance(curve, list) or len(curve) not in (2, 3):
                raise ValueError("Each lofted_plate curve must have 2 (line) or 3 (arc: start, "
                                 "end, point on it) points.")
            ends = [_point(tsg, entry, "curves") for entry in curve]
            lines.append(tsg.LineSegment(*ends) if len(ends) == 2 else tsg.Arc(*ends))
        names = catalog_names(tekla, profile, material)
        with all_or_nothing(tekla) as made:
            plate = tsm.LoftedPlate()
            for line in lines:
                plate.BaseCurves.Add(line)
            _finish_part(tekla, plate, args, names, "LOFTED_PLATE")
            insert(made, plate, "lofted plate")
            check_body(plate, "lofted plate", "Tekla cannot span those curves.")
        return {"kind": kind, "guid": _guid(plate)}

    if kind == "brep_item":
        start = _point(tsg, args.get("start_point"), "start_point")
        end = _point(tsg, args.get("end_point"), "end_point")
        shape_name = str(args.get("shape_name") or "")
        if not shape_name:
            raise ValueError("brep_item requires shape_name (from the shape catalog).")
        names = {**catalog_names(tekla, None, material), "profile": shape_name}
        with all_or_nothing(tekla) as made:
            item = tsm.Brep(start, end)
            _finish_part(tekla, item, args, names, "ITEM")
            insert(made, item, "item")
            check_body(item, "item", f"There may be no shape {shape_name!r} in the catalog.")
        return {"kind": kind, "guid": _guid(item)}

    # Construction objects
    is_magnetic = bool(args.get("is_magnetic", False))
    if kind == "construction_line":
        ends = [_point(tsg, args.get(name), name) for name in ("start_point", "end_point")]
        obj = tsm.ControlLine(tsg.LineSegment(*ends), is_magnetic)
    elif kind == "construction_plane":
        obj = tsm.ControlPlane(_plane(tekla, args), is_magnetic)
        if args.get("name"):
            obj.Name = str(args["name"])
    elif kind in ("construction_circle", "construction_arc"):
        points = args.get("points")
        if not isinstance(points, list) or len(points) != 3:
            raise ValueError(f"{kind} requires exactly 3 points"
                             + (" [start, end, point_on_arc]." if kind.endswith("arc") else "."))
        maker = tsm.ControlCircle if kind.endswith("circle") else tsm.ControlArc
        obj = maker(*[_point(tsg, entry, "points") for entry in points])
    else:  # construction_point
        obj = tsm.ControlPoint(_point(tsg, args.get("point"), "point"))
    if args.get("extension") is not None and kind in ("construction_line", "construction_circle"):
        obj.Extension = float(args["extension"])
    with all_or_nothing(tekla) as made:
        insert(made, obj, kind.replace("_", " "))
    return {"kind": kind, "guid": _guid(obj)}


def _part_summary(part) -> Dict[str, Any]:
    return {
        "guid": _guid(part),
        "name": getattr(part, "Name", None),
        "profile": getattr(getattr(part, "Profile", None), "ProfileString", None),
    }


def manage_assemblies(tekla, args: Dict[str, Any]) -> Dict[str, Any]:
    """Inspect and modify assemblies and cast units."""
    action = str(args.get("action", "")).strip().lower()
    if action not in ASSEMBLY_ACTIONS:
        raise ValueError(f"Unknown action: {action!r}. Use one of: {', '.join(ASSEMBLY_ACTIONS)}.")

    part = (_part(tekla, args["part_guid"]) if args.get("part_guid")
            else tekla._selected_parts()[0])
    assembly = part.GetAssembly()
    if assembly is None:
        raise ValueError("The object does not belong to an assembly.")

    if action == "inspect":
        main_part = assembly.GetMainPart()
        secondaries = list(assembly.GetSecondaries() or [])
        subs = list(assembly.GetSubAssemblies() or [])
        pos = tekla._report(main_part, "ASSEMBLY_POS", "") if main_part is not None else None
        return {
            "guid": _guid(assembly),
            "name": getattr(assembly, "Name", None),
            "assembly_pos": pos,
            "assembly_type": str(assembly.GetAssemblyType()),
            "main_part": _part_summary(main_part) if main_part is not None else None,
            "secondaries": [_part_summary(p) for p in secondaries],
            "sub_assemblies": [_guid(s) for s in subs],
        }

    if action == "set_cast_unit_type":
        cut = str(args.get("cast_unit_type", "")).strip().lower()
        if cut not in ("precast", "cast_in_place"):
            raise ValueError("cast_unit_type must be 'precast' or 'cast_in_place'.")
        part.CastUnitType = (
            tekla.TSM.Part.CastUnitTypeEnum.PRECAST
            if cut == "precast"
            else tekla.TSM.Part.CastUnitTypeEnum.CAST_IN_PLACE
        )
        if not part.Modify():
            raise TeklaAPIError("Tekla did not update CastUnitType.")
        tekla.model.CommitChanges()
        return {"action": action, "part_guid": _guid(part), "cast_unit_type": cut}

    targets = find_all(tekla, args.get("target_guids"), "target_guids", tekla.TSM.Part)
    if action == "set_main_part":
        if len(targets) != 1:
            raise ValueError("set_main_part takes one GUID in target_guids.")
        if not assembly.SetMainPart(targets[0]):
            raise TeklaAPIError("Tekla did not set the main part. It must be in the assembly.")
        _save_assembly(tekla, assembly)
        return {"action": action, "assembly_guid": _guid(assembly),
                "main_part_guid": _guid(targets[0])}

    done, refused = [], []
    for target in targets:
        if action == "add_parts":
            ok = assembly.Add(target)
        elif action == "remove_parts":
            ok = assembly.Remove(target)
        else:  # add_sub_assembly
            ok = assembly.Add(target.GetAssembly())
        (done if ok else refused).append(_guid(target))
    if not done:
        raise TeklaAPIError(f"Tekla refused {action} for every one of the {len(refused)} part(s).")
    _save_assembly(tekla, assembly)
    return {"action": action, "assembly_guid": _guid(assembly), "done": len(done),
            "refused": refused}


def _save_assembly(tekla, assembly) -> None:
    if not assembly.Modify():
        raise TeklaAPIError("Tekla did not save the change to the assembly.")
    tekla.model.CommitChanges()
