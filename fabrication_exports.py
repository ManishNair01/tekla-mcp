"""Native Tekla fabrication and model exports: NC, MIS and DGNv8.

IFC is written by export_to_ifc. Everything goes into the model's ``Exports``
folder, and nothing counts as exported until the files are really there.
"""
import os
from datetime import datetime
from typing import Any, Dict, Optional

import exporters
from errors import TeklaAPIError

FORMATS = ("nc", "mis", "dgn")
MIS_TYPES = {
    "dstv": "DSTV",
    "kiss": "KISS",
    "eje": "EJE",
    "epc": "EPC",
    "steel2000": "STEEL2000",
}
BASE_POINT_MODES = {
    "global": "GLOBAL",
    "work_plane": "WORK_PLANE",
    "base_point": "BASE_POINT",
}


def _nc_folder(export_dir: str, name: Optional[str], overwrite: bool) -> str:
    """An empty folder inside export_dir, or one that may be written over."""
    name = name or datetime.now().strftime("NC_%Y%m%d_%H%M%S")
    folder = os.path.abspath(os.path.join(export_dir, name))
    root = os.path.normcase(os.path.realpath(export_dir)) + os.sep
    if not os.path.normcase(os.path.realpath(folder)).startswith(root):
        raise ValueError(f"Exports are only saved inside {export_dir}.")
    if os.path.isfile(folder):
        raise ValueError(f"{folder} is a file; nc needs the name of a folder.")
    if not overwrite and os.path.isdir(folder) and os.listdir(folder):
        raise ValueError(f"{folder} already has files in it. Choose another name or set "
                         "overwrite to true.")
    os.makedirs(folder, exist_ok=True)
    return folder


def _nc_settings(tekla, name: str) -> str:
    """The NC settings with this name, spelled as Tekla has them."""
    files = tekla.TS.TeklaStructuresFiles(tekla.get_model_info()["path"])
    known = {str(item).casefold(): str(item)
             for item in files.GetMultiDirectoryFileList("ncfs", False)}
    if name.casefold() not in known:
        raise ValueError(f"No NC settings {name!r}. There are: "
                         f"{', '.join(sorted(known.values())) or 'none'}.")
    return known[name.casefold()]


def _written(folder: str) -> Dict[str, int]:
    """When each file in a folder and below it was written."""
    return {path: os.stat(path).st_mtime_ns
            for top, _, names in os.walk(folder)
            for path in (os.path.join(top, name) for name in names)}


def export_fabrication_and_model(tekla, args: Dict[str, Any]) -> Dict[str, Any]:
    """Run native Tekla NC, MIS or DGNv8 exports."""
    fmt = str(args.get("format", "")).strip().lower()
    if fmt not in FORMATS:
        raise ValueError(f"Unknown format: {fmt!r}. Use one of: {', '.join(FORMATS)}.")
    mis_key = str(args.get("mis_type", "kiss")).strip().lower()
    if mis_key not in MIS_TYPES:
        raise ValueError(f"Unknown mis_type: {mis_key!r}. Use one of: {', '.join(MIS_TYPES)}.")
    base_point = str(args.get("base_point_mode", "global")).strip().lower()
    if base_point not in BASE_POINT_MODES:
        raise ValueError(f"Unknown base_point_mode: {base_point!r}. "
                         f"Use one of: {', '.join(BASE_POINT_MODES)}.")
    base_point_guid = str(args.get("base_point_guid") or "")
    if base_point == "base_point" and not base_point_guid:
        raise ValueError("base_point_mode base_point requires base_point_guid.")

    whole_model = bool(args.get("whole_model", False))
    overwrite = bool(args.get("overwrite", False))
    file_path = args.get("file_path")
    if not whole_model and not tekla.get_selected_objects():
        raise ValueError("Select objects in Tekla first, or set whole_model=true.")
    export_dir = os.path.join(tekla.get_model_info()["path"], "Exports")
    tso = tekla.TSO.Operation
    result = {"format": fmt, "whole_model": whole_model}

    if fmt == "nc":
        settings = _nc_settings(tekla, str(args.get("nc_settings") or "DSTV"))
        folder = _nc_folder(export_dir, file_path, overwrite)
        before = _written(folder)
        create = tso.CreateNCFilesFromAll if whole_model else tso.CreateNCFilesFromSelected
        accepted = create(settings, folder + os.sep)    # Tekla only adds the file name to it
        files = [path for path, time in _written(folder).items() if before.get(path) != time]
        if not accepted or not files:
            if not os.listdir(folder):
                os.rmdir(folder)
            raise TeklaAPIError(f"Tekla wrote no NC files with the settings {settings!r}. The "
                                "parts must be numbered (run_numbering), and the settings must "
                                "take in those profiles.")
        return {**result, "folder": folder, "settings": settings, "files": len(files)}

    if fmt == "mis":
        # Tekla adds .kss or .eje itself if the name does not end in it
        extension = {"kiss": ".kss", "eje": ".eje", "epc": ".epc"}.get(mis_key, ".mis")
        path = exporters.resolve_export_path(file_path, export_dir, f"mis_{mis_key}", extension,
                                             overwrite)
        kind = getattr(tso.MISExportTypeEnum, MIS_TYPES[mis_key])
        create = tso.CreateMISFileFromAll if whole_model else tso.CreateMISFileFromSelected
        result["mis_type"] = mis_key

        def export():
            return create(kind, path)
        hint = "The parts must be numbered (run_numbering)."
    else:
        path = exporters.resolve_export_path(file_path, export_dir, "model_dgn", ".dgn", overwrite)
        folder, filename = os.path.split(path)
        origin = getattr(tso.ExportBasePoint, BASE_POINT_MODES[base_point])

        def export():
            return tso.CreateDGNv8Export(filename, folder, origin, base_point_guid,
                                        "ByObjectClass", "__Name__", not whole_model)
        hint = "See Tekla's session history log."

    before = _written(os.path.dirname(path)).get(path)
    accepted = export()
    if not accepted or _written(os.path.dirname(path)).get(path) in (None, before):
        raise TeklaAPIError(f"Tekla did not write {path}. {hint}")
    if not os.path.getsize(path):    # EPC does this and still reports success
        os.remove(path)
        raise TeklaAPIError(f"Tekla wrote an empty file, so nothing was kept. {hint}")
    return {**result, "path": path, "bytes": os.path.getsize(path)}
