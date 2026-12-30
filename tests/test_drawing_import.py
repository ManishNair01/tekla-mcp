"""Tests for reading a drawing and turning it into a grid and members."""

import asyncio
import json
from unittest.mock import MagicMock

import pytest

import cad_reader
import drawing_import
import tools
from tekla_model import TeklaModel

LAYERS = {"WEB": "members", "FLG": "flanges", "MARK": "marks"}
MARKS = {name: {"profile": "ISMB200", "material": "E250"} for name in ("BS1", "BS2", "C1")}


def line(layer, x1, y1, x2, y2):
    return {"type": "line", "layer": layer, "start": (x1, y1), "end": (x2, y2)}


def text(layer, words, x, y):
    return {"type": "text", "layer": layer, "text": words, "point": (x, y),
            "center": (x, y), "height": 250}


def bubble(label, x, y):
    return [{"type": "circle", "layer": "GRID", "center": (x, y), "radius": 400},
            text("GRID", label, x, y)]


def box(x1, y1, x2, y2):
    return {"type": "polyline", "layer": "FRAME", "closed": True,
            "points": [(x1, y1), (x2, y1), (x2, y2), (x1, y2)]}


def beam_across(x1, x2, y):
    return [line("WEB", x1, y - 3, x2, y - 3), line("WEB", x1, y + 3, x2, y + 3),
            line("FLG", x1, y - 75, x2, y - 75), line("FLG", x1, y + 75, x2, y + 75)]


def plan_view(left=0, title="PLAN AT: +3000m LEVEL"):
    """Grid 1-2 by A-B, three beams and one column mark."""
    found = [text("TITLE", title, left + 6000, 500)]
    for label, x in (("1", left + 4000), ("2", left + 10000)):
        found += [line("GRID", x, 3000, x, 13000), *bubble(label, x, 2600)]
    for label, y in (("A", 5000), ("B", 9000)):
        found += [line("GRID", left + 3000, y, left + 12000, y),
                  *bubble(label, left + 2600, y)]
    found += beam_across(left + 4150, left + 9850, 9000)
    found += beam_across(left + 4150, left + 9850, 5000)
    found += [line("WEB", left + 6997, 5100, left + 6997, 8900),
              line("WEB", left + 7003, 5100, left + 7003, 8900),
              text("MARK", "BS1", left + 6000, 9300), text("MARK", "BS1", left + 6000, 4700),
              text("MARK", "BS2", left + 7300, 7000), text("MARK", "C1", left + 4300, 9400)]
    return found


def one_plan():
    return [box(0, 0, 14000, 16000), *plan_view()]


def test_reads_the_grid_and_runs_beams_on_to_their_supports():
    result = drawing_import.plan(one_plan(), LAYERS, marks=MARKS)

    assert result["grid"] == {"x": [0, 6000], "y": [0, 4000], "z": [3000.0],
                              "x_labels": ["1", "2"], "y_labels": ["A", "B"],
                              "z_labels": ["+3000"]}
    beams = {(m["mark"], tuple(m["start"]), tuple(m["end"])) for m in result["members"]}
    assert beams == {("BS1", (0, 0, 3000), (6000, 0, 3000)),
                     ("BS1", (0, 4000, 3000), (6000, 4000, 3000)),
                     ("BS2", (3000, 0, 3000), (3000, 4000, 3000))}
    assert result["marks"]["BS1"]["flange"] == 150 and result["marks"]["BS1"]["web"] == 6
    assert result["report"]["level_unit_assumed"]
    assert result["report"]["layers_not_mapped"]["GRID"] > 0


def test_columns_run_from_the_base_level_given():
    result = drawing_import.plan(one_plan(), LAYERS, marks=MARKS, base_level=300)

    [column] = [m for m in result["members"] if m["kind"] == "column"]
    assert column["start"] == [0, 4000, 300] and column["end"] == [0, 4000, 3000]
    assert result["grid"]["z"] == [300, 3000.0]


def test_a_mark_without_a_profile_is_left_blank_not_guessed():
    result = drawing_import.plan(one_plan(), LAYERS, marks={"BS1": MARKS["BS1"]})

    assert result["marks"]["BS2"]["profile"] == ""


def test_two_plans_in_one_frame_are_told_apart():
    entities = [box(0, 0, 28000, 16000), *plan_view(),
                *plan_view(14000, "PLAN AT: +6000 LEVEL")]

    result = drawing_import.plan(entities, LAYERS, marks=MARKS)

    assert result["grid"]["x"] == [0, 6000]
    assert sorted({m["level"] for m in result["members"]}) == [3000, 6000]
    kinds = sorted(m["kind"] for m in result["members"])
    assert kinds == ["beam"] * 6 + ["column"]


def test_two_plans_of_one_level_are_not_chosen_between():
    entities = [box(0, 0, 14000, 16000), *plan_view(),
                box(20000, 0, 34000, 16000), *plan_view(20000),
                box(40000, 0, 54000, 16000), *plan_view(40000, "PLAN AT: +6000 LEVEL")]

    result = drawing_import.plan(entities, LAYERS, marks=MARKS)

    assert {m["level"] for m in result["members"]} == {6000}
    assert any("2 plans are titled +3000" in p for p in result["report"]["problems"])

    chosen = drawing_import.plan(entities, LAYERS, marks=MARKS, skip_views=[2])
    assert {m["level"] for m in chosen["members"]} == {3000, 6000}


def test_a_layer_map_without_members_is_refused():
    with pytest.raises(ValueError, match="no member layer"):
        drawing_import.plan(one_plan(), {"MARK": "marks"})


def run_import(tmp_path, monkeypatch, **args):
    monkeypatch.setattr(cad_reader, "read", lambda path, units=None: {
        "file": str(tmp_path / "plan.dwg"), "entities": one_plan(),
        "units": {"assumed": False}, "skipped": {}})
    utils = MagicMock()
    utils.model.GetInfo.return_value.ModelPath = str(tmp_path)
    utils._catalog_names.return_value = ({"ISMB200": "ISMB200"}, set(), {"E250": "E250"})
    utils._profile_name = TeklaModel._profile_name
    utils.create_members.return_value = {"members": 3, "batch": "b1", "grid": True}
    reply = drawing_import.import_to_grid(
        utils, {"path": "plan.dwg", "layer_map": LAYERS, **args})
    return utils, reply


def test_an_import_only_checks_unless_told_otherwise(tmp_path, monkeypatch):
    utils, reply = run_import(tmp_path, monkeypatch)

    assert reply.startswith("CHECK ONLY") and "PROFILE MISSING" in reply
    assert "no profile for BS1 (2), BS2 (1)" in reply
    utils.create_members.assert_not_called()
    planned = json.loads((tmp_path / "DrawingImport" / "plan_members.json").read_text())
    assert len(planned["members"]) == 3
    assert (tmp_path / "DrawingImport" / "plan_marks.json").exists()


def test_nothing_is_created_while_a_profile_is_missing(tmp_path, monkeypatch):
    with pytest.raises(ValueError, match="Nothing was created"):
        run_import(tmp_path, monkeypatch, check_only=False, marks={"BS1": MARKS["BS1"]})


def test_creates_when_every_member_is_right(tmp_path, monkeypatch):
    utils, reply = run_import(tmp_path, monkeypatch, check_only=False, marks=MARKS)

    checked, created = utils.create_members.call_args_list
    assert checked.kwargs == {"check_only": True}
    members, grid = created.args
    assert len(members) == 3 and grid["x_labels"] == ["1", "2"]
    assert reply.startswith("Created 3 member(s)")


def test_members_without_a_mark_take_a_profile_by_their_drawn_size():
    entities = [e for e in one_plan() if e.get("text") != "BS2"]

    result = drawing_import.plan(
        entities, LAYERS, marks={"unmarked ?x6.0": {"profile": "ISMB100"}})

    [unmarked] = [m for m in result["members"] if not m["mark"] and m["kind"] == "beam"]
    assert unmarked["profile"] == "ISMB100"
    assert "unmarked ?x6.0" in result["marks"]


def test_a_rerun_keeps_profiles_typed_into_marks_json(tmp_path, monkeypatch):
    run_import(tmp_path, monkeypatch)
    path = tmp_path / "DrawingImport" / "plan_marks.json"
    filled = json.loads(path.read_text())
    filled["BS2"]["profile"] = "ISMB200"
    path.write_text(json.dumps(filled))

    run_import(tmp_path, monkeypatch)

    assert json.loads(path.read_text())["BS2"]["profile"] == "ISMB200"


def test_suggests_the_layers_from_what_is_drawn_on_them():
    assert drawing_import.suggest_layer_map(one_plan()) == LAYERS


def test_an_incomplete_layer_map_is_reported_and_creates_nothing(tmp_path, monkeypatch):
    short = {"WEB": "members"}

    _, reply = run_import(tmp_path, monkeypatch, layer_map=short, marks=MARKS)

    assert "layer_map looks incomplete" in reply
    assert "FLG as flanges, MARK as marks" in reply
    with pytest.raises(ValueError, match="leaves out layers"):
        run_import(tmp_path, monkeypatch, check_only=False, layer_map=short,
                   marks={**MARKS, "unmarked ?x6.0": MARKS["BS1"]})


def test_a_layer_left_out_on_purpose_is_not_reported(tmp_path, monkeypatch):
    chosen = {"WEB": "members", "MARK": "marks", "FLG": "ignore"}

    _, reply = run_import(tmp_path, monkeypatch, layer_map=chosen, marks=MARKS)

    assert "incomplete" not in reply


def test_a_wrong_path_says_which_drawing_was_probably_meant(tmp_path, monkeypatch):
    home = tmp_path / "home"
    (home / "Downloads").mkdir(parents=True)
    (home / "Downloads" / "Test Plan.dxf").write_text(DXF)
    monkeypatch.setenv("USERPROFILE", str(home))
    monkeypatch.setenv("HOME", str(home))

    with pytest.raises(ValueError, match=r"Did you mean: .*Test Plan\.dxf"):
        cad_reader.read("/mnt/user-data/uploads/4635508b-Test_Plan.dxf")


def test_checking_steel_members_lists_the_planned_parts(monkeypatch):
    tekla = MagicMock()
    tekla.create_members.return_value = {
        "members": 1, "batch": None, "grid": False,
        "planned": [{"profile": "ISMB200", "material": "E250",
                     "start": [0, 0, 0], "end": [1000, 0, 0]}]}
    monkeypatch.setattr(tools, "tekla", tekla)

    reply = asyncio.run(tools.handle_tool_call(
        "create_steel_members", {"members": [{}], "check_only": True}))

    assert "ISMB200 E250 [0, 0, 0] -> [1000, 0, 0]" in reply


DXF = """0
SECTION
2
ENTITIES
0
LINE
8
WEB
10
0.0
20
0.0
11
1000.0
21
0.0
0
TEXT
8
MARK
10
100.0
20
50.0
40
200.0
1
BS1
0
ENDSEC
0
EOF
"""


def test_reads_a_dxf(tmp_path):
    path = tmp_path / "small.dxf"
    path.write_text(DXF)

    drawing = cad_reader.read(str(path))

    line_, words = drawing["entities"]
    assert line_["start"] == (0, 0) and line_["end"] == (1000, 0)
    assert words["text"] == "BS1" and words["layer"] == "MARK"


def test_only_drawings_are_read(tmp_path):
    with pytest.raises(ValueError, match=".dwg or .dxf"):
        cad_reader.read(str(tmp_path / "notes.txt"))
