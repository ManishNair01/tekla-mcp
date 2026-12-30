"""Tests for fabrication_exports.py."""
import os
from unittest.mock import MagicMock

import pytest

from errors import TeklaAPIError
from fabrication_exports import export_fabrication_and_model as export


def _write(*parts):
    with open(os.path.join(*parts), "w") as handle:
        handle.write("x")
    return True


@pytest.fixture
def tekla(tmp_path):
    tekla = MagicMock()
    tekla.get_model_info.return_value = {"name": "M", "path": str(tmp_path)}
    op = tekla.TSO.Operation
    op.CreateNCFilesFromAll.side_effect = lambda settings, folder: _write(folder + "P1.nc1")
    op.CreateMISFileFromSelected.side_effect = lambda kind, path: _write(path)
    op.CreateDGNv8Export.side_effect = lambda name, folder, *rest: _write(folder, name)
    tekla.TS.TeklaStructuresFiles.return_value.GetMultiDirectoryFileList.return_value = [
        "DSTV", "Plate NC"]
    return tekla


def test_every_format_reports_what_was_written(tekla):
    assert export(tekla, {"format": "nc", "whole_model": True})["files"] == 1
    mis = export(tekla, {"format": "mis", "file_path": "parts.kss"})
    assert mis["path"].endswith("parts.kss")
    assert export(tekla, {"format": "dgn", "whole_model": True})["path"].endswith(".dgn")


@pytest.mark.parametrize("fmt, method", [
    ("nc", "CreateNCFilesFromAll"), ("mis", "CreateMISFileFromAll"),
    ("dgn", "CreateDGNv8Export")])
def test_yes_without_a_file_is_a_failure(tekla, tmp_path, fmt, method):
    call = getattr(tekla.TSO.Operation, method)
    call.side_effect, call.return_value = None, True
    with pytest.raises(TeklaAPIError, match="wr"):
        export(tekla, {"format": fmt, "whole_model": True})
    assert not os.listdir(tmp_path / "Exports")


def test_an_empty_file_is_a_failure(tekla, tmp_path):
    tekla.TSO.Operation.CreateMISFileFromSelected.side_effect = (
        lambda kind, path: open(path, "w").close() or True)
    with pytest.raises(TeklaAPIError, match="empty"):
        export(tekla, {"format": "mis", "mis_type": "epc"})
    assert not os.listdir(tmp_path / "Exports")


def test_nc_does_not_mix_with_older_files(tekla):
    args = {"format": "nc", "whole_model": True, "file_path": "NC"}
    export(tekla, args)
    with pytest.raises(ValueError, match="already has files"):
        export(tekla, args)


@pytest.mark.parametrize("args, message", [
    ({"format": "nc", "whole_model": True, "file_path": "../outside"}, "Exports"),
    ({"format": "ifc2x3"}, "Unknown format"),
    ({"format": "nc", "whole_model": True, "nc_settings": "standard"}, "DSTV, Plate NC"),
    ({"format": "dgn", "base_point_mode": "base_point"}, "base_point_guid")])
def test_export_refuses(tekla, args, message):
    with pytest.raises(ValueError, match=message):
        export(tekla, args)
