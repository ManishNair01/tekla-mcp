"""Drawing management, annotations and 2D sketching tools.

Only official public Tekla Structures Open API classes are used. Every
operation that opens a drawing verifies no drawing is already open via
``drawings._ready_handler`` and always closes the drawing in ``finally``, saved only if everything worked.
"""
import math
from typing import Any, Dict, List, Optional

import drawings as dwg_mod
from errors import TeklaAPIError
from model_objects import guid, net_list

MANAGE_ACTIONS = (
    "update",
    "lock",
    "unlock",
    "freeze",
    "unfreeze",
    "mark_ready_for_issue",
    "unmark_ready_for_issue",
    "issue",
    "unissue",
    "rename",
    "delete",
    "create_cast_unit",
)
ANNOTATE_ACTIONS = (
    "list_views",
    "add_text",
    "add_symbol",
    "add_cloud",
    "add_level_mark",
    "add_straight_dimension",
    "add_part_marks",
    "merge_marks",
    "split_marks",
)
SHAPE_NEEDS = {
    "line": (("start", "end"),),
    "polyline": (("points",),),
    "rectangle": (("start", "end"), ("start", "width", "height")),
    "circle": (("center", "radius"),),
    "arc": (("start", "end", "point_on_arc"), ("start", "end", "radius")),
    "polygon": (("points",),),
}
SHAPE_TYPES = tuple(SHAPE_NEEDS)


def _find_drawings(tekla, handler, names: List[str]):
    """One drawing for each name. A name that fits several drawings is refused."""
    chosen = []
    for name in names:
        drawing = dwg_mod._one_drawing(tekla, handler, name)
        if not any(drawing is other or dwg_mod._label(drawing) == dwg_mod._label(other)
                   for other in chosen):
            chosen.append(drawing)
    return chosen


def _arc_for_tekla(shape: Dict[str, Any]):
    """The start, end and signed radius that make Tekla draw an arc.

    Tekla keeps no more than these of an arc, however it is made. The arc is to the left
    going from start to end: the short one if the radius is positive, the long one if it
    is negative. This is how Tekla 2026 prints them; GetGeometricalArc says otherwise.
    """
    start, end = shape["start"], shape["end"]
    (x1, y1), (x2, y2) = (map(float, point[:2]) for point in (start, end))
    chord = math.hypot(x2 - x1, y2 - y1)
    if shape.get("point_on_arc") is None:
        radius = float(shape["radius"])
        if not 0 < chord <= 2 * abs(radius):
            raise ValueError(f"No arc of radius {radius:g} joins {start} and {end}.")
        return start, end, radius
    x, y = map(float, shape["point_on_arc"][:2])
    side = (x2 - x1) * (y - y1) - (y2 - y1) * (x - x1)    # more than 0 is to the left
    if abs(side) <= 1e-6 * max(chord, 1.0) ** 2:
        raise ValueError(f"The arc's points {start}, {shape['point_on_arc']} and {end} "
                         "are on one line.")
    radius = chord * math.hypot(x - x1, y - y1) * math.hypot(x - x2, y - y2) / (2 * abs(side))
    long_way = (x1 - x) * (x2 - x) + (y1 - y) * (y2 - y) > 0
    if side < 0:
        start, end = end, start
    return start, end, -radius if long_way else radius


def _point2d(tsg, coords, label: str = "point"):
    if not isinstance(coords, (list, tuple)) or len(coords) < 2:
        raise ValueError(f"{label} must be [x, y] in millimetres.")
    z = float(coords[2]) if len(coords) >= 3 else 0.0
    return tsg.Point(float(coords[0]), float(coords[1]), z)


def _point_list(tsd, tsg, pts, label: str = "points"):
    plist = tsd.PointList()
    for p in pts:
        plist.Add(_point2d(tsg, p, label))
    return plist


def _views(drawing) -> List:
    found = drawing.GetSheet().GetViews()
    views = []
    while found.MoveNext():
        views.append(found.Current)
    return views


def _find_view_in_drawing(drawing, view: Optional[str]):
    """The view with this name or number, or the sheet if none is given."""
    if view is None or not str(view).strip():
        return drawing.GetSheet()
    views, wanted = _views(drawing), str(view).strip()
    named = [v for v in views if str(v.Name or "").strip().casefold() == wanted.casefold()]
    if len(named) == 1:
        return named[0]
    if not named and wanted.isdigit() and 1 <= int(wanted) <= len(views):
        return views[int(wanted) - 1]
    label = dwg_mod._label(drawing)
    if named:
        raise ValueError(f"{len(named)} views in drawing {label} are named {wanted!r}. Give the "
                         "number that list_views shows instead.")
    raise ValueError(f"No view named or numbered {wanted!r} in drawing {label}.")


def _of_type(view, kind) -> List:
    """What a view shows of one kind."""
    import System
    found = view.GetAllObjects(System.Array[System.Type]([kind]))
    items = []
    while found.MoveNext():
        items.append(found.Current)
    return items


def _apply_color(tsd, attrs, color_name: Optional[str]) -> None:
    if not color_name:
        return
    enum = tsd.DrawingColors
    match = next((n for n in dir(enum) if n.casefold() == str(color_name).strip().casefold()), None)
    if match is None:
        raise ValueError(f"Unknown drawing color: {color_name!r}.")
    if hasattr(attrs, "Line"):
        attrs.Line.Color = getattr(enum, match)
    elif hasattr(attrs, "Font"):
        attrs.Font.Color = getattr(enum, match)


def _with_open_drawing(tekla, drawing_name: Optional[str], save: bool, fn):
    handler = dwg_mod._ready_handler(tekla)
    drawing = dwg_mod._one_drawing(tekla, handler, drawing_name)
    if not handler.SetActiveDrawing(drawing, False):
        raise TeklaAPIError(f"Tekla did not open drawing {dwg_mod._label(drawing)}.")
    saved = False
    try:
        result = fn(handler, drawing)
        if save:
            if not drawing.CommitChanges():
                raise TeklaAPIError("Tekla did not keep the changes to the drawing.")
            saved = True
        return result
    finally:
        if handler.IsAnyDrawingOpen():
            handler.CloseActiveDrawing(saved)


def manage_drawings(tekla, args: Dict[str, Any]) -> Dict[str, Any]:
    """Update, lock, freeze, issue, rename, delete or create cast-unit drawings."""
    action = str(args.get("action", "")).strip().lower()
    if action not in MANAGE_ACTIONS:
        raise ValueError(f"Unknown action: {action!r}. Use one of: {', '.join(MANAGE_ACTIONS)}.")

    handler = dwg_mod._ready_handler(tekla)
    tsd = tekla.TSD

    if action == "create_cast_unit":
        attrs = str(args.get("attributes", "standard"))
        parts = tekla._selected_parts()
        unnumbered = [p for p in parts if not tekla.TSO.Operation.IsNumberingUpToDate(p)]
        if unnumbered:
            raise ValueError(f"{len(unnumbered)} of the {len(parts)} selected parts need "
                             "numbering first. Use run_numbering, then try again.")
        units = {}
        created, failed = [], []
        for part in parts:
            unit = part.GetAssembly()
            if unit is None:
                failed.append(guid(part))
                continue
            units.setdefault(guid(unit), unit)
        for key, unit in units.items():
            drawing = tsd.CastUnitDrawing(unit.Identifier, attrs)
            if drawing.Insert():
                created.append(dwg_mod._label(drawing))
            else:
                failed.append(key)
        if not created:
            raise TeklaAPIError("Tekla created no cast unit drawing. The parts must be concrete "
                                "cast units that have no drawing yet, and the drawing "
                                f"properties {attrs!r} must exist.")
        return {"action": action, "created": created, "failed": failed}

    names = args.get("drawings")
    if not names:
        raise ValueError(f"{action} requires 'drawings' (list of marks, names or labels).")
    targets = _find_drawings(tekla, handler, list(names))

    if action == "rename" and all(args.get(key) is None
                                  for key in ("name", "title1", "title2", "title3")):
        raise ValueError("rename requires name, title1, title2 or title3.")
    if action == "delete" and not args.get("confirm", False):
        return {
            "action": action,
            "deleted": False,
            "preview": [dwg_mod._label(d) for d in targets],
            "message": "Set confirm=true to delete these drawings.",
        }

    done, failed = [], []
    for d in targets:
        label = dwg_mod._label(d)
        ok = False
        if action == "update":
            ok = bool(handler.UpdateDrawing(d))
        elif action in ("lock", "unlock"):
            d.IsLocked = action == "lock"
            ok = bool(d.Modify())
        elif action in ("freeze", "unfreeze"):
            d.IsFrozen = action == "freeze"
            ok = bool(d.Modify())
        elif action in ("mark_ready_for_issue", "unmark_ready_for_issue"):
            d.IsReadyForIssue = action == "mark_ready_for_issue"
            ok = bool(d.Modify())
        elif action == "issue":
            ok = bool(handler.IssueDrawing(d))
        elif action == "unissue":
            ok = bool(handler.UnissueDrawing(d))
        elif action == "rename":
            if args.get("name") is not None:
                d.Name = str(args["name"])
            if args.get("title1") is not None:
                d.Title1 = str(args["title1"])
            if args.get("title2") is not None:
                d.Title2 = str(args["title2"])
            if args.get("title3") is not None:
                d.Title3 = str(args["title3"])
            ok = bool(d.Modify())
        elif action == "delete":
            ok = bool(d.Delete())
        (done if ok else failed).append(label)

    return {"action": action, "succeeded": done, "failed": failed}


def annotate_drawing(tekla, args: Dict[str, Any]) -> Dict[str, Any]:
    """List views, add annotations/dimensions/part marks or merge/split marks."""
    action = str(args.get("action", "")).strip().lower()
    if action not in ANNOTATE_ACTIONS:
        raise ValueError(f"Unknown action: {action!r}. Use one of: {', '.join(ANNOTATE_ACTIONS)}.")

    tsd = tekla.TSD
    tsg = tekla.TSG
    drawing_name = args.get("drawing")
    view_name = args.get("view")

    if action == "list_views":
        def _op(_handler, drawing):
            views = []
            for number, v in enumerate(_views(drawing), 1):
                origin = getattr(v, "Origin", None)
                views.append({
                    "number": number,    # most views in part drawings have no name
                    "name": getattr(v, "Name", None),
                    "scale": getattr(getattr(v, "Attributes", None), "Scale", None),
                    "width": getattr(v, "Width", None),
                    "height": getattr(v, "Height", None),
                    "origin": [origin.X, origin.Y] if origin is not None else None,
                })
            return {"drawing": dwg_mod._label(drawing), "views": views}

        return _with_open_drawing(tekla, drawing_name, save=False, fn=_op)

    if action in ("add_part_marks", "merge_marks", "split_marks") and not view_name:
        raise ValueError(f"{action} requires view: the sheet itself shows no parts. "
                         "list_views numbers them.")

    def _mutate(_handler, drawing):
        view = _find_view_in_drawing(drawing, view_name)
        label = dwg_mod._label(drawing)

        if action == "add_text":
            text_str = str(args.get("text") or "")
            if not text_str:
                raise ValueError("add_text requires text.")
            pt = _point2d(tsg, args.get("point"), "point")
            attrs = tsd.Text.TextAttributes()
            if args.get("text_height") is not None:
                attrs.Font.Height = float(args["text_height"])
            _apply_color(tsd, attrs, args.get("color"))
            obj = tsd.Text(view, pt, text_str, attrs)
            if not obj.Insert():
                raise TeklaAPIError("Tekla did not insert the text.")
            return {"action": action, "drawing": label, "text": text_str}

        if action == "add_symbol":
            pt = _point2d(tsg, args.get("point"), "point")
            sym_info = tsd.SymbolInfo(
                str(args.get("symbol_file", "xsteel")),
                int(args.get("symbol_index", 0)),
            )
            obj = tsd.Symbol(view, pt, sym_info)
            if not obj.Insert():
                raise TeklaAPIError("Tekla did not insert the symbol.")
            return {"action": action, "drawing": label}

        if action == "add_cloud":
            pts = args.get("points") or []
            if len(pts) == 2:
                obj = tsd.RectangularCloud(view, _point2d(tsg, pts[0]), _point2d(tsg, pts[1]))
            elif len(pts) >= 3:
                obj = tsd.Cloud(view, _point_list(tsd, tsg, pts, "points"))
            else:
                raise ValueError("add_cloud requires 2 (rectangular) or 3+ (polygon) points.")
            if not obj.Insert():
                raise TeklaAPIError("Tekla did not insert the cloud.")
            return {"action": action, "drawing": label}

        if action == "add_level_mark":
            ins_pt = _point2d(tsg, args.get("insertion_point"), "insertion_point")
            base_pt = _point2d(tsg, args.get("base_point"), "base_point")
            obj = tsd.LevelMark(view, ins_pt, base_pt)
            if not obj.Insert():
                raise TeklaAPIError("Tekla did not insert the level mark.")
            return {"action": action, "drawing": label}

        if action == "add_straight_dimension":
            pts = args.get("points") or []
            if len(pts) < 2:
                raise ValueError("add_straight_dimension requires at least 2 [x, y] points.")
            up_raw = args.get("up_direction", [0, 1])
            if (not isinstance(up_raw, (list, tuple)) or len(up_raw) < 2
                    or not all(isinstance(v, (int, float)) and not isinstance(v, bool)
                               for v in up_raw[:2])
                    or not any(float(v) for v in up_raw[:2])):
                raise ValueError("up_direction must be a non-zero [x, y] vector.")
            up = tsg.Vector(float(up_raw[0]), float(up_raw[1]), 0.0)
            dist = float(args.get("distance", 15.0))
            dim_set = tsd.StraightDimensionSetHandler().CreateDimensionSet(
                view, _point_list(tsd, tsg, pts, "points"), up, dist
            )
            if dim_set is None:
                raise TeklaAPIError("Tekla did not create the dimension set.")
            return {"action": action, "drawing": label, "point_count": len(pts)}

        if action == "add_part_marks":
            wanted = {str(text).strip().casefold() for text in args.get("part_guids") or []}
            added = 0
            for part in _of_type(view, tsd.Part):
                key = str(tekla.model.GetGUIDByIdentifier(part.ModelIdentifier)).casefold()
                if wanted and key not in wanted:
                    continue
                if tsd.Mark(part).Insert():
                    added += 1
            if not added:
                raise ValueError(f"No part was marked: view {view_name!r} shows none of the "
                                 "parts asked for.")
            return {"action": action, "drawing": label, "marks_added": added}

        # merge_marks / split_marks
        marks = net_list(tsd.MarkBase, _of_type(view, tsd.MarkBase))
        if not marks.Count:
            raise ValueError("No marks found in the target view.")
        if action == "merge_marks":
            merged, results = tsd.Operations.Operation.MergeMarks(marks, None)  # .NET out
            if not merged or not results.Count:
                raise TeklaAPIError("Tekla merged no marks. Only marks of the same kind with "
                                    "similar content can be merged.")
            return {"action": action, "drawing": label, "mark_count": marks.Count,
                    "merged_into": results.Count}
        if not tsd.Operations.Operation.SplitMarks(marks):
            raise TeklaAPIError("Tekla split no marks. Only merged marks can be split.")
        return {"action": action, "drawing": label, "mark_count": marks.Count}

    return _with_open_drawing(tekla, drawing_name, save=True, fn=_mutate)


def _is_complete(shape: Dict[str, Any]) -> bool:
    ways = SHAPE_NEEDS.get(str(shape.get("type", "")).strip().lower(), ((),))
    return any(all(shape.get(key) is not None for key in way) for way in ways)


def sketch_in_drawing(tekla, args: Dict[str, Any]) -> Dict[str, Any]:
    """Insert 2D sketch objects (line, polyline, rectangle, circle, arc, polygon)."""
    shapes = args.get("shapes")
    if not isinstance(shapes, list) or not shapes:
        raise ValueError("sketch_in_drawing requires a non-empty 'shapes' list.")

    incomplete = [shape for shape in shapes if not _is_complete(shape)]
    unknown = [shape.get("type") for shape in shapes
               if str(shape.get("type", "")).strip().lower() not in SHAPE_TYPES]
    if unknown:    # before the drawing is opened
        raise ValueError(f"Unknown shape type {unknown[0]!r}. Use one of: "
                         f"{', '.join(SHAPE_TYPES)}.")
    if incomplete:
        needs = "; ".join(f"{kind}: {' or '.join(' + '.join(way) for way in ways)}"
                          for kind, ways in SHAPE_NEEDS.items())
        raise ValueError(f"Something is missing in {incomplete[0]}. Shapes need {needs}.")

    tsd = tekla.TSD
    tsg = tekla.TSG

    def _draw(_handler, drawing):
        view = _find_view_in_drawing(drawing, args.get("view"))
        created = 0
        for shape in shapes:
            stype = str(shape.get("type", "")).strip().lower()
            color = shape.get("color")
            if stype == "line":
                attrs = tsd.Line.LineAttributes()
                _apply_color(tsd, attrs, color)
                obj = tsd.Line(view, _point2d(tsg, shape["start"]), _point2d(tsg, shape["end"]), attrs)
            elif stype == "polyline":
                attrs = tsd.Polyline.PolylineAttributes()
                _apply_color(tsd, attrs, color)
                obj = tsd.Polyline(view, _point_list(tsd, tsg, shape["points"]), attrs)
            elif stype == "rectangle":
                attrs = tsd.Rectangle.RectangleAttributes()
                _apply_color(tsd, attrs, color)
                if shape.get("end") is not None:
                    obj = tsd.Rectangle(view, _point2d(tsg, shape["start"]), _point2d(tsg, shape["end"]), attrs)
                else:
                    obj = tsd.Rectangle(
                        view, _point2d(tsg, shape["start"]),
                        float(shape["width"]), float(shape["height"]), attrs
                    )
            elif stype == "circle":
                attrs = tsd.Circle.CircleAttributes()
                _apply_color(tsd, attrs, color)
                obj = tsd.Circle(view, _point2d(tsg, shape["center"]), float(shape["radius"]), attrs)
            elif stype == "arc":
                attrs = tsd.Arc.ArcAttributes()
                _apply_color(tsd, attrs, color)
                first, last, radius = _arc_for_tekla(shape)
                obj = tsd.Arc(view, _point2d(tsg, first), _point2d(tsg, last), radius, attrs)
            else:  # polygon
                attrs = tsd.Polygon.PolygonAttributes()
                _apply_color(tsd, attrs, color)
                obj = tsd.Polygon(view, _point_list(tsd, tsg, shape["points"]), attrs)

            if not obj.Insert():
                raise TeklaAPIError(f"Tekla did not insert {stype}.")
            created += 1
        return {
            "drawing": dwg_mod._label(drawing),
            "view": getattr(view, "Name", "sheet"),
            "created": created,
        }

    return _with_open_drawing(tekla, args.get("drawing"), save=True, fn=_draw)
