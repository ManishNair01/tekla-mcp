"""Loads, load groups and structural analysis models via Tekla Open API.

Only official public ``Tekla.Structures.Model`` and
``Tekla.Structures.Analysis`` classes are used.
"""
from typing import Any, Dict

from errors import TeklaAPIError
from model_objects import all_or_nothing, find, find_all, insert, numbers
from model_objects import guid as _guid
from model_objects import point as _point

LOAD_ACTIONS = (
    "list_load_groups",
    "create_load_group",
    "list_loads",
    "create_point_load",
    "create_line_load",
    "create_area_load",
    "create_uniform_load",
    "create_temperature_load",
    "delete_loads",
)
ANALYSIS_ACTIONS = (
    "list_models",
    "get_active_model",
    "set_active_model",
    "list_parts",
    "list_nodes",
    "list_load_combinations",
    "add_selected_parts",
    "remove_selected_parts",
)


def _vector(tsg, coords, label: str):
    """A load, which unlike a direction may be zero at one end."""
    return tsg.Vector(*numbers(coords, label))


def _find_load_group(tekla, name: str | None):
    if not name:
        return None
    enum = tekla.TSM.ModelObject.ModelObjectEnum
    selector = tekla.model.GetModelObjectSelector()
    for lg in tekla._read_all(selector.GetAllObjectsWithType(enum.LOAD_GROUP)):
        if str(getattr(lg, "GroupName", "")).strip().casefold() == name.strip().casefold():
            return lg
    raise ValueError(f"No load group named {name!r} found.")


def manage_loads(tekla, args: Dict[str, Any]) -> Dict[str, Any]:
    """Create, list and delete load groups and structural loads."""
    action = str(args.get("action", "")).strip().lower()
    if action not in LOAD_ACTIONS:
        raise ValueError(f"Unknown action: {action!r}. Use one of: {', '.join(LOAD_ACTIONS)}.")

    tsm = tekla.TSM
    tsg = tekla.TSG
    enum = tsm.ModelObject.ModelObjectEnum
    selector = tekla.model.GetModelObjectSelector()

    if action == "list_load_groups":
        groups = [
            {
                "guid": _guid(lg),
                "name": getattr(lg, "GroupName", None),
                "group_type": str(getattr(lg, "GroupType", "")),
                "direction": str(getattr(lg, "Direction", "")),
            }
            for lg in tekla._read_all(selector.GetAllObjectsWithType(enum.LOAD_GROUP))
        ]
        return {"count": len(groups), "load_groups": groups}

    if action == "create_load_group":
        name = str(args.get("group_name") or "").strip()
        if not name:
            raise ValueError("create_load_group requires group_name.")
        type_name = str(args.get("group_type", "EUROCODE_PERMANENT_LOAD")).strip().upper()
        lg_enum = tsm.LoadGroup.LoadGroupType
        if not hasattr(lg_enum, type_name):
            raise ValueError(f"Unknown LoadGroupType: {type_name!r}.")
        if name.casefold() in (str(group.GroupName).strip().casefold() for group in
                               tekla._read_all(selector.GetAllObjectsWithType(enum.LOAD_GROUP))):
            raise ValueError(f"There already is a load group named {name!r}.")
        lg = tsm.LoadGroup()
        lg.GroupName = name
        lg.GroupType = getattr(lg_enum, type_name)
        lg.Direction = tsm.LoadGroup.LoadGroupDirection.DIR_Z    # Tekla's own default
        with all_or_nothing(tekla) as made:
            insert(made, lg, "load group")
        return {"action": action, "guid": _guid(lg), "group_name": name, "group_type": type_name}

    if action == "list_loads":
        rows = []
        for t in (enum.LOAD_POINT, enum.LOAD_LINE, enum.LOAD_AREA, enum.LOAD_UNIFORM, enum.LOAD_TEMPERATURE):
            for ld in tekla._read_all(selector.GetAllObjectsWithType(t)):
                rows.append({
                    "guid": _guid(ld),
                    "type": ld.GetType().Name,
                    "group": _group_name(ld),
                })
        return {"count": len(rows), "loads": rows}

    if action == "delete_loads":
        # A GUID can be a part's: only loads and load groups are deleted here
        found = find_all(tekla, args.get("guids"), "guids", tsm.Load, tsm.LoadGroup)
        listed = [{"guid": _guid(obj), "type": type(obj).__name__,
                   "group": _group_name(obj)} for obj in found]
        if not args.get("confirm", False):
            return {"action": action, "deleted": 0, "would_delete": listed,
                    "message": "Set confirm=true to delete these."}
        refused = [row["guid"] for obj, row in zip(found, listed) if not obj.Delete()]
        tekla.model.CommitChanges()
        return {"action": action, "deleted": len(found) - len(refused), "refused": refused}

    group = _find_load_group(tekla, args.get("group_name"))
    father_id = None
    if args.get("father_guid"):
        father_id = find(tekla, args["father_guid"], "father_guid", tsm.Part).Identifier

    with all_or_nothing(tekla) as made:
        if action == "create_point_load":
            load = tsm.LoadPoint()
            load.Position = _point(tsg, args.get("position"), "position")
            load.P = _vector(tsg, args.get("force"), "force")
            if args.get("moment") is not None:
                load.Moment = _vector(tsg, args["moment"], "moment")
        elif action == "create_line_load":
            load = tsm.LoadLine()
            load.Position1 = _point(tsg, args.get("position1"), "position1")
            load.Position2 = _point(tsg, args.get("position2"), "position2")
            load.P1 = _vector(tsg, args.get("p1"), "p1")
            load.P2 = _vector(tsg, args.get("p2", args.get("p1")), "p2")
        elif action == "create_area_load":
            load = tsm.LoadArea()
            load.Position1 = _point(tsg, args.get("position1"), "position1")
            load.Position2 = _point(tsg, args.get("position2"), "position2")
            load.Position3 = _point(tsg, args.get("position3"), "position3")
            load.P1 = _vector(tsg, args.get("p1"), "p1")
            load.P2 = _vector(tsg, args.get("p2", args.get("p1")), "p2")
            load.P3 = _vector(tsg, args.get("p3", args.get("p1")), "p3")
        elif action == "create_uniform_load":
            pts = args.get("polygon")
            if not isinstance(pts, list) or len(pts) < 4:    # Tekla refuses 3
                raise ValueError("create_uniform_load requires polygon with at least 4 points.")
            load = tsm.LoadUniform()
            poly = tsm.Polygon()
            for p in pts:
                poly.Points.Add(_point(tsg, p, "polygon"))
            load.Polygon = poly
            load.P1 = _vector(tsg, args.get("p1"), "p1")
        else:  # create_temperature_load
            load = tsm.LoadTemperature()
            load.Position1 = _point(tsg, args.get("position1"), "position1")
            load.Position2 = _point(tsg, args.get("position2"), "position2")
            if args.get("temp_change") is not None:
                load.TemperatureChangeForAxialElongation = float(args["temp_change"])
            if args.get("temp_diff_top_bottom") is not None:
                load.TemperatureDifferentialTopToBottom = float(args["temp_diff_top_bottom"])
            if args.get("temp_diff_side_to_side") is not None:
                load.TemperatureDifferentialSideToSide = float(args["temp_diff_side_to_side"])

        if group is not None:
            load.Group = group
        if father_id is not None:
            load.FatherId = father_id
        insert(made, load, action[len("create_"):].replace("_", " "))

    return {"action": action, "guid": _guid(load)}


def _group_name(obj):
    """The name of a load group, or of the group a load is in."""
    if hasattr(obj, "GroupName"):
        return obj.GroupName
    return obj.Group.GroupName if obj.Group is not None else None


def _analysis_model_dict(am) -> Dict[str, Any]:
    return {
        "name": am.AnalysisModelName,
        "engine": am.AnalysisEngine,
        "method": str(am.AnalysisMethod),
        "construction": str(am.ConstructionMethod),
        "physical_frozen": bool(am.PhysicalFrozen),
        "results_frozen": bool(am.ResultsFrozen),
    }


def _analysis_model(tekla, analysis, name):
    """The analysis model with this name, or the active one."""
    if not name:
        active = tekla.TSA.AnalysisModelHandler().GetActiveModel()
        if active is None or not active.AnalysisModelName:
            raise ValueError("No analysis model is active; give model_name.")
        active.Select()
        return active
    models = tekla._read_all(analysis.GetAnalysisObjectSelector().GetAnalysisModels())
    for model in models:
        if model.AnalysisModelName.strip().casefold() == str(name).strip().casefold():
            model.Select()    # it has no parts or loads before this
            return model
    known = ", ".join(model.AnalysisModelName for model in models) or "none"
    raise ValueError(f"No analysis model named {name!r}. There are: {known}.")


def manage_analysis_models(tekla, args: Dict[str, Any]) -> Dict[str, Any]:
    """Inspect and update Tekla structural analysis models and load combinations."""
    action = str(args.get("action", "")).strip().lower()
    if action not in ANALYSIS_ACTIONS:
        raise ValueError(
            f"Unknown action: {action!r}. Use one of: {', '.join(ANALYSIS_ACTIONS)}."
        )

    tsa = tekla.TSA
    analysis = tsa.Analysis()
    if not analysis.GetConnectionStatus():
        raise TeklaAPIError("Cannot reach Tekla's analysis API. Is a model open?")
    handler = tsa.AnalysisModelHandler()
    limit = int(args.get("limit", 100))

    if action == "list_models":
        models = [_analysis_model_dict(m) for m in
                  tekla._read_all(analysis.GetAnalysisObjectSelector().GetAnalysisModels())]
        return {"count": len(models), "models": models}

    if action == "get_active_model":
        active = handler.GetActiveModel()
        if active is None or not active.AnalysisModelName:
            return {"active_model": None}
        active.Select()
        return {"active_model": _analysis_model_dict(active)}

    if action == "set_active_model":
        name = str(args.get("model_name") or "").strip()
        if not name:
            raise ValueError("set_active_model requires model_name.")
        model = _analysis_model(tekla, analysis, name)
        handler.SetActiveModel(model)    # returns nothing, so look whether it worked
        active = handler.GetActiveModel()
        if active is None or active.AnalysisModelName != model.AnalysisModelName:
            raise TeklaAPIError(f"Tekla did not activate analysis model {name!r}.")
        return {"action": action, "active_model": _analysis_model_dict(model)}

    model = _analysis_model(tekla, analysis, args.get("model_name"))
    if action == "list_parts":
        parts = tekla._read_all(model.AnalysisParts)
        rows = [{"name": p.PartName,
                 "profile": p.Profile.Name if p.Profile is not None else None,
                 "material": p.Material.Name if p.Material is not None else None,
                 "part_type": str(p.PartType)} for p in parts[:limit]]
        return {"model": model.AnalysisModelName, "total": len(parts), "parts": rows}

    if action == "list_nodes":
        nodes = tekla._read_all(model.AnalysisNodes)
        rows = [{"label": f"{n.Label.Prefix}{n.Label.Number}" if n.Label is not None else None,
                 "is_user_node": bool(n.IsUserNode),
                 "is_user_support": bool(n.IsUserSupport),
                 "position": ([n.Position.X, n.Position.Y, n.Position.Z]
                              if n.Position is not None else None)} for n in nodes[:limit]]
        return {"model": model.AnalysisModelName, "total": len(nodes), "nodes": rows}

    if action == "list_load_combinations":
        try:
            combos = tekla._read_all(model.AnalysisLoadCombinations)
        except Exception as error:    # those made through the API cannot be read back
            raise TeklaAPIError(f"Tekla could not read the load combinations: {error}")
        rows = [{"name": c.Name, "type": str(c.Type),
                 "group_ids": [i.ID for i in c.GroupIDs or []],
                 "scaling_factors": list(c.ScalingFactors or [])} for c in combos[:limit]]
        return {"model": model.AnalysisModelName, "total": len(combos), "combinations": rows}

    # add_selected_parts, remove_selected_parts
    if "SELECTED_PARTS" not in str(model.ConstructionMethod):
        raise ValueError(f"Analysis model {model.AnalysisModelName!r} chooses its own parts "
                         f"({model.ConstructionMethod}), so none can be added or removed.")
    parts = tekla._selected_parts()
    before = len(tekla._read_all(model.AnalysisParts))
    change = handler.AddPart if action == "add_selected_parts" else handler.RemovePart
    for part in parts:
        change(model, part)
    tekla.model.CommitChanges()
    after = _analysis_model(tekla, analysis, model.AnalysisModelName)
    return {"action": action, "model": model.AnalysisModelName, "selected": len(parts),
            "parts_before": before, "parts_after": len(tekla._read_all(after.AnalysisParts))}
