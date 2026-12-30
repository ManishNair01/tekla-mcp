"""
Turn the entities cad_reader returns into grid lines and a list of members.

A drawing holds several plan views side by side. Each view is found by its title
("PLAN AT: +8000m LEVEL") and frame, placed by its grid bubbles, and its
members are read from it. Nothing is guessed: what cannot be worked out is
listed in the report.
"""

import csv
import json
import math
import os
import re
from bisect import bisect_left, bisect_right
from collections import Counter, defaultdict
from statistics import median
from typing import Any, Dict, List, Optional

import cad_reader

GRID_LABEL = r"^(?:[A-Z]{1,2}|\d{1,2})(?:'{1,2}|\")?$"
LEVEL_TITLE = (r"PLAN\s*(?:AT|@)?\s*:?\s*(?:EL\.?\s*)?(?P<level>[+-]\s*\d+(?:\.\d+)?)"
               r"\s*(?P<unit>MM|M)?")
BEAM_MARK = r"^\d?[A-Z]{1,4}\d+[A-Z]?(?:-\d+)?$"
COLUMN_MARK = r"^C\d+[A-Z]?$"
ROLES = ("members", "centerlines", "flanges", "marks", "ignore")
MIN_LENGTH = 500.0
MAX_WEB = 40.0
MAX_FLANGE = 600.0
MARK_REACH = 700.0
COLUMN_REACH = 1000.0


def level_millimetres(number: str, unit: Optional[str]):
    """A level in mm, and whether the unit had to be assumed."""
    value = float(number.replace(" ", ""))
    if (unit or "").lower() == "mm":
        return value, False
    if "." in number or abs(value) < 200:
        return value * 1000, False
    # "+8000m" cannot be 8 km: it is millimetres
    return value, True


# Geometry

def _segments(entities, layers=None):
    """(x1, y1, x2, y2, layer) for every line and polyline edge."""
    for entity in entities:
        if layers is not None and entity["layer"] not in layers:
            continue
        if entity["type"] == "line":
            yield (*entity["start"], *entity["end"], entity["layer"])
        elif entity["type"] == "polyline":
            points = list(entity["points"])
            if entity["closed"]:
                points.append(points[0])
            for first, second in zip(points, points[1:]):
                yield (*first, *second, entity["layer"])


def _position(entity):
    """One point that says where an entity is."""
    for key in ("point", "start", "center", "text_point"):
        if key in entity:
            return entity[key]
    return entity["points"][0]


def _within(window, point, margin=0.0):
    return (window[0] - margin <= point[0] <= window[2] + margin
            and window[1] - margin <= point[1] <= window[3] + margin)


class _Lines:
    """Segments grouped by direction and sorted by distance from the origin."""

    STEP = 0.5  # degrees

    def __init__(self, segments, minimum=1.0):
        groups = defaultdict(list)
        for x1, y1, x2, y2, *rest in segments:
            length = math.hypot(x2 - x1, y2 - y1)
            if length < minimum:
                continue
            angle = math.degrees(math.atan2(y2 - y1, x2 - x1)) % 180
            key = round(angle / self.STEP) % int(180 / self.STEP)
            turn = math.radians(key * self.STEP)
            cos, sin = math.cos(turn), math.sin(turn)
            start, end = sorted((x1 * cos + y1 * sin, x2 * cos + y2 * sin))
            offset = ((y1 + y2) * cos - (x1 + x2) * sin) / 2
            groups[key].append((offset, start, end, rest[0] if rest else ""))
        self.groups = {key: sorted(found) for key, found in groups.items()}

    def near(self, key, offset, reach):
        found = self.groups.get(key, [])
        return found[bisect_left(found, (offset - reach,)):
                     bisect_right(found, (offset + reach, math.inf, math.inf))]

    def point(self, key, offset, along):
        turn = math.radians(key * self.STEP)
        cos, sin = math.cos(turn), math.sin(turn)
        return (along * cos - offset * sin, along * sin + offset * cos)


def _web_members(segments, web_layers) -> List[Dict[str, Any]]:
    """
    Members drawn as two web lines: their centre line and web thickness.

    Both lines are usually on a member layer. A pair with only one there, the
    other on a flange layer, is taken too (a channel is often drawn that way).
    """
    lines = _Lines(segments, MIN_LENGTH)
    members = []
    for key, found in lines.groups.items():
        used = [False] * len(found)
        for needed in (2, 1):
            for i, (offset, start, end, layer) in enumerate(found):
                if used[i]:
                    continue
                partners = []
                for j in range(i + 1, len(found)):
                    other, first, last, second = found[j]
                    if other - offset > MAX_WEB:
                        break
                    # Both faces of a web are the same length; a grid line is not
                    if (not used[j] and other - offset >= 2
                            and (layer in web_layers) + (second in web_layers) >= needed
                            and min(end, last) - max(start, first)
                            >= 0.8 * max(end - start, last - first)):
                        partners.append(j)
                if not partners:
                    continue
                # The outermost: a centre line may lie between the two faces
                for j in [i, *partners]:
                    used[j] = True
                other, first, last, _ = found[partners[-1]]
                middle = (offset + other) / 2
                low, high = max(start, first), min(end, last)
                members.append({"key": key, "offset": middle, "low": low, "high": high,
                                "start": lines.point(key, middle, low),
                                "end": lines.point(key, middle, high),
                                "web": round(other - offset, 1)})
    return _without_repeats(members)


def _line_members(segments) -> List[Dict[str, Any]]:
    """Members drawn as one centre line each."""
    lines = _Lines(segments, MIN_LENGTH)
    members = [{"key": key, "offset": offset, "low": start, "high": end,
                "start": lines.point(key, offset, start),
                "end": lines.point(key, offset, end), "web": None}
               for key, found in lines.groups.items()
               for offset, start, end, _ in found]
    return _without_repeats(members)


def _without_repeats(members):
    """Drop a member drawn twice over itself."""
    kept = []
    by_line = defaultdict(list)
    for member in sorted(members, key=lambda m: m["low"] - m["high"]):
        cell = (member["key"], round(member["offset"] / 50))
        same = [other for near in (-1, 0, 1)
                for other in by_line[(cell[0], cell[1] + near)]]
        if any(abs(other["offset"] - member["offset"]) < 20
               and min(other["high"], member["high"]) - max(other["low"], member["low"])
               > 0.8 * (member["high"] - member["low"]) for other in same):
            continue
        by_line[cell].append(member)
        kept.append(member)
    return kept


def _flange_widths(members, segments):
    """Give each member the width between the flange lines either side of it."""
    lines = _Lines(segments, MIN_LENGTH)
    for member in members:
        length = member["high"] - member["low"]
        sides = {}
        for offset, start, end, _ in lines.near(member["key"], member["offset"],
                                                MAX_FLANGE / 2):
            gap = offset - member["offset"]
            if abs(gap) <= MAX_WEB / 2:
                continue
            if min(end, member["high"]) - max(start, member["low"]) < 0.6 * length:
                continue
            side = gap > 0
            sides[side] = min(sides.get(side, math.inf), abs(gap))
        member["flange"] = round(sum(sides.values())) if len(sides) == 2 else None


def _distance(point, start, end):
    """From a point to a member's centre line: across, and past its ends."""
    dx, dy = end[0] - start[0], end[1] - start[1]
    length = math.hypot(dx, dy)
    along = ((point[0] - start[0]) * dx + (point[1] - start[1]) * dy) / length
    across = abs((point[0] - start[0]) * dy - (point[1] - start[1]) * dx) / length
    return across, max(0.0, -along, along - length)


def _assign_marks(members, texts):
    """Give each mark text to the nearest member, one each. Returns the rest."""
    centres = [((m["start"][0] + m["end"][0]) / 2, (m["start"][1] + m["end"][1]) / 2)
               for m in members]
    pairs = []
    for t, text in enumerate(texts):
        for i, member in enumerate(members):
            half = (member["high"] - member["low"]) / 2 + MARK_REACH
            if (abs(text["center"][0] - centres[i][0]) > half + MARK_REACH
                    or abs(text["center"][1] - centres[i][1]) > half + MARK_REACH):
                continue
            across, past = _distance(text["center"], member["start"], member["end"])
            if across <= MARK_REACH and past <= MARK_REACH / 2:
                middle = math.dist(text["center"], centres[i])
                pairs.append((across + 2 * past + middle / 1e6, t, i))
    taken = set()
    for _, t, i in sorted(pairs):
        if t not in taken and "mark" not in members[i]:
            members[i]["mark"] = texts[t]["text"]
            taken.add(t)
    return [text for t, text in enumerate(texts) if t not in taken]


def _snap_ends(members, grid_x, grid_y, reach):
    """Run each end on to the member or grid line it stops short of."""
    targets = [(m["start"], m["end"], m) for m in members]
    spread = 1e9
    targets += [((x, -spread), (x, spread), None) for x in grid_x]
    targets += [((-spread, y), (spread, y), None) for y in grid_y]
    moved = []
    for member in members:
        (x1, y1), (x2, y2) = member["start"], member["end"]
        length = math.hypot(x2 - x1, y2 - y1)
        ux, uy = (x2 - x1) / length, (y2 - y1) / length
        ends = []
        for x, y, outward in ((x1, y1, -1), (x2, y2, 1)):
            best = None
            for (ax, ay), (bx, by), other in targets:
                if other is member:
                    continue
                if not (min(ax, bx) - reach <= x <= max(ax, bx) + reach
                        and min(ay, by) - reach <= y <= max(ay, by) + reach):
                    continue
                vx, vy = bx - ax, by - ay
                size = math.hypot(vx, vy)
                cross = ux * vy - uy * vx
                if abs(cross) < 0.3 * size:  # nearly parallel
                    continue
                step = ((ax - x) * vy - (ay - y) * vx) / cross
                at = (x + step * ux, y + step * uy)
                if other is not None:
                    _, past = _distance(at, (ax, ay), (bx, by))
                    if past > reach:
                        continue
                if abs(step) <= reach and (best is None or abs(step) < abs(best[0])):
                    best = (step, at)
            ends.append((best[1] if best else (x, y), best is not None))
        moved.append(ends)
    loose = 0
    for member, ((start, first), (end, last)) in zip(members, moved):
        member["start"], member["end"] = start, end
        loose += (not first) + (not last)
    return loose


def _between_grid_lines(members, point, shift, grid_x, grid_y):
    """A column off the grid intersections: where a member meets a grid line."""
    found = []
    for axis, lines in ((0, grid_x), (1, grid_y)):
        other = 1 - axis
        line = min(lines, key=lambda value: abs(value - point[axis]))
        if abs(line - point[axis]) > COLUMN_REACH:
            continue
        for member in members:
            start, end = member["start"], member["end"]
            # A member running into this grid line, level with the column
            if abs(start[other] - end[other]) > 1:
                continue
            across = start[other] + shift[other]
            low, high = sorted((start[axis] + shift[axis], end[axis] + shift[axis]))
            if abs(across - point[other]) <= COLUMN_REACH and low - 600 <= line <= high + 600:
                place = [0.0, 0.0]
                place[axis], place[other] = line, round(across)
                found.append((math.dist(place, point), tuple(place)))
    return min(found)[1] if found else None


# Views and grid

def find_views(entities, title_pattern: str = LEVEL_TITLE) -> List[Dict[str, Any]]:
    """Plan views: a title with a level, and the frame drawn round it."""
    frames = []
    for entity in entities:
        if entity["type"] != "polyline":
            continue
        xs = sorted({round(x) for x, _ in entity["points"]})
        ys = sorted({round(y) for _, y in entity["points"]})
        closed = entity["closed"] or entity["points"][0] == entity["points"][-1]
        if (closed and len(entity["points"]) <= 5 and len(xs) == 2 and len(ys) == 2
                and xs[1] - xs[0] > 5000 and ys[1] - ys[0] > 5000):
            frames.append((xs[0], ys[0], xs[1], ys[1]))

    views = []
    for entity in entities:
        if entity["type"] != "text":
            continue
        match = re.search(title_pattern, entity["text"], re.IGNORECASE)
        if not match:
            continue
        level, assumed = level_millimetres(match.group("level"), match.group("unit"))
        around = [frame for frame in frames if _within(frame, entity["point"])]
        window = min(around, key=lambda f: (f[2] - f[0]) * (f[3] - f[1]), default=None)
        views.append({"title": entity["text"], "level": level, "unit_assumed": assumed,
                      "window": list(window) if window else None,
                      "at": entity["point"]})
    _split_shared_frames(entities, views)
    views.sort(key=lambda view: (view["level"], view["at"][1], view["at"][0]))
    for number, view in enumerate(views, 1):
        view["id"] = number
        del view["at"]
    return views


def _split_shared_frames(entities, views) -> None:
    """Where one frame holds several titled plans, cut it at the widest gaps."""
    shared = defaultdict(list)
    for view in views:
        if view["window"]:
            shared[tuple(view["window"])].append(view)
    for window, group in shared.items():
        if len(group) < 2:
            continue
        spread = [max(v["at"][a] for v in group) - min(v["at"][a] for v in group)
                  for a in (0, 1)]
        axis = 0 if spread[0] >= spread[1] else 1
        group.sort(key=lambda view: view["at"][axis])
        size = window[axis + 2] - window[axis]
        covered = []
        for entity in entities:
            points = entity.get("points") or [
                entity[k] for k in ("point", "start", "end", "center") if k in entity]
            if not points or not all(_within(window, point) for point in points):
                continue
            low, high = min(p[axis] for p in points), max(p[axis] for p in points)
            if high - low < 0.9 * size:
                covered.append((low, high))
        gaps, reached = [], window[axis]
        for low, high in sorted(covered):
            if low > reached:
                gaps.append((low - reached, (low + reached) / 2))
            reached = max(reached, high)
        edges = [window[axis]]
        for first, second in zip(group, group[1:]):
            between = [g for g in gaps if first["at"][axis] < g[1] < second["at"][axis]]
            edges.append(max(between)[1] if between
                         else (first["at"][axis] + second["at"][axis]) / 2)
        edges.append(window[axis + 2])
        for view, low, high in zip(group, edges, edges[1:]):
            part = list(window)
            part[axis], part[axis + 2] = low, high
            view["window"] = part


def find_grid(entities) -> Dict[str, Dict[str, float]]:
    """
    Grid lines from their bubbles: a circle with a label in it and a line into it.

    Returns:
        {"x": {label: x of a line running up the page}, "y": {label: y}}
    """
    labels = [e for e in entities
              if e["type"] == "text" and re.match(GRID_LABEL, e["text"])]
    upright, level = [], []
    for x1, y1, x2, y2, _ in _segments(entities):
        if abs(x1 - x2) < 1 and abs(y1 - y2) > 1:
            upright.append((x1, min(y1, y2), max(y1, y2)))
        elif abs(y1 - y2) < 1 and abs(x1 - x2) > 1:
            level.append((y1, min(x1, x2), max(x1, x2)))
    upright.sort()
    level.sort()

    def reaches(lines, across, along, radius):
        found = lines[bisect_left(lines, (across - 25,)):
                      bisect_right(lines, (across + 25, math.inf, math.inf))]
        return any(min(abs(low - along), abs(high - along)) <= radius * 1.3
                   for _, low, high in found)

    grid = {"x": {}, "y": {}}
    for circle in (e for e in entities if e["type"] == "circle"):
        (x, y), radius = circle["center"], circle["radius"]
        if not 150 <= radius <= 1500:
            continue
        inside = [t["text"] for t in labels
                  if math.dist(t["center"], (x, y)) < radius * 0.8]
        if not inside:
            continue
        up, across = reaches(upright, x, y, radius), reaches(level, y, x, radius)
        if up != across:
            grid["x" if up else "y"][inside[0]] = x if up else y
    return grid


def _align(views, problems) -> Dict[str, Dict[str, float]]:
    """Put every view's grid in one set of coordinates, using shared labels."""
    merged = {"x": {}, "y": {}}
    for axis in "xy":
        order = sorted(views, key=lambda view: -len(view["grid"][axis]))
        placed = defaultdict(list)
        for view in order:
            found = view["grid"][axis]
            shared = [label for label in found if label in placed]
            if placed and not shared:
                problems.append(f"{view['title']}: no {axis} grid label in common with the "
                                "other views, so it was left out")
                view["skip"] = True
                continue
            shift = median(median(placed[s]) - found[s] for s in shared) if shared else 0.0
            view.setdefault("shift", {})[axis] = shift
            for label, value in found.items():
                placed[label].append(value + shift)
        # Most views settle where a line is; one drawn out of scale is reported
        merged[axis] = {label: median(values) for label, values in placed.items()}
        for view in order:
            for label, value in view["grid"][axis].items():
                if view.get("skip") or "shift" not in view or axis not in view["shift"]:
                    continue
                off = value + view["shift"][axis] - merged[axis][label]
                if abs(off) > 20:
                    problems.append(f"{view['title']}: grid {label} is drawn {off:+.0f} mm "
                                    "from where the other views have it")
    return merged


# Which layer holds what

def _mark_texts(entities, layers=None) -> List[Dict[str, Any]]:
    return [e for e in entities
            if e["type"] == "text" and re.match(BEAM_MARK, e["text"])
            and (layers is None or e["layer"] in layers)]


def suggest_layer_map(entities, views: Optional[List[Dict[str, Any]]] = None,
                      title_pattern: str = LEVEL_TITLE) -> Dict[str, str]:
    """
    The roles the layers of the plan views appear to have.

    A suggestion for the caller to confirm, never applied by itself: mark layers
    hold the mark texts, member layers the pairs of lines those marks sit beside,
    and the flange layer the lines either side of those pairs.
    """
    framed = [v for v in views or find_views(entities, title_pattern) if v.get("window")]
    boxes = [[e for e in entities if _within(v["window"], _position(e))]
             for v in framed] or [entities]
    held = Counter(e["layer"] for box in boxes for e in _mark_texts(box))
    enough = max(2, 0.02 * sum(held.values()))
    found = {layer: "marks" for layer, count in held.items() if count >= enough}
    if not found:
        return {}
    beam_marks = [[e for e in _mark_texts(box, set(found))
                   if not re.match(COLUMN_MARK, e["text"])] for box in boxes]
    layers = sorted({segment[4] for box in boxes for segment in _segments(box)
                     if math.dist(segment[:2], segment[2:4]) >= MIN_LENGTH})

    def members_of(webs, flanges=frozenset()):
        """(marks placed, members) per view, for these layers."""
        placed, made = 0, []
        for box, texts in zip(boxes, beam_marks):
            members = _web_members(list(_segments(box, webs | flanges)), webs)
            placed += len(texts) - len(_assign_marks(members, texts))
            made.append(members)
        return placed, made

    alone = {layer: members_of({layer})[0] for layer in layers}
    main = max(alone, key=alone.get, default=None)
    # Too few marks beside paired lines: the members are not drawn as two webs
    if main is None or alone[main] < 0.3 * sum(map(len, beam_marks)):
        return found
    webs = {main}
    found[main] = "members"

    placed, made = members_of(webs)
    widths = {}
    for layer in layers:
        if layer in found:
            continue
        count = 0
        for box, members in zip(boxes, made):
            _flange_widths(members, list(_segments(box, {layer})))
            count += sum(1 for m in members if m["flange"])
        widths[layer] = count
    flange = max(widths, key=widths.get, default=None)
    flanges = set()
    if flange and widths[flange] >= 0.5 * sum(map(len, made)):
        flanges = {flange}
        found[flange] = "flanges"

    # A further member layer places marks the others miss, without much noise
    placed, made = members_of(webs, flanges)
    total = sum(map(len, made))
    for layer in layers:
        if layer in found:
            continue
        more, with_it = members_of(webs | {layer}, flanges)
        gained, added = more - placed, sum(map(len, with_it)) - total
        if gained >= max(2, 0.01 * placed) and gained >= 0.5 * added:
            found[layer] = "members"
    return found


def _gaps(suggested: Dict[str, str], layer_map: Dict[str, Any]) -> Dict[str, str]:
    """Layers that look needed but are not given their role. "ignore" is a choice."""
    gaps = {}
    for layer, role in suggested.items():
        value = layer_map.get(layer)
        if isinstance(value, dict):
            given = {"members"}
        else:
            given = set([value] if isinstance(value, str) else value or [])
        if "centerlines" in given:
            given.add("members")
        if role not in given and "ignore" not in given:
            gaps[layer] = role
    return gaps


# The plan

def _group(mark, found) -> str:
    """The name a member goes by in "marks": its mark, or its drawn size."""
    return mark or f"unmarked {found.get('flange') or '?'}x{found.get('web') or '?'}"


def _roles(layer_map):
    """Split a layer map into layers by role, and layers that are one profile."""
    roles = {role: set() for role in ROLES}
    fixed = {}
    for layer, value in layer_map.items():
        if isinstance(value, dict):
            fixed[layer] = value
        else:
            for role in [value] if isinstance(value, str) else value:
                if role not in ROLES:
                    raise ValueError(f"Layer {layer!r}: unknown role {role!r}. Use "
                                     f"{', '.join(ROLES)}, or give its profile.")
                roles[role].add(layer)
    if not (roles["members"] or roles["centerlines"] or fixed):
        raise ValueError("layer_map names no member layer. Give a layer the role "
                         "'members' (two web lines) or 'centerlines', or a profile.")
    return roles, fixed


def plan(entities, layer_map: Dict[str, Any], marks: Optional[Dict[str, Any]] = None,
         views: Optional[List[Dict[str, Any]]] = None,
         levels: Optional[List[float]] = None, base_level: Optional[float] = None,
         material: Optional[str] = None, origin=(0.0, 0.0, 0.0), snap: float = 400.0,
         title_pattern: str = LEVEL_TITLE,
         skip_views: Optional[List[int]] = None) -> Dict[str, Any]:
    """
    The grid and members a drawing describes.

    Args:
        entities: From cad_reader.read
        layer_map: For each layer, a role ("members": two web lines per member,
                   "centerlines", "flanges", "marks", "ignore") or an object with
                   the "profile" (and "material", "class") of every line on it
        marks: For each mark, its "profile" and optionally "material", "class",
               "name" and "rotation"
        views: Instead of finding them by title, {"level": mm, "window":
               [x1, y1, x2, y2]} for each plan view
        levels: Only make the members of these levels (mm)
        base_level: Where the lowest columns start (mm)
        material: For marks that give none
        origin: Model position of the first grid intersection
        snap: How far a member's end may be run on to meet its support (mm)

    Returns:
        "grid", "members", "marks" (a summary per mark) and "report"
    """
    marks = marks or {}
    roles, fixed = _roles(layer_map)
    problems: List[str] = []

    if views:
        views = [{"title": f"view at {view['level']:+.0f}", "unit_assumed": False, **view}
                 for view in views]
    else:
        views = find_views(entities, title_pattern)
    if not views:
        raise ValueError("No plan view was found. Give views, each with its level "
                         "and window.")
    for view in [v for v in views if not v.get("window") and len(views) > 1]:
        problems.append(f"{view['title']}: no frame round the title, so it was left out")
    views = [v for v in views if v.get("window") or len(views) == 1]
    skipped = set(skip_views or [])
    views = [v for v in views if v.get("id") not in skipped]
    repeated = Counter(view["level"] for view in views)
    for level, count in sorted(repeated.items()):
        if count > 1:
            same = ", ".join(f"view {v.get('id')} (window "
                             f"{[round(n) for n in v['window']]})"
                             for v in views if v["level"] == level)
            problems.append(f"{count} plans are titled {level:+.0f}: {same}. Neither was "
                            "imported; give skip_views with the ones not wanted")
    views = [v for v in views if repeated[v["level"]] == 1]

    everywhere = sorted(entities, key=lambda e: _position(e)[0])
    across = [_position(e)[0] for e in everywhere]
    inside_a_view = set()
    for view in views:
        window = view.get("window")
        found = everywhere
        if window:
            found = [e for e in everywhere[bisect_left(across, window[0]):
                                           bisect_right(across, window[2])]
                     if _within(window, _position(e))]
        view["entities"] = found
        view["grid"] = find_grid(found)
        inside_a_view.update(map(id, found))
        for axis, name in (("x", "upright"), ("y", "level")):
            if not view["grid"][axis]:
                problems.append(f"{view['title']}: no {name} grid bubbles found")

    merged = _align(views, problems)
    if not merged["x"] or not merged["y"]:
        raise ValueError("No grid was found, so the views cannot be placed. " +
                         "; ".join(problems[:5]))
    low = {axis: min(merged[axis].values()) for axis in "xy"}
    shift_to_model = {"x": origin[0] - low["x"], "y": origin[1] - low["y"]}
    grid_lines = {axis: sorted((round(value + shift_to_model[axis]), label)
                               for label, value in merged[axis].items()) for axis in "xy"}
    gx = [value for value, _ in grid_lines["x"]]
    gy = [value for value, _ in grid_lines["y"]]

    beams, columns = [], defaultdict(dict)
    unused_marks: List[Dict[str, Any]] = []
    loose = 0
    member_layers = roles["members"] | roles["centerlines"] | set(fixed)
    for view in [v for v in views if not v.get("skip")]:
        dx = view["shift"]["x"] + shift_to_model["x"]
        dy = view["shift"]["y"] + shift_to_model["y"]
        found = view["entities"]
        texts = [e for e in found if e["type"] == "text" and e["layer"] in roles["marks"]]
        column_texts = [t for t in texts if re.match(COLUMN_MARK, t["text"])]
        beam_texts = [t for t in texts if re.match(BEAM_MARK, t["text"])
                      and t not in column_texts]

        # Columns: each column mark belongs to the nearest grid intersection
        here, between = [], []
        for text in column_texts:
            x, y = text["center"][0] + dx, text["center"][1] + dy
            near = (min(gx, key=lambda v: abs(v - x)), min(gy, key=lambda v: abs(v - y)))
            if math.dist(near, (x, y)) > COLUMN_REACH:
                between.append((text["text"], x, y))
                continue
            columns[near][view["level"]] = text["text"]
            here.append((near[0] - dx, near[1] - dy))

        members = []
        if roles["members"]:
            members = _web_members(
                list(_segments(found, roles["members"] | roles["flanges"])),
                roles["members"])
        members += _line_members(list(_segments(found, roles["centerlines"])))
        for layer, spec in fixed.items():
            for member in _line_members(list(_segments(found, {layer}))):
                member["fixed"] = {**spec, "name": spec.get("name", layer)}
                member["mark"] = spec.get("mark", layer)
                members.append(member)
        _flange_widths(members, list(_segments(found, roles["flanges"])))
        # The lines of a column's own section are not a beam
        members = [m for m in members
                   if not (m["high"] - m["low"] < 1300 and any(
                       _distance(column, m["start"], m["end"])[0] < 250
                       and _distance(column, m["start"], m["end"])[1] < 250
                       for column in here))]
        for mark, x, y in between:
            at = _between_grid_lines(members, (x, y), (dx, dy), gx, gy)
            if at:
                columns[at][view["level"]] = mark
            else:
                problems.append(f"{view['title']}: column {mark} at ({x:.0f}, {y:.0f}) "
                                "is not where a grid line meets another or a member")
        unused = _assign_marks([m for m in members if "fixed" not in m], beam_texts)
        unused_marks += [{"mark": t["text"], "level": view["level"]} for t in unused]

        for member in members:
            member["start"] = (member["start"][0] + dx, member["start"][1] + dy)
            member["end"] = (member["end"][0] + dx, member["end"][1] + dy)
            member["level"] = view["level"]
        loose += _snap_ends(members, gx, gy, snap)
        beams += members

    wanted = None if levels is None else {float(v) for v in levels}
    z0 = origin[2]
    made = []

    def member(kind, mark, spec, start, end, level, found):
        spec = spec or {}
        entry = {
            "name": str(spec.get("name") or mark or "UNMARKED"),
            "profile": str(spec.get("profile") or ""),
            "material": str(spec.get("material") or material or ""),
            "start": [round(v, 1) for v in start], "end": [round(v, 1) for v in end],
            "mark": mark or "", "kind": kind, "level": level,
            "web": found.get("web"), "flange": found.get("flange"),
        }
        if spec.get("class") is not None:
            entry["class"] = str(spec["class"])
        if spec.get("rotation") is not None:
            entry["rotation"] = spec["rotation"]
        # A plan's level is top of steel; columns stay centred on the grid
        entry["depth"] = "behind" if kind == "beam" else "middle"
        return entry

    for found in beams:
        if wanted is not None and found["level"] not in wanted:
            continue
        mark = found.get("mark")
        z = found["level"] + z0
        spec = found.get("fixed") or marks.get(_group(mark, found))
        made.append(member("beam", mark, spec,
                           (*found["start"], z), (*found["end"], z), found["level"], found))

    no_base = []
    for (x, y), by_level in sorted(columns.items()):
        heights = sorted(by_level)
        if base_level is None or base_level >= heights[0]:
            no_base.append((x, y, heights[0]))
            below = heights[0]
            heights = heights[1:]
        else:
            below = float(base_level)
        runs = []
        for top in heights:
            mark = by_level[top]
            if runs and runs[-1][0] == mark:
                runs[-1][2] = top
                runs[-1][3].append(top)
            else:
                runs.append([mark, below, top, [top]])
            below = top
        for mark, bottom, top, covered in runs:
            if wanted is not None and not wanted.intersection(covered):
                continue
            made.append(member("column", mark, marks.get(mark), (x, y, bottom + z0),
                               (x, y, top + z0), top, {}))

    made.sort(key=lambda m: (m["level"], m["kind"], m["start"][1], m["start"][0]))

    summary: Dict[str, Dict[str, Any]] = {}
    for entry in made:
        key = _group(entry["mark"], entry)
        info = summary.setdefault(key, {"count": 0, "kind": entry["kind"],
                                        "profile": entry["profile"],
                                        "material": entry["material"],
                                        "webs": Counter(), "flanges": Counter()})
        info["count"] += 1
        for name in ("web", "flange"):
            if entry[name]:
                info[name + "s"][entry[name]] += 1
    for info in summary.values():
        for name in ("web", "flange"):
            counted = info.pop(name + "s")
            info[name] = counted.most_common(1)[0][0] if counted else None

    # What was not turned into anything
    other_layers, outside = Counter(), 0
    named = set().union(*roles.values(), fixed)
    for entity in entities:
        if id(entity) not in inside_a_view:
            outside += 1
        elif entity["layer"] not in named and entity["type"] != "dimension":
            other_layers[entity["layer"]] += 1
    dimensions, unused_dimensions, wrong = 0, 0, []
    for view in [v for v in views if not v.get("skip")]:
        dx = view["shift"]["x"] + shift_to_model["x"]
        dy = view["shift"]["y"] + shift_to_model["y"]
        for entity in view["entities"]:
            if entity["type"] != "dimension" or entity["dimension"].startswith("angular"):
                continue
            dimensions += 1
            ends = entity["points"][:2]
            on_grid = len(ends) == 2 and any(
                all(min(abs(p[axis] + shift - line) for line in lines) < 20 for p in ends)
                and abs(ends[0][axis] - ends[1][axis]) > 20
                for axis, shift, lines in ((0, dx, gx), (1, dy, gy)))
            unused_dimensions += not on_grid
            written = re.fullmatch(r"\s*(\d+(?:\.\d+)?)\s*(?:mm)?\s*", entity["override"])
            if written and abs(float(written.group(1)) - entity["value"]) > 1:
                wrong.append(f"{view['title']}: a dimension reads {written.group(1)} "
                             f"but measures {entity['value']:.0f}")

    zs = sorted({view["level"] + z0 for view in views if not view.get("skip")}
                | ({base_level + z0} if base_level is not None else set()))
    grid = {"x": gx, "y": gy, "z": zs,
            "x_labels": [label for _, label in grid_lines["x"]],
            "y_labels": [label for _, label in grid_lines["y"]],
            "z_labels": [f"{value - z0:+.0f}" for value in zs]}
    return {
        "grid": grid,
        "members": made,
        "marks": summary,
        "report": {
            "views": [{"title": v["title"], "level": v["level"], "window": v.get("window"),
                       "used": not v.get("skip")} for v in views],
            "level_unit_assumed": any(v["unit_assumed"] for v in views),
            "problems": problems,
            "unmarked_members": sum(1 for m in made if not m["mark"]),
            "marks_without_member": dict(Counter(m["mark"] for m in unused_marks)),
            "ends_not_supported": loose,
            "columns_without_base": [
                {"x": x, "y": y, "lowest_level": level} for x, y, level in no_base],
            "layers_not_mapped": dict(other_layers.most_common()),
            "entities_outside_views": outside,
            "dimensions": dimensions,
            "dimensions_not_between_grid_lines": unused_dimensions,
            "dimension_mismatches": wrong,
        },
    }


# The tools' work, with the Tekla helper passed in

def read_geometry(args: Dict[str, Any]) -> str:
    """read_drawing_geometry: a summary and the matching entities, as JSON."""
    drawing = cad_reader.read(args["path"], args.get("units"))
    entities = drawing["entities"]
    layers = defaultdict(Counter)
    for entity in entities:
        layers[entity["layer"]][entity["type"]] += 1

    found = entities
    if args.get("layers"):
        found = [e for e in found if e["layer"] in set(args["layers"])]
    if args.get("types"):
        found = [e for e in found if e["type"] in set(args["types"])]
    if args.get("window"):
        found = [e for e in found if _within(args["window"], _position(e))]
    origin = args.get("origin")
    if origin:
        found = [_moved(e, -origin[0], -origin[1]) for e in found]

    offset = int(args.get("offset", 0))
    limit = int(args.get("limit", 200))
    result = {
        "file": drawing["file"], "version": drawing["version"], "units": drawing["units"],
        "not_read": drawing["skipped"],
        "views": find_views(entities),
        "suggested_layer_map": suggest_layer_map(entities),
        "layers": {name: dict(counts) for name, counts in sorted(layers.items())},
        "matching": len(found),
        "returned": len(found[offset:offset + limit]),
        "entities": found[offset:offset + limit],
    }
    if args.get("output_file"):
        path = os.path.abspath(args["output_file"])
        if not path.lower().endswith(".json"):
            raise ValueError("output_file must end in .json")
        with open(path, "w", encoding="utf-8") as handle:
            json.dump({**result, "returned": len(found), "entities": found}, handle)
        result["output_file"] = path
    return json.dumps(result, separators=(",", ":"), ensure_ascii=False)


def _moved(entity, dx, dy):
    moved = dict(entity)
    for key in ("point", "start", "end", "center", "text_point"):
        if key in moved:
            moved[key] = (round(moved[key][0] + dx, 3), round(moved[key][1] + dy, 3))
    if "points" in moved:
        moved["points"] = [(round(x + dx, 3), round(y + dy, 3)) for x, y in moved["points"]]
    return moved


def _catalog_problems(utils, result) -> List[str]:
    """What stops the planned members being created, one line per mark."""
    profiles, prefixes, materials = utils._catalog_names()
    missing_profile, missing_material = [], []
    unknown = defaultdict(list)
    for mark, info in sorted(result["marks"].items()):
        label = f"{mark} ({info['count']})"
        if not info["profile"]:
            missing_profile.append(label)
        elif not utils._profile_name(info["profile"], profiles, prefixes):
            unknown[f"unknown profile {info['profile']!r}"].append(label)
        if not info["material"]:
            missing_material.append(label)
        elif info["material"].upper() not in materials:
            unknown[f"unknown material {info['material']!r}"].append(label)
    def listed(found):
        if len(found) <= 12:
            return ", ".join(found)
        return f"{len(found)} marks, such as {', '.join(found[:8])} (see marks.json)"

    errors = []
    if missing_profile:
        errors.append("no profile for " + listed(missing_profile))
    if missing_material:
        errors.append("no material for " + listed(missing_material))
    errors += [f"{problem}: {listed(found)}" for problem, found in unknown.items()]
    return errors


def _filled(path: str, marks: Dict[str, Any]) -> Dict[str, Any]:
    """
    The marks to write: this run's, keeping what was already filled in.

    A profile typed into an earlier marks.json is not wiped by a run that was
    not given it, and marks outside this run's levels stay in the file.
    """
    try:
        with open(path, encoding="utf-8-sig") as handle:
            before = json.load(handle)
    except (OSError, ValueError):
        before = {}
    for mark, old in before.items():
        new = marks.setdefault(mark, {**old, "count": 0})
        for key in ("profile", "material", "class", "rotation"):
            if old.get(key) not in (None, "") and new.get(key) in (None, ""):
                new[key] = old[key]
    return dict(sorted(marks.items()))


def _write_files(folder: str, name: str, result, material) -> Dict[str, str]:
    """The planned parts, for review and for the next run."""
    os.makedirs(folder, exist_ok=True)
    files = {kind: os.path.join(folder, f"{name}_{kind}") for kind in
             ("members.json", "members.csv", "marks.json")}
    with open(files["members.json"], "w", encoding="utf-8") as handle:
        json.dump({"grid": result["grid"], "material": material,
                   "members": result["members"]}, handle)
    columns = ["level", "kind", "mark", "profile", "material", "class", "start", "end",
               "flange", "web"]
    with open(files["members.csv"], "w", encoding="utf-8-sig", newline="") as handle:
        writer = csv.DictWriter(handle, columns, extrasaction="ignore")
        writer.writeheader()
        writer.writerows(result["members"])
    marks = _filled(files["marks.json"], {
        mark: {"profile": info["profile"], "material": info["material"],
               "count": info["count"], "kind": info["kind"],
               "drawn_flange_width": info["flange"], "drawn_web_thickness": info["web"]}
        for mark, info in result["marks"].items()})
    with open(files["marks.json"], "w", encoding="utf-8") as handle:
        json.dump(marks, handle, indent=1)
    return files


def _describe(result, files, errors) -> List[str]:
    grid, report, members = result["grid"], result["report"], result["members"]
    lines = []
    for axis in "xy":
        lines.append(f"Grid {axis.upper()}: " + ", ".join(
            f"{label}={value}" for label, value in zip(grid[axis + "_labels"], grid[axis])))
    lines.append("Levels Z: " + ", ".join(grid["z_labels"])
                 + (" (titles say 'm'; read as mm)" if report["level_unit_assumed"] else ""))

    per_level = defaultdict(Counter)
    for entry in members:
        per_level[entry["level"]][entry["kind"]] += 1
    lines.append("")
    lines.append(f"Planned: {len(members)} members")
    lines += [f"  {level:+.0f}: " + ", ".join(f"{n} {kind}(s)" for kind, n in sorted(c.items()))
              for level, c in sorted(per_level.items())]

    lines.append("")
    lines.append("By mark (count, drawn flange x web, profile):")
    ordered = sorted(result["marks"].items(), key=lambda item: -item[1]["count"])
    for mark, info in ordered:
        lines.append(f"  {mark}: {info['count']} {info['kind']}(s), "
                     f"{info['flange'] or '?'} x {info['web'] or '?'}, "
                     f"{info['profile'] or 'PROFILE MISSING'}")

    lines.append("")
    lines.append("Not mapped or uncertain:")
    notes = list(report["problems"])
    if report["unmarked_members"]:
        notes.append(f"{report['unmarked_members']} member(s) have no mark beside them")
    if report["marks_without_member"]:
        notes.append("marks with no member found: " + ", ".join(
            f"{m} ({n})" for m, n in sorted(report["marks_without_member"].items())))
    if report["columns_without_base"]:
        notes.append(f"{len(report['columns_without_base'])} column(s) stop at their lowest "
                     "plan level: give base_level to run them down to the base")
    if any(m["kind"] == "column" for m in members):
        notes.append("column rotation is not read from the drawing; check it, or give "
                     "'rotation' with the mark")
    if report["ends_not_supported"]:
        notes.append(f"{report['ends_not_supported']} member end(s) meet no member or "
                     "grid line, so are left where drawn")
    if report["layers_not_mapped"]:
        notes.append("layers not in layer_map (entities in the views): " + ", ".join(
            f"{layer} ({n})" for layer, n in report["layers_not_mapped"].items()))
    notes.append(f"{report['entities_outside_views']} entities are outside the plan views "
                 "(details, sections) and were not imported")
    notes.append(f"{report['dimensions_not_between_grid_lines']} of {report['dimensions']} "
                 "dimensions in the views are not between grid lines and were not used")
    notes += report["dimension_mismatches"][:5]
    lines += [f"  - {note}" for note in notes[:30]]

    lines.append("")
    lines.append(f"First parts (all {len(members)} are in the files below):")
    for entry in members[:15]:
        lines.append(f"  {entry['kind']} {entry['mark'] or 'unmarked'} "
                     f"{entry['profile'] or '?'} {entry['start']} -> {entry['end']}")
    lines.append("")
    lines += [f"{label}: {files[kind]}" for label, kind in
              (("Review list", "members.csv"), ("Member list", "members.json"),
               ("Marks to fill in", "marks.json"))]
    if errors:
        lines.append("")
        lines.append("Cannot be created yet: " + "; ".join(errors))
    return lines


def import_to_grid(utils, args: Dict[str, Any]) -> str:
    """import_drawing_to_grid: plan, report, and create only if asked and all is well."""
    drawing = cad_reader.read(args["path"], args.get("units"))
    marks = {}
    if args.get("marks_file"):
        with open(args["marks_file"], encoding="utf-8-sig") as handle:
            marks = json.load(handle)
    marks.update(args.get("marks") or {})
    result = plan(drawing["entities"], args["layer_map"], marks=marks,
                  views=args.get("views"), levels=args.get("levels"),
                  base_level=args.get("base_level"), material=args.get("material"),
                  origin=args.get("origin") or (0.0, 0.0, 0.0),
                  snap=float(args.get("snap", 400)), skip_views=args.get("skip_views"))
    if not result["members"]:
        raise ValueError("No members were found. Check layer_map against the layers "
                         "read_drawing_geometry lists.")

    errors = _catalog_problems(utils, result)
    suggested = suggest_layer_map(drawing["entities"], args.get("views"))
    gaps = _gaps(suggested, args["layer_map"])
    warning = []
    if gaps:
        named = ", ".join(f"{layer} as {role}" for layer, role in sorted(gaps.items()))
        whole = {**args["layer_map"], **{layer: role for layer, role in suggested.items()
                                         if layer in gaps}}
        warning = [f"WARNING: layer_map looks incomplete, so this list is probably wrong. "
                   f"The drawing suggests also giving: {named}.",
                   f"Run again with layer_map: {json.dumps(whole, ensure_ascii=False)}",
                   "To leave a layer out on purpose, give it 'ignore'.", ""]
    if not errors:
        # The same checks creation makes, over the whole list
        try:
            utils.create_members(result["members"], result["grid"], check_only=True)
        except ValueError as error:
            errors = [str(error)]
    if gaps:
        errors.insert(0, "layer_map leaves out layers the members seem to need "
                         f"({', '.join(sorted(gaps))})")
    folder = os.path.join(utils.model.GetInfo().ModelPath, "DrawingImport")
    name = os.path.splitext(os.path.basename(drawing["file"]))[0]
    files = _write_files(folder, name, result, args.get("material"))
    lines = warning + _describe(result, files, errors)
    if drawing["units"]["assumed"]:
        lines.insert(0, "The file does not state its units; read as millimetres.")

    if args.get("check_only", True):
        return "\n".join(["CHECK ONLY: the model was not changed."] + lines)
    if errors:
        raise ValueError("Nothing was created. " + "; ".join(errors))
    made = utils.create_members(result["members"], result["grid"],
                                replace_grid=args.get("replace_grid", False))
    return "\n".join([f"Created {made['members']} member(s) and the grid. Batch: "
                      f"{made['batch']} (create_steel_members remove_batch deletes them)."]
                     + lines)
