"""Selecting, reading properties and zooming, against a fake Tekla."""
from types import SimpleNamespace
from unittest.mock import Mock, patch

import pytest

from tekla_model import ArrayList, TeklaAPIError, TeklaModel


class FakePart:
    """Stands in for Tekla.Structures.Model.Part."""

    def __init__(self, name="BEAM", profile="IPE300", material="S355JR",
                 finish="", tekla_class="2", phase=1):
        self.Name = name
        self.Profile = SimpleNamespace(ProfileString=profile)
        self.Material = SimpleNamespace(MaterialString=material)
        self.Finish = finish
        self.Class = tekla_class  # a string in the Tekla API
        self.phase = phase

    def GetPhase(self, phase):
        return True, SimpleNamespace(PhaseNumber=self.phase)


BEAM = FakePart()
COLUMN = FakePart(name="COLUMN", profile="HEA200", material="S235JR",
                  finish="PAINT", tekla_class="3", phase=2)
NOT_A_PART = SimpleNamespace(Name="BEAM", Class="2")
BEAM_GUID = "0f8fad5b-d9cb-469f-a165-70867728950e"
UNKNOWN_GUID = "7c9e6679-7425-40de-944b-e07fc1f90ae7"


@pytest.fixture
def selection_utils():
    """TeklaModel over a two-part model that records what gets selected."""
    utils = TeklaModel.__new__(TeklaModel)
    utils.selector = Mock()
    utils.TSM = SimpleNamespace(
        Part=FakePart,
        UI=SimpleNamespace(ModelObjectSelector=lambda: utils.selector))
    utils.TS = SimpleNamespace(Identifier=lambda guid: guid.ToString())
    utils.model = Mock()
    utils.model.GetModelObjectSelector.return_value.GetAllObjects.return_value = [
        BEAM, COLUMN, NOT_A_PART]
    utils.model.SelectModelObject.side_effect = {BEAM_GUID: BEAM}.get
    return utils


def selected_in_tekla(utils):
    """The objects in the .NET ArrayList handed to Tekla."""
    items = utils.selector.Select.call_args.args[0]
    assert isinstance(items, ArrayList)
    return list(items)


class TestSelectByFilter:
    """Filtered selection picks matching parts only."""

    @pytest.mark.parametrize("criteria, expected", [
        ({"profile": "IPE300"}, BEAM),
        ({"profile": "hea200"}, COLUMN),
        ({"material": "S235JR"}, COLUMN),
        ({"name": "BEAM"}, BEAM),
        ({"finish": "paint"}, COLUMN),
        ({"element_type": "column"}, COLUMN),
        ({"phase": 2}, COLUMN),
    ])
    def test_each_criterion(self, selection_utils, criteria, expected):
        assert selection_utils.select_by_filter(criteria) == 1
        assert selected_in_tekla(selection_utils) == [expected]

    def test_all_criteria_must_match(self, selection_utils):
        mixed = {"profile": "IPE300", "material": "S235JR"}
        assert selection_utils.select_by_filter(mixed) == 0
        selection_utils.selector.Select.assert_not_called()

    @pytest.mark.parametrize("criteria", [{}, {"element_type": "girder"}])
    def test_refuses_an_unusable_filter(self, selection_utils, criteria):
        with pytest.raises(ValueError):
            selection_utils.select_by_filter(criteria)
        selection_utils.selector.Select.assert_not_called()

    def test_refuses_a_misspelled_criterion(self):
        with pytest.raises(ValueError, match="materail"):
            TeklaModel.__new__(TeklaModel).select_by_filter(
                {"profile": "IPE300", "materail": "S355JR"})


class TestSelectByGuid:
    """Selection by GUID."""

    def test_selects_the_objects_that_exist(self, selection_utils):
        assert selection_utils.select_by_guid([BEAM_GUID, UNKNOWN_GUID]) == 1
        assert selected_in_tekla(selection_utils) == [BEAM]

    def test_bad_guid_selects_nothing(self, selection_utils):
        with pytest.raises(ValueError, match="not-a-guid"):
            selection_utils.select_by_guid([BEAM_GUID, "not-a-guid"])
        selection_utils.selector.Select.assert_not_called()

    def test_selection_tekla_rejects_is_an_error(self, selection_utils):
        selection_utils.selector.Select.return_value = False
        with pytest.raises(TeklaAPIError):
            selection_utils.select_by_guid([BEAM_GUID])


class TestElementProperties:
    """Properties read from a part."""

    def test_weight_comes_from_the_report_property(self, selection_utils):
        part = FakePart()
        part.Identifier = SimpleNamespace(GUID=SimpleNamespace(ToString=lambda: BEAM_GUID))
        part.GetReportProperty = lambda name, default: (name == "WEIGHT", 276.006)

        assert selection_utils.part_properties(part)["weight_kg"] == 276.01


class TestZoomToSelection:
    """Test zooming model views to the selected parts."""

    class Part:
        def __init__(self, low, high):
            self.solid = SimpleNamespace(
                MinimumPoint=SimpleNamespace(**dict(zip("XYZ", low))),
                MaximumPoint=SimpleNamespace(**dict(zip("XYZ", high))),
            )

        def GetSolid(self):
            return self.solid

    @staticmethod
    def views(*items):
        queue = list(items)
        enumerator = SimpleNamespace(Current=None)

        def move_next():
            if not queue:
                return False
            enumerator.Current = queue.pop(0)
            return True

        enumerator.MoveNext = move_next
        return enumerator

    @pytest.fixture
    def utils(self):
        utils = TeklaModel.__new__(TeklaModel)
        utils.TSM = Mock()
        utils.TSM.Part = self.Part
        utils.TSG = Mock()
        utils.TSG.Point.side_effect = lambda x, y, z: (x, y, z)
        utils.TSG.AABB.side_effect = lambda low, high: (low, high)
        utils.get_selected_objects = Mock(return_value=[
            self.Part((0, 0, 0), (1000, 100, 300)),
            self.Part((-200, 50, 100), (500, 400, 200)),
        ])
        return utils

    def test_box_encloses_all_parts_in_visible_views(self, utils):
        handler = utils.TSM.UI.ViewHandler
        handler.GetSelectedViews.return_value = self.views()
        handler.GetVisibleViews.return_value = self.views("3d")
        handler.ZoomToBoundingBox.return_value = True

        assert utils.zoom_to_selection(margin=100) == 1
        handler.ZoomToBoundingBox.assert_called_once_with(
            "3d", ((-300, -100, -100), (1100, 500, 400)))

    def test_selected_views_take_priority(self, utils):
        handler = utils.TSM.UI.ViewHandler
        handler.GetSelectedViews.return_value = self.views("plan")
        handler.ZoomToBoundingBox.return_value = True

        assert utils.zoom_to_selection() == 1
        handler.GetVisibleViews.assert_not_called()

    def test_nothing_selected(self, utils):
        utils.get_selected_objects.return_value = []

        with pytest.raises(ValueError):
            utils.zoom_to_selection()
        utils.TSM.UI.ViewHandler.ZoomToBoundingBox.assert_not_called()

    def test_no_open_view(self, utils):
        handler = utils.TSM.UI.ViewHandler
        handler.GetSelectedViews.return_value = self.views()
        handler.GetVisibleViews.return_value = self.views()

        with pytest.raises(TeklaAPIError, match="No model view"):
            utils.zoom_to_selection()
