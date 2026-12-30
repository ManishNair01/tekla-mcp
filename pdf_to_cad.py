"""
Turn the pages of a PDF drawing into a DXF or DWG file.

Lines, arcs, circles, fills and texts become CAD entities. Pictures do not, so a
scanned drawing gives nothing. PDFium reads the PDF and the bundled ACadSharp
writes the file; Tekla is not needed.
"""

import ctypes
import math
import os
import re
import tempfile
from collections import Counter
from typing import Any, Dict, List, Optional, Sequence

import cad_reader
import exporters

MM = 25.4 / 72          # one PDF point
FORMATS = ("dxf", "dwg")
MAX_PAGES = 20          # more than this has to be asked for page by page
CURVE_TOLERANCE = 0.02  # mm on paper, when a curve becomes short lines
PIXEL_GAP = 0.1         # mm on paper: a gap no one can see
PIXEL_STEP = 0.05       # mm on paper: more than one dot of a 600 dpi printer
CAP_HEIGHT = 0.716      # CAD text height is the capitals', PDF size is the font's
LINE_WEIGHTS = (0, 5, 9, 13, 15, 18, 20, 25, 30, 35, 40, 50, 53, 60, 70, 80, 90, 100,
                106, 120, 140, 158, 200, 211)
HIDDEN_LAYER = "PDF_TEXT_HIDDEN"
SCALE_TEXT = re.compile(r"(?<![\d:.])1\s*:\s*(\d+(?:\.\d+)?)(?![\d:])")

FONT_FILES = (("arialnarrow", "arialn"), ("times", "times"), ("courier", "cour"),
              ("calibri", "calibri"), ("verdana", "verdana"), ("tahoma", "tahoma"))
# Widths of Arial's letters from space to ~, in thousandths of its size
ARIAL = (278, 278, 355, 556, 556, 889, 667, 191, 333, 333, 389, 584, 278, 333, 278, 278,
         556, 556, 556, 556, 556, 556, 556, 556, 556, 556, 278, 278, 584, 584, 584, 556,
         1015, 667, 667, 722, 722, 667, 611, 778, 722, 278, 500, 667, 556, 833, 722, 778,
         667, 778, 722, 667, 611, 722, 667, 944, 667, 667, 611, 278, 278, 278, 469, 556,
         333, 556, 556, 500, 556, 556, 278, 556, 556, 222, 222, 500, 222, 833, 556, 556,
         556, 556, 333, 500, 278, 556, 500, 722, 500, 500, 500, 334, 260, 334, 584)
BOLD = {"arial": "arialbd", "arialn": "arialnb", "times": "timesbd", "cour": "courbd",
        "calibri": "calibrib", "verdana": "verdanab", "tahoma": "tahomabd"}


# Geometry

def _join(first, then):
    """The matrix that applies `first`, then `then`."""
    a, b, c, d, e, f = first
    A, B, C, D, E, F = then
    return (a * A + b * C, a * B + b * D, c * A + d * C, c * B + d * D,
            e * A + f * C + E, e * B + f * D + F)


def _apply(matrix, x, y):
    a, b, c, d, e, f = matrix
    return (a * x + c * y + e, b * x + d * y + f)


def _curve_points(p0, p1, p2, p3, tolerance) -> List[tuple]:
    """Points along a Bezier curve, without its start."""
    bend = max(math.dist((p0[0] + p2[0], p0[1] + p2[1]), (2 * p1[0], 2 * p1[1])),
               math.dist((p1[0] + p3[0], p1[1] + p3[1]), (2 * p2[0], 2 * p2[1])))
    count = min(max(1, math.ceil(math.sqrt(0.75 * bend / tolerance))), 200)
    points = []
    for step in range(1, count + 1):
        t = step / count
        u = 1 - t
        w = (u ** 3, 3 * u * u * t, 3 * u * t * t, t ** 3)
        points.append(tuple(w[0] * p0[i] + w[1] * p1[i] + w[2] * p2[i] + w[3] * p3[i]
                            for i in (0, 1)))
    return points


def _fit_arc(p0, p1, p2, p3, tolerance) -> Optional[tuple]:
    """(centre, radius, sweep) if a Bezier curve is a circular arc, sweep in radians."""
    t0 = (p1[0] - p0[0], p1[1] - p0[1])
    t1 = (p3[0] - p2[0], p3[1] - p2[1])
    cross = t0[0] * t1[1] - t0[1] * t1[0]
    if abs(cross) < 1e-9 * (math.hypot(*t0) * math.hypot(*t1) + 1e-12):
        return None
    # The centre is where the normals at both ends meet
    m0 = p0[0] * t0[0] + p0[1] * t0[1]
    m1 = p3[0] * t1[0] + p3[1] * t1[1]
    centre = ((m0 * t1[1] - m1 * t0[1]) / cross, (t0[0] * m1 - t1[0] * m0) / cross)
    radius = math.dist(centre, p0)
    allowed = max(tolerance, radius * 0.002)
    for t in (0.25, 0.5, 0.75, 1.0):
        u = 1 - t
        point = [u ** 3 * p0[i] + 3 * u * u * t * p1[i] + 3 * u * t * t * p2[i] + t ** 3 * p3[i]
                 for i in (0, 1)]
        if abs(math.dist(centre, point) - radius) > allowed:
            return None
    start = math.atan2(p0[1] - centre[1], p0[0] - centre[0])
    end = math.atan2(p3[1] - centre[1], p3[0] - centre[0])
    turn = 1 if (p0[0] - centre[0]) * t0[1] - (p0[1] - centre[1]) * t0[0] > 0 else -1
    sweep = (end - start) * turn % (2 * math.pi)
    return centre, radius, sweep * turn


def _polygon_circle(points) -> Optional[tuple]:
    """(centre, radius) if a closed outline is a circle drawn as many short sides."""
    if len(points) < 12:
        return None
    centre = (sum(p[0] for p in points) / len(points), sum(p[1] for p in points) / len(points))
    radii = [math.dist(centre, p) for p in points]
    sides = [math.dist(p, q) for p, q in zip(points, points[1:] + points[:1])]
    radius = sum(radii) / len(radii)
    if radius == 0 or max(radii) - min(radii) > 0.02 * radius:
        return None
    if max(sides) - min(sides) > 0.1 * max(sides):
        return None
    # One turn only: a star or a spiral has longer sides
    if abs(sum(sides) - 2 * math.pi * radius) > 0.05 * radius * math.pi:
        return None
    return centre, radius


def _join_runs(runs, gap) -> List[List[tuple]]:
    """Join runs of points where one starts, or ends, within a gap of the last one's end."""
    joined: List[List[tuple]] = []
    for points in runs:
        if joined:
            end = joined[-1][-1]
            if math.dist(end, points[0]) <= gap:
                joined[-1] += points[1:] if end == points[0] else points
                continue
            if math.dist(end, points[-1]) <= gap:
                joined[-1] += points[::-1]
                continue
        joined.append(list(points))
    return joined


def _straighten(points, tolerance) -> List[tuple]:
    """Leave out the points that are within the tolerance of a straight line."""
    keep = {0, len(points) - 1}
    waiting = [(0, len(points) - 1)]
    while waiting:
        first, last = waiting.pop()
        if last - first < 2:
            continue
        x, y = points[first]
        dx, dy = points[last][0] - x, points[last][1] - y
        length = math.hypot(dx, dy)
        worst, where = tolerance, None
        for index in range(first + 1, last):
            px, py = points[index][0] - x, points[index][1] - y
            along = (px * dx + py * dy) / length if length else 0.0
            if 0 <= along <= length and length:
                away = abs(px * dy - py * dx) / length
            else:
                away = min(math.hypot(px, py), math.hypot(px - dx, py - dy))
            if away > worst:
                worst, where = away, index
        if where is not None:
            keep.add(where)
            waiting += [(first, where), (where, last)]
    return [points[index] for index in sorted(keep)]


def _pattern(lengths, gaps, grid) -> tuple:
    """The dash pattern that lengths and gaps repeat, or () if they do not."""
    def middle(values):
        return sorted(values)[len(values) // 2]

    def steady(values, size):
        near = sum(abs(value - size) <= max(0.3 * size, grid) for value in values)
        return near >= 0.8 * len(values)

    gap = middle(gaps)
    inner = lengths[1:-1]       # the ends of a line are cut short
    half = (min(inner) + max(inner)) / 2
    long = [length for length in inner if length >= half]
    short = [length for length in inner if length < half]
    # Two sizes, or one with the odd dash cut short
    two = len(short) >= 0.25 * len(inner) and middle(short) < 0.75 * middle(long)
    if not steady(gaps, gap) or not (steady(long, middle(long)) and steady(short, middle(short))
                                     if two else steady(inner, middle(inner))):
        return ()
    sizes = (middle(long), gap, middle(short), gap) if two else (middle(inner), gap)
    return tuple(round(max(round(size / grid), 1) * grid, 3) for size in sizes)


def _join_dashes(lines, aside, longest, grid) -> List[tuple]:
    """
    Put the dashes of a dashed line back together.

    Args:
        lines: (start, end) of straight lines, in the order they were drawn
        aside: How far from the line a dash may lie
        longest: The longest gap in a pattern
        grid: What dash lengths are rounded to

    Returns:
        (start, end, dashes) of each line; dashes is () for a full line
    """
    groups: List[List[tuple]] = []
    for start, end in lines:
        if groups:
            group = groups[-1]
            x, y = group[0][0]
            far = group[-1][1]
            dx, dy = end[0] - x, end[1] - y
            length = math.hypot(dx, dy)
            if length and 0 < math.dist(far, start) <= longest and all(
                    abs((px - x) * dy - (py - y) * dx) <= aside * length
                    for px, py in (far, start)):
                before = ((far[0] - x) * dx + (far[1] - y) * dy) / length
                here = ((start[0] - x) * dx + (start[1] - y) * dy) / length
                if 0 <= before < here < length:
                    group.append((start, end))
                    continue
        groups.append([(start, end)])

    found = []
    for group in groups:
        dashes = _pattern([math.dist(*line) for line in group],
                          [math.dist(a[1], b[0]) for a, b in zip(group, group[1:])],
                          grid) if len(group) > 4 else ()
        if dashes:
            found.append((group[0][0], group[-1][1], dashes))
        else:
            found += [(start, end, ()) for start, end in group]
    return found


def _fit_circle(points, tolerance) -> Optional[tuple]:
    """(centre, radius, sweep) if points lie in order along a circle, sweep in radians."""
    count = len(points)
    mx, my = sum(p[0] for p in points) / count, sum(p[1] for p in points) / count
    suu = svv = suv = su = sv = 0.0
    for x, y in points:
        u, v = x - mx, y - my
        square = u * u + v * v
        suu, svv, suv = suu + u * u, svv + v * v, suv + u * v
        su, sv = su + u * square / 2, sv + v * square / 2
    cross = suu * svv - suv * suv
    if cross <= 1e-12 * (suu + svv) ** 2:
        return None
    u, v = (su * svv - sv * suv) / cross, (sv * suu - su * suv) / cross
    centre, radius = (mx + u, my + v), math.sqrt(u * u + v * v + (suu + svv) / count)
    if any(abs(math.dist(centre, point) - radius) > tolerance for point in points):
        return None
    angles = [math.atan2(y - centre[1], x - centre[0]) for x, y in points]
    steps = [math.remainder(b - a, 2 * math.pi) for a, b in zip(angles, angles[1:])]
    sweep = sum(steps)
    # Going back on itself, or a jump across: not one arc
    if sum(map(abs, steps)) > abs(sweep) + 4 * tolerance / radius or max(map(abs, steps)) > 1:
        return None
    return centre, radius, sweep


def _turned(entity, quarters, size) -> Dict[str, Any]:
    """An entity after turning its page anticlockwise, a quarter at a time."""
    width, height = size

    def at(point):
        x, y = point
        return {1: (height - y, x), 2: (width - x, height - y), 3: (y, width - x)}[quarters]

    turned = dict(entity)
    for key in ("start", "end", "center", "point"):
        if key in entity:
            turned[key] = at(entity[key])
    if "points" in entity:
        turned["points"] = [at(point) for point in entity["points"]]
    if "loops" in entity:
        turned["loops"] = [[at(point) for point in loop] for loop in entity["loops"]]
    for key in ("start_angle", "end_angle"):
        if key in entity:
            turned[key] = _turn(entity[key] + quarters * math.pi / 2)
    if "angle" in entity:
        turned["angle"] = entity["angle"] + quarters * math.pi / 2
    return turned


def _upright(entities) -> int:
    """How many quarter turns anticlockwise make most of the lettering upright."""
    texts = [entity for entity in entities if entity["type"] == "text"]
    if len(texts) < 8:
        return 0
    letters: Counter = Counter()
    for text in texts:
        letters[round(text["angle"] / (math.pi / 2)) % 4] += len(text["text"])
    way, most = letters.most_common(1)[0]
    return -way % 4 if most > 0.6 * sum(letters.values()) else 0


def _turn(angle) -> float:
    """An angle from 0 up to, but not, a full turn."""
    angle %= 2 * math.pi
    return 0.0 if 2 * math.pi - angle < 1e-9 else angle


def _inside(box, points) -> bool:
    return all(box[0] - 1e-6 <= x <= box[2] + 1e-6 and box[1] - 1e-6 <= y <= box[3] + 1e-6
               for x, y in points)


def _outside(box, points) -> bool:
    """Whether the points are all to one side of the box."""
    return (all(x < box[0] for x, _ in points) or all(x > box[2] for x, _ in points)
            or all(y < box[1] for _, y in points) or all(y > box[3] for _, y in points))


def _clip_line(box, start, end) -> Optional[tuple]:
    """The part of a line inside the box."""
    dx, dy = end[0] - start[0], end[1] - start[1]
    low, high = 0.0, 1.0
    for p, q in ((-dx, start[0] - box[0]), (dx, box[2] - start[0]),
                 (-dy, start[1] - box[1]), (dy, box[3] - start[1])):
        if p == 0:
            if q < 0:
                return None
        elif p < 0:
            low = max(low, q / p)
        else:
            high = min(high, q / p)
    if low >= high:
        return None
    return ((start[0] + low * dx, start[1] + low * dy),
            (start[0] + high * dx, start[1] + high * dy))


def _clip_run(box, points) -> List[List[tuple]]:
    """The pieces of a run of lines inside the box."""
    runs: List[List[tuple]] = []
    for start, end in zip(points, points[1:]):
        piece = _clip_line(box, start, end)
        if piece is None:
            continue
        if runs and math.dist(runs[-1][-1], piece[0]) < 1e-6:
            runs[-1].append(piece[1])
        else:
            runs.append(list(piece))
    return runs


def _clip_area(box, points) -> List[tuple]:
    """The part of an outline inside the box."""
    for axis, limit, keep in ((0, box[0], 1), (0, box[2], -1), (1, box[1], 1), (1, box[3], -1)):
        clipped = []
        for start, end in zip(points[-1:] + points[:-1], points):
            before, after = (start[axis] - limit) * keep, (end[axis] - limit) * keep
            if (before < 0) != (after < 0):
                t = before / (before - after)
                clipped.append((start[0] + t * (end[0] - start[0]),
                                start[1] + t * (end[1] - start[1])))
            if after >= 0:
                clipped.append(end)
        points = clipped
        if not points:
            break
    return points


# Reading a page

class _Page:
    """Collect one page's entities, in millimetres from its bottom left corner."""

    def __init__(self, page, scale: float):
        import pypdfium2.raw as raw
        self.raw = raw
        self.page = page
        self.scale = scale
        self.tolerance = CURVE_TOLERANCE * scale
        self.words = page.get_textpage()
        self.found: List[Dict[str, Any]] = []
        self.skipped: Counter = Counter()
        self.pictures = 0

        left, bottom, right, top = page.get_cropbox()
        k = MM * scale
        matrix, size = {
            0: ((k, 0, 0, k, -left * k, -bottom * k), (right - left, top - bottom)),
            90: ((0, -k, k, 0, -bottom * k, right * k), (top - bottom, right - left)),
            180: ((-k, 0, 0, -k, right * k, top * k), (right - left, top - bottom)),
            270: ((0, k, -k, 0, top * k, -left * k), (top - bottom, right - left)),
        }[page.get_rotation() % 360]
        self.size = (size[0] * k, size[1] * k)
        count = raw.FPDFPage_CountObjects(page)
        self.walk((raw.FPDFPage_GetObject(page, i) for i in range(count)),
                  matrix, (0.0, 0.0, *self.size), 0)
        self.words.close()
        self.draw_strokes()
        for entity in self.found:
            if entity["type"] == "text":
                entity["text"] = entity["text"].rstrip()

    def walk(self, objects, matrix, box, depth):
        raw = self.raw
        for item in objects:
            kind = raw.FPDFPageObj_GetType(item)
            inner = self.clip(item, matrix, box)
            if inner[0] >= inner[2] or inner[1] >= inner[3]:
                continue
            if kind == raw.FPDF_PAGEOBJ_PATH:
                self.path(item, matrix, inner)
            elif kind == raw.FPDF_PAGEOBJ_TEXT:
                self.text(item, matrix, inner)
            elif kind == raw.FPDF_PAGEOBJ_FORM:
                if depth < 12:
                    count = raw.FPDFFormObj_CountObjects(item)
                    self.walk((raw.FPDFFormObj_GetObject(item, i) for i in range(count)),
                              _join(self.matrix(item), matrix), inner, depth + 1)
            elif kind == raw.FPDF_PAGEOBJ_IMAGE:
                self.pictures += 1
            else:
                self.skipped["shaded area(s)"] += 1

    def matrix(self, item):
        found = self.raw.FS_MATRIX()
        self.raw.FPDFPageObj_GetMatrix(item, found)
        return (found.a, found.b, found.c, found.d, found.e, found.f)

    def clip(self, item, matrix, box):
        """The box an object shows through. A clip of another shape counts as its box."""
        raw = self.raw
        clip = raw.FPDFPageObj_GetClipPath(item)
        count = raw.FPDFClipPath_CountPaths(clip) if clip else 0
        x, y = ctypes.c_float(), ctypes.c_float()
        for index in range(max(count, 0)):
            points = []
            for number in range(raw.FPDFClipPath_CountPathSegments(clip, index)):
                segment = raw.FPDFClipPath_GetPathSegment(clip, index, number)
                raw.FPDFPathSegment_GetPoint(segment, x, y)
                points.append(_apply(matrix, x.value, y.value))
            if points:
                xs, ys = zip(*points)
                box = (max(box[0], min(xs)), max(box[1], min(ys)),
                       min(box[2], max(xs)), min(box[3], max(ys)))
        return box

    def layer(self, item) -> Optional[str]:
        """The PDF's own layer name, if the object is on one."""
        raw = self.raw
        for index in range(raw.FPDFPageObj_CountMarks(item)):
            mark = raw.FPDFPageObj_GetMark(item, index)
            if self.mark_text(raw.FPDFPageObjMark_GetName, mark) == "OC":
                name = self.mark_text(
                    lambda *rest: raw.FPDFPageObjMark_GetParamStringValue(
                        rest[0], b"Name", *rest[1:]), mark)
                if name:
                    return name
        return None

    def mark_text(self, read, mark) -> str:
        size = ctypes.c_ulong()
        if not read(mark, None, 0, size) or size.value < 2:
            return ""
        buffer = (ctypes.c_ushort * (size.value // 2))()
        if not read(mark, buffer, size.value, size):
            return ""
        return bytes(buffer).decode("utf-16-le", "replace").rstrip("\0")

    def colour(self, read, item) -> Optional[tuple]:
        """An object's (red, green, blue), or None if it is see-through."""
        parts = [ctypes.c_uint() for _ in range(4)]
        if not read(item, *parts):
            return (0, 0, 0)
        return tuple(p.value for p in parts[:3]) if parts[3].value else None

    def dashes(self, item, size) -> tuple:
        """Dash and gap lengths in turn, or () for a full line."""
        count = self.raw.FPDFPageObj_GetDashCount(item)
        if count <= 0:
            return ()
        lengths = (ctypes.c_float * count)()
        if not self.raw.FPDFPageObj_GetDashArray(item, lengths, count):
            return ()
        found = [round(length * size, 3) for length in lengths]
        if count % 2:
            found *= 2
        return tuple(found) if sum(found[1::2]) > 0 else ()

    def path(self, item, outer, box):
        raw = self.raw
        fill, stroke = ctypes.c_int(), ctypes.c_int()
        raw.FPDFPath_GetDrawMode(item, fill, stroke)
        fill_colour = self.colour(raw.FPDFPageObj_GetFillColor, item) if fill.value else None
        line_colour = self.colour(raw.FPDFPageObj_GetStrokeColor, item) if stroke.value else None
        # White only hides what is under it
        for colour in (fill_colour, line_colour):
            if colour and min(colour) >= 250:
                self.skipped["white shape(s)"] += 1
        fill_colour = fill_colour if fill_colour and min(fill_colour) < 250 else None
        line_colour = line_colour if line_colour and min(line_colour) < 250 else None
        if not fill_colour and not line_colour:
            return

        matrix = _join(self.matrix(item), outer)
        subpaths = self.subpaths(item, matrix)
        layer = self.layer(item)
        if fill_colour:
            self.fill(subpaths, fill_colour, layer, box, bool(line_colour))
        if line_colour:
            size = math.sqrt(abs(matrix[0] * matrix[3] - matrix[1] * matrix[2]))
            width = ctypes.c_float()
            raw.FPDFPageObj_GetStrokeWidth(item, width)
            style = {"colour": line_colour, "pdf_layer": layer,
                     "width": round(width.value * size / self.scale, 2),
                     "dashes": self.dashes(item, size)}
            # Drawn once the whole page is read, as draw_strokes has to judge it
            self.found.append({"type": "strokes", "paths": subpaths, "style": style, "box": box})

    def draw_strokes(self):
        """Turn the lines read so far into entities, in their place among the others."""
        read, self.found = self.found, []
        # Some PDF printers cut every line into the dots of a 600 dpi page, which
        # leaves gaps too small to see between most of the pieces
        breaks = [math.dist(before["pieces"][-1][-1], after["pieces"][0][1])
                  for item in read if item["type"] == "strokes"
                  for before, after in zip(item["paths"], item["paths"][1:])]
        unseen = sum(1e-3 < size / self.scale <= PIXEL_GAP for size in breaks)
        self.pixels = unseen > 500 and unseen > 0.3 * len(breaks)
        for item in read:
            if item["type"] != "strokes":
                self.found.append(item)
            elif self.pixels:
                self.mend(item["paths"], item["style"], item["box"])
            else:
                for path in item["paths"]:
                    self.outline(path, item["style"], item["box"])

    def mend(self, paths, style, box):
        """Draw a path that was cut into dots as the lines and arcs it came from."""
        step = PIXEL_STEP * self.scale
        lines = []
        for points in _join_runs([self.points(path) for path in paths], PIXEL_GAP * self.scale):
            if _outside(box, points):
                continue
            straight = _straighten(points, step)
            if len(straight) > 3 and len(points) > 8 and _inside(box, points):
                fitted = _fit_circle(points, 1.2 * step)
                if fitted and fitted[1] > self.scale and abs(fitted[2]) > math.pi / 4:
                    self.arc(fitted[0], fitted[1], points[0], fitted[2], style)
                    continue
            closed = len(straight) > 3 and math.dist(straight[0], straight[-1]) <= 2 * step
            if len(straight) == 2:
                lines.append(straight)
                continue
            for run in [straight] if _inside(box, straight) else _clip_run(box, straight):
                whole = closed and run is straight
                self.run([(point, 0.0) for point in (run[:-1] if whole else run)], whole, style)
        for start, end, dashes in _join_dashes(lines, step, 4 * self.scale, self.scale / 20):
            piece = _clip_line(box, start, end)
            if piece:
                self.add("line", {**style, "dashes": dashes or style["dashes"]},
                         start=piece[0], end=piece[1])

    def subpaths(self, item, matrix) -> List[Dict[str, Any]]:
        """Each run of a path: its start, its pieces and whether it closes."""
        raw = self.raw
        found: List[Dict[str, Any]] = []
        x, y = ctypes.c_float(), ctypes.c_float()
        waiting = []
        for index in range(raw.FPDFPath_CountSegments(item)):
            segment = raw.FPDFPath_GetPathSegment(item, index)
            raw.FPDFPathSegment_GetPoint(segment, x, y)
            point = _apply(matrix, x.value, y.value)
            kind = raw.FPDFPathSegment_GetType(segment)
            if kind == raw.FPDF_SEGMENT_MOVETO or not found:
                found.append({"start": point, "pieces": [], "closed": False})
                here = point
            elif kind == raw.FPDF_SEGMENT_LINETO:
                if math.dist(here, point) > 1e-6:
                    found[-1]["pieces"].append(("line", here, point))
                here = point
            else:
                waiting.append(point)
                if len(waiting) == 3:
                    found[-1]["pieces"].append(("curve", here, *waiting))
                    here = point
                    waiting = []
            if raw.FPDFPathSegment_GetClose(segment):
                start = found[-1]["start"]
                if math.dist(here, start) > 1e-6:
                    found[-1]["pieces"].append(("line", here, start))
                found[-1]["closed"] = True
                here = start
        return [path for path in found if path["pieces"]]

    def points(self, path) -> List[tuple]:
        """A run as short straight lines."""
        points = [path["pieces"][0][1]]
        for kind, *ends in path["pieces"]:
            points += [ends[1]] if kind == "line" else _curve_points(*ends, self.tolerance)
        return points

    def add(self, kind, style, **data):
        self.found.append({"type": kind, **style, **data})

    def outline(self, path, style, box):
        points = self.points(path)
        if _outside(box, points):
            return
        if not _inside(box, points):
            for run in _clip_run(box, points):
                self.run([(point, 0.0) for point in run], False, style)
            return

        arcs = [_fit_arc(*piece[1:], self.tolerance) if piece[0] == "curve" else None
                for piece in path["pieces"]]
        if all(arcs):
            centre, radius, _ = arcs[0]
            near = max(self.tolerance, radius * 0.005)
            sweep = sum(arc[2] for arc in arcs)
            if all(math.dist(arc[0], centre) <= near and abs(arc[1] - radius) <= near
                   and arc[2] * sweep > 0 for arc in arcs):
                self.arc(centre, radius, points[0], sweep, style)
                return

        closed = path["closed"] or math.dist(points[0], points[-1]) < 1e-6
        if closed and all(piece[0] == "line" for piece in path["pieces"]):
            circle = _polygon_circle(points[:-1])
            if circle:
                self.add("circle", style, center=circle[0], radius=circle[1])
                return

        # Each vertex carries the bulge of the piece that leaves it
        vertices = []
        for piece, arc in zip(path["pieces"], arcs):
            if piece[0] == "line":
                vertices.append((piece[1], 0.0))
            elif arc:
                vertices.append((piece[1], math.tan(arc[2] / 4)))
            else:
                run = [piece[1]] + _curve_points(*piece[1:], self.tolerance)
                vertices += [(point, 0.0) for point in run[:-1]]
        if not closed:
            vertices.append((points[-1], 0.0))
        self.run(vertices, closed, style)

    def arc(self, centre, radius, start, sweep, style):
        if abs(sweep) > 2 * math.pi - (0.2 if self.pixels else 0.01):
            self.add("circle", style, center=centre, radius=radius)
            return
        first = math.atan2(start[1] - centre[1], start[0] - centre[0])
        last = first + sweep
        if sweep < 0:       # CAD arcs always run anticlockwise
            first, last = last, first
        self.add("arc", style, center=centre, radius=radius,
                 start_angle=_turn(first), end_angle=_turn(last))

    def run(self, vertices, closed, style):
        if len(vertices) == 2 and not any(bulge for _, bulge in vertices):
            self.add("line", style, start=vertices[0][0], end=vertices[1][0])
        elif len(vertices) > 1:
            self.add("polyline", style, points=[point for point, _ in vertices],
                     bulges=[bulge for _, bulge in vertices], closed=closed)

    def fill(self, subpaths, colour, layer, box, outlined):
        style = {"colour": colour, "pdf_layer": layer, "width": 0.0, "dashes": ()}
        loops = []
        for path in subpaths:
            points = self.points(path)
            if math.dist(points[0], points[-1]) < 1e-6:
                points.pop()
            if len(points) == 4 and len(subpaths) == 1 and not outlined:
                line = self.thin(points)
                if line:
                    start, end, width = line
                    piece = _clip_line(box, start, end)
                    if piece:
                        self.add("line", {**style, "width": round(width / self.scale, 2)},
                                 start=piece[0], end=piece[1])
                    return
            if not _inside(box, points):
                points = _clip_area(box, points)
            if len(points) > 2:
                loops.append(points)
        if loops:
            self.add("fill", style, loops=loops)

    def thin(self, points) -> Optional[tuple]:
        """(start, end, width) if a filled box is really a drawn line."""
        middle = [((p[0] + q[0]) / 2, (p[1] + q[1]) / 2)
                  for p, q in zip(points, points[1:] + points[:1])]
        first, second = math.dist(middle[0], middle[2]), math.dist(middle[1], middle[3])
        width, length = min(first, second), max(first, second)
        if width > 0.7 * self.scale or length < 5 * width or length == 0:
            return None
        ends = (middle[0], middle[2]) if first > second else (middle[1], middle[3])
        return (*ends, width)

    def text(self, item, outer, box):
        raw = self.raw
        size = raw.FPDFTextObj_GetText(item, self.words, None, 0)
        buffer = (ctypes.c_ushort * max(size // 2, 1))()
        raw.FPDFTextObj_GetText(item, self.words, buffer, size)
        words = bytes(buffer).decode("utf-16-le", "replace").rstrip("\0")
        words = re.sub(r"\s", " ", words)
        if not words.strip():
            return
        # Behind lettering drawn as lines, and scans, the words are there but not shown
        hidden = raw.FPDFTextObj_GetTextRenderMode(item) == raw.FPDF_TEXTRENDERMODE_INVISIBLE
        if any(ord(letter) < 32 or letter in "\ufffd\ufffe\uffff" for letter in words):
            self.skipped["text(s) the PDF gives no letters for"] += 1
            return

        font_size = ctypes.c_float()
        raw.FPDFTextObj_GetFontSize(item, font_size)
        a, b, c, d, e, f = _join(self.matrix(item), outer)
        # Tekla's prints have a negative size, which turns the matrix round again
        a, b, c, d = (value * font_size.value for value in (a, b, c, d))
        across, up = math.hypot(a, b), math.hypot(c, d)
        if not across or not up or not _inside(box, [(e, f)]):
            return
        quad = raw.FS_QUADPOINTSF()
        width = 0.0
        if raw.FPDFPageObj_GetRotatedBounds(item, quad):
            corners = [_apply(outer, x, y) for x, y in (
                (quad.x1, quad.y1), (quad.x2, quad.y2), (quad.x3, quad.y3), (quad.x4, quad.y4))]
            width = max((x - e) * a / across + (y - f) * b / across for x, y in corners)
        style = {"colour": self.colour(raw.FPDFPageObj_GetFillColor, item) or (0, 0, 0),
                 "pdf_layer": HIDDEN_LAYER if hidden else self.layer(item),
                 "width": 0.0, "dashes": ()}
        self.words_at((e, f), math.atan2(b, a), up, across / up, width, words,
                      self.font(item), style)

    def font(self, item) -> str:
        """The font's name, without the prefix of a font stored in part."""
        font = self.raw.FPDFTextObj_GetFont(item)
        size = self.raw.FPDFFont_GetBaseFontName(font, None, 0) if font else 0
        if not size:
            return ""
        buffer = ctypes.create_string_buffer(size)
        self.raw.FPDFFont_GetBaseFontName(font, buffer, size)
        return re.sub(r"^[A-Z]{6}\+", "", buffer.value.decode("utf-8", "replace"))

    def words_at(self, point, angle, size, stretch, width, words, font, style):
        """Add a text, or join it to the last one if it carries straight on."""
        last = self.found[-1] if self.found else None
        if (last and last["type"] == "text" and last["font"] == font
                and last["colour"] == style["colour"] and last["pdf_layer"] == style["pdf_layer"]
                and abs(last["size"] - size) < 0.02 * size
                and abs(math.remainder(last["angle"] - angle, 2 * math.pi)) < 0.01):
            dx, dy = point[0] - last["point"][0], point[1] - last["point"][1]
            along = dx * math.cos(angle) + dy * math.sin(angle)
            aside = -dx * math.sin(angle) + dy * math.cos(angle)
            gap = along - last["length"]
            if abs(aside) < 0.05 * size and -0.15 * size < gap < 0.45 * size:
                space = gap > 0.15 * size and not (last["text"][-1] == " " or words[0] == " ")
                last["text"] += (" " if space else "") + words
                last["length"] = along + width
                return
        self.add("text", style, point=point, angle=angle, size=size, stretch=stretch,
                 length=width, text=words, font=font)


def read(path: str, pages: Optional[Sequence[int]] = None, scale: float = 1.0,
         rotate: Optional[int] = None) -> Dict[str, Any]:
    """
    The drawn contents of a PDF's pages, in millimetres.

    Args:
        path: A .pdf file
        pages: Page numbers from 1; all of them if left out
        scale: What to multiply paper sizes by: 50 for a drawing at 1:50
        rotate: Degrees to turn the pages anticlockwise: 0, 90, 180 or 270.
                If left out, a page is turned so that most lettering is upright

    Returns:
        The "file", its "page_count" and a list of "pages", each with a
        "number", "size", "entities", "pictures" count, what was "skipped",
        the degrees it was "turned" and whether it was "mended" from dots

    Raises:
        ValueError: If the file or the pages cannot be used
    """
    import pypdfium2

    path = os.path.abspath(os.path.expandvars(os.path.expanduser(str(path))))
    if os.path.splitext(path)[1].lower() != ".pdf":
        raise ValueError("Give a .pdf file.")
    if not os.path.isfile(path):
        raise ValueError(cad_reader._missing(path, (".pdf",)))
    if not (math.isfinite(scale) and scale > 0):
        raise ValueError("scale must be more than 0: 50 for a drawing at 1:50.")
    if rotate not in (None, 0, 90, 180, 270):
        raise ValueError("rotate must be 0, 90, 180 or 270.")
    try:
        document = pypdfium2.PdfDocument(path)
    except pypdfium2.PdfiumError as error:
        locked = "password" in str(error).lower()
        raise ValueError(f"{os.path.basename(path)} is protected by a password." if locked
                         else f"Could not read {os.path.basename(path)}: {error}")
    try:
        count = len(document)
        wanted = list(dict.fromkeys(pages or range(1, count + 1)))
        wrong = [number for number in wanted if not 1 <= number <= count]
        if wrong:
            raise ValueError(f"There is no page {wrong[0]}: the PDF has {count} page(s).")
        if len(wanted) > MAX_PAGES:
            raise ValueError(f"That is {len(wanted)} pages. Give up to {MAX_PAGES} at a time "
                             "in pages, such as [1, 2, 3].")
        found = []
        for number in wanted:
            page = document[number - 1]
            read_page = _Page(page, scale)
            entities, size = read_page.found, read_page.size
            quarters = _upright(entities) if rotate is None else rotate // 90
            if quarters:
                entities = [_turned(entity, quarters, size) for entity in entities]
                size = size[::-1] if quarters % 2 else size
            found.append({"number": number, "size": size, "entities": entities,
                          "pictures": read_page.pictures, "skipped": dict(read_page.skipped),
                          "turned": 90 * quarters, "mended": read_page.pixels})
            page.close()
    finally:
        document.close()
    return {"file": path, "page_count": count, "pages": found}


# Writing the drawing

def _layer_name(entity) -> str:
    """The PDF's own layer, or one per kind, colour and line width."""
    if entity["pdf_layer"]:
        name = re.sub(r'[<>/\\":;?*|=`,\x00-\x1f]', "_", entity["pdf_layer"]).strip()
        return f"PDF_{name}" if name in ("", "0") else name     # every CAD file has a 0
    colour = "%02X%02X%02X" % entity["colour"]
    if entity["type"] == "text":
        return f"PDF_TEXT_{colour}"
    if entity["type"] == "fill":
        return f"PDF_FILL_{colour}"
    return f"PDF_LINE_{colour}_{entity['width']:.2f}"


def _width_factor(entity) -> float:
    """How much to stretch a text so that it is as wide as in the PDF."""
    words = entity["text"].rstrip()
    plain = re.sub(r"[^a-z]", "", entity["font"].lower())
    known = any(key in plain for key in ("arial", "helvetica", "liberationsans",
                                         *(key for key, _ in FONT_FILES)))
    factor = entity["stretch"]
    if not known and entity["length"] > 0:
        # Drawn in Arial instead of a font the CAD program may not have
        usual = sum(ARIAL[ord(letter) - 32] if 32 <= ord(letter) < 127 else 556
                    for letter in words) / 1000 * entity["size"]
        factor = entity["length"] / usual
    return min(max(factor, 0.1), 10.0)


def _font_file(name: str) -> str:
    plain = re.sub(r"[^a-z]", "", name.lower())
    file = next((file for key, file in FONT_FILES if key in plain), "arial")
    if "bold" in plain:
        file = BOLD[file]
    return file + ".ttf"


class _Writer:
    """Build an ACadSharp document from entities."""

    def __init__(self, scale: float):
        cad_reader._load_library()
        import System
        from ACadSharp import ACadVersion, CadDocument
        from ACadSharp.Tables import Layer
        from ACadSharp.Types.Units import UnitsType

        self.scale = scale
        self.enum = System.Enum
        # AutoCAD 2013 and newer; it holds every letter
        self.document = CadDocument(System.Enum.Parse(ACadVersion, "AC1027"))
        self.document.Header.InsUnits = UnitsType.Millimeters
        self.layers: Dict[str, tuple] = {}
        self.patterns: Dict[tuple, Any] = {}
        self.fonts: Dict[str, Any] = {}
        # The writer leaves the layer out of anything on layer 0, which DXF requires
        sheet = Layer("PDF_VIEWPORT")
        self.document.Layers.Add(sheet)
        self.layers["pdf_viewport"] = (sheet, None)
        for item in self.document.PaperSpace.Entities:
            item.Layer = sheet

    def colour(self, rgb):
        from ACadSharp import Color
        import System
        # Colour 7 is black on a white background and white on a black one
        return Color(System.Int16(7)) if max(rgb) == 0 else Color(*map(System.Byte, rgb))

    def weight(self, width):
        from ACadSharp import LineWeightType
        nearest = min(LINE_WEIGHTS, key=lambda known: abs(known - width * 100))
        return self.enum.Parse(LineWeightType, f"W{nearest}")

    def pattern(self, dashes):
        """The line type with these dashes, which are drawing millimetres."""
        from ACadSharp.Tables import LineType
        if dashes not in self.patterns:
            made = LineType(f"PDF_DASH_{len(self.patterns) + 1}")
            made.Description = "From the PDF"
            for number, length in enumerate(dashes):
                segment = LineType.Segment()
                segment.Length = -length if number % 2 else length
                made.AddSegment(segment)
            self.document.LineTypes.Add(made)
            self.patterns[dashes] = made
        return self.patterns[dashes]

    def font(self, name):
        from ACadSharp.Tables import TextStyle
        file = _font_file(name)
        if file not in self.fonts:
            made = TextStyle("PDF_" + file[:-4].upper())
            made.Filename = file
            self.document.TextStyles.Add(made)
            self.fonts[file] = made
        return self.fonts[file]

    def place(self, item, entity):
        """Give a CAD entity its layer and look, and add it."""
        from ACadSharp.Tables import Layer
        name = _layer_name(entity)
        look = (entity["colour"], entity["width"])
        if name.lower() not in self.layers:
            layer = Layer(name)
            layer.Color = self.colour(entity["colour"])
            layer.LineWeight = self.weight(entity["width"])
            layer.IsOn = name != HIDDEN_LAYER
            self.document.Layers.Add(layer)
            self.layers[name.lower()] = (layer, look)
        layer, usual = self.layers[name.lower()]
        item.Layer = layer
        if look != usual:
            item.Color = self.colour(entity["colour"])
            item.LineWeight = self.weight(entity["width"])
        if entity["dashes"]:
            item.LineType = self.pattern(entity["dashes"])
        self.document.Entities.Add(item)

    def add(self, entity, across: float = 0.0):
        """Add one entity, moved to the right by `across`."""
        from ACadSharp.Entities import Arc, Circle, Hatch, HatchPattern, Line, LwPolyline
        from ACadSharp.Entities import TextEntity
        from CSMath import XY, XYZ
        import System

        def at(point):
            return XYZ(point[0] + across, point[1], 0.0)

        kind = entity["type"]
        if kind == "line":
            item = Line(at(entity["start"]), at(entity["end"]))
        elif kind == "polyline":
            item = LwPolyline()
            for point, bulge in zip(entity["points"], entity["bulges"]):
                vertex = LwPolyline.Vertex(XY(point[0] + across, point[1]))
                vertex.Bulge = bulge
                item.Vertices.Add(vertex)
            item.IsClosed = entity["closed"]
        elif kind in ("circle", "arc"):
            item = Circle() if kind == "circle" else Arc()
            item.Center = at(entity["center"])
            item.Radius = entity["radius"]
            if kind == "arc":
                item.StartAngle = entity["start_angle"]
                item.EndAngle = entity["end_angle"]
        elif kind == "fill":
            item = Hatch()
            item.Pattern = HatchPattern.Solid
            item.IsSolid = True
            for loop in entity["loops"]:
                corners = System.Array[XYZ]([at(point) for point in loop])
                edge = Hatch.BoundaryPath.Polyline(corners, True)
                item.Paths.Add(Hatch.BoundaryPath(
                    System.Array[Hatch.BoundaryPath.Edge]([edge])))
        else:
            item = TextEntity()
            item.Value = entity["text"]
            item.InsertPoint = at(entity["point"])
            item.Height = entity["size"] * CAP_HEIGHT
            item.Rotation = entity["angle"] % (2 * math.pi)
            item.WidthFactor = _width_factor(entity)
            item.Style = self.font(entity["font"])
        self.place(item, entity)

    def save(self, path: str):
        """Write the file, leaving nothing behind if that fails."""
        from ACadSharp.IO import DwgWriter, DxfWriter
        extension = os.path.splitext(path)[1]
        handle, part = tempfile.mkstemp(extension, "~", os.path.dirname(path))
        os.close(handle)
        try:
            writer = (DwgWriter(part, self.document) if extension.lower() == ".dwg"
                      else DxfWriter(part, self.document, False))
            try:
                writer.Write()
            finally:
                writer.Dispose()
            os.replace(part, path)
        finally:
            if os.path.exists(part):
                os.remove(part)


def write(pages: Sequence[Dict[str, Any]], path: str, scale: float = 1.0) -> None:
    """Write pages from read() to a .dxf or .dwg, side by side from left to right."""
    writer = _Writer(scale)
    across = 0.0
    for page in pages:
        for entity in page["entities"]:
            writer.add(entity, across)
        across += page["size"][0] * 1.05
    writer.save(path)


def convert(args: Dict[str, Any], model_folder: Optional[str] = None) -> str:
    """export_pdf_to_cad: write the file or files and describe them."""
    kind = str(args.get("format") or "dxf").lower()
    if kind not in FORMATS:
        raise ValueError("format must be dxf or dwg.")
    raw_scale = args.get("scale")
    scale = 1.0 if raw_scale is None else float(raw_scale)
    drawing = read(args["path"], args.get("pages"), scale, args.get("rotate"))
    pages = drawing["pages"]
    if all(entity["pdf_layer"] == HIDDEN_LAYER for page in pages for entity in page["entities"]):
        if any(page["pictures"] for page in pages):
            raise ValueError("These pages are pictures, such as a scan, so there are no lines "
                             "to convert. Use a PDF printed from the CAD program.")
        raise ValueError("Nothing is drawn on these pages, so no file was written.")

    folder = (os.path.join(model_folder, "Exports") if model_folder
              else os.path.dirname(drawing["file"]))
    stem = os.path.splitext(os.path.basename(drawing["file"]))[0]
    overwrite = args.get("overwrite", False)
    target = exporters.resolve_export_path(args.get("file_path") or f"{stem}.{kind}", folder,
                                           stem, f".{kind}",
                                           overwrite or args.get("separate_files", False))
    if args.get("separate_files"):
        base = os.path.splitext(target)[0]
        jobs = [([page], f"{base}_page{page['number']}.{kind}")
                for page in pages if page["entities"]]
        for _, name in jobs:
            exporters.check_free(name, overwrite)
    else:
        jobs = [(pages, target)]
    for group, name in jobs:
        write(group, name, scale)
    return _describe(drawing, [name for _, name in jobs], scale, bool(model_folder),
                     args.get("rotate"))


def _describe(drawing, files, scale, in_model, rotate=None) -> str:
    pages = drawing["pages"]
    entities = [entity for page in pages for entity in page["entities"]]
    counts = Counter(entity["type"] for entity in entities)
    layers = Counter(_layer_name(entity) for entity in entities)
    lines = [f"Converted {len(pages)} of {drawing['page_count']} page(s): "
             + ", ".join(f"{count} {kind}(s)" for kind, count in counts.most_common()) + "."]
    if not in_model:
        lines.append("No Tekla model is open, so the file is beside the PDF.")
    lines += ["Written to:"] + [f"  {name}" for name in files]

    written = Counter(value for entity in entities if entity["type"] == "text"
                      for value in SCALE_TEXT.findall(entity["text"]))
    found = ", ".join(f"1:{value}" for value, _ in written.most_common(6))
    if scale == 1:
        lines.append("Sizes are millimetres on paper, not real sizes."
                     + (f" Scales written on the sheet: {found}. For real sizes, run again "
                        "with scale set to the one that applies." if found else
                        " For real sizes, set scale, such as 50 for 1:50."))
    else:
        # A scale corrected for the printing is a little off the one on the sheet
        others = [value for value in written if abs(float(value) / scale - 1) > 0.1]
        lines.append(f"Sizes are real millimetres for what is drawn at 1:{scale:g}."
                     + (f" Scales written on the sheet: {found}; views at another scale "
                        "come out the wrong size." if others else ""))
        lines.append("Check one known dimension: sheets are often printed slightly larger or "
                     "smaller to fit the paper. If it is off, run again with "
                     "scale x (right length / measured length).")
    lines.append(f"Layers ({len(layers)}): "
                 + ", ".join(f"{name} ({count})" for name, count in layers.most_common(15))
                 + (" and more" if len(layers) > 15 else ""))

    if HIDDEN_LAYER in layers:
        lines.append(f"{HIDDEN_LAYER} is switched off: it holds words the PDF does not show, "
                     "such as those behind lettering drawn as lines.")

    turned = [f"{page['number']} by {page['turned']}" for page in pages if page["turned"]]
    if turned and rotate is None:
        lines.append(f"Turned to make the lettering upright, in degrees anticlockwise: page "
                     f"{', '.join(turned)}. Set rotate to 0 to keep the PDF's own way up.")
    if any(page["mended"] for page in pages):
        lines.append("The PDF's printer had cut its lines into tiny dashes; they were joined up "
                     f"again. Gaps under {PIXEL_GAP} mm on paper are closed, so very fine "
                     "dotted lines come out solid.")

    left_out = Counter()
    for page in pages:
        left_out.update(page["skipped"])
        left_out["picture(s)"] += page["pictures"]
    left_out = [f"{count} {what}" for what, count in left_out.items() if count]
    if left_out:
        lines.append(f"Left out: {', '.join(left_out)}.")
    blank = [str(page["number"]) for page in pages if not page["entities"]]
    if blank:
        lines.append(f"Nothing to convert on page(s) {', '.join(blank)}.")
    return "\n".join(lines)
