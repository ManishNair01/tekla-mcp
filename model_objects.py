"""Helpers shared by the tools that find, create and check single model objects."""
from contextlib import contextmanager
from typing import Any, Dict, List

from errors import TeklaAPIError


def guid(obj) -> str:
    return obj.Identifier.GUID.ToString()


def numbers(coords, label: str) -> List[float]:
    """Three numbers from a tool argument, or ValueError."""
    if not isinstance(coords, (list, tuple)) or len(coords) != 3:
        raise ValueError(f"{label} must be [x, y, z] in millimetres.")
    return [float(value) for value in coords]


def point(tsg, coords, label: str = "point"):
    return tsg.Point(*numbers(coords, label))


def vector(tsg, coords, label: str = "vector"):
    values = numbers(coords, label)
    if not any(values):
        raise ValueError(f"{label} must not be zero.")
    return tsg.Vector(*values)


def across(first, second) -> bool:
    """Whether two directions, given as [x, y, z], are not on one line."""
    product = [first[1] * second[2] - first[2] * second[1],
               first[2] * second[0] - first[0] * second[2],
               first[0] * second[1] - first[1] * second[0]]
    return any(abs(value) > 1e-9 for value in product)


def net_list(item_type, items):
    """A .NET list; Tekla does not take a Python one."""
    from System.Collections.Generic import List as NetList
    result = NetList[item_type]()
    for item in items:
        result.Add(item)
    return result


def find(tekla, text, label: str, *kinds):
    """
    The model object with this GUID, if it is of one of the kinds.

    A GUID can belong to anything in the model, so every tool says what it
    expects before it changes or deletes what it found.
    """
    if not text:
        raise ValueError(f"{label} is required.")
    obj = tekla.select_object_by_guid(text)
    if not isinstance(obj, kinds):
        wanted = " or ".join(kind.__name__ for kind in kinds)
        raise ValueError(f"{label} {text} is a {type(obj).__name__}, not a {wanted}.")
    return obj


def find_all(tekla, texts, label: str, *kinds) -> List:
    """As find, for a list of GUIDs. Nothing is returned unless all are good."""
    if not texts:
        raise ValueError(f"{label} is required.")
    return [find(tekla, text, label, *kinds) for text in texts]


@contextmanager
def all_or_nothing(tekla):
    """
    Work in model coordinates and keep everything that is made, or none of it.

    Objects put in the list this gives are deleted again if the block fails.
    """
    made = []
    with tekla._model_coordinates():
        try:
            yield made
            tekla.model.CommitChanges()
        except Exception:
            for obj in reversed(made):
                obj.Delete()
            tekla.model.CommitChanges()
            raise


def insert(made: List, obj, what: str):
    """Insert an object and note it, so all_or_nothing can take it out again."""
    if not obj.Insert():
        raise TeklaAPIError(f"Tekla did not create the {what}. Nothing was kept.")
    made.append(obj)
    return obj


def check_body(part, what: str, why: str) -> None:
    """Tekla reports success for parts it cannot build, so look for the body."""
    if not part.GetSolid().IsValid():
        raise TeklaAPIError(f"Tekla has no body for the {what}. {why} Nothing was kept.")


def catalog_names(tekla, profile, material) -> Dict[str, Any]:
    """The profile (if given) and material as the catalogs spell them."""
    profiles, prefixes, materials = tekla._catalog_names()
    found = tekla._profile_name(str(profile), profiles, prefixes) if profile else None
    if profile and not found:
        raise ValueError(f"Unknown profile: {profile!r}. Nothing was created.")
    if str(material).upper() not in materials:
        raise ValueError(f"Unknown material: {material!r}. Give one from the material "
                         "catalog. Nothing was created.")
    return {"profile": found, "material": materials[str(material).upper()]}
