"""Unit tests for curved beams and runs with bends (Tekla is mocked)."""

import asyncio
import json
import math
from unittest.mock import MagicMock, Mock

import pytest

import curved_beams
import tools
from curved_beams import CORNER, ON_ARC, PLAIN
from errors import TeklaAPIError
from test_create_members import make_utils

RADIUS = 685.8
ELBOW = {"name": "BEND 101", "profile": "PD457*9.5", "material": "s355jr", "radius": RADIUS,
         "points": [[0, 0, 0], [2000, 0, 0], [2000, 2000, 0]]}


def on_circle(radius, degrees):
    """A point on a sloping circle that passes through 100, 200, 300."""
    turn = math.radians(degrees)
    along, up = radius * math.sin(turn), radius * (1 - math.cos(turn))
    return [100 + 0.6 * along, 200 + 0.8 * along, 300 + up]


def run(*points, radius=RADIUS):
    return curved_beams.shape({"points": [list(point) for point in points], "radius": radius})


def make_tekla(bodies=(True, True, True)):
    utils = make_utils()
    profiles, _, materials = utils._catalog_names()
    utils._catalog_names.return_value = (profiles, {"PD"}, materials)

    def new_beam():
        beam = MagicMock()
        beam.Insert.return_value = True
        beam.GetSolid.return_value.IsValid.return_value = bodies[len(utils.created)]
        utils.created.append(beam)
        return beam

    utils.TSM.PolyBeam.side_effect = new_beam
    utils.TSM.ContourPoint = lambda point, chamfer: (point, chamfer)
    utils.TSM.Chamfer = Mock(side_effect=lambda x, y, kind: (x, y, kind))
    utils.TSM.Chamfer.ChamferTypeEnum = MagicMock(
        CHAMFER_NONE=PLAIN, CHAMFER_ROUNDING=CORNER, CHAMFER_ARC_POINT=ON_ARC)
    utils.TSG.Point = lambda x, y, z: (x, y, z)
    return utils


@pytest.mark.parametrize("radius, middle, end", [
    (685.8, 45, 90), (685.8, 10, 90), (2000, 90, 180), (2000, 135, 270), (2000, 20, 270),
    (90, 5, 340), (625000, 0.5, 0.9),
])
def test_an_arc_goes_the_way_of_its_middle_point(radius, middle, end):
    arc = curved_beams.shape({"start": on_circle(radius, 0), "through": on_circle(radius, middle),
                              "end": on_circle(radius, end)})
    assert arc["radii"] == [pytest.approx(radius, rel=1e-6)]
    assert arc["length"] == pytest.approx(radius * math.radians(end), rel=1e-6)
    assert [kind for _, kind, _ in arc["corners"]] == [PLAIN, ON_ARC, PLAIN]


def test_a_run_has_a_bend_at_every_corner():
    made = run((0, 0, 0), (2000, 0, 0), (2000, 3000, 0), (2000, 3000, 1500), radius=[600, 300])
    assert [(kind, radius) for _, kind, radius in made["corners"]] == [
        (PLAIN, 0), (CORNER, 600), (CORNER, 300), (PLAIN, 0)]
    assert made["length"] == pytest.approx(6500 - 2 * 900 + 900 * math.pi / 2)


def test_the_bend_may_take_the_whole_leg_at_the_ends():
    made = run((0, 0, 0), (RADIUS, 0, 0), (RADIUS, RADIUS, 0))
    assert made["radii"] == [pytest.approx(RADIUS)]
    assert made["length"] == pytest.approx(RADIUS * math.pi / 2)


@pytest.mark.parametrize("last", [(1000, 0), (0, 0)])    # an S-bend and a U-bend
def test_bends_that_touch_keep_a_little_straight_between_them(last):
    made = run((0, 0, 0), (1000, 0, 0), (1000, 2 * RADIUS, 0),
               (1000 + (last[0] or -1000), 2 * RADIUS, 0))
    assert 2 * RADIUS - sum(made["radii"]) == pytest.approx(curved_beams.STRAIGHT)
    assert made["radii"] == [pytest.approx(RADIUS, abs=0.1)] * 2


def test_a_corner_beside_a_point_where_the_bend_starts_does_not_touch_it():
    made = run((0, 0, 0), (1000, 0, 0), (1000 + RADIUS, 0, 0), (1000 + RADIUS, RADIUS, 0),
               (1000 + RADIUS, 2000, 0))
    assert [kind for _, kind, _ in made["corners"]] == [PLAIN, PLAIN, CORNER, PLAIN, PLAIN]
    assert made["radii"] == [pytest.approx(RADIUS - curved_beams.STRAIGHT)]


def test_rounded_points_still_fit_but_a_short_leg_does_not():
    short = RADIUS - 0.6
    assert run((0, 0, 0), (short, 0, 0), (short, 5000, 0))["radii"] == [pytest.approx(short)]
    with pytest.raises(ValueError, match="need 685.8 mm between points 1 and 2, which are 500.0"):
        run((0, 0, 0), (500, 0, 0), (500, 5000, 0))
    with pytest.raises(ValueError, match="need 1371.6 mm between points 2 and 3"):
        run((0, 0, 0), (1000, 0, 0), (1000, 1200, 0), (2000, 1200, 0))


@pytest.mark.parametrize("change, message", [
    ({"points": None}, "give start, through and end"),
    ({"points": [[0, 0, 0], [1, 0, 0]]}, "three or more"),
    ({"points": [[0, 0, 0], [900, 0], [900, 900, 0]]}, "three or more"),
    ({"points": [[0, 0, 0], [0, 0, 0], [900, 900, 0]]}, "point 2 is the same"),
    ({"points": [[0, 0, 0], [900, 0, 0], [0, 0, 0]]}, "turns back on itself at point 2"),
    ({"radius": None}, "radius must be"),
    ({"radius": -5}, "radius must be"),
    ({"radius": float("nan")}, "radius must be"),
    ({"radius": [100, 100]}, "each of the 1 corner"),
    ({"through": [5, 5, 5]}, "either start, through and end, or points"),
    ({"profile": "XX9"}, "unknown profile"),
    ({"depth": "below"}, "depth"),
])
def test_one_bad_curve_stops_the_whole_list(change, message):
    utils = make_tekla()
    with pytest.raises(ValueError, match=message):
        curved_beams.create(utils, [ELBOW, {**ELBOW, **change}])
    assert utils.created == []
    utils.model.CommitChanges.assert_not_called()


@pytest.mark.parametrize("through, more, message", [
    ([500, 0, 0], {}, "one straight line"),
    ([500, 0, 0.05], {}, "one straight line"),
    ([0, 0, 0], {}, "three different points"),
    ([500, 90, 0], {"radius": 500}, "leave radius out"),
])
def test_an_arc_needs_three_points_that_make_one(through, more, message):
    with pytest.raises(ValueError, match=message):
        curved_beams.shape({"start": [0, 0, 0], "through": through, "end": [1000, 0, 0], **more})


def test_a_curve_is_one_part_in_global_coordinates():
    utils = make_tekla()
    planes = utils.model.GetWorkPlaneHandler.return_value
    before = planes.GetCurrentTransformationPlane.return_value

    result = curved_beams.create(utils, [{**ELBOW, "class": 5, "depth": "behind"}])

    beam, = utils.created
    assert [call.args[0] for call in beam.AddContourPoint.call_args_list] == [
        ((0, 0, 0), (0, 0, PLAIN)), ((2000, 0, 0), (RADIUS, 0, CORNER)),
        ((2000, 2000, 0), (0, 0, PLAIN))]
    assert (beam.Profile.ProfileString, beam.Material.MaterialString) == ("PD457*9.5", "S355JR")
    assert (beam.Name, beam.Class) == ("BEND 101", "5")
    assert beam.Position.Depth == utils.TSM.Position.DepthEnum.BEHIND
    beam.SetUserProperty.assert_called_once_with("MCP_BATCH", result["batch"])
    utils.model.CommitChanges.assert_called_once()
    assert [call.args[0] for call in planes.SetCurrentTransformationPlane.call_args_list] == [
        utils.TSM.TransformationPlane.return_value, before]


def test_a_curve_tekla_cannot_build_takes_the_others_with_it():
    utils = make_tekla(bodies=(True, False))
    with pytest.raises(TeklaAPIError, match="nothing was kept.*BEND 101.*radius of 685.8.*tight"):
        curved_beams.create(utils, [ELBOW, ELBOW, ELBOW])
    assert len(utils.created) == 2
    for beam in utils.created:
        beam.Delete.assert_called_once()


def call(monkeypatch, utils, args):
    monkeypatch.setattr(tools, "tekla", utils)
    return asyncio.run(tools.handle_tool_call("create_curved_beams", args))


def test_a_check_changes_nothing_and_shows_the_curves(monkeypatch):
    utils = make_tekla()
    reply = call(monkeypatch, utils, {"members": [ELBOW], "check_only": True})
    assert "Checked 1" in reply and "Nothing was created" in reply
    assert ("BEND 101: PD457*9.5 S355JR, 1 bend(s) of radius 685.8, length 3705.7, "
            "[0.0, 0.0, 0.0] -> [2000.0, 2000.0, 0.0]") in reply
    assert utils.created == []


def test_the_tool_reads_a_file_and_removes_a_batch(monkeypatch, tmp_path):
    utils = make_tekla()
    path = tmp_path / "bends.json"
    path.write_text(json.dumps({"material": "S355JR", "members": [
        {key: value for key, value in ELBOW.items() if key != "material"}]}))
    reply = call(monkeypatch, utils, {"members_file": str(path)})
    assert "Created 1 curved beam(s), 3.706 m" in reply and "Batch: C" in reply

    utils.remove_members = Mock(return_value=1)
    assert call(monkeypatch, utils, {"remove_batch": "C1"}) == (
        "Removed 1 curved beam(s) of batch C1.")
    utils.remove_members.assert_called_once_with("C1")
