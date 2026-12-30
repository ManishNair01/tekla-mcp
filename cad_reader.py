"""
Read a DWG or DXF file into plain dictionaries, using the bundled ACadSharp.

Coordinates are converted to millimetres. Blocks are exploded, so the lines and
texts inside them are listed in place; each block reference is listed as well.
"""

import math
import os
import re
import sys
from typing import Any, Dict, List, Optional

HERE = os.path.dirname(os.path.abspath(__file__))
DLL = os.path.join(HERE, "vendor", "ACadSharp.dll")
DEFAULT_TEKLA_BIN = r"C:\Program Files\Tekla Structures\2026.0\bin"

# DXF $INSUNITS codes
UNITS = {1: ("inch", 25.4), 2: ("foot", 304.8), 4: ("mm", 1.0),
         5: ("cm", 10.0), 6: ("m", 1000.0)}
UNIT_SCALES = {name: scale for name, scale in UNITS.values()}

_reader_types = None
_cache: Dict[tuple, Dict[str, Any]] = {}


def _load_library():
    """ACadSharp's DWG and DXF readers."""
    global _reader_types
    if _reader_types:
        return _reader_types
    if not os.path.isfile(DLL):
        raise RuntimeError(f"The DWG library is missing: {DLL}")
    import clr
    import System
    from System.Reflection import Assembly

    tekla_bin = os.environ.get("TEKLA_BIN") or DEFAULT_TEKLA_BIN
    folders = [os.path.dirname(DLL), tekla_bin, os.path.join(tekla_bin, "Net48Runtime")]

    def resolve(sender, event):
        # ACadSharp needs System.Memory and its helpers, which Tekla ships
        name = event.Name.split(",")[0]
        if not name.startswith("System."):
            return None
        for folder in folders:
            path = os.path.join(folder, name + ".dll")
            if os.path.isfile(path):
                return Assembly.LoadFrom(path)
        return None

    System.AppDomain.CurrentDomain.AssemblyResolve += System.ResolveEventHandler(resolve)
    clr.AddReference(DLL)
    from ACadSharp.IO import DwgReader, DxfReader
    _reader_types = {".dwg": DwgReader, ".dxf": DxfReader}
    return _reader_types


def clean_text(value: str) -> str:
    """A text's words without the MText formatting codes."""
    text = str(value).replace("\\P", " | ").replace("\\~", " ")
    text = re.sub(r"\\p[^;]*;", "", text)
    text = re.sub(r"\\[ACFHQTWfS][^;\\{}]*;", "", text)
    text = re.sub(r"\\[LlOoKk]", "", text)
    text = re.sub(r"%%[uUoO]", "", text).replace("%%c", "Ø").replace("%%C", "Ø")
    text = text.replace("%%d", "°").replace("%%D", "°").replace("%%p", "±")
    return " ".join(text.replace("{", "").replace("}", "").split())


def _text_centre(x, y, height, angle, text, across, up):
    """The middle of a text, from its anchor. across and up are 0, 0.5 or 1."""
    width = 0.8 * height * max(len(line) for line in text.split(" | "))
    dx, dy = (0.5 - across) * width, (0.5 - up) * height
    return (x + dx * math.cos(angle) - dy * math.sin(angle),
            y + dx * math.sin(angle) + dy * math.cos(angle))


class _Explode:
    """Walk the entities, applying each block reference's position."""

    def __init__(self, scale: float):
        self.scale = scale
        self.found: List[Dict[str, Any]] = []
        self.skipped: Dict[str, int] = {}

    def point(self, matrix, x, y):
        a, b, c, d, tx, ty = matrix
        return (round((a * x + c * y + tx) * self.scale, 3),
                round((b * x + d * y + ty) * self.scale, 3))

    def add(self, kind, layer, block, **data):
        self.found.append({"type": kind, "layer": layer, "block": block, **data})

    def walk(self, entities, matrix, inherited, depth, block):
        for entity in entities:
            name = type(entity).__name__
            layer = str(entity.Layer.Name)
            if layer == "0" and inherited:
                layer = inherited
            normal = getattr(entity, "Normal", None)
            # Entities drawn on a plane seen from below are mirrored in X
            flip = -1.0 if normal is not None and normal.Z < 0 else 1.0
            size = math.hypot(matrix[0], matrix[1])

            if name == "Line":
                self.add("line", layer, block,
                         start=self.point(matrix, entity.StartPoint.X, entity.StartPoint.Y),
                         end=self.point(matrix, entity.EndPoint.X, entity.EndPoint.Y))
            elif name in ("LwPolyline", "Polyline2D", "Polyline3D", "Polyline"):
                side = 1.0 if name == "Polyline3D" else flip
                points = [self.point(matrix, side * v.Location.X, v.Location.Y)
                          for v in entity.Vertices]
                if len(points) > 1:
                    self.add("polyline", layer, block, points=points,
                             closed=bool(entity.IsClosed))
            elif name in ("Circle", "Arc"):
                data = {"center": self.point(matrix, flip * entity.Center.X, entity.Center.Y),
                        "radius": round(entity.Radius * size * self.scale, 3)}
                if name == "Arc":
                    data["start_angle"] = round(math.degrees(entity.StartAngle), 3)
                    data["end_angle"] = round(math.degrees(entity.EndAngle), 3)
                self.add(name.lower(), layer, block, **data)
            elif name in ("TextEntity", "MText", "AttributeEntity"):
                self.text(entity, name, matrix, layer, block, flip)
            elif name == "Insert":
                self.insert(entity, matrix, layer, depth, block, flip)
            elif name.startswith("Dimension"):
                self.dimension(entity, name, matrix, layer, block)
            elif name == "Point":
                self.add("point", layer, block,
                         point=self.point(matrix, entity.Location.X, entity.Location.Y))
            else:
                self.skipped[name] = self.skipped.get(name, 0) + 1

    def text(self, entity, kind, matrix, layer, block, flip):
        words = clean_text(entity.Value)
        if not words:
            return
        anchor = entity.InsertPoint
        across, up = 0.0, 0.0
        if kind == "MText":
            number = int(entity.AttachmentPoint) - 1
            across, up = (number % 3) / 2, 1 - (number // 3) / 2
            angle = math.atan2(entity.AlignmentPoint.Y, entity.AlignmentPoint.X)
        else:
            angle = float(entity.Rotation)
            horizontal = str(entity.HorizontalAlignment)
            vertical = str(entity.VerticalAlignment)
            if horizontal not in ("Left", "0") or vertical not in ("Baseline", "0"):
                anchor = entity.AlignmentPoint
                across = {"Center": 0.5, "Middle": 0.5, "Right": 1.0}.get(horizontal, 0.0)
                up = {"Middle": 0.5, "Top": 1.0}.get(vertical, 0.0)
                if horizontal == "Middle":
                    up = 0.5
        height = float(entity.Height)
        x, y = flip * anchor.X, anchor.Y
        turned = angle + math.atan2(matrix[1], matrix[0])
        size = math.hypot(matrix[0], matrix[1])
        point = self.point(matrix, x, y)
        centre = _text_centre(point[0], point[1], height * size * self.scale, turned,
                              words, across, up)
        self.add("text", layer, block, text=words, point=point,
                 center=(round(centre[0], 3), round(centre[1], 3)),
                 height=round(height * size * self.scale, 3),
                 rotation=round(math.degrees(turned), 3))

    def insert(self, entity, matrix, layer, depth, block, flip):
        record = entity.Block
        if record is None or depth >= 8:
            return
        at = entity.InsertPoint
        cos, sin = math.cos(entity.Rotation), math.sin(entity.Rotation)
        sx, sy = entity.XScale, entity.YScale
        base = record.BlockEntity.BasePoint
        a, b, c, d = flip * cos * sx, sin * sx, -flip * sin * sy, cos * sy
        tx = flip * at.X - (a * base.X + c * base.Y)
        ty = at.Y - (b * base.X + d * base.Y)
        A, B, C, D, TX, TY = matrix
        combined = (A * a + C * b, B * a + D * b, A * c + C * d, B * c + D * d,
                    A * tx + C * ty + TX, B * tx + D * ty + TY)
        attributes = {}
        for attribute in entity.Attributes:
            attributes[str(attribute.Tag)] = clean_text(attribute.Value)
            self.text(attribute, "AttributeEntity", matrix, layer, str(record.Name), 1.0)
        self.add("insert", layer, block, name=str(record.Name),
                 point=self.point(matrix, flip * at.X, at.Y),
                 scale=(round(sx, 6), round(sy, 6)),
                 rotation=round(math.degrees(entity.Rotation), 3),
                 attributes=attributes)
        self.walk(record.Entities, combined, layer, depth + 1, str(record.Name))

    def dimension(self, entity, kind, matrix, layer, block):
        data = {"dimension": kind.replace("Dimension", "").lower(),
                "override": clean_text(entity.Text or ""),
                "value": float(entity.Measurement)}
        if not data["dimension"].startswith("angular"):
            data["value"] = round(data["value"] * math.hypot(matrix[0], matrix[1])
                                  * self.scale, 3)
        points = []
        for name in ("FirstPoint", "SecondPoint", "DefinitionPoint"):
            point = getattr(entity, name, None)
            if point is not None:
                points.append(self.point(matrix, point.X, point.Y))
        middle = entity.TextMiddlePoint
        self.add("dimension", layer, block, points=points,
                 text_point=self.point(matrix, middle.X, middle.Y), **data)


def _plain(name: str) -> str:
    """A file name without what an upload does to it: a hex prefix, "_" for space."""
    name = re.sub(r"^[0-9a-f]{8}-", "", name.lower())
    return name.replace("_", " ")


def _missing(path: str, extensions=(".dwg", ".dxf")) -> str:
    """Say a drawing is not there, and which drawings on this PC it may be."""
    home = os.path.expanduser("~")
    folders = [os.path.dirname(path)]
    folders += [os.path.join(home, name) for name in ("Downloads", "Desktop", "Documents")]
    drawings = []
    for folder in dict.fromkeys(folders):
        try:
            drawings += [entry.path for entry in os.scandir(folder)
                         if entry.is_file() and entry.name.lower().endswith(extensions)]
        except OSError:
            continue

    message = (f"There is no file {path}. A file attached to a chat cannot be read here; "
               "give its full path on the PC that runs Tekla.")
    wanted = _plain(os.path.basename(path))
    same = [found for found in drawings if _plain(os.path.basename(found)) == wanted]
    if same:
        return f"{message} Did you mean: {', '.join(same)}"
    # Other PDFs are as likely to be private papers as drawings, so they are not named
    if drawings and ".pdf" not in extensions:
        newest = sorted(drawings, key=os.path.getmtime, reverse=True)[:5]
        return f"{message} Drawings found there: {', '.join(newest)}"
    return message


def read(path: str, units: Optional[str] = None) -> Dict[str, Any]:
    """
    The model-space contents of a drawing, in millimetres.

    Args:
        path: A .dwg or .dxf file
        units: What one drawing unit is ("mm", "cm", "m", "inch" or "foot"),
               if the file does not say or says it wrongly

    Returns:
        "entities", the file's "version", its "units" and the entity types
        that were "skipped"

    Raises:
        ValueError: If the file cannot be used
    """
    path = os.path.abspath(os.path.expandvars(os.path.expanduser(str(path))))
    extension = os.path.splitext(path)[1].lower()
    if extension not in (".dwg", ".dxf"):
        raise ValueError("Give a .dwg or .dxf file.")
    if not os.path.isfile(path):
        raise ValueError(_missing(path))
    if units and units not in UNIT_SCALES:
        raise ValueError(f"units must be one of: {', '.join(UNIT_SCALES)}")
    key = (path, os.path.getmtime(path), units)
    if key in _cache:
        return _cache[key]

    reader = _load_library()[extension](path)
    try:
        document = reader.Read()
    except Exception as error:
        raise ValueError(f"Could not read {os.path.basename(path)}: {error}")
    finally:
        reader.Dispose()

    named, scale = UNITS.get(int(document.Header.InsUnits), (None, 1.0))
    if units:
        named, scale = units, UNIT_SCALES[units]
    explode = _Explode(scale)
    explode.walk(document.Entities, (1.0, 0.0, 0.0, 1.0, 0.0, 0.0), None, 0, "")

    result = {
        "file": path,
        "version": str(document.Header.Version),
        "units": {"drawing": named or "mm", "millimetres_per_unit": scale,
                  "assumed": named is None},
        "entities": explode.found,
        "skipped": explode.skipped,
    }
    _cache.clear()
    _cache[key] = result
    return result


if __name__ == "__main__":
    drawing = read(sys.argv[1])
    print(drawing["version"], drawing["units"], len(drawing["entities"]), drawing["skipped"])
