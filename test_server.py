"""Tests that run without Tekla: fake modules stand in for it."""
import os
import sys
from types import ModuleType
from unittest.mock import MagicMock, patch

import clr
import pytest


class FakePart:
    def __init__(self, name, profile, weight):
        self.Name = name
        self.Profile = MagicMock(ProfileString=profile)
        self.Material = MagicMock(MaterialString="S355JR")
        self.Identifier = name
        self.weight = weight

    def GetReportProperty(self, key, default):
        return True, self.weight


def fake_module(name, **contents):
    module = ModuleType(name)
    module.__dict__.update(contents)
    sys.modules[name] = module


# These must be in place before server.py is imported
fake_module("Tekla")
fake_module("Tekla.Structures")
fake_module("Tekla.Structures.Catalogs",
            LibraryProfileItem=MagicMock(), MaterialItem=MagicMock())
fake_module("Tekla.Structures.Geometry3d", Point=MagicMock())
fake_module("Tekla.Structures.Model", Beam=MagicMock(), Model=MagicMock(),
            Part=FakePart, TransformationPlane=MagicMock())

# The real clr stays; it is only stopped from looking for Tekla's DLLs
with patch.object(clr, "AddReference"):
    import server


@pytest.fixture
def model(monkeypatch, tmp_path):
    """A fake open model holding two parts."""
    fake = MagicMock()
    fake.GetModelObjectSelector().GetAllObjects.return_value = [
        FakePart("COLUMN", "ISHB300", 500.0),
        FakePart("BEAM", "ISMB300", 276.0),
    ]
    fake.GetInfo().ModelPath = str(tmp_path)
    fake.GetGUIDByIdentifier.side_effect = lambda identifier: f"guid-{identifier}"
    monkeypatch.setattr(server, "connect", lambda: fake)
    monkeypatch.setattr(server, "Beam", MagicMock())
    return fake


def test_filter_ignores_case(model):
    result = server.list_parts(profile="ishb")
    assert result["total"] == 1
    assert result["parts"][0]["name"] == "COLUMN"


def test_preview_creates_nothing(model):
    result = server.create_beam([0, 0, 0], [6000, 0, 0], "ISMB300")
    assert result["created"] is False
    server.Beam.assert_not_called()
    model.CommitChanges.assert_not_called()


def test_rejects_beam_of_zero_length(model):
    with pytest.raises(server.ToolError):
        server.create_beam([0, 0, 0], [0, 0, 0], "ISMB300")


def test_export_does_not_overwrite(model):
    assert server.export_csv()["total_weight_kg"] == 776.0
    with pytest.raises(server.ToolError):
        server.export_csv()


def test_export_stays_in_exports_folder(model, tmp_path):
    result = server.export_csv("../../outside.csv")
    assert result["path"] == os.path.join(str(tmp_path), "Exports", "outside.csv")