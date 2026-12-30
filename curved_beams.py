"""Curved beams, pipe bends and bent runs, each made as one Tekla polybeam.

Tekla takes curves it cannot build: it reports success and leaves a part with no
body. So every curve is checked before anything is created, and every part again
once Tekla has made it.
"""

import math
import time
from typing import Any, Dict, List

from errors import TeklaAPIError

# Tekla builds nothing where one bend starts exactly where another ends, so this much
# stays straight between corners (mm). A bend that takes less than this is left out
STRAIGHT = 0.1
# How much too short a leg may be, for points that were rounded (mm)
ROUNDED = 1.0

# Tekla's names for what happens at a point
PLAIN, CORNER, ON_ARC = "CHAMFER_NONE", "CHAMFER_ROUNDING", "CHAMFER_ARC_POINT"


def create(tekla, members: List[Dict[str, Any]], check_only: bool = False) -> Dict[str, Any]:
    """
    Create curved beams from a list. Changes the model.

    Args:
        members: As for create_members, but each has either "start", "through"
                 and "end" (one arc), or "points" and "radius" (straight legs
                 with rounded corners) in model millimetres
        check_only: Check the list and change nothing

    Returns:
        How many "members" were created (or checked), their "batch" and their
        "length" along the lines given, in millimetres

    Raises:
        ValueError: If anything in the list cannot be used
                    (the model is not changed)
    """
    if not members:
        raise ValueError("The member list is empty.")
    specs = tekla._member_specs(members, shape)
    length = sum(spec["length"] for spec in specs)
    if check_only:
        return {"members": len(specs), "batch": None, "length": length, "planned": specs}

    batch = time.strftime("C%Y%m%d-%H%M%S")
    made = []
    with tekla._model_coordinates():
        try:
            for spec in specs:
                made.append(_insert(tekla, spec, batch))
            tekla.model.CommitChanges()
        except Exception as e:
            for beam in made:
                beam.Delete()
            tekla.model.CommitChanges()
            raise TeklaAPIError(f"Failed to create curved beams, nothing was kept: {str(e)}")
    return {"members": len(made), "batch": batch, "length": length}


def _insert(tekla, spec: Dict[str, Any], batch: str):
    """Insert one checked curve, and make sure that Tekla could build it."""
    beam = tekla.TSM.PolyBeam()
    for point, kind, radius in spec["corners"]:
        beam.AddContourPoint(tekla.TSM.ContourPoint(
            tekla.TSG.Point(*point),
            tekla.TSM.Chamfer(radius, 0.0, getattr(tekla.TSM.Chamfer.ChamferTypeEnum, kind))))
    tekla._insert_as(beam, spec, batch)
    if not beam.GetSolid().IsValid():
        beam.Delete()
        radius = f" with a radius of {min(spec['radii']):.1f}" if spec["radii"] else ""
        raise TeklaAPIError(
            f"Tekla cannot build {spec.get('name') or 'one'} from {spec['profile']}{radius}. "
            "Either the bend is too tight for the profile (to the centre line, the least is "
            "half the profile's size across the bend), or there is no such profile")
    return beam


def shape(member: Dict[str, Any]) -> Dict[str, Any]:
    """
    Check where a curved member goes.

    Returns:
        Its "corners" (point, what Tekla does there, radius), the "radii" of
        its bends and its "length" along the line

    Raises:
        ValueError: If Tekla could not build it
    """
    ends = [member.get(name) for name in ("start", "through", "end")]
    points, radius = member.get("points"), member.get("radius")
    if points is None:
        if not all(map(_is_point, ends)):
            raise ValueError("give start, through and end as [x, y, z], where through is a "
                             "point on the arc between them; or give points and radius")
        if radius is not None:
            raise ValueError("leave radius out: start, through and end already set it")
        return _arc(*[list(map(float, point)) for point in ends])

    if any(point is not None for point in ends):
        raise ValueError("give either start, through and end, or points and radius")
    if not (isinstance(points, (list, tuple)) and len(points) > 2
            and all(map(_is_point, points))):
        raise ValueError("points must be three or more [x, y, z]; "
                         "create_steel_members makes straight members")
    return _run([list(map(float, point)) for point in points], radius)


def _arc(start, through, end) -> Dict[str, Any]:
    """One arc from start to end by way of a point on it."""
    if min(math.dist(start, end), math.dist(start, through), math.dist(through, end)) < 1:
        raise ValueError("start, through and end must be three different points")
    # The angle seen from a point on a circle is half of the one at its centre
    seen = _angle(_minus(start, through), _minus(end, through))
    if math.dist(start, through) * math.dist(through, end) * math.sin(seen) < (
            STRAIGHT * math.dist(start, end)):
        raise ValueError("start, through and end are on one straight line")
    radius = math.dist(start, end) / (2 * math.sin(seen))
    return {"corners": [(start, PLAIN, 0.0), (through, ON_ARC, 0.0), (end, PLAIN, 0.0)],
            "radii": [radius], "length": radius * (2 * math.pi - 2 * seen)}


def _run(points, radius) -> Dict[str, Any]:
    """Straight legs through the points, with a bend at each corner."""
    count = len(points) - 2
    radii = list(radius) if isinstance(radius, (list, tuple)) else [radius] * count
    if len(radii) != count or not all(_is_number(value) and value >= 0 for value in radii):
        raise ValueError("radius must be one number, or a list with one for each of the "
                         f"{count} corner(s); 0 leaves a corner sharp")
    legs = [math.dist(a, b) for a, b in zip(points, points[1:])]
    if min(legs) < 1:
        raise ValueError(f"point {legs.index(min(legs)) + 2} is the same as the one before it")
    turns = [_angle(_minus(b, a), _minus(c, b))
             for a, b, c in zip(points, points[1:], points[2:])]
    if max(turns) > math.radians(179):
        raise ValueError(f"the line turns back on itself at point {turns.index(max(turns)) + 2}")

    # What each bend takes from the legs beside it; nothing at the two ends
    taken = [0.0] + [value * math.tan(turn / 2) for value, turn in zip(radii, turns)] + [0.0]
    fit = [1.0] * len(points)
    for number, leg in enumerate(legs):
        both = taken[number:number + 2]
        if sum(both) > leg + ROUNDED:
            raise ValueError(f"the bends need {sum(both):.1f} mm between points {number + 1} "
                             f"and {number + 2}, which are {leg:.1f} mm apart")
        room = leg - STRAIGHT if 0 < number < len(legs) - 1 else leg
        if sum(both) > room:
            for corner in (number, number + 1):
                fit[corner] = min(fit[corner], room / sum(both))

    corners, bends, length = [(points[0], PLAIN, 0.0)], [], sum(legs)
    for point, value, share, turn in zip(points[1:], radii, fit[1:], turns):
        value = float(value) * share
        if value * math.tan(turn / 2) < STRAIGHT:
            corners.append((point, PLAIN, 0.0))
            continue
        corners.append((point, CORNER, value))
        bends.append(value)
        length -= value * (2 * math.tan(turn / 2) - turn)
    corners.append((points[-1], PLAIN, 0.0))
    return {"corners": corners, "radii": bends, "length": length}


def _is_number(value) -> bool:
    return (isinstance(value, (int, float)) and not isinstance(value, bool)
            and math.isfinite(value))


def _is_point(value) -> bool:
    return (isinstance(value, (list, tuple)) and len(value) == 3
            and all(map(_is_number, value)))


def _minus(a, b) -> List[float]:
    return [p - q for p, q in zip(a, b)]


def _angle(a, b) -> float:
    """The angle between two directions, in radians."""
    across = [a[1] * b[2] - a[2] * b[1], a[2] * b[0] - a[0] * b[2], a[0] * b[1] - a[1] * b[0]]
    return math.atan2(math.hypot(*across), sum(p * q for p, q in zip(a, b)))
