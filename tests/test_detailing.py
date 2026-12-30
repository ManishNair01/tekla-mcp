"""Tests for detailing.py."""
from unittest.mock import MagicMock

import pytest

import detailing
from errors import TeklaAPIError
from model_fakes import fake_tekla, guid, recorded, refusing


def _bolt_tekla(hit=True):
    """Two parts and a catalog; hit is whether the bolts go through the parts."""
    tekla = fake_tekla()
    parts = [tekla.add("Beam"), tekla.add("ContourPlate")]
    for part in parts:
        part.GetSolid.return_value.Intersect.return_value.Count = 2 if hit else 0
    tekla.TSC.CatalogHandler.return_value.GetBoltItems.return_value = [
        MagicMock(Standard="8.8XOX", Size=20.0), MagicMock(Standard="4.6CSK", Size=16.0)]
    original = tekla.TSM.BoltArray

    class BoltArray(original):
        def __init__(self, *args):
            super().__init__(*args)
            self.BoltPositions = [MagicMock(X=0, Y=0, Z=0)] * 4

    tekla.TSM.BoltArray = BoltArray
    args = {"main_part_guid": guid(parts[0]), "secondary_part_guids": [guid(parts[1])],
            "first_position": [0, 0, 0], "second_position": [100, 0, 0],
            "dist_x": [60, 60], "dist_y": [70], "bolt_standard": "8.8xox"}
    return tekla, args


def test_create_bolts_uses_the_catalog_name_and_rotation():
    tekla, args = _bolt_tekla()
    made = recorded(tekla, "BoltArray")

    result = detailing.create_bolts(tekla, {**args, "rotation": "top", "hole_type": "slotted"})

    assert result["bolt_count"] == 4
    assert result["bolt_standard"] == "8.8XOX"
    assert made[0].Position.Rotation is tekla.TSM.Position.RotationEnum.TOP
    assert made[0].AddBoltDistX.call_count == 2
    tekla.model.CommitChanges.assert_called_once()


def test_bolts_that_miss_the_parts_are_taken_out():
    tekla, args = _bolt_tekla(hit=False)
    made = recorded(tekla, "BoltArray")
    with pytest.raises(TeklaAPIError, match="do not go through"):
        detailing.create_bolts(tekla, args)
    made[0].Delete.assert_called_once()


@pytest.mark.parametrize("changes, message", [
    ({"bolt_type": "circle", "number_of_bolts": 4}, "diameter"),
    ({"bolt_standard": "7990"}, "no 20 mm bolt"),
    ({"bolt_standard": "4.6CSK"}, "8.8XOX"),
    ({"second_position": [0, 0, 0]}, "same point"),
    ({"rotation": "sideways"}, "rotation"),
])
def test_create_bolts_refuses_bad_values_before_inserting(changes, message):
    tekla, args = _bolt_tekla()
    made = recorded(tekla, "BoltArray")
    with pytest.raises(ValueError, match=message):
        detailing.create_bolts(tekla, {**args, **changes})
    assert not made


def test_create_bolts_refuses_a_guid_that_is_not_a_part():
    tekla, args = _bolt_tekla()
    weld = tekla.add("Weld")
    with pytest.raises(ValueError, match="is a Weld, not a Part"):
        detailing.create_bolts(tekla, {**args, "main_part_guid": guid(weld)})


def test_create_welds_standard_and_polygon():
    tekla = fake_tekla()
    args = {"main_part_guid": guid(tekla.add("Beam")),
            "secondary_part_guid": guid(tekla.add("Beam"))}
    assert detailing.create_welds(tekla, {**args, "size_above": 8})["kind"] == "weld"
    polygon = detailing.create_welds(tekla, {**args, "polygon_points": [[0, 0, 0], [100, 0, 0]]})
    assert polygon["kind"] == "polygon_weld"
    with pytest.raises(ValueError, match="same part"):
        detailing.create_welds(tekla, {**args, "secondary_part_guid": args["main_part_guid"]})


def test_fitting_on_the_selection():
    tekla = fake_tekla()
    tekla._selected_parts.return_value = [tekla.add("Beam"), tekla.add("Beam")]
    result = detailing.detail_parts(tekla, {"operation": "fitting", "origin": [0, 0, 0]})
    assert result["count"] == 2


def test_a_cut_that_spoils_one_part_is_undone_on_all():
    tekla = fake_tekla()
    good, bad = tekla.add("Beam"), tekla.add("Beam")
    bad.GetSolid.return_value.IsValid.return_value = False
    tekla._selected_parts.return_value = [good, bad]
    cuts = recorded(tekla, "CutPlane")
    with pytest.raises(TeklaAPIError, match="no body"):
        detailing.detail_parts(tekla, {"operation": "cut_plane", "origin": [0, 0, 0]})
    assert [cut.Delete.call_count for cut in cuts] == [1, 1]


def test_plane_axes_must_differ():
    tekla = fake_tekla()
    tekla._selected_parts.return_value = [tekla.add("Beam")]
    with pytest.raises(ValueError, match="different directions"):
        detailing.detail_parts(tekla, {"operation": "fitting", "origin": [0, 0, 0],
                                       "axis_x": [0, 1, 0], "axis_y": [0, 2, 0]})


def test_split_needs_a_part_of_the_right_kind():
    tekla = fake_tekla()
    plate = tekla.add("ContourPlate")
    with pytest.raises(ValueError, match="not a Beam or PolyBeam"):
        detailing.detail_parts(tekla, {"operation": "split", "part_guid": guid(plate),
                                       "point": [0, 0, 0]})


def test_convert_to_item():
    tekla = fake_tekla()
    item = tekla.add("Brep")
    tekla.TSO.Operation.ConvertPartToItem.return_value = (True, None, item)
    result = detailing.detail_parts(tekla, {"operation": "convert_to_item",
                                            "part_guid": guid(tekla.add("Beam"))})
    assert result["item_guid"] == guid(item)


SPIRAL = {"kind": "spiral_beam", "profile": "hea300", "start_point": [1000, 0, 0],
          "axis_base_point": [0, 0, 0], "axis_up_point": [0, 0, 1], "total_rise": 1000}


def test_a_spiral_beam_without_a_body_is_not_kept():
    tekla = fake_tekla()
    made = recorded(tekla, "SpiralBeam")
    detailing.create_advanced_parts(tekla, SPIRAL)
    assert made[0].Profile.ProfileString == "HEA300"

    refusing(tekla, "SpiralBeam")
    with pytest.raises(TeklaAPIError, match="did not create"):
        detailing.create_advanced_parts(tekla, SPIRAL)

    tekla = fake_tekla()
    made = recorded(tekla, "SpiralBeam")
    original = tekla.TSM.SpiralBeam

    def bodiless(*args):
        beam = original(*args)
        beam.GetSolid.return_value.IsValid.return_value = False
        return beam
    tekla.TSM.SpiralBeam = bodiless
    with pytest.raises(TeklaAPIError, match="no body"):
        detailing.create_advanced_parts(tekla, SPIRAL)
    made[0].Delete.assert_called_once()


@pytest.mark.parametrize("changes, message", [
    ({"profile": "NOPE"}, "Unknown profile"), ({"material": "NOPE"}, "Unknown material"),
    ({"kind": "polybeam"}, "Unknown kind")])
def test_advanced_parts_are_checked_first(changes, message):
    tekla = fake_tekla()
    made = recorded(tekla, "SpiralBeam")
    with pytest.raises(ValueError, match=message):
        detailing.create_advanced_parts(tekla, {**SPIRAL, **changes})
    assert not made


def test_construction_line():
    tekla = fake_tekla()
    made = recorded(tekla, "ControlLine")
    detailing.create_advanced_parts(tekla, {"kind": "construction_line", "extension": 50,
                                            "start_point": [0, 0, 0], "end_point": [500, 0, 0]})
    assert made[0].Extension == 50.0


def _assembly(tekla):
    part = tekla.add("Beam")
    assembly = part.GetAssembly.return_value
    assembly.Identifier.GUID.ToString.return_value = "assembly"
    assembly.GetMainPart.return_value = part
    assembly.GetSecondaries.return_value = []
    assembly.GetSubAssemblies.return_value = []
    return part, assembly


def test_manage_assemblies_reports_refused_parts():
    tekla = fake_tekla()
    part, assembly = _assembly(tekla)
    tekla._report.return_value = "A/1"
    info = detailing.manage_assemblies(tekla, {"action": "inspect", "part_guid": guid(part)})
    assert info["assembly_pos"] == "A/1"

    targets = [guid(tekla.add("Beam")), guid(tekla.add("Beam"))]
    args = {"action": "add_parts", "part_guid": guid(part), "target_guids": targets}
    assembly.Add.side_effect = [True, False]
    result = detailing.manage_assemblies(tekla, args)
    assert (result["done"], result["refused"]) == (1, targets[1:])

    assembly.Add.side_effect = [False, False]
    with pytest.raises(TeklaAPIError, match="refused"):
        detailing.manage_assemblies(tekla, args)

    assembly.Add.side_effect = [True, True]
    assembly.Modify.return_value = False
    with pytest.raises(TeklaAPIError, match="did not save"):
        detailing.manage_assemblies(tekla, args)


def test_create_bolts_checks_half_cut_length_each_side():
    tekla, args = _bolt_tekla()
    made = recorded(tekla, "BoltArray")
    points = []
    tekla.TSG.Point.side_effect = lambda x, y, z: MagicMock(X=x, Y=y, Z=z)
    original_along = detailing._along

    def capture_along(t, spot, axis, distance):
        points.append(distance)
        return original_along(t, spot, axis, distance)

    from unittest.mock import patch
    with patch.object(detailing, "_along", side_effect=capture_along):
        detailing.create_bolts(tekla, {**args, "cut_length": 120.0})

    assert made[0].CutLength == 120.0
    assert set(points) == {-60.0, 60.0}


def test_create_welds_sets_intermittent_type():
    tekla = fake_tekla()
    args = {"main_part_guid": guid(tekla.add("Beam")),
            "secondary_part_guid": guid(tekla.add("Beam"))}
    made = recorded(tekla, "Weld")

    detailing.create_welds(tekla, {**args, "length_above": 50.0, "pitch_above": 150.0})
    assert made[0].IntermittentType is tekla.TSM.BaseWeld.WeldIntermittentTypeEnum.CHAIN_INTERMITTENT

    detailing.create_welds(tekla, {**args, "length_above": 50.0})
    assert made.pop().IntermittentType is not (
        tekla.TSM.BaseWeld.WeldIntermittentTypeEnum.CHAIN_INTERMITTENT)

    detailing.create_welds(tekla, {**args, "intermittent_type": "staggered",
                                   "length_above": 50.0, "pitch_above": 150.0})
    assert made[1].IntermittentType is tekla.TSM.BaseWeld.WeldIntermittentTypeEnum.STAGGERED_INTERMITTENT
