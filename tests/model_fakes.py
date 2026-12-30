"""A stand-in for the connection to Tekla whose objects have types, as real ones do."""
from contextlib import nullcontext
from itertools import count
from unittest.mock import MagicMock

numbers = count(1)


class ModelObject(MagicMock):
    """Records what happens to it. Everything Tekla could answer is a yes at first."""

    def __new__(cls, *args, **kwargs):
        return super().__new__(cls)

    def __init__(self, *args, **kwargs):
        super().__init__()
        self.made_with = args
        name = f"{type(self).__name__.lower()}-{next(numbers)}"
        self.Identifier.GUID.ToString.return_value = name
        self.Name = name
        for answer in (self.Insert, self.Modify, self.Delete,
                       self.GetSolid.return_value.IsValid, self.IsGeometryValid):
            answer.return_value = True
        self.GetNumberOfRebars.return_value = 1
        solid = self.GetSolid.return_value
        solid.MinimumPoint = MagicMock(X=0.0, Y=0.0, Z=0.0)
        solid.MaximumPoint = MagicMock(X=1000.0, Y=1000.0, Z=1000.0)

    def _get_child_mock(self, **kwargs):
        return MagicMock(**kwargs)


def _kinds(base, *names):
    return {name: type(name, (base,), {}) for name in names}


def fake_tekla():
    """
    A mock with real classes in TSM. New objects are kept in ``created``, and
    those from ``add`` are found again by their GUID.
    """
    tekla = MagicMock()
    kinds = _kinds(ModelObject, "Part", "Load", "LoadGroup", "ReferenceModel", "Task", "PourUnit",
                   "PourBreak", "BoltArray", "BoltCircle", "BoltXYList", "Weld", "PolygonWeld",
                   "Fitting", "CutPlane", "EdgeChamfer", "SurfaceTreatment", "SingleRebar",
                   "RebarGroup", "RebarMesh", "RebarStrand", "RebarSet", "RebarSplice",
                   "ControlLine", "ControlPlane", "ControlCircle", "ControlArc", "ControlPoint",
                   "TaskWorktype", "TaskDependency")
    kinds |= _kinds(kinds["Part"], "Beam", "PolyBeam", "ContourPlate", "LoftedPlate",
                    "SpiralBeam", "Brep")
    kinds |= _kinds(kinds["Load"], "LoadPoint", "LoadLine", "LoadArea", "LoadUniform",
                    "LoadTemperature")
    kinds["ModelObject"] = type("ModelObject", (ModelObject,), {})
    for owner, enum in (("ModelObject", "ModelObjectEnum"), ("LoadGroup", "LoadGroupType"),
                        ("LoadGroup", "LoadGroupDirection"), ("RebarMesh", "RebarMeshTypeEnum"),
                        ("RebarMesh", "RebarMeshSpacingMethodEnum"),
                        ("TaskDependency", "DependencyTypeEnum")):
        setattr(kinds[owner], enum, MagicMock())
    for name, kind in kinds.items():
        setattr(tekla.TSM, name, kind)

    known = {}

    def add(kind, **values):
        obj = kinds[kind]()
        for name, value in values.items():
            setattr(obj, name, value)
        known[obj.Identifier.GUID.ToString()] = obj
        return obj

    def find(guid):
        if guid not in known:
            raise ValueError(f"No model object found for GUID {guid!r}.")
        return known[guid]

    tekla.add = add
    tekla.select_object_by_guid.side_effect = find
    tekla._model_coordinates.side_effect = nullcontext
    tekla._read_all.side_effect = list
    tekla._catalog_names.return_value = (
        {"HEA300": "HEA300"}, {"PL"}, {"S355JR": "S355JR"})
    tekla._profile_name.side_effect = lambda name, profiles, prefixes: (
        profiles.get(name.upper()) or (name if name.startswith("PL") else None))
    for maker in (tekla.TSG.Point, tekla.TSG.Vector):
        maker.side_effect = lambda x, y, z: MagicMock(X=x, Y=y, Z=z)
    return tekla


def guid(obj):
    return obj.Identifier.GUID.ToString()


def refusing(tekla, kind, method="Insert"):
    """Make every new object of a kind answer no to a method."""
    original = getattr(tekla.TSM, kind)

    class Refusing(original):
        def __init__(self, *args, **kwargs):
            super().__init__(*args, **kwargs)
            getattr(self, method).return_value = False

    Refusing.__name__ = kind
    setattr(tekla.TSM, kind, Refusing)


def recorded(tekla, kind):
    """The list that every object of a kind is added to when it is made."""
    original, made = getattr(tekla.TSM, kind), []

    class Recorded(original):
        def __init__(self, *args, **kwargs):
            super().__init__(*args, **kwargs)
            made.append(self)

    Recorded.__name__ = kind
    setattr(tekla.TSM, kind, Recorded)
    return made
