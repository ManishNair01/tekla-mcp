"""The connection to Tekla, and work on the current selection."""
import os
import sys
from contextlib import contextmanager
from typing import Any, Dict, List, Optional

import clr
import System
from System.Collections import ArrayList, Hashtable

from errors import TeklaAPIError, TeklaConnectionError
from operations import PART_FIELDS, Operations, _keys

# The class number used for each kind of element
ELEMENT_CLASSES = {
    "beam": 2,
    "column": 3,
    "slab": 8,
    "connection": 99,
    "cutting_part": 0,
}
FILTER_FIELDS = ("element_type", "name", "profile", "material", "finish", "phase")


@contextmanager
def tekla_call(action: str):
    """Report anything that goes wrong inside the block as a TeklaAPIError."""
    try:
        yield
    except TeklaAPIError:
        raise
    except Exception as error:
        raise TeklaAPIError(f"Could not {action}: {error}") from error


def _same(left: Any, right: Any) -> bool:
    return str(left).strip().casefold() == str(right).strip().casefold()


class TeklaModel(Operations):
    """The model that is open in Tekla Structures."""

    def __init__(self, tekla_bin: str):
        self._load_api(tekla_bin)
        self.model = self.TSM.Model()
        if not self.model.GetConnectionStatus():
            raise TeklaConnectionError("Open a model in Tekla Structures first.")

    def _load_api(self, tekla_bin: str) -> None:
        """Make Tekla's .NET namespaces available as attributes."""
        if not os.path.isdir(tekla_bin):
            raise TeklaConnectionError(f"Tekla was not found at {tekla_bin}.")
        # Tekla 2026 keeps some DLLs one folder down
        for folder in (tekla_bin, os.path.join(tekla_bin, "Net48Runtime")):
            if folder not in sys.path:
                sys.path.append(folder)
        for library in ("", ".Model", ".Drawing", ".Catalogs", ".Analysis"):
            clr.AddReference("Tekla.Structures" + library)

        import Tekla.Structures as structures
        import Tekla.Structures.Analysis as analysis
        import Tekla.Structures.Catalogs as catalogs
        import Tekla.Structures.Drawing as drawing
        import Tekla.Structures.Geometry3d as geometry
        import Tekla.Structures.Model as model
        import Tekla.Structures.Model.History as history
        import Tekla.Structures.Model.Operations as operations

        self.TS, self.TSA, self.TSC, self.TSD = structures, analysis, catalogs, drawing
        self.TSG, self.TSH, self.TSM, self.TSO = geometry, history, model, operations

    def get_model_info(self) -> Dict[str, str]:
        with tekla_call("read the model details"):
            info = self.model.GetInfo()
            return {"name": info.ModelName, "path": info.ModelPath}

    # ---- selection

    def get_selected_objects(self) -> List:
        with tekla_call("read the selection"):
            return list(self.TSM.UI.ModelObjectSelector().GetSelectedObjects())

    def select_objects(self, objects: List) -> bool:
        with tekla_call("change the selection"):
            chosen = ArrayList()  # Tekla does not take a Python list
            for item in objects:
                chosen.Add(item)
            if not self.TSM.UI.ModelObjectSelector().Select(chosen):
                raise TeklaAPIError("Tekla did not accept the selection.")
            return True

    def select_object_by_guid(self, guid_str: str):
        """Return the model object for a GUID string, or raise ValueError."""
        try:
            identifier = self.TS.Identifier(System.Guid(str(guid_str).strip()))
        except Exception:
            raise ValueError(f"Not a valid GUID: {guid_str!r}")
        with tekla_call(f"find object {guid_str}"):
            obj = self.model.SelectModelObject(identifier)
        if obj is None:
            raise ValueError(f"No model object found for GUID {guid_str!r}.")
        return obj

    def select_by_guid(self, guids: List[str]) -> int:
        """Select the objects with these GUIDs and return how many were found."""
        wanted = []
        for text in guids:  # read them all first, so a typo changes nothing
            try:
                wanted.append(self.TS.Identifier(System.Guid(text)))
            except System.FormatException:
                raise ValueError(f"Not a valid GUID: {text!r}")

        with tekla_call("select by GUID"):
            found = [item for item in map(self.model.SelectModelObject, wanted)
                     if item is not None]
            if found:
                self.select_objects(found)
            return len(found)

    def select_by_filter(self, criteria: Dict[str, Any]) -> int:
        """
        Select the parts that meet every criterion, ignoring case.

        The selection is left alone if nothing matches.
        """
        wanted = {key: value for key, value in criteria.items() if value is not None}
        if not wanted:
            # An empty filter would select the whole model
            raise ValueError("Give at least one filter criterion.")
        unknown = sorted(set(wanted) - set(FILTER_FIELDS))
        if unknown:
            raise ValueError(f"Unknown filter criterion: {', '.join(unknown)}.")
        if "element_type" in wanted:
            kind = str(wanted.pop("element_type")).strip().casefold()
            if kind not in ELEMENT_CLASSES:
                raise ValueError(f"Unknown element type {kind!r}. "
                                 f"Use one of: {', '.join(ELEMENT_CLASSES)}.")
            wanted["tekla_class"] = ELEMENT_CLASSES[kind]

        with tekla_call("select by filter"):
            matches = [item for item in self.model.GetModelObjectSelector().GetAllObjects()
                       if self._meets(item, wanted)]
            if matches:
                self.select_objects(matches)
            return len(matches)

    def _meets(self, item, wanted: Dict[str, Any]) -> bool:
        if not isinstance(item, self.TSM.Part):
            return False
        for field, value in wanted.items():
            if field == "phase":
                found, phase = item.GetPhase(None)  # .NET out parameter
                actual = phase.PhaseNumber if found else None
            else:
                actual = PART_FIELDS[field](item)
            if not _same(actual, value):
                return False
        return True

    # ---- properties

    def part_properties(self, item) -> Dict[str, Any]:
        """The main details of one object; None where it has no such thing."""
        with tekla_call("read properties"):
            start = getattr(item, "StartPoint", None)
            weight = self._report(item, "WEIGHT", 0.0)
            return {
                "guid": item.Identifier.GUID.ToString(),
                "name": getattr(item, "Name", None),
                "profile": getattr(getattr(item, "Profile", None), "ProfileString", None),
                "material": getattr(getattr(item, "Material", None), "MaterialString", None),
                "finish": getattr(item, "Finish", None),
                "class": getattr(item, "Class", None),
                "start_point": None if start is None else
                [round(start.X, 1), round(start.Y, 1), round(start.Z, 1)],
                "weight_kg": None if weight is None else round(weight, 2),
            }

    def get_user_defined_attributes(self, item) -> Dict[str, Any]:
        with tekla_call("read custom attributes"):
            _, table = item.GetAllUserProperties(Hashtable())  # .NET ref parameter
            return {str(key): table[key] for key in _keys(table)}

    def set_user_defined_attribute(self, item, name: str, value: Any,
                                   keep_existing: bool = False) -> Optional[bool]:
        """True if written, False if Tekla refused, None if the old value was kept."""
        with tekla_call(f"set {name}"):
            if keep_existing:
                old = self.get_user_defined_attributes(item).get(name)
                if old is not None and old != "":  # zero counts as a value
                    return None
            if not item.SetUserProperty(name, value):
                return False
            item.Modify()
            self.model.CommitChanges()
            return True

    # ---- components

    def insert_detail(self, part, number: int, name: str, at: str = "start",
                      attributes_file: Optional[str] = None,
                      attributes: Optional[Dict[str, Any]] = None) -> Optional[Dict[str, Any]]:
        """
        Put a one-part component on the start or end of a beam or column.

        Returns its status and how many objects it built, or None (and leaves
        nothing behind) if it built nothing.
        """
        ends = {"start": "StartPoint", "end": "EndPoint"}
        if at not in ends:
            raise ValueError("'at' must be 'start' or 'end'.")
        point = getattr(part, ends[at], None)
        if point is None:
            raise ValueError("Details go on a beam or column; this object has no ends.")
        # Tekla silently uses its defaults for a setting that does not exist
        if attributes_file and not self._setting_exists(number, attributes_file):
            raise ValueError(f"There is no setting {attributes_file!r} for component "
                             f"{number}. Nothing was changed.")

        with tekla_call(f"insert component {number}"):
            detail = self.TSM.Detail()
            detail.Number, detail.Name = number, name
            if attributes_file:
                detail.LoadAttributesFromFile(attributes_file)
            for key, value in (attributes or {}).items():
                detail.SetAttribute(key, value)
            detail.SetPrimaryObject(part)
            detail.SetReferencePoint(point)
            if not detail.Insert():
                return None
            self.model.CommitChanges()
            detail.Select()  # reads back the status Tekla gave it

            # A wrong number can leave nothing but control points
            built = [child for child in self._read_all(detail.GetChildren())
                     if not isinstance(child, self.TSM.ControlPoint)]
            if not built:
                detail.Delete()
                self.model.CommitChanges()
                return None
            status = str(detail.Status).replace("STATUS_", "").lower()
            return {"status": status, "built": len(built)}

    def remove_components(self, parts: List, name: Optional[str] = None,
                          number: Optional[int] = None):
        """
        Delete the components on these parts that match the name and number.

        Returns how many were deleted and a description of those that did not match.
        """
        if not name and number is None:
            raise ValueError("Give a component name or a component number.")

        with tekla_call("remove components"):
            components = {component.Identifier.ID: component
                          for part in parts if hasattr(part, "GetComponents")
                          for component in self._read_all(part.GetComponents())}
            removed, others = 0, []
            for component in components.values():
                matches = ((not name or _same(component.Name, name))
                           and (number is None or component.Number == number))
                if not matches:
                    others.append(f"{component.Number} '{component.Name}'")
                elif component.Delete():
                    removed += 1
            if removed:
                self.model.CommitChanges()
            return removed, others
