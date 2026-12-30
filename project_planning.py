"""Project planning: Phase Manager and Task Manager tools.

Only official public Tekla Structures Open API classes are used.
"""
from datetime import datetime
from typing import Any, Dict, Optional

from errors import TeklaAPIError
from model_objects import all_or_nothing, find, insert
from model_objects import guid as _guid

PHASE_ACTIONS = ("list", "create", "modify", "assign_to_selected", "set_current")
TASK_ACTIONS = (
    "list_tasks",
    "create_task",
    "modify_task",
    "delete_task",
    "assign_selected",
    "remove_selected",
    "add_dependency",
    "list_worktypes",
    "create_worktype",
)
DEPENDENCY_TYPES = {
    "finish_to_start": "FINISH_TO_START",
    "start_to_start": "START_TO_START",
    "finish_to_finish": "FINISH_TO_FINISH",
    "start_to_finish": "START_TO_FINISH",
}


def _parse_date(value: Optional[str]):
    if not value:
        return None
    try:
        dt = datetime.fromisoformat(str(value).strip().replace("Z", "+00:00"))
    except ValueError as err:
        raise ValueError(f"Invalid ISO date {value!r}. Use YYYY-MM-DD.") from err
    import System
    return System.DateTime(dt.year, dt.month, dt.day, dt.hour, dt.minute, dt.second)


def _format_date(dt) -> Optional[str]:
    if dt is None:
        return None
    try:
        if getattr(dt, "Year", 1) <= 1970:    # what Tekla gives for a date not set
            return None
        return f"{dt.Year:04d}-{dt.Month:02d}-{dt.Day:02d}"
    except Exception:
        return str(dt)


def _phase_dict(phase) -> Dict[str, Any]:
    return {
        "number": phase.PhaseNumber,
        "name": phase.PhaseName,
        "comment": phase.PhaseComment,
        "is_current": bool(phase.IsCurrentPhase),
    }


def _find_phase(tekla, number: int):
    for phase in tekla.model.GetPhases():
        if phase.PhaseNumber == number:
            return phase
    return None


def manage_phases(tekla, args: Dict[str, Any]) -> Dict[str, Any]:
    """List, create, modify, assign or set current model phase."""
    action = str(args.get("action", "")).strip().lower()
    if action not in PHASE_ACTIONS:
        raise ValueError(f"Unknown action: {action!r}. Use one of: {', '.join(PHASE_ACTIONS)}.")

    if action == "list":
        phases = [_phase_dict(p) for p in tekla.model.GetPhases()]
        return {"count": len(phases), "phases": phases}

    if args.get("phase_number") is None:
        raise ValueError(f"{action} requires phase_number.")
    number = int(args["phase_number"])

    if action == "create":
        if _find_phase(tekla, number) is not None:
            raise ValueError(f"Phase {number} already exists.")
        phase = tekla.TSM.Phase(
            number,
            str(args.get("phase_name", f"Phase {number}")),
            str(args.get("phase_comment", "")),
            0,
        )
        if not phase.Insert():
            raise TeklaAPIError(f"Tekla did not create phase {number}.")
        tekla.model.CommitChanges()
        return {"action": action, "phase": _phase_dict(phase)}

    phase = _find_phase(tekla, number)
    if phase is None:
        raise ValueError(f"Phase {number} does not exist.")

    if action == "modify":
        if args.get("phase_name") is None and args.get("phase_comment") is None:
            raise ValueError("modify requires phase_name or phase_comment.")
        if args.get("phase_name") is not None:
            phase.PhaseName = str(args["phase_name"])
        if args.get("phase_comment") is not None:
            phase.PhaseComment = str(args["phase_comment"])
        if not phase.Modify():
            raise TeklaAPIError(f"Tekla did not modify phase {number}.")
        tekla.model.CommitChanges()
        return {"action": action, "phase": _phase_dict(phase)}

    if action == "set_current":
        phase.IsCurrentPhase = 1
        if not phase.Modify():
            raise TeklaAPIError(f"Tekla did not set phase {number} as current.")
        tekla.model.CommitChanges()
        phase = _find_phase(tekla, number)
        if not phase.IsCurrentPhase:
            raise TeklaAPIError(f"Tekla did not set phase {number} as current.")
        return {"action": action, "phase": _phase_dict(phase)}

    # assign_to_selected
    selected = tekla.get_selected_objects()
    if not selected:
        raise ValueError("Select objects in Tekla first.")
    refused = [_guid(obj) for obj in selected if not obj.SetPhase(phase)]
    tekla.model.CommitChanges()
    if len(refused) == len(selected):
        raise TeklaAPIError(f"Tekla put none of the {len(selected)} object(s) in phase {number}.")
    return {"action": action, "phase_number": number, "assigned": len(selected) - len(refused),
            "refused": refused}


def _task_dict(task) -> Dict[str, Any]:
    return {
        "guid": _guid(task),
        "name": getattr(task, "Name", None),
        "description": getattr(task, "Description", None),
        "planned_start": _format_date(getattr(task, "PlannedStartDate", None)),
        "planned_end": _format_date(getattr(task, "PlannedEndDate", None)),
        "actual_start": _format_date(getattr(task, "ActualStartDate", None)),
        "actual_end": _format_date(getattr(task, "ActualEndDate", None)),
        "completeness": task.Completeness,
        "critical": bool(task.Critical),
        "scenario": task.Scenario.Name if task.Scenario is not None else None,
    }


def _apply_task_fields(task, args: Dict[str, Any]) -> None:
    if args.get("name") is not None:
        task.Name = str(args["name"])
    if args.get("description") is not None:
        task.Description = str(args["description"])
    if args.get("completeness") is not None:
        done = round(float(args["completeness"]))    # whole percent in Tekla
        if not 0 <= done <= 100:
            raise ValueError("completeness must be from 0 to 100 percent.")
        task.Completeness = done
    if args.get("critical") is not None:
        task.Critical = bool(args["critical"])
    for key, prop in (
        ("planned_start", "PlannedStartDate"),
        ("planned_end", "PlannedEndDate"),
        ("actual_start", "ActualStartDate"),
        ("actual_end", "ActualEndDate"),
    ):
        dt = _parse_date(args.get(key))
        if dt is not None:
            setattr(task, prop, dt)


def _array_list(items):
    from System.Collections import ArrayList
    result = ArrayList()    # Tekla does not take a Python list
    for item in items:
        result.Add(item)
    return result


def manage_tasks(tekla, args: Dict[str, Any]) -> Dict[str, Any]:
    """Manage Task Manager tasks, worktypes, dependencies and object assignments."""
    action = str(args.get("action", "")).strip().lower()
    if action not in TASK_ACTIONS:
        raise ValueError(f"Unknown action: {action!r}. Use one of: {', '.join(TASK_ACTIONS)}.")

    tsm = tekla.TSM
    enum = tsm.ModelObject.ModelObjectEnum
    selector = tekla.model.GetModelObjectSelector()

    if action == "list_tasks":
        tasks = [_task_dict(t) for t in tekla._read_all(selector.GetAllObjectsWithType(enum.TASK))]
        return {"count": len(tasks), "tasks": tasks}

    if action == "list_worktypes":
        wts = [
            {"guid": _guid(w), "name": getattr(w, "Name", None)}
            for w in tekla._read_all(selector.GetAllObjectsWithType(enum.TASK_WORKTYPE))
        ]
        return {"count": len(wts), "worktypes": wts}

    if action == "create_worktype":
        name = str(args.get("name") or "").strip()
        if not name:
            raise ValueError("create_worktype requires name.")
        wt = tsm.TaskWorktype()
        wt.Name = name
        with all_or_nothing(tekla) as made:
            insert(made, wt, "task worktype")
        return {"action": action, "guid": _guid(wt), "name": name}

    if action == "create_task":
        if not args.get("name"):
            raise ValueError("create_task requires name.")
        task = tsm.Task()
        _apply_task_fields(task, args)
        with all_or_nothing(tekla) as made:
            insert(made, task, "task")
        return {"action": action, "task": _task_dict(task)}

    task = find(tekla, args.get("task_guid"), "task_guid", tsm.Task)

    if action == "modify_task":
        _apply_task_fields(task, args)
        if not task.Modify():
            raise TeklaAPIError("Tekla did not modify the task.")
        tekla.model.CommitChanges()
        return {"action": action, "task": _task_dict(task)}

    if action == "delete_task":
        if not args.get("confirm", False):
            return {
                "action": action,
                "deleted": False,
                "task": _task_dict(task),
                "message": "Set confirm=true to delete this task.",
            }
        deleted = _guid(task)
        # Tekla would leave these behind, tied to a task that is gone
        links = tekla._read_all(task.GetDependencies())
        if not all(link.Delete() for link in links):
            raise TeklaAPIError("Tekla did not delete the task's dependencies.")
        if not task.Delete():
            raise TeklaAPIError("Tekla did not delete the task.")
        tekla.model.CommitChanges()
        return {"action": action, "deleted": True, "guid": deleted,
                "dependencies_deleted": len(links)}

    if action == "assign_selected":
        selected = tekla.get_selected_objects()
        if not selected:
            raise ValueError("Select objects in Tekla first.")
        if not task.AddObjectsToTask(_array_list(selected)):
            raise TeklaAPIError("Tekla did not assign objects to the task.")
        tekla.model.CommitChanges()
        return {"action": action, "task_guid": _guid(task), "count": len(selected)}

    if action == "remove_selected":
        selected = tekla.get_selected_objects()
        if not selected:
            raise ValueError("Select objects in Tekla first.")
        if not task.RemoveObjectsFromTask(_array_list(selected)):
            raise TeklaAPIError("Tekla did not remove objects from the task.")
        tekla.model.CommitChanges()
        return {"action": action, "task_guid": _guid(task), "count": len(selected)}

    # add_dependency
    secondary = find(tekla, args.get("secondary_task_guid"), "secondary_task_guid", tsm.Task)
    dep_key = str(args.get("dependency_type", "finish_to_start")).strip().lower()
    if dep_key not in DEPENDENCY_TYPES:
        raise ValueError(
            f"Unknown dependency_type: {dep_key!r}. Use one of: {', '.join(DEPENDENCY_TYPES)}."
        )
    dep = tsm.TaskDependency(task, secondary)
    dep.DependencyType = getattr(tsm.TaskDependency.DependencyTypeEnum, DEPENDENCY_TYPES[dep_key])
    if args.get("lag") is not None:
        dep.Lag = int(args["lag"])
    with all_or_nothing(tekla) as made:
        insert(made, dep, "task dependency")
    return {
        "action": action,
        "guid": _guid(dep),
        "dependency_type": dep_key,
    }
