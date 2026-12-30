"""Tests for project_planning.py."""
from unittest.mock import MagicMock

import pytest

import project_planning
from errors import TeklaAPIError
from model_fakes import fake_tekla, guid, recorded


def _phase(number, current=0):
    return MagicMock(PhaseNumber=number, PhaseName=f"Phase {number}", PhaseComment="",
                     IsCurrentPhase=current)


def test_phases_list_create_and_assign():
    tekla = fake_tekla()
    tekla.model.GetPhases.return_value = [_phase(1, current=1)]
    tekla._read_all.side_effect = AssertionError("phases are a collection, not an enumerator")
    listed = project_planning.manage_phases(tekla, {"action": "list"})
    assert listed["phases"][0]["is_current"] is True

    tekla.TSM.Phase.return_value = _phase(2)
    created = project_planning.manage_phases(
        tekla, {"action": "create", "phase_number": 2, "phase_name": "Erection"})
    assert created["phase"]["number"] == 2

    good, bad = tekla.add("Beam"), tekla.add("Beam")
    good.SetPhase.return_value, bad.SetPhase.return_value = True, False
    tekla.get_selected_objects.return_value = [good, bad]
    args = {"action": "assign_to_selected", "phase_number": 1}
    result = project_planning.manage_phases(tekla, args)
    assert (result["assigned"], result["refused"]) == (1, [guid(bad)])
    good.SetPhase.return_value = False
    with pytest.raises(TeklaAPIError, match="none of the 2"):
        project_planning.manage_phases(tekla, args)


def test_set_current_phase_looks_whether_it_worked():
    tekla = fake_tekla()
    tekla.model.GetPhases.side_effect = lambda: [_phase(1)]
    with pytest.raises(TeklaAPIError, match="as current"):
        project_planning.manage_phases(tekla, {"action": "set_current", "phase_number": 1})


def test_modify_phase_needs_a_change():
    tekla = fake_tekla()
    tekla.model.GetPhases.return_value = [_phase(1)]
    with pytest.raises(ValueError, match="requires phase_name"):
        project_planning.manage_phases(tekla, {"action": "modify", "phase_number": 1})


def test_create_task_with_whole_percent():
    tekla = fake_tekla()
    made = recorded(tekla, "Task")
    project_planning.manage_tasks(tekla, {"action": "create_task", "name": "Erect",
                                          "completeness": 40.0})
    assert made[0].Completeness == 40 and isinstance(made[0].Completeness, int)
    with pytest.raises(ValueError, match="0 to 100"):
        project_planning.manage_tasks(tekla, {"action": "create_task", "name": "Erect",
                                              "completeness": 140})


def test_delete_task_asks_first_and_only_takes_tasks():
    tekla = fake_tekla()
    task, beam = tekla.add("Task"), tekla.add("Beam")
    args = {"action": "delete_task", "task_guid": guid(task)}
    assert project_planning.manage_tasks(tekla, args)["deleted"] is False
    task.Delete.assert_not_called()
    assert project_planning.manage_tasks(tekla, {**args, "confirm": True})["deleted"] is True

    with pytest.raises(ValueError, match="is a Beam, not a Task"):
        project_planning.manage_tasks(tekla, {"action": "delete_task", "task_guid": guid(beam),
                                              "confirm": True})
    beam.Delete.assert_not_called()


def test_add_dependency():
    tekla = fake_tekla()
    made = recorded(tekla, "TaskDependency")
    result = project_planning.manage_tasks(tekla, {
        "action": "add_dependency", "task_guid": guid(tekla.add("Task")),
        "secondary_task_guid": guid(tekla.add("Task")), "lag": 2})
    assert result["guid"] == guid(made[0])


def test_manage_tasks_rejects_bad_date():
    with pytest.raises(ValueError, match="Invalid ISO date"):
        project_planning.manage_tasks(fake_tekla(), {
            "action": "create_task", "name": "Bad", "planned_start": "not-a-date"})


def test_a_deleted_task_takes_its_dependencies_along():
    tekla = fake_tekla()
    task, link = tekla.add("Task", Completeness=0), tekla.add("TaskDependency")
    task.GetDependencies.return_value = [link]
    args = {"action": "delete_task", "task_guid": guid(task)}
    project_planning.manage_tasks(tekla, args)
    link.Delete.assert_not_called()
    result = project_planning.manage_tasks(tekla, {**args, "confirm": True})
    assert result["dependencies_deleted"] == 1
    link.Delete.assert_called_once()


def test_a_date_that_is_not_set_is_left_out():
    assert project_planning._format_date(MagicMock(Year=1970, Month=1, Day=1)) is None
    assert project_planning._format_date(MagicMock(Year=2027, Month=1, Day=4)) == "2027-01-04"
