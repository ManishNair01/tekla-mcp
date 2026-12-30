"""
Checks the tools against Tekla's own libraries, which a mock cannot do.

Nothing here connects to a model: names are looked up, and objects are filled in
but never inserted. Skipped where Tekla is not installed.
"""
import ast
import os
import sys
from pathlib import Path
from unittest.mock import patch

import pytest

TEKLA_BIN = os.environ.get("TEKLA_BIN") or r"C:\Program Files\Tekla Structures\2026.0\bin"
if not os.path.isdir(TEKLA_BIN):
    pytest.skip("Tekla Structures is not installed", allow_module_level=True)

import analysis  # noqa: E402
import concrete  # noqa: E402
import detailing  # noqa: E402
import project_planning  # noqa: E402
import workspace  # noqa: E402
from model_objects import net_list  # noqa: E402

ROOT = Path(__file__).parent.parent
MODULES = ("detailing", "concrete", "workspace", "drawing_ops", "fabrication_exports",
           "project_planning", "collaboration", "analysis", "model_objects",
           "cad_placing", "curved_beams")
SHORT = {"tsm": "TSM", "tsg": "TSG", "tsd": "TSD", "tsa": "TSA"}
LINE = [[0, 0, 0], [1000, 0, 0]]
FACE = LINE + [[1000, 1000, 0]]


@pytest.fixture(scope="module")
def tekla():
    """Tekla's namespaces, without the connection to a model."""
    from tekla_model import TeklaModel
    api = TeklaModel.__new__(TeklaModel)
    with patch.dict(sys.modules):
        # test_server.py leaves fake modules with these names
        for name in [name for name in sys.modules if name.split(".")[0] == "Tekla"]:
            del sys.modules[name]
        api._load_api(TEKLA_BIN)
        import Tekla.Structures.Model.UI  # noqa: F401
        yield api


def _chain(node):
    """["tekla", "TSM", "Beam"] for tekla.TSM.Beam."""
    names = []
    while isinstance(node, ast.Attribute):
        names.append(node.attr)
        node = node.value
    return [node.id] + names[::-1] if isinstance(node, ast.Name) else []


def _missing_names(tekla, source):
    """Names in the source that Tekla does not have, also those behind a local alias."""
    missing = set()
    for function in ast.parse(source).body:
        aliases = {name: ["tekla", space] for name, space in SHORT.items()}
        for node in ast.walk(function):
            if (isinstance(node, ast.Assign) and isinstance(node.targets[0], ast.Name)
                    and _chain(node.value)[:1] in [[name] for name in ("tekla", *SHORT)]):
                aliases[node.targets[0].id] = _chain(node.value)
        for node in ast.walk(function):
            names = _chain(node)
            for _ in aliases:    # an alias can be made from another
                names = aliases.get(names[0], names[:1]) + names[1:] if names else names
            if names[:1] != ["tekla"] or len(names) < 2 or not names[1].startswith("TS"):
                continue
            found = tekla
            for name in names[1:]:
                if not hasattr(found, name):
                    missing.add(".".join(names))
                    break
                found = getattr(found, name)
    return missing


@pytest.mark.parametrize("module", MODULES)
def test_every_name_exists_in_tekla(tekla, module):
    assert not _missing_names(tekla, (ROOT / f"{module}.py").read_text(encoding="utf-8"))


def test_a_wrong_name_is_noticed(tekla):
    source = ("def f(tekla):\n    tsm = tekla.TSM\n    enum = tsm.ModelObject.ModelObjectEnum\n"
              "    return enum.REBARSET, enum.REBAR_SET")
    assert _missing_names(tekla, source) == {"tekla.TSM.ModelObject.ModelObjectEnum.REBARSET"}


def _tables(tekla):
    model = tekla.TSM
    return [
        (model.BaseWeld.WeldTypeEnum, detailing.WELD_TYPES),
        (model.BaseWeld.WeldIntermittentTypeEnum, detailing.INTERMITTENT_TYPES),
        (model.BoltGroup.BoltHoleTypeEnum, detailing.HOLE_TYPES),
        (model.Chamfer.ChamferTypeEnum, detailing.CHAMFER_TYPES),
        (model.Position.RotationEnum, {name: name.upper() for name in detailing.ROTATIONS}),
        (model.BaseRebarGroup.RebarGroupSpacingTypeEnum, concrete.SPACING_TYPES),
        (model.RebarGroup.RebarGroupStirrupTypeEnum, concrete.STIRRUP_TYPES),
        (model.TaskDependency.DependencyTypeEnum, project_planning.DEPENDENCY_TYPES),
        (model.UI.TemporaryTransparency, workspace.TRANSPARENCY_MODES),
    ]


def test_every_choice_exists_in_tekla(tekla):
    for enum, choices in _tables(tekla):
        missing = [name for name in choices.values() if not hasattr(enum, name)]
        assert not missing, enum


@pytest.mark.parametrize("kind, args", [
    ("single_bar", {"points": LINE, "class": 3, "from_plane_offset": 30,
                    "on_plane_offsets": [25], "radius_values": [40]}),
    ("rebar_group", {"polygons": [LINE], "start_point": [0, 0, 0], "end_point": [0, 1000, 0]}),
    ("rebar_mesh", {"polygon": FACE}),
    ("rebar_mesh", {"polygon": FACE, "catalog_name": "A252", "longitudinal_size": "8",
                    "cross_size": "8", "cross_distances": [200.0]}),
    ("rebar_strand", {"patterns": FACE, "start_point": [0, 0, 0], "end_point": [0, 1000, 0],
                      "pull_per_strand": 100}),
    ("rebar_set", {"leg_faces": [FACE], "guideline_points": LINE, "class": 3,
                   "radius_values": [40]}),
])
def test_reinforcement_can_be_described(tekla, kind, args):
    father = tekla.TSM.Beam()
    bar = concrete.BUILDERS[kind](
        tekla.TSM, tekla.TSG, father, {"grade": "Fe500", "size": "12", **args})
    properties = bar.RebarProperties if kind == "rebar_set" else bar
    assert properties.Grade == "Fe500"


def test_shapes_can_be_described(tekla):
    face = concrete._face(tekla.TSG, FACE)
    tekla.TSM.PourBreak().Polymesh = face
    treatment = tekla.TSM.SurfaceTreatment()
    treatment.Polygon = detailing._contour(tekla, FACE, "points")
    assert treatment.Polygon.ContourPoints.Count == 3
    assert tekla.TSM.CutPlane().Plane is not None
    plane = detailing._plane(tekla, {"origin": [0, 0, 5]})
    assert plane.Origin.Z == 5.0
    color = workspace._color(tekla.TSM.UI, [1, 0, 0], 1.0)
    points = [tekla.TSG.Point(0.0, 0.0, 0.0), tekla.TSG.Point(1.0, 0.0, 0.0)]
    assert workspace._polyline(tekla.TSM.UI, tekla.TSG, points, color, 2)


def test_task_can_be_described(tekla):
    task = tekla.TSM.Task()
    project_planning._apply_task_fields(task, {"name": "Erect", "completeness": 40.0,
                                               "critical": True, "planned_start": "2026-06-01"})
    assert task.Completeness == 40
    assert project_planning._task_dict(task)["scenario"] is None


def test_marks_go_to_tekla_as_a_typed_list(tekla):
    assert net_list(tekla.TSD.MarkBase, []).Count == 0


def test_drawing_arc_takes_a_radius(tekla):
    import clr
    ctors = [tuple(param.ParameterType.Name for param in ctor.GetParameters())
             for ctor in clr.GetClrType(tekla.TSD.Arc).GetConstructors()]
    assert ("ViewBase", "Point", "Point", "Double", "ArcAttributes") in ctors


FILTER = """TITLE_OBJECT_GROUP
{{
    Version= 1.05
    Count= {count}
{section}    }}
"""
SECTION = """    SECTION_OBJECT_GROUP
    {{
        0
        1
        co_part
        proNAME
        albl_Name
        ==
        albl_Equals
        {value}
        0
        Empty
        }}
"""


@pytest.mark.parametrize("value, problem", [
    ("BEAM", None),
    ('"FLOOR SLAB" "BRICK WALL"', "badly written"),
    (None, "no conditions"),
])
def test_tekla_tells_a_badly_written_filter_from_a_good_one(tekla, tmp_path, value, problem):
    path = tmp_path / "mine.SObjGrp"
    section = SECTION.format(value=value) if value else ""
    path.write_text(FILTER.format(count=int(bool(value)), section=section))

    found = tekla._filter_problem(str(path))
    assert problem in found if problem else found is None
