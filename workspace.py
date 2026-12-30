"""Clash checking, visualization, model workspace, catalogs and settings.

Only official public Tekla Structures Open API classes are used.
"""
import math
import threading
from typing import Any, Dict, List, Optional

from errors import TeklaAPIError
from model_objects import across, net_list, numbers
from model_objects import guid as _guid
from model_objects import point as _point
from model_objects import vector as _vector

VIS_ACTIONS = (
    "set_color",
    "set_transparency",
    "clear_colors",
    "unhide_all",
    "list_views",
    "set_view_representation",
    "add_clip_plane",
    "clear_clip_planes",
    "draw_graphics",
    "clear_graphics",
)
TRANSPARENCY_MODES = {
    "hidden": "HIDDEN",
    "transparent": "TRANSPARENT",
    "semitransparent": "SEMITRANSPARENT",
    "semivisible": "SEMIVISIBLE",
    "visible": "VISIBLE",
}
WORKSPACE_ACTIONS = (
    "get_project_info",
    "set_project_info",
    "save_model",
    "get_work_plane",
    "set_work_plane",
    "reset_work_plane",
    "list_base_points",
    "create_base_point",
    "set_current_base_point",
    "get_model_history",
)
PROJECT_INFO_FIELDS = (
    "Name",
    "ProjectNumber",
    "Builder",
    "Designer",
    "Description",
    "Location",
    "Address",
    "Town",
    "Region",
    "Country",
    "PostalCode",
    "StartDate",
    "EndDate",
    "Info1",
    "Info2",
    "Object",
)
CATALOG_KINDS = (
    "profiles",
    "materials",
    "bolts",
    "rebars",
    "meshes",
    "shapes",
    "components",
    "finishes",
    "printers",
    "user_properties",
    "advanced_option",
    "tekla_info",
)


def _find_view(tekla, view_name: Optional[str]):
    handler = tekla.TSM.UI.ViewHandler
    if view_name:
        target = view_name.strip().casefold()
        for view in tekla._read_all(handler.GetAllViews()):
            if str(getattr(view, "Name", "")).strip().casefold() == target:
                return view
        raise ValueError(f"No view named {view_name!r} found.")
    view = handler.GetActiveView()
    if view is None:
        visible = tekla._read_all(handler.GetVisibleViews())
        view = visible[0] if visible else None
    if view is None:
        raise TeklaAPIError("No model view is open.")
    return view


def _color(tsm_ui, rgb, alpha: float = 1.0):
    if not isinstance(rgb, (list, tuple)) or len(rgb) != 3:
        raise ValueError("rgb must be [r, g, b] with values from 0.0 to 1.0.")
    r, g, b = (float(c) for c in rgb)
    a = float(alpha)
    if not all(0.0 <= v <= 1.0 for v in (r, g, b, a)):
        raise ValueError("rgb and alpha values must be between 0.0 and 1.0.")
    return tsm_ui.Color(r, g, b, a)


def run_clash_check(tekla, args: Dict[str, Any]) -> Dict[str, Any]:
    """Run Tekla's clash checker on the currently selected objects."""
    selected = tekla.get_selected_objects()
    if len(selected) < 2:
        raise ValueError("Select at least 2 objects in Tekla before running clash check.")

    timeout = float(args.get("timeout_seconds", 30.0))
    limit = int(args.get("limit", 100))

    done = threading.Event()
    clashes: List = []
    lock = threading.Lock()

    def on_clash(data):    # on Tekla's thread, so only note it here
        with lock:
            clashes.append(data)

    def on_done(_number_of_clashes=0):
        done.set()

    handler = tekla.model.GetClashCheckHandler()
    events = tekla.TSM.Events()
    events.ClashDetected += on_clash
    events.ClashCheckDone += on_done
    events.Register()
    try:
        started = handler.RunClashCheck()
        if started is False:
            raise TeklaAPIError("Tekla did not start the clash check.")
        completed = done.wait(timeout=max(0.1, timeout))
        if not completed:
            handler.StopClashCheck()
    finally:
        try:
            events.UnRegister()
        except Exception:
            pass

    with lock:
        found = list(clashes)
    return {
        "completed": completed,
        "total_clashes": len(found),
        "clashes": [_clash(data) for data in found[:limit]],
    }


def _clash(data) -> Dict[str, Any]:
    row: Dict[str, Any] = {}
    for number, obj in enumerate((data.Object1, data.Object2), 1):
        if obj is not None:
            obj.Select()    # only its GUID is filled in before this
        row[f"object{number}_guid"] = _guid(obj) if obj is not None else None
        row[f"object{number}_name"] = getattr(obj, "Name", None)
    row["clash_type"] = str(data.Type).replace("CLASH_TYPE_", "").lower()
    if data.Overlap:    # Tekla mostly leaves it at 0
        row["overlap_mm"] = round(float(data.Overlap), 2)
    return row


def _views(tekla, ui) -> Dict[str, Any]:
    views = []
    for view in tekla._read_all(ui.ViewHandler.GetAllViews()):
        wa = getattr(view, "WorkArea", None)
        views.append({
            "name": getattr(view, "Name", None),
            "is_visible": bool(view.IsVisible()) if hasattr(view, "IsVisible") else None,
            "representation": getattr(view, "CurrentRepresentation", None),
            "work_area_min": (
                [round(wa.MinPoint.X, 1), round(wa.MinPoint.Y, 1), round(wa.MinPoint.Z, 1)]
                if wa is not None and getattr(wa, "MinPoint", None) is not None else None
            ),
            "work_area_max": (
                [round(wa.MaxPoint.X, 1), round(wa.MaxPoint.Y, 1), round(wa.MaxPoint.Z, 1)]
                if wa is not None and getattr(wa, "MaxPoint", None) is not None else None
            ),
        })
    return {"count": len(views), "views": views}


def manage_visualization(tekla, args: Dict[str, Any]) -> Dict[str, Any]:
    """Temporary colors, transparency, views, clip planes and graphics."""
    action = str(args.get("action", "")).strip().lower()
    if action not in VIS_ACTIONS:
        raise ValueError(f"Unknown action: {action!r}. Use one of: {', '.join(VIS_ACTIONS)}.")

    ui = tekla.TSM.UI
    tsg = tekla.TSG
    vis = ui.ModelObjectVisualization

    if action == "set_color":
        color = _color(ui, args.get("rgb", [1.0, 0.0, 0.0]), args.get("alpha", 1.0))
        if args.get("whole_model", False):
            vis.SetTemporaryStateForAll(color)
            return {"action": action, "scope": "whole_model"}
        selected = tekla.get_selected_objects()
        if not selected:
            raise ValueError("Select objects first, or set whole_model=true.")
        vis.SetTemporaryState(net_list(tekla.TSM.ModelObject, selected), color)
        return {"action": action, "count": len(selected)}

    if action == "set_transparency":
        mode_key = str(args.get("transparency", "")).strip().lower()
        if mode_key not in TRANSPARENCY_MODES:
            raise ValueError(
                f"Unknown transparency: {mode_key!r}. Use one of: {', '.join(TRANSPARENCY_MODES)}."
            )
        mode = getattr(ui.TemporaryTransparency, TRANSPARENCY_MODES[mode_key])
        if args.get("whole_model", False):
            vis.SetTransparencyForAll(mode)
            return {"action": action, "scope": "whole_model", "transparency": mode_key}
        selected = tekla.get_selected_objects()
        if not selected:
            raise ValueError("Select objects first, or set whole_model=true.")
        vis.SetTransparency(net_list(tekla.TSM.ModelObject, selected), mode)
        return {"action": action, "count": len(selected), "transparency": mode_key}

    if action == "clear_colors":
        if args.get("selected_only", False):
            selected = tekla.get_selected_objects()
            if not selected:
                raise ValueError("Select objects first, or leave selected_only=false.")
            vis.ClearTemporaryStates(net_list(tekla.TSM.ModelObject, selected))
            return {"action": action, "count": len(selected)}
        vis.ClearAllTemporaryStates()
        return {"action": action, "scope": "all"}

    if action == "unhide_all":
        vis.UnhideParts()
        return {"action": action, "ok": True}

    if action == "list_views":
        with tekla._model_coordinates():    # work areas are read in the work plane
            return _views(tekla, ui)

    if action == "set_view_representation":
        rep = str(args.get("representation") or "").strip()
        if not rep:
            raise ValueError("set_view_representation requires representation name.")
        view = _find_view(tekla, args.get("view_name"))
        # Tekla takes any name, also one that does not exist
        files = tekla.TS.TeklaStructuresFiles(tekla.get_model_info()["path"])
        known = sorted(set(files.GetMultiDirectoryFileList("rep", False)), key=str.casefold)
        match = next((name for name in known if name.casefold() == rep.casefold()), None)
        if match is None:
            raise ValueError(f"No representation {rep!r}. There are: {', '.join(known)}.")
        rep = match
        view.CurrentRepresentation = rep
        if not view.Modify():
            raise TeklaAPIError(f"Tekla did not set view representation to {rep!r}.")
        return {"action": action, "view": view.Name, "representation": rep}

    if action == "add_clip_plane":
        view = _find_view(tekla, args.get("view_name"))
        plane = ui.ClipPlane()
        plane.View = view
        plane.Location = _point(tsg, args.get("location"), "location")
        plane.UpVector = _vector(tsg, args.get("up_vector", [0, 0, 1]), "up_vector")
        with tekla._model_coordinates():
            if not plane.Insert():
                raise TeklaAPIError("Tekla did not insert the clip plane.")
        return {"action": action, "view": view.Name, "clip_plane_id": getattr(plane, "ClipPlaneID", None)}

    if action == "clear_clip_planes":
        view = _find_view(tekla, args.get("view_name"))
        planes = list(view.GetClipPlanes() or [])
        removed = 0
        for plane in planes:
            if plane.Delete():
                removed += 1
        return {"action": action, "view": view.Name, "removed": removed}

    drawer = ui.GraphicsDrawer()
    if action == "clear_graphics":
        import System
        ids = args.get("graphics_ids")
        if ids:
            drawer.RemoveTemporaryGraphicsObjects(
                net_list(System.Int32, [int(number) for number in ids]))
            return {"action": action, "removed": len(ids)}
        raise ValueError("Provide graphics_ids to remove temporary graphics objects.")

    # draw_graphics
    gtype = str(args.get("graphics_type", "line")).strip().lower()
    color = _color(ui, args.get("rgb", [1.0, 0.0, 0.0]), args.get("alpha", 1.0))
    if gtype not in ("line", "polyline", "text"):
        raise ValueError("graphics_type must be 'line', 'polyline' or 'text'.")
    pts = [_point(tsg, entry, "points") for entry in args.get("points") or []]
    text = str(args.get("text") or "")
    if gtype == "text" and (len(pts) != 1 or not text):
        raise ValueError("text graphics require points=[[x, y, z]] and non-empty text.")
    if gtype == "line" and len(pts) != 2:
        raise ValueError("line graphics require 2 [x, y, z] points.")
    if gtype == "polyline" and len(pts) < 2:
        raise ValueError("polyline graphics require at least 2 [x, y, z] points.")
    with tekla._model_coordinates():
        if gtype == "text":
            drawn = drawer.DrawText(pts[0], text, color)
        elif gtype == "line":
            drawn = drawer.DrawLineSegment(pts[0], pts[1], color)
        else:
            number = drawer.DrawPolyLine(_polyline(ui, tsg, pts, color, int(args.get("width", 2))))
            return {"action": action, "graphics_type": gtype, "graphics_id": number}
    if not drawn:
        raise TeklaAPIError(f"Tekla did not draw the {gtype}.")
    return {"action": action, "graphics_type": gtype, "ok": True}


def _polyline(ui, tsg, points, color, width: int):
    return ui.GraphicPolyLine(tsg.PolyLine(net_list(tsg.Point, points)), color, width,
                              ui.GraphicPolyLine.LineType.Solid)


def _base_point(model, name: str):
    """The base point with this name. GetBasePointByName gives one that is not there."""
    return next((bp for bp in model.GetProjectInfo().GetBasePoints() or []
                 if str(bp.Name).casefold() == name.casefold()), None)


def _base_point_dict(bp) -> Dict[str, Any]:
    return {
        "guid": str(bp.Guid),
        "name": getattr(bp, "Name", None),
        "description": getattr(bp, "Description", None),
        "coordinate_system": getattr(bp, "CoordinateSystem", None),
        "north_south": getattr(bp, "NorthSouth", None),
        "east_west": getattr(bp, "EastWest", None),
        "elevation": getattr(bp, "Elevation", None),
        "location_in_model": [
            getattr(bp, "LocationInModelX", 0.0),
            getattr(bp, "LocationInModelY", 0.0),
            getattr(bp, "LocationInModelZ", 0.0),
        ],
        "angle_to_north": getattr(bp, "AngleToNorth", None),
        "is_current": bool(getattr(bp, "IsCurrentBasePoint", False)),
        "is_project_base_point": bool(getattr(bp, "IsProjectBasePoint", False)),
    }


def manage_model_workspace(tekla, args: Dict[str, Any]) -> Dict[str, Any]:
    """Project info, saving, work plane, base points and model history."""
    action = str(args.get("action", "")).strip().lower()
    if action not in WORKSPACE_ACTIONS:
        raise ValueError(f"Unknown action: {action!r}. Use one of: {', '.join(WORKSPACE_ACTIONS)}.")

    model = tekla.model
    tsg = tekla.TSG

    if action == "get_project_info":
        info = model.GetProjectInfo()
        return {field: getattr(info, field, None) for field in PROJECT_INFO_FIELDS}

    if action == "set_project_info":
        info = model.GetProjectInfo()
        values = args.get("fields") or {}
        if not values:
            raise ValueError("set_project_info requires a non-empty 'fields' dict.")
        lookup = {f.lower(): f for f in PROJECT_INFO_FIELDS}
        updated = []
        for k, v in values.items():
            target = lookup.get(str(k).strip().lower())
            if target is None:
                raise ValueError(
                    f"Unknown ProjectInfo field {k!r}. Use one of: {', '.join(PROJECT_INFO_FIELDS)}."
                )
            setattr(info, target, str(v))
            updated.append(target)
        if not info.Modify():
            raise TeklaAPIError("Tekla did not update ProjectInfo.")
        model.CommitChanges()
        return {"action": action, "updated": updated}

    if action == "save_model":
        if not args.get("confirm", False):
            return {"action": action, "ok": False,
                    "message": "Set confirm=true to save the model over the one on disk. "
                               "Everything changed since the last save is saved with it."}
        handler = tekla.TSM.ModelHandler()
        comment = str(args.get("comment") or "Saved via Tekla MCP")
        user = str(args.get("user") or tekla.TS.TeklaStructuresInfo.GetCurrentUser() or "")
        ok = handler.Save(comment, user)
        if not ok:
            raise TeklaAPIError("Tekla did not save the model.")
        return {"action": action, "ok": True, "comment": comment}

    planes = model.GetWorkPlaneHandler()
    if action == "get_work_plane":
        return _work_plane(tsg, planes.GetCurrentTransformationPlane())

    if action in ("set_work_plane", "reset_work_plane"):
        saved = planes.GetCurrentTransformationPlane()
        new = None
        if action == "set_work_plane":
            axis_x, axis_y = args.get("axis_x") or [1, 0, 0], args.get("axis_y") or [0, 1, 0]
            if not across(numbers(axis_x, "axis_x"), numbers(axis_y, "axis_y")):
                raise ValueError("axis_x and axis_y must point in different directions.")
            new = tsg.CoordinateSystem(_point(tsg, args.get("origin"), "origin"),
                                       _vector(tsg, axis_x, "axis_x"),
                                       _vector(tsg, axis_y, "axis_y"))
        # A plane is read in the coordinates of the one before it, so start from the model's
        done = planes.SetCurrentTransformationPlane(tekla.TSM.TransformationPlane())
        if done and new is not None:
            done = planes.SetCurrentTransformationPlane(tekla.TSM.TransformationPlane(new))
        if not done:
            planes.SetCurrentTransformationPlane(saved)
            raise TeklaAPIError("Tekla did not change the work plane.")
        tekla.TSM.UI.ViewHandler.RedrawWorkplane()
        return {"action": action, **_work_plane(tsg, planes.GetCurrentTransformationPlane())}

    if action == "list_base_points":
        bps = list(model.GetProjectInfo().GetBasePoints() or [])
        return {"count": len(bps), "base_points": [_base_point_dict(bp) for bp in bps]}

    if action == "create_base_point":
        name = str(args.get("name") or "").strip()
        if not name:
            raise ValueError("create_base_point requires name.")
        if _base_point(model, name) is not None:
            raise ValueError(f"There already is a base point named {name!r}.")
        bp = tekla.TSM.BasePoint(name)
        for key, prop in (("description", "Description"), ("coordinate_system", "CoordinateSystem")):
            if args.get(key) is not None:
                setattr(bp, prop, str(args[key]))
        for key, prop in (
            ("north_south", "NorthSouth"),
            ("east_west", "EastWest"),
            ("elevation", "Elevation"),
            ("angle_to_north", "AngleToNorth"),
        ):
            if args.get(key) is not None:
                val = args[key]
                if isinstance(val, bool):
                    raise ValueError(f"{key} must be a number, not a boolean.")
                if key == "angle_to_north" and abs(float(val)) > 2 * math.pi:
                    raise ValueError("angle_to_north is in radians, so it is at most 6.28.")
                setattr(bp, prop, float(val))
        if args.get("location_in_model") is not None:
            loc = _point(tsg, args["location_in_model"], "location_in_model")
            bp.LocationInModelX, bp.LocationInModelY, bp.LocationInModelZ = loc.X, loc.Y, loc.Z
        if not bp.Insert():
            raise TeklaAPIError("Tekla did not create the base point.")
        model.CommitChanges()
        return {"action": action, "base_point": _base_point_dict(bp)}

    if action == "set_current_base_point":
        name = str(args.get("name") or "").strip()
        if not name:
            raise ValueError("set_current_base_point requires name.")
        bp = _base_point(model, name)
        if bp is None:
            raise ValueError(f"No base point named {name!r}.")
        # BasePoint.SetAsCurrent only lasts until its result is disposed of
        if not model.GetProjectInfo().SetCurrentCoordsysToBasePoint(bp):
            raise TeklaAPIError("Tekla did not set the current base point.")
        return {"action": action, "name": name}

    # get_model_history
    changes = tekla.TSH.ModelHistory.GetLocalChanges()
    if changes is None:
        return {"modified_count": 0, "deleted_count": 0}
    return {
        "modified_count": len(tekla._read_all(changes.Modified)) if changes.Modified else 0,
        "deleted_count": len(tekla._read_all(changes.Deleted)) if changes.Deleted else 0,
    }


def _work_plane(tsg, plane) -> Dict[str, Any]:
    """Where a work plane is, in model coordinates."""
    to_model = plane.TransformationMatrixToGlobal
    origin, x, y = (to_model.Transform(tsg.Point(*spot))
                    for spot in ((0.0, 0.0, 0.0), (1.0, 0.0, 0.0), (0.0, 1.0, 0.0)))
    return {"origin": [round(value, 2) for value in (origin.X, origin.Y, origin.Z)],
            "axis_x": [round(value, 6) for value in
                       (x.X - origin.X, x.Y - origin.Y, x.Z - origin.Z)],
            "axis_y": [round(value, 6) for value in
                       (y.X - origin.X, y.Y - origin.Y, y.Z - origin.Z)]}


def _item_summary(catalog: str, item) -> Dict[str, Any]:
    if catalog == "profiles":
        # Fixed profiles have a name; parametric ones a prefix that sizes are added to
        if hasattr(item, "ProfilePrefix"):
            return {"prefix": item.ProfilePrefix, "type": str(item.ProfileItemType)}
        return {"name": item.ProfileName, "type": str(item.ProfileItemType)}
    if catalog == "materials":
        return {"name": item.MaterialName, "type": str(item.Type)}
    if catalog == "bolts":
        return {"standard": item.Standard, "size": item.Size, "type": str(item.Type)}
    if catalog == "rebars":
        return {"grade": item.Grade, "size": item.Size, "usage": item.Usage,
                "bend_radius": item.BendRadius}
    if catalog == "meshes":
        return {"name": item.Name, "grade": item.Grade}
    if catalog == "shapes":
        return {"name": item.Name, "guid": item.Guid}
    if catalog == "components":
        return {"name": item.UIName or item.Name, "internal_name": item.Name,
                "number": item.Number, "type": str(item.Type)}
    if catalog == "finishes":
        return {"name": item.Abbreviation, "description": item.Description}
    if catalog == "printers":
        return {"name": item.Name}
    return {"name": item.Name, "label": item.GetLabel(), "type": str(item.Type)}


def query_catalogs_and_settings(tekla, args: Dict[str, Any]) -> Dict[str, Any]:
    """Query Tekla catalogs, advanced options and installation info."""
    catalog = str(args.get("catalog", "")).strip().lower()
    if catalog not in CATALOG_KINDS:
        raise ValueError(f"Unknown catalog: {catalog!r}. Use one of: {', '.join(CATALOG_KINDS)}.")

    if catalog == "tekla_info":
        info = tekla.TS.TeklaStructuresInfo
        return {
            "version": info.GetCurrentProgramVersion(),
            "build": info.GetBuildNumber(),
            "plugins_folder": info.GetPluginsFolder(),
            "common_appdata": info.GetCommonAppDataFolder(),
            "local_appdata": info.GetLocalAppDataFolder(),
        }

    if catalog == "advanced_option":
        opt = str(args.get("option_name") or "").strip()
        if not opt:
            raise ValueError("catalog='advanced_option' requires option_name (e.g. 'XS_SYSTEM').")
        found, value = tekla.TS.TeklaStructuresSettings.GetAdvancedOption(opt, "")
        if not found or value == "":    # Tekla says it found names that do not exist
            return {"option": opt, "value": None,
                    "message": "Not set, or there is no option with this name."}
        return {"option": opt, "value": value}

    handler = tekla.TSC.CatalogHandler()
    getter_map = {
        "profiles": "GetProfileItems",
        "materials": "GetMaterialItems",
        "bolts": "GetBoltItems",
        "rebars": "GetRebarItems",
        "meshes": "GetMeshItems",
        "shapes": "GetShapeItems",
        "components": "GetComponentItems",
        "finishes": "GetSteelFinishItems",
        "printers": "GetPrinterItems",
        "user_properties": "GetUserPropertyItems",
    }
    search = str(args.get("search") or "").strip().casefold()
    limit = int(args.get("limit", 50))
    found = getattr(handler, getter_map[catalog])()
    # Finishes come as an ordinary .NET collection, the others as Tekla enumerators
    items = list(found) if catalog == "finishes" else tekla._read_all(found)
    rows = []
    for item in items:
        row = _item_summary(catalog, item)
        if search and not any(search in str(v).casefold() for v in row.values() if v is not None):
            continue
        rows.append(row)
    return {"catalog": catalog, "total": len(rows), "items": rows[:limit]}
