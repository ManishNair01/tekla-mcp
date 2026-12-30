"""Unit tests for placing a DWG or DXF in the model or a drawing (Tekla is mocked)."""

import asyncio
import os
from contextlib import nullcontext
from types import SimpleNamespace
from unittest.mock import MagicMock

import pytest

import cad_placing
import cad_reader
import pdf_to_cad
import tools
from test_drawings import make_drawing

STYLE = {"colour": (0, 0, 0), "width": 0.3, "pdf_layer": None, "dashes": ()}


def cad_file(path, left=-1000, bottom=-500, right=4000, top=2500):
    corners = [(left, bottom), (right, bottom), (right, top), (left, top)]
    pdf_to_cad.write([{"size": (1, 1), "entities": [
        {"type": "polyline", "points": corners, "bulges": [0] * 4, "closed": True, **STYLE}]}],
        str(path))
    return str(path)


def point(x, y, z=0.0):
    return SimpleNamespace(X=x, Y=y, Z=z)


class Tekla:
    """A drawing with one plan view, which measures files as Tekla does."""

    def __init__(self, tmp_path, words=0.0, sheet=(1152.0, 804.0), names=("PLAN",)):
        self.placed, self.words = [], words
        self.views = [self.make_view(name) for name in names]
        self.drawing = make_drawing("GADrawing", "[1]", "1 - GA", "GA")
        page = self.drawing.GetSheet.return_value
        page.Width, page.Height = sheet
        page.GetViews.return_value = self.views
        page.GetAllObjects.side_effect = lambda: list(self.placed)

        self.utils = MagicMock()
        self.utils.get_model_info.return_value = {"path": str(tmp_path)}
        self.utils._model_coordinates.return_value = nullcontext()
        self.utils.TSG.Point = point
        self.utils.TSD.DwgObject = self.dwg_object
        self.handler = self.utils.TSD.DrawingHandler.return_value
        self.handler.GetConnectionStatus.return_value = True
        self.handler.IsAnyDrawingOpen.side_effect = [False] + [True] * 5
        self.handler.GetDrawings.side_effect = lambda: [self.drawing]

    def make_view(self, name):
        view = MagicMock()
        view.Name = name
        view.Attributes.Scale = 50.0
        view.Origin = point(300.0, 200.0)
        view.DisplayCoordinateSystem = SimpleNamespace(
            Origin=point(1000, 2000), AxisX=point(1, 0),
            AxisY=point(0, 1) if name != "FRONT" else point(0, 0, 1))
        view.GetAllObjects.side_effect = lambda: list(self.placed)
        return view

    def dwg_object(self, view, corner, file, attributes):
        left, bottom, right, top = cad_placing._extents(cad_placing._load(file))
        # Words may reach past everything else that is drawn
        right = max(right, self.words)
        item = MagicMock()
        item.GetType.return_value.Name = "DwgObject"
        item.FileName, item.corner = file, corner
        item.GetView.return_value = view
        width, height = [1.05 * side * attributes.XScale
                         for side in (right - left, top - bottom)]
        item.Size = SimpleNamespace(Width=width, Height=height)
        # Where the file's 0,0 ends up in the view, as measured in Tekla
        item.zero = (corner.X + 0.025 * width - left * attributes.XScale,
                     corner.Y + 0.975 * height - top * attributes.XScale)
        item.Insert.side_effect = lambda: self.placed.append(item) or True
        item.Delete.side_effect = lambda: self.placed.remove(item) or True
        return item


def copies(tmp_path):
    folder = tmp_path / cad_placing.COPIES
    return os.listdir(folder) if folder.exists() else []


@pytest.mark.parametrize("scale", [1.0, 25.4])
def test_the_origin_of_the_file_lands_on_the_model_point(tmp_path, scale):
    fake = Tekla(tmp_path)
    made = cad_placing.place_in_drawing(fake.utils, cad_file(tmp_path / "a.dxf"),
                                        at=(3000, 5000, 0), scale=scale)
    item, = fake.placed
    assert item.zero == pytest.approx((2000, 3000), abs=0.01)    # the view starts at 1000, 2000
    assert made["box"][0] == pytest.approx(300 + (2000 - 1000 * scale) / 50)
    assert made["view_scale"] == 50 and made["label"] == "1 - GA"
    fake.handler.CloseActiveDrawing.assert_called_once_with(True)


def test_words_that_stick_out_do_not_shift_the_file(tmp_path):
    fake = Tekla(tmp_path, words=5500.0)
    cad_placing.place_in_drawing(fake.utils, cad_file(tmp_path / "a.dxf"))
    item, = fake.placed
    assert item.zero == pytest.approx((-1000, -2000), abs=0.01)
    assert len(copies(tmp_path)) == 1    # those of the tries that failed are gone


def test_a_file_tekla_measures_differently_is_not_placed(tmp_path):
    fake = Tekla(tmp_path, words=5500.0)
    with pytest.raises(ValueError, match="Save it as DXF"):
        cad_placing.place_in_drawing(fake.utils, cad_file(tmp_path / "a.dwg"))
    assert fake.placed == []
    fake.handler.CloseActiveDrawing.assert_called_once_with(False)

    fake = Tekla(tmp_path, words=99999.0)
    with pytest.raises(ValueError, match="measures"):
        cad_placing.place_in_drawing(fake.utils, cad_file(tmp_path / "b.dxf"))
    assert fake.placed == [] and copies(tmp_path) == []


def test_the_same_file_is_placed_twice_only_to_replace_it(tmp_path):
    fake = Tekla(tmp_path)
    path = cad_file(tmp_path / "a.dxf")
    cad_placing.place_in_drawing(fake.utils, path)
    first, = fake.placed
    fake.handler.IsAnyDrawingOpen.side_effect = [False] + [True] * 5
    with pytest.raises(ValueError, match="already in view PLAN"):
        cad_placing.place_in_drawing(fake.utils, path)
    assert fake.placed == [first]

    other = MagicMock(FileName=str(tmp_path / "ab 01234567.dxf"))
    other.GetType.return_value.Name = "DwgObject"
    fake.placed.append(other)
    fake.handler.IsAnyDrawingOpen.side_effect = [False] + [True] * 5
    assert cad_placing.place_in_drawing(fake.utils, path, replace=True)["replaced"] == 1
    assert first not in fake.placed and other in fake.placed and len(fake.placed) == 2


def test_the_file_can_be_centred_on_the_sheet(tmp_path):
    fake = Tekla(tmp_path)
    left, bottom, right, top = cad_placing.place_in_drawing(
        fake.utils, cad_file(tmp_path / "a.dxf"), center=True)["box"]
    assert ((left + right) / 2, (bottom + top) / 2) == pytest.approx((576, 402))
    assert (right - left, top - bottom) == pytest.approx((100, 60))
    fake.views[0].Modify.assert_called_once()


def test_the_plan_view_is_found(tmp_path):
    path = cad_file(tmp_path / "a.dxf")
    assert cad_placing.place_in_drawing(
        Tekla(tmp_path, names=("FRONT", "PLAN")).utils, path)["view"] == "PLAN"
    with pytest.raises(ValueError, match="2 plan views .* PLAN, LEVEL 2"):
        cad_placing.place_in_drawing(Tekla(tmp_path, names=("PLAN", "LEVEL 2")).utils, path)
    with pytest.raises(ValueError, match="0 views are named 'ROOF'"):
        cad_placing.place_in_drawing(Tekla(tmp_path).utils, path, view_name="ROOF")


def test_an_open_drawing_is_left_alone(tmp_path):
    fake = Tekla(tmp_path)
    fake.handler.IsAnyDrawingOpen.side_effect = None
    fake.handler.IsAnyDrawingOpen.return_value = True
    with pytest.raises(ValueError, match="open in Tekla"):
        cad_placing.place_in_drawing(fake.utils, cad_file(tmp_path / "a.dxf"))
    fake.handler.CloseActiveDrawing.assert_not_called()


def test_a_marked_copy_adds_two_points_and_changes_nothing_else(tmp_path):
    path = cad_file(tmp_path / "a.dxf")
    before = open(path, "rb").read()
    copy, extents, made = cad_placing._marked_copy(path, [-1000, -500, 4000, 2500], 0.02,
                                                   str(tmp_path))
    assert made and open(path, "rb").read() == before
    assert extents == (-1100, -600, 4100, 2600)
    entities = cad_reader.read(copy)["entities"]
    assert [e["type"] for e in entities] == ["polyline", "point", "point"]
    assert [e["point"] for e in entities[1:]] == [(-1100, -600), (4100, 2600)]
    document = cad_placing._load(copy)
    handles = [int(e.Handle) for e in document.Entities]
    assert len(set(handles)) == 3
    assert not cad_placing._marked_copy(path, [-1000, -500, 4000, 2500], 0.02,
                                        str(tmp_path))[2]


def test_a_dxf_without_handles_can_be_marked(tmp_path):
    path = tmp_path / "old.dxf"
    path.write_text("0\nSECTION\n2\nENTITIES\n0\nLINE\n8\n0\n10\n0\n20\n0\n11\n9\n21\n9\n"
                    "0\nENDSEC\n0\nEOF\n")
    copy, _, _ = cad_placing._marked_copy(str(path), [0, 0, 9, 9], 0.1, str(tmp_path))
    text = open(copy).read()
    assert text.count("POINT") == 2 and "AcDb" not in text
    assert text.endswith("0\nENDSEC\n0\nEOF\n")


def model_with(tmp_path, *files):
    utils = MagicMock()
    utils.get_model_info.return_value = {"path": str(tmp_path)}
    utils._model_coordinates.return_value = nullcontext()
    utils.TSG.Point = point
    old = [MagicMock(Filename=name, Position=point(0, 0), Scale=1.0) for name in files]
    utils.model.GetModelObjectSelector.return_value.GetAllObjectsWithType.return_value = old
    return utils, old


def test_a_reference_model_is_placed(tmp_path):
    utils, _ = model_with(tmp_path)
    path = cad_file(tmp_path / "a.dxf")
    placed = cad_placing.place_in_model(utils, path, (100, 200, 0), 2)
    file, where, scale = utils.TSM.ReferenceModel.call_args.args
    assert (file, where.X, where.Y, scale) == (path, 100, 200, 2.0)
    assert placed["box"] == [-1900, -800, 8100, 5200]
    utils.model.CommitChanges.assert_called_once()


def test_a_reference_model_is_replaced_only_when_asked(tmp_path):
    utils, old = model_with(tmp_path, ".\\a.dxf", str(tmp_path / "b.dxf"))
    path = cad_file(tmp_path / "a.dxf")
    with pytest.raises(ValueError, match="already in the model, at 0, 0, 0 with scale 1"):
        cad_placing.place_in_model(utils, path)
    utils.TSM.ReferenceModel.assert_not_called()

    utils.TSM.ReferenceModel.return_value.Insert.return_value = False
    with pytest.raises(ValueError, match="did not insert"):
        cad_placing.place_in_model(utils, path, replace=True)
    old[0].Delete.assert_not_called()

    utils.TSM.ReferenceModel.return_value.Insert.return_value = True
    assert cad_placing.place_in_model(utils, path, replace=True)["replaced"] == 1
    old[0].Delete.assert_called_once()
    old[1].Delete.assert_not_called()


@pytest.mark.parametrize("name, scale, words", [
    ("a.pdf", 1, "dwg or .dxf"), ("gone.dxf", 1, "There is no file"), ("a.dxf", 0, "more than 0")])
def test_wrong_arguments_are_refused(tmp_path, name, scale, words):
    cad_file(tmp_path / "a.dxf")
    (tmp_path / "a.pdf").write_text("x")
    utils, _ = model_with(tmp_path)
    with pytest.raises(ValueError, match=words):
        cad_placing.place_in_model(utils, str(tmp_path / name), scale=scale)


@pytest.mark.parametrize("sheet, words", [
    ((1152.0, 804.0), "100 x 60 mm. Save"), ((330.0, 804.0), "run this again with center"),
    ((50.0, 804.0), "needs 1:100")])
def test_the_reply_says_whether_the_file_fits_the_sheet(tmp_path, monkeypatch, sheet, words):
    monkeypatch.setattr(tools, "tekla", Tekla(tmp_path, sheet=sheet).utils)
    reply = asyncio.run(tools.place_cad_file(
        {"path": cad_file(tmp_path / "a.dxf"), "target": "drawing"}))
    assert words in reply


def reference(name, x=0.0):
    return SimpleNamespace(Filename=name, Position=point(x, 0), Scale=1.0,
                           Delete=MagicMock(return_value=True))


def take_out(utils, monkeypatch, **args):
    monkeypatch.setattr(tools, "tekla", utils)
    return asyncio.run(tools.handle_tool_call("remove_cad_file", args))


def model_with(tmp_path, *names):
    utils = Tekla(tmp_path).utils
    items = [reference(name) for name in names]
    utils.model.GetModelObjectSelector.return_value.GetAllObjectsWithType.return_value = items
    return utils, items


def test_a_file_is_taken_out_of_the_model_only_when_confirmed(tmp_path, monkeypatch):
    utils, (plan, other) = model_with(tmp_path, r"C:\jobs\Plan.dxf", r"C:\jobs\Site.ifc")

    reply = take_out(utils, monkeypatch, target="model", file="plan.DXF")
    assert "Nothing was taken out" in reply and r"C:\jobs\Plan.dxf at 0, 0, 0, scale 1" in reply
    assert "Site.ifc" not in reply and "confirm" in reply
    plan.Delete.assert_not_called()
    utils.model.CommitChanges.assert_not_called()

    reply = take_out(utils, monkeypatch, target="model", file="plan.DXF", confirm=True)
    assert reply.startswith("Took out 1 reference model(s) from the model")
    plan.Delete.assert_called_once()
    other.Delete.assert_not_called()
    utils.model.CommitChanges.assert_called_once()


@pytest.mark.parametrize("wanted, count", [
    (r"C:\jobs\Plan.dxf", 1), ("Plan.dxf", 2), ("Plan", 2), (r"C:\new\Plan.dxf", 0),
    ("Pla.dxf", 0),
])
def test_a_path_is_exact_and_a_name_is_enough(tmp_path, wanted, count):
    utils, items = model_with(tmp_path, r"C:\jobs\Plan.dxf", r"D:\old\plan.dxf", "Plan 2.dxf")
    result = cad_placing.remove_from_model(utils, wanted, confirm=True)
    assert result["removed"] == len(result["found"]) == count
    assert sum(item.Delete.called for item in items) == count


def test_a_file_in_the_model_folder_is_found_by_its_full_path(tmp_path):
    utils, _ = model_with(tmp_path, "Plan.dxf")
    assert cad_placing.remove_from_model(utils, str(tmp_path / "Plan.dxf"))["found"]


def test_without_a_name_everything_is_listed_and_nothing_goes(tmp_path, monkeypatch):
    utils, items = model_with(tmp_path, "Plan.dxf", "Site.ifc")
    reply = take_out(utils, monkeypatch, target="model")
    assert "Plan.dxf" in reply and "Site.ifc" in reply and "give its name" in reply
    with pytest.raises(ValueError, match="Name the file"):
        take_out(utils, monkeypatch, target="model", confirm=True)
    assert "It has:\n  Plan.dxf" in take_out(
        utils, monkeypatch, target="model", file="Roof.dxf", confirm=True)
    assert not any(item.Delete.called for item in items)
    empty, _ = model_with(tmp_path)
    assert take_out(empty, monkeypatch, target="model", file="Roof.dxf") == (
        "Nothing was taken out: the model has no reference model(s).")


def test_a_refusal_by_tekla_is_reported(tmp_path, monkeypatch):
    utils, (plan,) = model_with(tmp_path, "Plan.dxf")
    plan.Delete.return_value = False
    assert take_out(utils, monkeypatch, target="model", file="Plan.dxf",
                    confirm=True).startswith("Tekla took out 0 of 1")


def test_a_file_is_taken_out_of_a_drawing_by_its_own_name(tmp_path, monkeypatch):
    fake = Tekla(tmp_path)
    path = cad_file(tmp_path / "a.dxf")
    cad_placing.place_in_drawing(fake.utils, path)
    other = MagicMock(FileName=str(tmp_path / "logo.dwg"))
    other.GetType.return_value.Name = "DwgObject"
    fake.placed.append(other)
    first = fake.placed[0]

    def again(**args):
        fake.handler.IsAnyDrawingOpen.side_effect = [False] + [True] * 5
        fake.handler.CloseActiveDrawing.reset_mock()
        return take_out(fake.utils, monkeypatch, target="drawing", **args)

    reply = again(file="a.dxf", view="PLAN")
    assert "1 - GA has 1 DWG or DXF file(s) from a.dxf" in reply and "in view PLAN" in reply
    assert fake.placed == [first, other]
    fake.handler.CloseActiveDrawing.assert_called_once_with(False)

    reply = again(file=path, confirm=True)
    assert reply.startswith("Took out 1 DWG or DXF file(s) from 1 - GA")
    assert fake.placed == [other] and len(copies(tmp_path)) == 1
    fake.handler.CloseActiveDrawing.assert_called_once_with(True)

    assert "It has:" in again(file="a.dxf", confirm=True)
    fake.handler.CloseActiveDrawing.assert_called_once_with(False)


def test_a_drawing_is_not_saved_when_taking_out_goes_wrong(tmp_path):
    fake = Tekla(tmp_path)
    path = cad_file(tmp_path / "a.dxf")
    cad_placing.place_in_drawing(fake.utils, path)
    fake.drawing.CommitChanges.side_effect = RuntimeError("lost")
    fake.handler.IsAnyDrawingOpen.side_effect = [False] + [True] * 5
    fake.handler.CloseActiveDrawing.reset_mock()
    with pytest.raises(RuntimeError):
        cad_placing.remove_from_drawing(fake.utils, path, confirm=True)
    fake.handler.CloseActiveDrawing.assert_called_once_with(False)
