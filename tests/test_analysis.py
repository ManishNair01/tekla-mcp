"""Tests for analysis.py."""
from types import SimpleNamespace
from unittest.mock import MagicMock

import pytest

import analysis
from errors import TeklaAPIError
from model_fakes import fake_tekla, guid, recorded


def _load_tekla():
    tekla = fake_tekla()
    group = tekla.add("LoadGroup", GroupName="DL")
    tekla.model.GetModelObjectSelector.return_value.GetAllObjectsWithType.return_value = [group]
    return tekla, group


def test_create_load_group_and_point_load():
    tekla, group = _load_tekla()
    made = recorded(tekla, "LoadPoint")
    result = analysis.manage_loads(tekla, {"action": "create_load_group", "group_name": "LL"})
    assert result["group_name"] == "LL"
    with pytest.raises(ValueError, match="already"):
        analysis.manage_loads(tekla, {"action": "create_load_group", "group_name": "dl"})

    analysis.manage_loads(tekla, {"action": "create_point_load", "group_name": "DL",
                                  "position": [0, 0, 3000], "force": [0, 0, -10000]})
    assert made[0].P.Z == -10000.0
    with pytest.raises(ValueError, match="at least 4"):
        analysis.manage_loads(tekla, {"action": "create_uniform_load", "p1": [0, 0, -1],
                                      "polygon": [[0, 0, 0], [1, 0, 0], [1, 1, 0]]})


def test_delete_loads_asks_first_and_spares_parts():
    tekla, group = _load_tekla()
    beam = tekla.add("Beam")
    args = {"action": "delete_loads", "guids": [guid(group)]}
    preview = analysis.manage_loads(tekla, args)
    assert (preview["deleted"], preview["would_delete"][0]["group"]) == (0, "DL")
    group.Delete.assert_not_called()

    with pytest.raises(ValueError, match="is a Beam"):
        analysis.manage_loads(tekla, {**args, "guids": [guid(group), guid(beam)],
                                      "confirm": True})
    group.Delete.assert_not_called()
    assert analysis.manage_loads(tekla, {**args, "confirm": True})["deleted"] == 1


@pytest.fixture
def analysed():
    """A mock with one analysis model, whose void methods return None."""
    tekla, _ = _load_tekla()
    model = MagicMock(AnalysisModelName="MainModel", AnalysisEngine="SAP2000",
                      AnalysisMethod="FIRST_ORDER", ConstructionMethod="FULL",
                      PhysicalFrozen=False, ResultsFrozen=True)
    model.AnalysisParts = []
    model.AnalysisNodes = [SimpleNamespace(
        Label=SimpleNamespace(Prefix="N", Number=3), IsUserNode=False, IsUserSupport=True,
        Position=SimpleNamespace(X=1.0, Y=2.0, Z=3.0))]
    model.AnalysisLoadCombinations = []
    api = tekla.TSA.Analysis.return_value
    api.GetAnalysisObjectSelector.return_value.GetAnalysisModels.return_value = [model]
    handler = tekla.TSA.AnalysisModelHandler.return_value
    handler.GetActiveModel.return_value = model
    for method in (handler.SetActiveModel, handler.AddPart, handler.RemovePart):
        method.return_value = None
    return tekla, model, handler


def _run(tekla, action, **args):
    return analysis.manage_analysis_models(tekla, {"action": action, **args})


def test_analysis_models_and_nodes(analysed):
    tekla, _, handler = analysed
    assert _run(tekla, "list_models")["models"][0]["name"] == "MainModel"
    active = _run(tekla, "set_active_model", model_name="mainmodel")
    assert active["active_model"]["name"] == "MainModel"
    assert _run(tekla, "list_nodes")["nodes"][0]["label"] == "N3"
    with pytest.raises(ValueError, match="There are: MainModel"):
        _run(tekla, "list_parts", model_name="Other")
    handler.GetActiveModel.return_value = MagicMock(AnalysisModelName="Other")
    with pytest.raises(TeklaAPIError, match="did not activate"):
        _run(tekla, "set_active_model", model_name="MainModel")


def test_parts_are_only_added_where_the_model_takes_them(analysed):
    tekla, model, handler = analysed
    tekla._selected_parts.return_value = [tekla.add("Beam")]
    with pytest.raises(ValueError, match="chooses its own parts"):
        _run(tekla, "add_selected_parts")
    handler.AddPart.assert_not_called()
    model.ConstructionMethod = "SELECTED_PARTS"
    assert _run(tekla, "add_selected_parts")["selected"] == 1


def test_a_model_given_by_name_is_read_first(analysed):
    tekla, model, _ = analysed
    _run(tekla, "list_parts", model_name=model.AnalysisModelName)
    model.Select.assert_called()    # it has no parts or loads before that


def test_unreadable_load_combinations_are_reported(analysed):
    tekla, _, _ = analysed
    tekla._read_all.side_effect = [RuntimeError("Load combination ID is not valid")]
    with pytest.raises(TeklaAPIError, match="could not read"):
        _run(tekla, "list_load_combinations")
