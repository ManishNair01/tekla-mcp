"""Tests for workspace.py."""
from unittest.mock import MagicMock

import pytest

import workspace
from errors import TeklaAPIError


class FakeEvent:
    def __init__(self):
        self.handlers = []

    def __iadd__(self, fn):
        self.handlers.append(fn)
        return self

    def fire(self, *args):
        for h in list(self.handlers):
            h(*args)


@pytest.fixture(autouse=True)
def plain_lists(monkeypatch):
    monkeypatch.setattr(workspace, "net_list", lambda kind, items: list(items))


def _mock_tekla():
    tekla = MagicMock()
    tekla._read_all.side_effect = lambda x: list(x)
    tekla.TSG.Point.side_effect = lambda x, y, z: (x, y, z)
    tekla.TSG.Vector.side_effect = lambda x, y, z: (x, y, z)
    return tekla


def test_run_clash_check_collects_clashes_and_unregisters():
    tekla = _mock_tekla()
    o1, o2 = MagicMock(), MagicMock()
    o1.Identifier.GUID.ToString.return_value = "g1"
    o2.Identifier.GUID.ToString.return_value = "g2"
    o1.Name, o2.Name = "B1", "C1"
    tekla.get_selected_objects.return_value = [o1, o2]

    ev = MagicMock()
    ev.ClashDetected = FakeEvent()
    ev.ClashCheckDone = FakeEvent()
    tekla.TSM.Events.return_value = ev

    clash = MagicMock(Object1=o1, Object2=o2, Type="CLASH_TYPE_CLASH", Overlap=12.345)
    o1.Name = ""    # as Tekla hands it over, until it is selected
    o1.Select.side_effect = lambda: setattr(o1, "Name", "B1")

    def start():
        ev.ClashDetected.fire(clash)
        ev.ClashCheckDone.fire(1)
        return True

    handler = tekla.model.GetClashCheckHandler.return_value
    handler.RunClashCheck.side_effect = start

    res = workspace.run_clash_check(tekla, {"timeout_seconds": 2.0})
    assert res["completed"] is True
    assert res["total_clashes"] == 1
    assert res["clashes"][0] == {
        "object1_guid": "g1", "object1_name": "B1", "object2_guid": "g2", "object2_name": "C1",
        "clash_type": "clash", "overlap_mm": 12.35}
    ev.UnRegister.assert_called_once()


def test_run_clash_check_requires_two_objects():
    tekla = _mock_tekla()
    tekla.get_selected_objects.return_value = [MagicMock()]
    with pytest.raises(ValueError, match="at least 2"):
        workspace.run_clash_check(tekla, {})


def test_manage_visualization_color_and_transparency():
    tekla = _mock_tekla()
    tekla.get_selected_objects.return_value = [MagicMock()]

    res = workspace.manage_visualization(tekla, {"action": "set_color", "rgb": [1, 0, 0]})
    assert res["count"] == 1
    tekla.TSM.UI.ModelObjectVisualization.SetTemporaryState.assert_called_once()

    res2 = workspace.manage_visualization(tekla, {
        "action": "set_transparency",
        "transparency": "transparent",
        "whole_model": True,
    })
    assert res2["scope"] == "whole_model"
    tekla.TSM.UI.ModelObjectVisualization.SetTransparencyForAll.assert_called_once()


def test_save_asks_first_and_uses_two_arg_signature():
    tekla = _mock_tekla()
    tekla.TS.TeklaStructuresInfo.GetCurrentUser.return_value = "tester"
    tekla.TSM.ModelHandler.return_value.Save.return_value = True

    args = {"action": "save_model", "comment": "ckpt"}
    assert workspace.manage_model_workspace(tekla, args)["ok"] is False
    tekla.TSM.ModelHandler.return_value.Save.assert_not_called()

    res = workspace.manage_model_workspace(tekla, {**args, "confirm": True})
    assert res["ok"] is True
    tekla.TSM.ModelHandler.return_value.Save.assert_called_once_with("ckpt", "tester")


def test_query_catalogs_and_settings_advanced_option_and_materials():
    tekla = _mock_tekla()
    tekla.TS.TeklaStructuresSettings.GetAdvancedOption.return_value = (True, "C:\\sys")
    opt = workspace.query_catalogs_and_settings(tekla, {
        "catalog": "advanced_option",
        "option_name": "XS_SYSTEM",
    })
    assert opt == {"option": "XS_SYSTEM", "value": "C:\\sys"}
    tekla.TS.TeklaStructuresSettings.GetAdvancedOption.return_value = (True, "")
    opt = workspace.query_catalogs_and_settings(tekla, {
        "catalog": "advanced_option", "option_name": "XS_NOT_REAL"})
    assert opt["value"] is None

    m1 = MagicMock(MaterialName="S355JR", Type="MATERIAL_STEEL")
    m2 = MagicMock(MaterialName="C30/37", Type="MATERIAL_CONCRETE")
    tekla.TSC.CatalogHandler.return_value.GetMaterialItems.return_value = [m1, m2]

    mats = workspace.query_catalogs_and_settings(tekla, {"catalog": "materials", "search": "355"})
    assert mats["total"] == 1
    assert mats["items"][0]["name"] == "S355JR"


def test_representation_is_set_on_the_view():
    tekla = _mock_tekla()
    view = MagicMock()
    view.Name = "3d"
    tekla.TSM.UI.ViewHandler.GetAllViews.return_value = [view]
    tekla.TS.TeklaStructuresFiles.return_value.GetMultiDirectoryFileList.return_value = [
        "standard"]
    args = {"action": "set_view_representation", "view_name": "3d", "representation": "standard"}
    with pytest.raises(ValueError, match="There are: standard"):
        workspace.manage_visualization(tekla, {**args, "representation": "none"})
    workspace.manage_visualization(tekla, args)
    assert view.CurrentRepresentation == "standard"
    view.Modify.return_value = False
    with pytest.raises(TeklaAPIError):
        workspace.manage_visualization(tekla, args)


def test_graphics_are_drawn_in_model_coordinates():
    tekla = _mock_tekla()
    workspace.manage_visualization(tekla, {"action": "draw_graphics", "graphics_type": "line",
                                           "points": [[0, 0, 0], [1, 0, 0]]})
    tekla._model_coordinates.assert_called_once()
    with pytest.raises(ValueError, match="2 \\[x"):
        workspace.manage_visualization(tekla, {"action": "draw_graphics", "graphics_type": "line",
                                               "points": [[0, 0, 0]]})


def test_set_work_plane_starts_from_the_model_plane():
    tekla = _mock_tekla()
    planes = tekla.model.GetWorkPlaneHandler.return_value
    planes.SetCurrentTransformationPlane.side_effect = [True, False, True]
    saved = planes.GetCurrentTransformationPlane.return_value
    with pytest.raises(TeklaAPIError, match="work plane"):
        workspace.manage_model_workspace(tekla, {"action": "set_work_plane",
                                                 "origin": [0, 0, 3000]})
    calls = planes.SetCurrentTransformationPlane.call_args_list
    assert len(calls) == 3 and calls[-1].args == (saved,)    # put back as it was
    assert tekla.TSM.TransformationPlane.call_args_list[0].args == ()


def test_base_points_are_looked_up_by_name():
    tekla = _mock_tekla()
    point = MagicMock()
    point.Name = "Site"
    info = tekla.model.GetProjectInfo.return_value
    info.GetBasePoints.return_value = [point]
    args = {"action": "set_current_base_point", "name": "site"}
    workspace.manage_model_workspace(tekla, args)
    info.SetCurrentCoordsysToBasePoint.assert_called_once_with(point)
    with pytest.raises(ValueError, match="No base point"):
        workspace.manage_model_workspace(tekla, {**args, "name": "other"})
    with pytest.raises(ValueError, match="already"):
        workspace.manage_model_workspace(tekla, {**args, "action": "create_base_point"})


def test_tekla_info_leaves_the_user_out():
    tekla = _mock_tekla()
    tekla.TS.TeklaStructuresInfo.GetCurrentUser.return_value = "someone@example.com"
    info = workspace.query_catalogs_and_settings(tekla, {"catalog": "tekla_info"})
    assert "someone@example.com" not in info.values()


@pytest.mark.parametrize("rgb, alpha", [
    ([255, 0, 0], 1.0),
    ([-0.1, 0, 0], 1.0),
    ([1, 0, 0], 1.5),
])
def test_color_rejects_out_of_range_values(rgb, alpha):
    tekla = _mock_tekla()
    with pytest.raises(ValueError, match="between 0.0 and 1.0"):
        workspace._color(tekla.TSM.UI, rgb, alpha)


def test_create_base_point_parses_numeric_strings_and_rejects_bool():
    tekla = _mock_tekla()
    info = tekla.model.GetProjectInfo.return_value
    info.GetBasePoints.return_value = []
    bp = tekla.TSM.BasePoint.return_value
    bp.Insert.return_value = True

    workspace.manage_model_workspace(tekla, {
        "action": "create_base_point",
        "name": "BP1",
        "north_south": "12.5",
        "angle_to_north": 0.5,
    })
    assert bp.NorthSouth == 12.5
    assert bp.AngleToNorth == 0.5

    with pytest.raises(ValueError, match="radians"):
        workspace.manage_model_workspace(tekla, {
            "action": "create_base_point", "name": "BP3", "angle_to_north": 45})

    with pytest.raises(ValueError, match="not a boolean"):
        workspace.manage_model_workspace(tekla, {
            "action": "create_base_point",
            "name": "BP2",
            "elevation": True,
        })


def test_get_model_history_handles_none():
    tekla = _mock_tekla()
    tekla.TSH.ModelHistory.GetLocalChanges.return_value = None
    assert workspace.manage_model_workspace(tekla, {"action": "get_model_history"}) == {
        "modified_count": 0,
        "deleted_count": 0,
    }
