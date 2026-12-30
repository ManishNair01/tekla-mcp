"""Tests for drawing_ops.py."""
from unittest.mock import MagicMock

import pytest

import drawing_ops
from errors import TeklaAPIError


def _enum(items):
    it = iter(items)
    e = MagicMock()
    e.MoveNext.side_effect = lambda: next(it, None) is not None
    return e


def _mock_drawing(mark="GA1", name="Main GA"):
    d = MagicMock()
    d.Mark = mark
    d.Name = name
    d.GetPlotFileName.return_value = f"{mark} - {name}"
    d.GetType.return_value.Name = "GADrawing"
    d.UpToDateStatus = "DrawingIsUpToDate"
    d.Modify.return_value = True
    d.Delete.return_value = True
    sheet = MagicMock()
    sheet.Name = "Sheet"
    sheet.GetViews.return_value = MagicMock(MoveNext=MagicMock(return_value=False))
    d.GetSheet.return_value = sheet
    return d


def _mock_tekla(drawing):
    tekla = MagicMock()
    handler = tekla.TSD.DrawingHandler.return_value
    handler.GetConnectionStatus.return_value = True
    opened = []
    handler.IsAnyDrawingOpen.side_effect = lambda: bool(opened)
    handler.GetDrawings.return_value = [drawing]
    handler.SetActiveDrawing.side_effect = lambda *args: opened.append(1) or True
    handler.CloseActiveDrawing.side_effect = lambda *args: opened.clear()
    handler.IssueDrawing.return_value = True
    handler.UpdateDrawing.return_value = True
    tekla.TSG.Point.side_effect = lambda x, y, z: (x, y, z)
    return tekla, handler


def test_manage_drawings_delete_requires_confirm():
    d = _mock_drawing()
    tekla, _ = _mock_tekla(d)

    preview = drawing_ops.manage_drawings(tekla, {"action": "delete", "drawings": ["GA1"]})
    assert preview["deleted"] is False
    d.Delete.assert_not_called()

    done = drawing_ops.manage_drawings(tekla, {"action": "delete", "drawings": ["GA1"], "confirm": True})
    assert len(done["succeeded"]) == 1
    d.Delete.assert_called_once()


def test_manage_drawings_lock_and_issue():
    d = _mock_drawing()
    tekla, handler = _mock_tekla(d)

    drawing_ops.manage_drawings(tekla, {"action": "lock", "drawings": ["GA1"]})
    assert d.IsLocked is True
    drawing_ops.manage_drawings(tekla, {"action": "issue", "drawings": ["GA1"]})
    handler.IssueDrawing.assert_called_once_with(d)


def test_annotate_drawing_text_always_closes_active_drawing():
    d = _mock_drawing()
    tekla, handler = _mock_tekla(d)
    tekla.TSD.Text.return_value.Insert.return_value = True

    res = drawing_ops.annotate_drawing(tekla, {
        "action": "add_text",
        "drawing": "GA1",
        "point": [10, 20],
        "text": "NOTE",
    })
    assert res["text"] == "NOTE"
    d.CommitChanges.assert_called_once()
    handler.CloseActiveDrawing.assert_called_once_with(True)


def test_sketch_in_drawing_inserts_shapes():
    d = _mock_drawing()
    tekla, handler = _mock_tekla(d)
    tekla.TSD.Line.return_value.Insert.return_value = True
    tekla.TSD.Circle.return_value.Insert.return_value = True

    res = drawing_ops.sketch_in_drawing(tekla, {
        "drawing": "GA1",
        "shapes": [
            {"type": "line", "start": [0, 0], "end": [100, 0]},
            {"type": "circle", "center": [50, 50], "radius": 10},
        ],
    })
    assert res["created"] == 2
    handler.CloseActiveDrawing.assert_called_once_with(True)


def test_sketch_in_drawing_rejects_unknown_shape():
    d = _mock_drawing()
    tekla, handler = _mock_tekla(d)
    with pytest.raises(ValueError, match="Unknown shape type"):
        drawing_ops.sketch_in_drawing(tekla, {
            "drawing": "GA1",
            "shapes": [{"type": "spiral"}],
        })
    handler.SetActiveDrawing.assert_not_called()


def test_a_drawing_is_closed_unsaved_after_a_failure():
    d = _mock_drawing()
    tekla, handler = _mock_tekla(d)
    tekla.TSD.Line.return_value.Insert.return_value = False
    with pytest.raises(TeklaAPIError):
        drawing_ops.sketch_in_drawing(tekla, {
            "drawing": "GA1", "shapes": [{"type": "line", "start": [0, 0], "end": [100, 0]}]})
    handler.CloseActiveDrawing.assert_called_once_with(False)
    d.CommitChanges.assert_not_called()


def test_a_name_that_fits_two_drawings_is_refused():
    first, second = _mock_drawing("GA1", "Plan"), _mock_drawing("GA2", "Plan")
    tekla, handler = _mock_tekla(first)
    handler.GetDrawings.return_value = [first, second]
    with pytest.raises(ValueError, match="2 drawings match"):
        drawing_ops.manage_drawings(tekla, {"action": "delete", "drawings": ["Plan"],
                                            "confirm": True})
    first.Delete.assert_not_called()


def test_rename_and_part_marks_need_their_arguments():
    tekla, handler = _mock_tekla(_mock_drawing())
    with pytest.raises(ValueError, match="rename requires"):
        drawing_ops.manage_drawings(tekla, {"action": "rename", "drawings": ["GA1"]})
    with pytest.raises(ValueError, match="requires view"):
        drawing_ops.annotate_drawing(tekla, {"action": "add_part_marks", "drawing": "GA1"})
    handler.SetActiveDrawing.assert_not_called()


def test_cast_unit_drawings_need_numbers_and_come_once_per_unit():
    tekla, _ = _mock_tekla(_mock_drawing())
    part = MagicMock()
    tekla._selected_parts.return_value = [part, part]
    numbered = tekla.TSO.Operation.IsNumberingUpToDate
    numbered.return_value = False
    with pytest.raises(ValueError, match="numbering first"):
        drawing_ops.manage_drawings(tekla, {"action": "create_cast_unit"})
    numbered.return_value = True
    tekla.TSD.CastUnitDrawing.return_value.Insert.return_value = True
    result = drawing_ops.manage_drawings(tekla, {"action": "create_cast_unit"})
    assert len(result["created"]) == 1


def test_views_without_a_name_are_found_by_number(monkeypatch):
    drawing, first, second = _mock_drawing(), MagicMock(), MagicMock()
    first.Name = second.Name = ""
    monkeypatch.setattr(drawing_ops, "_views", lambda _: [first, second])
    assert drawing_ops._find_view_in_drawing(drawing, "2") is second
    with pytest.raises(ValueError, match="numbered '3'"):
        drawing_ops._find_view_in_drawing(drawing, "3")
    first.Name = second.Name = "A"
    with pytest.raises(ValueError, match="2 views"):
        drawing_ops._find_view_in_drawing(drawing, "a")


def test_an_incomplete_shape_is_refused_before_the_drawing_opens():
    tekla, handler = _mock_tekla(_mock_drawing())
    with pytest.raises(ValueError, match="line: start"):
        drawing_ops.sketch_in_drawing(tekla, {
            "drawing": "GA1", "shapes": [{"type": "line", "start": [0, 0]}]})
    handler.SetActiveDrawing.assert_not_called()


@pytest.mark.parametrize("through, expected", [
    ([50, 20], ([0, 0], [100, 0], 72.5)),       # short, above
    ([50, -20], ([100, 0], [0, 0], 72.5)),      # short, below
    ([50, 125], ([0, 0], [100, 0], -72.5)),     # long, above
    ([50, -125], ([100, 0], [0, 0], -72.5)),    # long, below
])
def test_an_arc_through_a_point_is_on_its_side(through, expected):
    """As Tekla printed them: left of start to end, short if the radius is positive."""
    start, end, radius = drawing_ops._arc_for_tekla(
        {"start": [0, 0], "end": [100, 0], "point_on_arc": through})
    assert (start, end) == expected[:2]
    assert radius == pytest.approx(expected[2])


@pytest.mark.parametrize("shape, message", [
    ({"point_on_arc": [50, 0]}, "one line"),
    ({"radius": 40}, "No arc of radius"),
])
def test_an_impossible_arc_is_refused(shape, message):
    with pytest.raises(ValueError, match=message):
        drawing_ops._arc_for_tekla({"start": [0, 0], "end": [100, 0], **shape})


def test_sketch_ignores_explicit_none_optional_fields():
    d = _mock_drawing()
    tekla, handler = _mock_tekla(d)
    tekla.TSD.Rectangle.return_value.Insert.return_value = True
    tekla.TSD.Arc.return_value.Insert.return_value = True

    res = drawing_ops.sketch_in_drawing(tekla, {
        "drawing": "GA1",
        "shapes": [
            {"type": "rectangle", "start": [0, 0], "end": None, "width": 100, "height": 50},
            {"type": "arc", "start": [0, 0], "end": [100, 0], "point_on_arc": None, "radius": 60},
        ],
    })

    assert res["created"] == 2
    assert tekla.TSD.Arc.call_args.args[3] == 60.0
    handler.CloseActiveDrawing.assert_called_once_with(True)


@pytest.mark.parametrize("up_direction", [[0, 0], [1], ["a", 0], [True, 0]])
def test_straight_dimension_rejects_invalid_up_direction(up_direction):
    tekla, handler = _mock_tekla(_mock_drawing())
    with pytest.raises(ValueError, match="up_direction"):
        drawing_ops.annotate_drawing(tekla, {
            "action": "add_straight_dimension",
            "drawing": "GA1",
            "points": [[0, 0], [100, 0]],
            "up_direction": up_direction,
        })
    handler.CloseActiveDrawing.assert_called_once_with(False)


def test_create_cast_unit_handles_part_without_assembly():
    tekla, _ = _mock_tekla(_mock_drawing())
    orphan, good = MagicMock(), MagicMock()
    orphan.Identifier.GUID.ToString.return_value = "orphan-guid"
    orphan.GetAssembly.return_value = None
    good.GetAssembly.return_value.Identifier.GUID.ToString.return_value = "unit-guid"
    tekla._selected_parts.return_value = [orphan, good]
    tekla.TSO.Operation.IsNumberingUpToDate.return_value = True
    tekla.TSD.CastUnitDrawing.return_value.Insert.return_value = True

    result = drawing_ops.manage_drawings(tekla, {"action": "create_cast_unit"})
    assert len(result["created"]) == 1
    assert result["failed"] == ["orphan-guid"]
