"""Collaboration tools: reference models, point clouds and Tekla Model Sharing.

Only official public Tekla Structures Open API classes are used. Local file
parameters use the key ``path`` so ``remote.check_remote_arguments`` blocks
them automatically over HTTP.
"""
import os
from typing import Any, Dict

from errors import TeklaAPIError
from model_objects import all_or_nothing, find, insert, net_list
from model_objects import guid as _guid
from model_objects import point as _point

REF_ACTIONS = (
    "list",
    "insert",
    "modify",
    "refresh",
    "delete",
    "list_revisions",
    "set_revision",
    "get_objects",
)
POINT_CLOUD_ACTIONS = ("list", "attach", "detach", "set_visibility")
SHARING_ACTIONS = (
    "status",
    "read_in",
    "write_out",
    "create_baseline",
    "reserve_write_out",
    "release_write_out",
)


def _await(task):
    if hasattr(task, "GetAwaiter"):
        return task.GetAwaiter().GetResult()
    return task


def _ref_dict(ref) -> Dict[str, Any]:
    pos = getattr(ref, "Position", None)
    return {
        "guid": _guid(ref),
        "title": getattr(ref, "Title", None),
        "filename": getattr(ref, "Filename", None),
        "active_file_path": getattr(ref, "ActiveFilePath", None),
        "position": [pos.X, pos.Y, pos.Z] if pos is not None else None,
        "scale": getattr(ref, "Scale", None),
        "rotation": getattr(ref, "Rotation", None),
        "visibility": str(getattr(ref, "Visibility", "")),
    }


def manage_reference_models(tekla, args: Dict[str, Any]) -> Dict[str, Any]:
    """List, insert, modify, refresh, delete and inspect reference models."""
    action = str(args.get("action", "")).strip().lower()
    if action not in REF_ACTIONS:
        raise ValueError(f"Unknown action: {action!r}. Use one of: {', '.join(REF_ACTIONS)}.")
    if action not in ("list", "insert"):
        ref = find(tekla, args.get("guid"), "guid", tekla.TSM.ReferenceModel)
    else:
        ref = None
    with tekla._model_coordinates():    # positions are read and set in the work plane
        return _reference_model(tekla, action, ref, args)


def _reference_model(tekla, action: str, ref, args: Dict[str, Any]) -> Dict[str, Any]:
    tsm = tekla.TSM
    tsg = tekla.TSG

    if action == "list":
        refs = [_ref_dict(r) for r in _reference_models(tekla)]
        return {"count": len(refs), "reference_models": refs}

    if action == "insert":
        path = os.path.abspath(str(args.get("path") or "").strip().strip('"'))
        if not args.get("path"):
            raise ValueError("insert requires path.")
        if not os.path.isfile(path):
            raise ValueError(f"There is no file {path}.")
        # Once it is placed, Tekla knows a file only by the path it was placed from
        placed = [r for r in _reference_models(tekla)
                  if os.path.normcase(_file(tekla, r)) == os.path.normcase(path)]
        if placed:
            raise ValueError(f"That file is in the model already, as {_guid(placed[0])}. Use "
                             "modify to move it, or refresh if the file has changed.")
        ref = tsm.ReferenceModel(path, _point(tsg, args.get("position", [0, 0, 0]), "position"),
                                 float(args.get("scale", 1.0)))
        with all_or_nothing(tekla) as made:
            insert(made, ref, "reference model")
        ref.Select()    # Tekla titles it after the file, whatever title it is given
        return {"action": action, "reference_model": _ref_dict(ref)}

    if action == "modify":
        if all(args.get(name) is None for name in ("position", "scale", "visibility")):
            raise ValueError("modify requires position, scale or visibility.")
        if args.get("position") is not None:
            ref.Position = _point(tsg, args["position"], "position")
        if args.get("scale") is not None:
            ref.Scale = float(args["scale"])
        if args.get("visibility") is not None:
            vis_enum = tsm.ReferenceModel.VisibilityEnum
            ref.Visibility = vis_enum.VISIBLE if args["visibility"] else vis_enum.HIDDEN
        if not ref.Modify():
            raise TeklaAPIError("Tekla did not modify the reference model.")
        tekla.model.CommitChanges()
        return {"action": action, "reference_model": _ref_dict(ref)}

    if action == "refresh":
        # False means that the file is the same as before, or that Tekla could not read it
        if not os.path.isfile(_file(tekla, ref)):
            raise ValueError(f"The file is gone, so there is nothing to refresh: {ref.Filename}")
        changed = bool(ref.RefreshFile())
        tekla.model.CommitChanges()
        return {"action": action, "guid": _guid(ref), "changed": changed}

    if action == "delete":
        if not args.get("confirm", False):
            return {
                "action": action,
                "deleted": False,
                "reference_model": _ref_dict(ref),
                "message": "Set confirm=true to delete this reference model.",
            }
        deleted = _guid(ref)
        if not ref.Delete():
            raise TeklaAPIError("Tekla did not delete the reference model.")
        tekla.model.CommitChanges()
        return {"action": action, "deleted": True, "guid": deleted}

    revisions = {rev.Id: rev for rev in ref.GetRevisions() or []} if "revision" in action else {}
    if action == "list_revisions":
        return {"guid": _guid(ref), "revisions": [
            {"revision_id": rev.Id, "filename": rev.FileName,
             "date": rev.Time.ToString("yyyy-MM-dd HH:mm"),
             "is_current": bool(rev.IsCurrentRevision)} for rev in revisions.values()]}

    if action == "set_revision":
        if args.get("revision_id") is None:
            raise ValueError("set_revision requires revision_id.")
        revision = revisions.get(int(args["revision_id"]))
        if revision is None:
            raise ValueError(f"No revision {args['revision_id']}. There are: "
                             f"{', '.join(map(str, revisions)) or 'none'}.")
        if not ref.SetAsCurrentRevision(revision):
            raise TeklaAPIError(f"Tekla did not activate revision {revision.Id}.")
        tekla.model.CommitChanges()
        return {"action": action, "guid": _guid(ref), "revision_id": revision.Id}

    # get_objects
    limit = int(args.get("limit", 100))
    children = tekla._read_all(ref.GetChildren())
    # They have no GUID in Tekla, only the one in the file, such as an IFC GlobalId
    items = [{"id": c.Identifier.ID, "guid_in_file": tekla._report(c, "GUID", None) or None}
             for c in children[:limit]]
    return {"guid": _guid(ref), "total": len(children), "objects": items}


def _file(tekla, ref) -> str:
    """The full path of the file, which Tekla may keep relative to the model folder."""
    return os.path.abspath(os.path.join(tekla.get_model_info()["path"], str(ref.Filename)))


def _reference_models(tekla):
    kind = tekla.TSM.ModelObject.ModelObjectEnum.REFERENCE_MODEL
    return tekla._read_all(tekla.model.GetModelObjectSelector().GetAllObjectsWithType(kind))


def _pc_dict(pc) -> Dict[str, Any]:
    return {
        "guid": str(getattr(pc, "Guid", "")),
        "name": getattr(pc, "Name", None),
        "original_path": getattr(pc, "OriginalPath", None),
        "scale": getattr(pc, "Scale", None),
        "offset": [
            getattr(pc, "OffsetX", 0.0),
            getattr(pc, "OffsetY", 0.0),
            getattr(pc, "OffsetZ", 0.0),
        ],
        "rotation_z": getattr(pc, "RotationZ", None),
    }


def manage_point_clouds(tekla, args: Dict[str, Any]) -> Dict[str, Any]:
    """List, attach, detach and control visibility of point clouds."""
    action = str(args.get("action", "")).strip().lower()
    if action not in POINT_CLOUD_ACTIONS:
        raise ValueError(
            f"Unknown action: {action!r}. Use one of: {', '.join(POINT_CLOUD_ACTIONS)}."
        )

    pc_cls = tekla.TSM.PointCloud
    clouds = list(pc_cls.GetPointClouds() or [])

    if action == "list":
        return {"count": len(clouds), "point_clouds": [_pc_dict(c) for c in clouds]}

    if action == "attach":
        path = str(args.get("path") or "").strip()
        if not path:
            raise ValueError("attach requires path.")
        if not os.path.isfile(path):
            raise ValueError(f"There is no file {path}.")
        pc = pc_cls()
        pc.OriginalPath = path
        if args.get("scale") is not None:
            pc.Scale = float(args["scale"])
        if args.get("offset") is not None:
            off = args["offset"]
            if len(off) != 3:
                raise ValueError("offset must be [x, y, z].")
            pc.OffsetX, pc.OffsetY, pc.OffsetZ = float(off[0]), float(off[1]), float(off[2])
        if args.get("rotation_z") is not None:
            pc.RotationZ = float(args["rotation_z"])
        if not pc.Attach():
            raise TeklaAPIError("Tekla did not attach the point cloud.")
        # Other formats than Potree are converted first, which Tekla does in the background
        return {"action": action, "point_cloud": _pc_dict(pc), "ready": bool(pc.AttachComplete())}

    guid = str(args.get("guid") or "").strip()
    if not guid:
        raise ValueError(f"{action} requires guid.")
    target = next((c for c in clouds if str(getattr(c, "Guid", "")).casefold() == guid.casefold()), None)
    if target is None:
        raise ValueError(f"No point cloud found with GUID {guid!r}.")

    if action == "detach":
        if not args.get("confirm", False):
            return {
                "action": action,
                "detached": False,
                "point_cloud": _pc_dict(target),
                "message": "Set confirm=true to detach this point cloud.",
            }
        if not target.Detach():
            raise TeklaAPIError("Tekla did not detach the point cloud.")
        return {"action": action, "detached": True, "guid": guid}

    # set_visibility
    if args.get("visible") is None:
        raise ValueError("set_visibility requires visible (true/false).")
    visible = bool(args["visible"])
    handler = tekla.TSM.UI.ViewHandler
    view_name = args.get("view_name")
    if view_name:
        views = [
            v for v in tekla._read_all(handler.GetAllViews())
            if str(getattr(v, "Name", "")).strip().casefold() == view_name.strip().casefold()
        ]
        if not views:
            raise ValueError(f"No view named {view_name!r} found.")
    else:
        views = tekla._read_all(handler.GetVisibleViews())
    if not views:
        raise TeklaAPIError("No model view is open.")
    if not target.SetVisibility(net_list(tekla.TSM.UI.View, views), visible):
        raise TeklaAPIError("Tekla did not update point cloud visibility.")
    return {"action": action, "guid": guid, "visible": visible, "views": len(views)}


def manage_model_sharing(tekla, args: Dict[str, Any]) -> Dict[str, Any]:
    """Tekla Model Sharing status, read-in, write-out, baseline and reservation."""
    action = str(args.get("action", "")).strip().lower()
    if action not in SHARING_ACTIONS:
        raise ValueError(
            f"Unknown action: {action!r}. Use one of: {', '.join(SHARING_ACTIONS)}."
        )

    handler = tekla.TSM.ModelSharingHandler()
    comment = str(args.get("comment") or "")
    code = str(args.get("code") or "")

    if action == "status":
        reply = {}
        for name, call in (("shared_models", handler.GetModelsAsync),
                           ("pending_updates", lambda: handler.GetUpdatesAsync(None))):
            result = _await(call())
            if str(result.Code) == "OK":
                reply[name] = len(list(result.Data or []))
            else:
                reply[name], reply[name + "_error"] = None, _reason(result)
        return reply

    calls = {
        "read_in": ("read other people's changes into this model", lambda: handler.ReadInAsync(None)),
        "write_out": ("write out local changes for everyone",
                      lambda: handler.WriteOutAsync(code, comment, None)),
        "create_baseline": ("create a new baseline for everyone",
                            lambda: handler.CreateBaselineAsync(code, comment, None)),
        "reserve_write_out": ("keep others from writing out next",
                              lambda: handler.ReserveNextWriteOutAsync(comment)),
        "release_write_out": ("give up the reserved write-out",
                              lambda: handler.ReleaseNextWriteOutAsync(comment)),
    }
    what, call = calls[action]
    if action != "read_in" and not comment.strip():
        raise ValueError(f"{action} requires a comment.")
    if not args.get("confirm", False):
        return {"action": action, "executed": False, "message": f"Set confirm=true to {what}."}
    result = _await(call())
    if str(result.Code) != "OK":
        raise TeklaAPIError(f"Tekla Model Sharing did not {what}: {_reason(result)}")
    return {"action": action, "succeeded": True, "notes": [str(n) for n in result.Notifications or []]}


def _reason(result) -> str:
    return " ".join(filter(None, (str(result.Code), str(result.ErrorDetails or ""))))
