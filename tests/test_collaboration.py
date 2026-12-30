"""Tests for collaboration.py."""
from types import SimpleNamespace
from unittest.mock import MagicMock

import pytest

import collaboration
from errors import TeklaAPIError
from model_fakes import fake_tekla, guid


@pytest.fixture
def tekla(tmp_path):
    tekla = fake_tekla()
    tekla.get_model_info.return_value = {"name": "M", "path": str(tmp_path)}
    tekla.model.GetModelObjectSelector.return_value.GetAllObjectsWithType.return_value = []
    return tekla


def _run(tekla, action, **args):
    return collaboration.manage_reference_models(tekla, {"action": action, **args})


def test_insert_needs_a_file_that_is_not_there_yet(tekla, tmp_path):
    with pytest.raises(ValueError, match="no file"):
        _run(tekla, "insert", path=str(tmp_path / "arch.ifc"))
    (tmp_path / "arch.ifc").write_text("x")
    assert _run(tekla, "insert", path=str(tmp_path / "arch.ifc"))["reference_model"]["guid"]

    # Tekla may keep the name relative to the model folder
    placed = tekla.add("ReferenceModel", Filename=r".\arch.ifc")
    selector = tekla.model.GetModelObjectSelector.return_value
    selector.GetAllObjectsWithType.return_value = [placed]
    with pytest.raises(ValueError, match="already"):
        _run(tekla, "insert", path=str(tmp_path / "arch.ifc"))


def test_positions_are_model_coordinates(tekla):
    ref = tekla.add("ReferenceModel")
    _run(tekla, "modify", guid=guid(ref), position=[1, 2, 3])
    tekla._model_coordinates.assert_called()
    assert ref.Position.Z == 3.0
    with pytest.raises(ValueError, match="requires position"):
        _run(tekla, "modify", guid=guid(ref))


def test_delete_asks_first_and_only_takes_reference_models(tekla):
    ref, beam = tekla.add("ReferenceModel"), tekla.add("Beam")
    assert _run(tekla, "delete", guid=guid(ref))["deleted"] is False
    ref.Delete.assert_not_called()
    assert _run(tekla, "delete", guid=guid(ref), confirm=True)["deleted"] is True
    with pytest.raises(ValueError, match="not a ReferenceModel"):
        _run(tekla, "delete", guid=guid(beam), confirm=True)


def test_refresh_tells_unchanged_from_missing(tekla, tmp_path):
    ref = tekla.add("ReferenceModel", Filename="arch.ifc")
    with pytest.raises(ValueError, match="gone"):
        _run(tekla, "refresh", guid=guid(ref))
    (tmp_path / "arch.ifc").write_text("x")
    ref.RefreshFile.return_value = False
    assert _run(tekla, "refresh", guid=guid(ref))["changed"] is False


def test_revisions(tekla):
    time = MagicMock(ToString=MagicMock(return_value="2026-06-01 10:00"))
    revision = SimpleNamespace(Id=4, FileName="a.ifc", Time=time, IsCurrentRevision=True)
    ref = tekla.add("ReferenceModel")
    ref.GetRevisions.return_value = [revision]
    assert _run(tekla, "list_revisions", guid=guid(ref))["revisions"][0]["revision_id"] == 4
    _run(tekla, "set_revision", guid=guid(ref), revision_id=4)
    ref.SetAsCurrentRevision.assert_called_once_with(revision)
    with pytest.raises(ValueError, match="There are: 4"):
        _run(tekla, "set_revision", guid=guid(ref), revision_id=5)


def test_point_clouds_attach_and_detach_confirm(tekla, tmp_path):
    scan = tmp_path / "scan.e57"
    scan.touch()
    cloud = tekla.TSM.PointCloud.return_value
    cloud.Guid = "pc1"
    cloud.Name = "Scan"
    cloud.OriginalPath = "C:\\scan.e57"
    cloud.Scale = 1.0
    cloud.OffsetX = cloud.OffsetY = cloud.OffsetZ = cloud.RotationZ = 0.0
    cloud.Attach.return_value = cloud.Detach.return_value = True
    cloud.AttachComplete.return_value = False
    tekla.TSM.PointCloud.GetPointClouds.return_value = [cloud]

    attached = collaboration.manage_point_clouds(
        tekla, {"action": "attach", "path": str(scan)})
    assert (attached["point_cloud"]["guid"], attached["ready"]) == ("pc1", False)

    with pytest.raises(ValueError, match="There is no file"):
        collaboration.manage_point_clouds(tekla, {"action": "attach", "path": "gone.e57"})

    args = {"action": "detach", "guid": "pc1"}
    assert collaboration.manage_point_clouds(tekla, args)["detached"] is False
    cloud.Detach.assert_not_called()
    assert collaboration.manage_point_clouds(tekla, {**args, "confirm": True})["detached"] is True


def _task(code="OK", details="", data=()):
    task = MagicMock()
    task.GetAwaiter.return_value.GetResult.return_value = SimpleNamespace(
        Code=code, ErrorDetails=details, Notifications=[], Data=data)
    return task


def test_sharing_status_says_why_it_failed():
    tekla = fake_tekla()
    handler = tekla.TSM.ModelSharingHandler.return_value
    handler.GetModelsAsync.return_value = _task(data=[1])
    handler.GetUpdatesAsync.return_value = _task("MODEL_NOT_SHARED")
    status = collaboration.manage_model_sharing(tekla, {"action": "status"})
    assert status == {"shared_models": 1, "pending_updates": None,
                      "pending_updates_error": "MODEL_NOT_SHARED"}


@pytest.mark.parametrize("action, method", [
    ("read_in", "ReadInAsync"), ("write_out", "WriteOutAsync"),
    ("create_baseline", "CreateBaselineAsync"), ("reserve_write_out", "ReserveNextWriteOutAsync"),
    ("release_write_out", "ReleaseNextWriteOutAsync")])
def test_every_sharing_change_asks_first(action, method):
    tekla = fake_tekla()
    call = getattr(tekla.TSM.ModelSharingHandler.return_value, method)
    args = {"action": action, "comment": "sync"}
    assert collaboration.manage_model_sharing(tekla, args)["executed"] is False
    call.assert_not_called()
    call.return_value = _task()
    assert collaboration.manage_model_sharing(tekla, {**args, "confirm": True})["succeeded"]
    call.return_value = _task("CANCELLED", "by the user")
    with pytest.raises(TeklaAPIError, match="CANCELLED by the user"):
        collaboration.manage_model_sharing(tekla, {**args, "confirm": True})
