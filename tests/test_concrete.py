"""Tests for concrete.py."""
from unittest.mock import MagicMock

import pytest

import concrete
from errors import TeklaAPIError
from model_fakes import fake_tekla, guid, recorded

LINE = [[0, 0, 0], [1000, 0, 0]]
FACE = LINE + [[1000, 1000, 0]]
REAL_FACE = concrete._face


@pytest.fixture(autouse=True)
def plain_lists(monkeypatch):
    monkeypatch.setattr(concrete, "net_list", lambda kind, items: list(items))
    monkeypatch.setattr(concrete, "_face", lambda tsg, points: points)


def _tekla():
    """With one grade of bar, which bends tighter in a stirrup, and one mesh."""
    tekla = fake_tekla()
    catalog = tekla.TSC.CatalogHandler.return_value
    catalog.GetRebarItems.return_value = [
        MagicMock(Grade="Fe500", Size="12", Usage="main", BendRadius=48.0),
        MagicMock(Grade="Fe500", Size="12", Usage="tie/stirrup", BendRadius=24.0),
        MagicMock(Grade="Fe500", Size="16", Usage="main", BendRadius=64.0)]
    mesh = MagicMock(Grade="Fe480", DiameterLongitudinal="8", DiameterCross="7",
                     DistanceLongitudinal="100 2*200", DistanceCross="200")
    mesh.Name = "A252"
    catalog.GetMeshItems.return_value = [mesh]
    return tekla


def test_single_bar_uses_the_default_size():
    tekla = _tekla()
    slab = tekla.add("Beam")
    made = recorded(tekla, "SingleRebar")
    result = concrete.create_reinforcement(tekla, {
        "kind": "single_bar", "father_guid": guid(slab), "points": LINE,
        "grade": "fe500"})
    assert (result["bar_count"], result["inside_part"]) == (1, True)
    assert (made[0].Size, made[0].Grade, made[0].Father) == ("12", "Fe500", slab)
    assert made[0].Class == 3    # Tekla refuses a bar without a class
    made[0].RadiusValues.Add.assert_called_once_with(48.0)


@pytest.mark.parametrize("args, message", [
    ({}, "Fe500"), ({"grade": "B500B"}, "Fe500"),
    ({"grade": "Fe500", "size": "13"}, "Sizes: 12, 16"),
    ({"kind": "rebar_mesh", "catalog_name": "Z9"}, "A252")])
def test_only_bars_from_the_catalog(args, message):
    tekla = _tekla()
    slab = tekla.add("Beam")
    made = recorded(tekla, "SingleRebar")
    with pytest.raises(ValueError, match=message):
        concrete.create_reinforcement(tekla, {
            "kind": "single_bar", "father_guid": guid(slab), "points": LINE, **args})
    assert not made


def test_stirrups_use_their_own_radius():
    items = concrete._from_catalog(_tekla(), "rebar_group", {"grade": "Fe500"})
    assert items["radius_values"] == [24.0]


def test_a_catalog_mesh_brings_its_own_bars():
    tekla = _tekla()
    slab = tekla.add("Beam")
    made = recorded(tekla, "RebarMesh")
    concrete.create_reinforcement(tekla, {
        "kind": "rebar_mesh", "father_guid": guid(slab), "polygon": FACE,
        "catalog_name": "a252"})
    mesh = made[0]
    assert (mesh.CatalogName, mesh.LongitudinalSize, mesh.CrossSize) == ("A252", "8", "7")
    assert (mesh.Length, mesh.Width) == (1000.0, 1000.0)
    assert [call.args[0] for call in mesh.LongitudinalDistances.Add.call_args_list] == [
        100.0, 200.0, 200.0]
    assert (mesh.LongitudinalSpacingMethod
            is tekla.TSM.RebarMesh.RebarMeshSpacingMethodEnum.SPACING_TYPE_MULTIPLE_VARYING_DISTANCES)
    mesh.OnPlaneOffsets.Add.assert_called_once()


def test_one_distance_fills_the_mesh_when_the_other_way_is_uneven():
    tekla = _tekla()
    slab = tekla.add("Beam")
    made = recorded(tekla, "RebarMesh")
    concrete.create_reinforcement(tekla, {
        "kind": "rebar_mesh", "father_guid": guid(slab), "polygon": FACE, "grade": "Fe500",
        "size": "8", "longitudinal_distances": [100, 200], "cross_distances": [250]})
    added = [call.args[0] for call in made[0].LongitudinalDistances.Add.call_args_list]
    assert added == [100.0, 200.0]    # Tekla lays these once each
    added = [call.args[0] for call in made[0].CrossDistances.Add.call_args_list]
    assert set(added) == {250.0} and sum(added) >= 1000


def test_a_mesh_spacing_must_be_more_than_zero():
    tekla = _tekla()
    with pytest.raises(ValueError, match="more than 0"):
        concrete.create_reinforcement(tekla, {
            "kind": "rebar_mesh", "father_guid": guid(tekla.add("Beam")), "polygon": FACE,
            "grade": "Fe500", "size": "8", "longitudinal_distances": [100, 0]})


def test_a_uniform_mesh_uses_same_distance_spacing():
    tekla = _tekla()
    slab = tekla.add("Beam")
    made = recorded(tekla, "RebarMesh")
    concrete.create_reinforcement(tekla, {
        "kind": "rebar_mesh", "father_guid": guid(slab), "polygon": FACE,
        "grade": "Fe500", "size": "8", "spacing": 200})
    assert (made[0].LongitudinalSpacingMethod
            is tekla.TSM.RebarMesh.RebarMeshSpacingMethodEnum.SPACING_TYPE_SAME_DISTANCE)


def test_bars_outside_the_part_are_pointed_out():
    tekla = _tekla()
    slab = tekla.add("Beam")
    slab.GetSolid.return_value.MaximumPoint.Z = 200.0
    result = concrete.create_reinforcement(tekla, {
        "kind": "single_bar", "father_guid": guid(slab), "points": LINE, "grade": "Fe500"})
    assert result["inside_part"] is False and "sticks out" in result["warning"]


def test_bars_that_cannot_be_built_are_taken_out():
    tekla = _tekla()
    tekla._selected_parts.return_value = [tekla.add("Beam")]
    made = []
    original = tekla.TSM.SingleRebar

    def broken():
        made.append(original())
        made[0].IsGeometryValid.return_value = False
        return made[0]
    tekla.TSM.SingleRebar = broken
    with pytest.raises(TeklaAPIError, match="no bars"):
        concrete.create_reinforcement(tekla, {"kind": "single_bar", "points": LINE,
                                                "grade": "Fe500"})
    made[0].Delete.assert_called_once()


def test_rebar_set_counts_its_bars():
    tekla = _tekla()
    slab = tekla.add("Beam")
    original = tekla.TSM.RebarSet

    class Filled(original):
        def __init__(self):
            super().__init__()
            bars = slab.__class__()
            bars.GetNumberOfRebars.return_value = 7
            self.GetReinforcements.return_value = [bars]
    tekla.TSM.RebarSet = Filled
    args = {"kind": "rebar_set", "father_guid": guid(slab), "leg_faces": [FACE],
            "guideline_points": LINE, "spacing": 150, "grade": "Fe500"}
    assert concrete.create_reinforcement(tekla, args)["bar_count"] == 7
    assert tekla.TSM.RebarSpacing.Create.call_args.args[-1] == 150.0

    tekla.TSM.RebarSet = original
    with pytest.raises(TeklaAPIError, match="no bars"):
        concrete.create_reinforcement(tekla, args)


def test_splice_needs_rebar_groups():
    tekla = fake_tekla()
    group, bar = tekla.add("RebarGroup"), tekla.add("SingleRebar")
    with pytest.raises(ValueError, match="not a RebarGroup"):
        concrete.create_reinforcement(tekla, {
            "kind": "rebar_splice", "rebar_group1_guid": guid(group),
            "rebar_group2_guid": guid(bar)})


def test_list_reinforcement_filters_kind():
    tekla = fake_tekla()
    bar = tekla.add("SingleRebar", Grade="B500B", Size="12", Class=3, Father=tekla.add("Beam"))
    enum = tekla.TSM.ModelObject.ModelObjectEnum
    selector = tekla.model.GetModelObjectSelector.return_value
    selector.GetAllObjectsWithType.side_effect = (
        lambda kind: [bar] if kind == enum.SINGLEREBAR else [])
    tekla._report.return_value = 4.2
    result = concrete.list_reinforcement(tekla, {"kind": "single_bar"})
    assert result["total"] == 1
    assert result["reinforcement"][0]["weight_kg"] == 4.2


def test_pours():
    tekla = fake_tekla()
    settings = tekla.TS.TeklaStructuresSettings
    settings.IsPourEnabled.return_value = True
    assert concrete.manage_pours(tekla, {"action": "status"})["pour_management_enabled"] is True
    made = recorded(tekla, "PourBreak")
    args = {"action": "create_pour_break", "points": FACE}
    concrete.manage_pours(tekla, args)
    assert made[0].Polymesh == FACE

    settings.IsPourEnabled.return_value = False
    with pytest.raises(ValueError, match="Pour management is off"):
        concrete.manage_pours(tekla, args)
    with pytest.raises(ValueError, match="Unknown action"):
        concrete.manage_pours(tekla, {"action": "nope"})


def test_list_reinforcement_handles_selected_rebar_set_and_mesh_size():
    tekla = fake_tekla()
    child1 = tekla.add("SingleRebar")
    child1.GetNumberOfRebars.return_value = 3
    child2 = tekla.add("SingleRebar")
    child2.GetNumberOfRebars.return_value = 4
    rset = tekla.add("RebarSet", FatherPart=tekla.add("Beam"))
    rset.GetReinforcements.return_value = [child1, child2]
    mesh = tekla.add("RebarMesh", Grade="Fe480", LongitudinalSize="8", CrossSize="7",
                     Class=3, Father=tekla.add("Beam"))
    # RebarSet selected twice should be deduplicated and not expanded into children
    tekla.get_selected_objects.return_value = [rset, rset, mesh]
    tekla._report.return_value = 10.0

    result = concrete.list_reinforcement(tekla, {"selected_only": True})
    assert result["total"] == 2
    by_kind = {row["kind"]: row for row in result["reinforcement"]}
    assert by_kind["rebar_set"]["bar_count"] == 7
    assert by_kind["rebar_set"]["weight_kg"] == 20.0    # its two bars, 10 kg each
    assert by_kind["rebar_mesh"]["size"] == "8/7"


def test_the_bars_of_a_set_are_not_listed_again():
    tekla = fake_tekla()
    bar, loose = tekla.add("SingleRebar"), tekla.add("SingleRebar")
    rset = tekla.add("RebarSet", FatherPart=tekla.add("Beam"))
    rset.GetReinforcements.return_value = [bar]
    enum = tekla.TSM.ModelObject.ModelObjectEnum
    found = {enum.SINGLEREBAR: [bar, loose], enum.REBAR_SET: [rset]}
    selector = tekla.model.GetModelObjectSelector.return_value
    selector.GetAllObjectsWithType.side_effect = found.get
    tekla._report.return_value = 1.0

    rows = concrete.list_reinforcement(tekla, {})["reinforcement"]
    assert [(row["kind"], row["guid"]) for row in rows] == [
        ("single_bar", guid(loose)), ("rebar_set", guid(rset))]


def test_face_rejects_non_3d_points():
    with pytest.raises(ValueError, match=r"\[x, y, z\]"):
        REAL_FACE(MagicMock(), [[0, 0], [1000, 0], [1000, 1000]])


def test_rebar_mesh_validates_polygon_point_dimensions():
    tekla = _tekla()
    slab = tekla.add("Beam")
    with pytest.raises(ValueError, match=r"\[x, y, z\]"):
        concrete.create_reinforcement(tekla, {
            "kind": "rebar_mesh", "father_guid": guid(slab),
            "polygon": [[0, 0], [1000, 0], [1000, 1000]],
            "grade": "Fe500", "size": "8",
        })
