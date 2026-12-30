"""Placing a DWG or DXF file in the model or in a drawing view, and taking it out."""

import hashlib
import math
import os
import re
from typing import Any, Dict, List, Optional

import cad_reader
import drawings

# Copies made for drawings, in the model folder. A drawing reads its copy each
# time it opens, so they stay there.
COPIES = "CAD in drawings"
# Tekla draws the file inside a frame 5% larger than it. The spare part is at the
# left and the top: 2.5% of the frame there, a little less on the other sides.
# Measured in Tekla 2026 from printed drawings at 1:40, 1:50 and 1:200.
FRAME = 1.05
FRAME_MARGIN = 0.025
# How far outside the file the marks go, as a share of its size. Words can stick
# out further than expected, so there are larger ones to try.
MARK_MARGINS = (0.02, 0.1, 0.5)


def place_in_model(utils, path: str, at=(0.0, 0.0, 0.0), scale: float = 1.0,
                   replace: bool = False) -> Dict[str, Any]:
    """
    Insert a file as a reference model. Changes the model.

    Args:
        path: A .dwg or .dxf file
        at: Where the file's 0,0 goes, in global millimetres
        scale: Millimetres for each unit in the file
        replace: Take out the same file if it is already there

    Returns:
        The "file", its "box" in the model and how many were "replaced"
    """
    path = _checked(path, scale)
    left, bottom, right, top = _extents(_load(path))
    model_dir = utils.get_model_info()["path"]
    with utils._model_coordinates():
        kind = utils.TSM.ModelObject.ModelObjectEnum.REFERENCE_MODEL
        found = utils.model.GetModelObjectSelector().GetAllObjectsWithType(kind)
        old = [item for item in list(found)
               if _same_file(os.path.join(model_dir, str(item.Filename)), path)]
        if old and not replace:
            where = old[0].Position
            raise ValueError(f"{os.path.basename(path)} is already in the model, at "
                             f"{where.X:g}, {where.Y:g}, {where.Z:g} with scale "
                             f"{old[0].Scale:g}. Set replace to true to place it again.")
        reference = utils.TSM.ReferenceModel(
            path, utils.TSG.Point(*map(float, at)), float(scale))
        if not reference.Insert():
            raise ValueError(f"Tekla did not insert {os.path.basename(path)}.")
        for item in old:
            item.Delete()
        utils.model.CommitChanges()
    return {"file": path, "replaced": len(old),
            "box": [at[0] + left * scale, at[1] + bottom * scale,
                    at[0] + right * scale, at[1] + top * scale]}


def place_in_drawing(utils, path: str, name: Optional[str] = None,
                     view_name: Optional[str] = None, at=(0.0, 0.0, 0.0), scale: float = 1.0,
                     replace: bool = False, center: bool = False) -> Dict[str, Any]:
    """
    Draw a file in a drawing view, at the view's scale. Changes the drawing.

    Args:
        path: A .dwg or .dxf file
        name: Drawing mark, name or list label; the only general arrangement if None
        view_name: Name of the view; the only plan view if None
        at: The model point where the file's 0,0 goes, in global millimetres
        scale: Millimetres for each unit in the file
        replace: Take out the same file if it is already in the view
        center: Move the view so that the file is in the middle of the sheet

    Returns:
        The "file", the drawing's "label", the "view" and its "view_scale", the
        file's "box" on the sheet, the "sheet" size and how many were "replaced"
    """
    path = _checked(path, scale)
    handler = drawings._ready_handler(utils)
    model_dir = utils.get_model_info()["path"]
    drawing = drawings._one_drawing(utils, handler, name)
    label = drawings._label(drawing)
    extents = _extents(_load(path))

    if not handler.SetActiveDrawing(drawing, False):
        raise ValueError(f"Tekla could not open {label} to draw on it.")
    finished = False
    try:
        sheet = drawing.GetSheet()
        view = _view(sheet, view_name)
        old = [item for item in list(view.GetAllObjects())
               if item.GetType().Name == "DwgObject" and _is_copy(str(item.FileName), path)]
        if old and not replace:
            raise ValueError(f"{os.path.basename(path)} is already in view {view.Name} of "
                             f"{label}. Set replace to true to place it again.")
        x, y = _in_view(view, at)
        _draw(utils, view, path, extents, (x, y), scale, model_dir)
        for item in old:
            item.Delete()

        ratio = float(view.Attributes.Scale)
        box = [(origin + side * scale) / ratio
               for origin, side in zip((x, y, x, y), extents)]
        size = (float(sheet.Width), float(sheet.Height))
        if center:
            view.Origin = utils.TSG.Point(size[0] / 2 - (box[0] + box[2]) / 2,
                                          size[1] / 2 - (box[1] + box[3]) / 2, 0.0)
            if not view.Modify():
                raise ValueError(f"Tekla did not move view {view.Name}.")
        origin = view.Origin
        box = [side + move for side, move in zip(box, (origin.X, origin.Y) * 2)]
        drawing.CommitChanges()
        finished = True
    finally:
        if handler.IsAnyDrawingOpen():
            handler.CloseActiveDrawing(finished)
    return {"file": path, "label": label, "view": str(view.Name), "view_scale": ratio,
            "box": box, "sheet": size, "replaced": len(old)}


def remove_from_model(utils, file: Optional[str] = None,
                      confirm: bool = False) -> Dict[str, Any]:
    """
    Delete the reference models that show a file. Changes the model if confirmed.

    Args:
        file: The name or full path of the file; every reference model if None
        confirm: Delete them; otherwise they are only listed

    Returns:
        A line for each one "found", a line for each of the "others", and how
        many were "removed"
    """
    _named_if(confirm, file)
    model_dir = utils.get_model_info()["path"]
    with utils._model_coordinates():
        kind = utils.TSM.ModelObject.ModelObjectEnum.REFERENCE_MODEL
        items = list(utils.model.GetModelObjectSelector().GetAllObjectsWithType(kind))
        found, others = _sorted_by_name(
            items, lambda item: os.path.join(model_dir, str(item.Filename)), file, _is_named)
        lines = [[f"{item.Filename} at {item.Position.X:g}, {item.Position.Y:g}, "
                  f"{item.Position.Z:g}, scale {item.Scale:g}" for item in part]
                 for part in (found, others)]
        removed = 0
        if confirm:
            removed = sum(bool(item.Delete()) for item in found)
            utils.model.CommitChanges()
    return {"found": lines[0], "others": lines[1], "removed": removed}


def remove_from_drawing(utils, file: Optional[str] = None, name: Optional[str] = None,
                        view_name: Optional[str] = None,
                        confirm: bool = False) -> Dict[str, Any]:
    """
    Delete a file from the views of a drawing. Changes the drawing if confirmed.

    Args:
        file: The name or full path of the file; every DWG and DXF if None
        name: Drawing mark, name or list label; the only general arrangement if None
        view_name: Name of the view; the whole drawing if None
        confirm: Delete it; otherwise it is only listed

    Returns:
        As remove_from_model, and the drawing's "label"
    """
    _named_if(confirm, file)
    handler = drawings._ready_handler(utils)
    drawing = drawings._one_drawing(utils, handler, name)
    label = drawings._label(drawing)
    if not handler.SetActiveDrawing(drawing, False):
        raise ValueError(f"Tekla could not open {label}.")
    removed = 0
    try:
        sheet = drawing.GetSheet()
        place = _view(sheet, view_name) if view_name else sheet
        items = [item for item in list(place.GetAllObjects())
                 if item.GetType().Name == "DwgObject"]
        found, others = _sorted_by_name(
            items, lambda item: str(item.FileName), file,
            lambda placed, wanted: _is_named(placed, wanted) or _is_copy(placed, wanted))
        lines = [[f"{item.FileName} in {_where(item)}" for item in part]
                 for part in (found, others)]
        if confirm:
            removed = sum(bool(item.Delete()) for item in found)
            drawing.CommitChanges()
    except Exception:
        removed = 0
        raise
    finally:
        if handler.IsAnyDrawingOpen():
            handler.CloseActiveDrawing(removed > 0)
    return {"found": lines[0], "others": lines[1], "removed": removed, "label": label}


def _named_if(confirm: bool, file: Optional[str]) -> None:
    if confirm and not file:
        raise ValueError("Name the file to take out.")


def _sorted_by_name(items, placed, wanted: Optional[str], matches):
    """The items that show the wanted file (all, if none is named), and the rest."""
    found, others = [], []
    for item in items:
        (found if not wanted or matches(placed(item), wanted) else others).append(item)
    return found, others


def _is_named(placed: str, wanted: str) -> bool:
    """Whether a placed file has this full path, or this name if no folder is given."""
    if os.path.dirname(wanted):
        return _same_file(placed, wanted)
    name = os.path.basename(placed.replace("\\", "/")).lower()
    return wanted.strip().lower() in (name, os.path.splitext(name)[0])


def _where(item) -> str:
    view = str(getattr(item.GetView(), "Name", "") or "")
    return f"view {view}" if view else "the sheet"


def _checked(path: str, scale: float) -> str:
    path = os.path.abspath(os.path.expandvars(os.path.expanduser(str(path))))
    if os.path.splitext(path)[1].lower() not in (".dwg", ".dxf"):
        raise ValueError("Give a .dwg or .dxf file.")
    if not os.path.isfile(path):
        raise ValueError(cad_reader._missing(path))
    if not scale > 0:
        raise ValueError("The scale must be more than 0.")
    return path


def _same_file(left: str, right: str) -> bool:
    return os.path.normcase(os.path.abspath(left)) == os.path.normcase(os.path.abspath(right))


def _load(path: str):
    reader = cad_reader._load_library()[os.path.splitext(path)[1].lower()](path)
    try:
        return reader.Read()
    except Exception as error:
        raise ValueError(f"Could not read {os.path.basename(path)}: {error}")
    finally:
        reader.Dispose()


def _extents(document) -> List[float]:
    """Left, bottom, right and top of what is drawn, in the file's units."""
    boxes = []
    for entity in document.Entities:
        try:
            box = entity.GetBoundingBox()
            sides = (box.Min.X, box.Min.Y, box.Max.X, box.Max.Y)
        except Exception:
            continue    # Endless lines and the like have no box
        if all(math.isfinite(side) and abs(side) < 1e15 for side in sides):
            boxes.append(sides)
    if not boxes:
        raise ValueError("Nothing is drawn in the file's model space.")
    found = [min(b[0] for b in boxes), min(b[1] for b in boxes),
             max(b[2] for b in boxes), max(b[3] for b in boxes)]
    if found[2] <= found[0] or found[3] <= found[1]:
        raise ValueError("What is drawn in the file has no width or no height.")
    return found


def _view(sheet, name: Optional[str]):
    views = list(sheet.GetViews())
    if name:
        found = [view for view in views if drawings._key(view.Name) == drawings._key(name)]
    else:
        found = [view for view in views if _is_plan(view)]
    if len(found) != 1:
        names = ", ".join(str(view.Name) or "(no name)" for view in views) or "none"
        what = f"views are named {name!r}" if name else "plan views"
        raise ValueError(f"{len(found)} {what} in this drawing. Its views: {names}.")
    return found[0]


def _axes(view):
    system = view.DisplayCoordinateSystem
    axes = []
    for axis in (system.AxisX, system.AxisY):
        length = math.sqrt(axis.X ** 2 + axis.Y ** 2 + axis.Z ** 2)
        axes.append((axis.X / length, axis.Y / length, axis.Z / length))
    return system.Origin, axes


def _is_plan(view) -> bool:
    _, axes = _axes(view)
    return (axes[0][0] * axes[1][1] - axes[0][1] * axes[1][0]) > 0.999


def _in_view(view, at):
    """A model point in the view's own coordinates."""
    origin, axes = _axes(view)
    offset = (at[0] - origin.X, at[1] - origin.Y, at[2] - origin.Z)
    return tuple(sum(a * b for a, b in zip(axis, offset)) for axis in axes)


def _draw(utils, view, path, extents, at, scale, model_dir) -> None:
    """
    Insert the file so that its 0,0 is at a point of the view.

    Tekla places the corner of the frame it puts round a file, and does not say
    where the file is inside it. A copy with a mark beyond each end of the drawing
    makes that known, and the size Tekla reports shows whether it holds.
    """
    if os.path.splitext(path)[1].lower() == ".dwg":
        tries = [(path, extents, False)]
    else:
        tries = (_marked_copy(path, extents, margin, model_dir) for margin in MARK_MARGINS)
    for file, (left, bottom, right, top), made in tries:
        width, height = ((right - left) * scale * FRAME, (top - bottom) * scale * FRAME)
        corner = utils.TSG.Point(
            at[0] + left * scale - width * FRAME_MARGIN,
            at[1] + top * scale + height * FRAME_MARGIN - height, 0.0)
        attributes = utils.TSD.EmbeddedObjectAttributes()
        attributes.XScale = float(scale)
        attributes.YScale = float(scale)
        # Tekla keeps a frame whatever its type is set to, but it can be invisible
        attributes.Frame.Color = utils.TSD.DrawingColors.Invisible
        item = utils.TSD.DwgObject(view, corner, file, attributes)
        if not item.Insert():
            raise ValueError(f"Tekla did not insert {os.path.basename(path)}.")
        item.Select()
        if (abs(item.Size.Width - width) <= 0.001 * width
                and abs(item.Size.Height - height) <= 0.001 * height):
            return
        item.Delete()
        if made:
            os.remove(file)
    raise ValueError(f"Tekla measures {os.path.basename(path)} differently, so it would not "
                     "line up. It was not placed."
                     + (" Save it as DXF and try that." if path.lower().endswith(".dwg") else ""))


def _marked_copy(path: str, extents, margin: float, model_dir: str):
    """
    A copy of a DXF with a dot beyond its bottom left and top right corners.

    Returns:
        The copy's path, its extents and whether it was made now
    """
    with open(path, "rb") as handle:
        data = handle.read()
    if data.startswith(b"AutoCAD Binary DXF"):
        raise ValueError("This is a binary DXF. Save it as an ordinary (ASCII) DXF.")
    left, bottom, right, top = extents
    aside = margin * max(right - left, top - bottom)
    left, bottom, right, top = left - aside, bottom - aside, right + aside, top + aside

    end = b"\r\n" if b"\r\n" in data[:200] else b"\n"
    section = re.search(rb"(?m)^[ \t]*2[ \t]*\r?\n[ \t]*ENTITIES[ \t]*\r?\n", data)
    close = section and re.compile(rb"(?m)^[ \t]*0[ \t]*\r?\n[ \t]*ENDSEC").search(
        data, section.end())
    if not close:
        raise ValueError(f"{os.path.basename(path)} has no ENTITIES section.")
    used = [int(value, 16) for value in
            re.findall(rb"(?m)^[ \t]*(?:5|105)[ \t]*\r?\n[ \t]*([0-9A-Fa-f]{1,15})[ \t]*\r?$",
                       data)]
    seed = re.search(rb"\$HANDSEED\s+5\s+([0-9A-Fa-f]+)", data)
    free = max(used + [int(seed[1], 16) if seed else 0]) + 1

    marks = b""
    for number, (x, y) in enumerate(((left, bottom), (right, top))):
        pairs = [(0, "POINT")]
        if used:
            pairs += [(5, f"{free + number:X}"), (100, "AcDbEntity")]
        pairs += [(8, "0")] + ([(100, "AcDbPoint")] if used else [])
        pairs += [(10, repr(float(x))), (20, repr(float(y))), (30, "0.0")]
        marks += b"".join(f"{code}".encode() + end + value.encode() + end
                          for code, value in pairs)
    data = data[:close.start()] + marks + data[close.start():]
    if seed:
        data = (data[:seed.start(1)] + f"{free + 2:X}".encode() + data[seed.end(1):])

    folder = os.path.join(model_dir, COPIES)
    os.makedirs(folder, exist_ok=True)
    stem = os.path.splitext(os.path.basename(path))[0]
    # Named after what is in it, so a copy another drawing uses never changes
    copy = os.path.join(folder, f"{stem} {hashlib.sha256(data).hexdigest()[:8]}.dxf")
    made = not os.path.isfile(copy)
    if made:
        with open(copy, "wb") as handle:
            handle.write(data)
    return copy, (left, bottom, right, top), made


def _is_copy(file: str, path: str) -> bool:
    """Whether a file in a drawing is this one, or a copy made of it."""
    name = os.path.basename(file.replace("\\", "/")).lower()
    stem = os.path.splitext(os.path.basename(path))[0].lower()
    return (_same_file(file, path)
            or re.fullmatch(re.escape(stem) + r" [0-9a-f]{8}\.dxf", name) is not None)
