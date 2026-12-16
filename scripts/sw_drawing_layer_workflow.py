"""File-scoped entry point for the shared drawing layer and CAD export core."""

import hashlib
import os
from pathlib import Path
import shutil
from tempfile import TemporaryDirectory
from uuid import uuid4

from scripts.sw_connect import activate_document, get_com_member as com, save_document
from scripts.sw_drawing_layers import (
    CAD_MAP, BendExportMatchError, correct_dxf_export, export_mapped, inspect,
    load_config, normalize_existing, optimize_template,
)
from scripts.sw_session import SolidWorksSession


def _drawing_refs(drawing):
    rows = tuple(com(drawing, "GetDependencies2", False, True, False) or ())
    if len(rows) % 2 or any(not Path(path).is_file() for path in rows[1::2]):
        raise RuntimeError("Drawing has unresolved model references")
    return {str(Path(path).resolve()).casefold() for path in rows[1::2]}


def _new_output(path, extensions):
    path = Path(os.path.abspath(path))
    if path.suffix.casefold() not in extensions or os.path.lexists(path):
        raise ValueError(f"Specify a new output file with one of these extensions: {sorted(extensions)}")
    return path


def _is_flat_view(view):
    from pythoncom import VT_ARRAY, VT_BSTR
    from win32com.client import VARIANT

    from scripts.sw_assembly import iter_feature_tree

    if com(view, "IsFlatPatternView"):
        return True
    model = com(view, "ReferencedDocument")
    if model is None or com(model, "GetType") != 1:
        return False
    configuration = com(view, "ReferencedConfiguration")
    for feature, _ in iter_feature_tree(model):
        if com(feature, "GetTypeName2") == "FlatPattern":
            states = com(feature, "IsSuppressed2", 3, VARIANT(VT_ARRAY | VT_BSTR, (configuration,)))
            if not states:
                raise RuntimeError(f"Could not verify the FlatPattern state in {configuration}")
            if not states[0]:
                return True
    return False


def _paper_bends(drawing):
    from scripts.sw_drawing_flat_existing import _projection, _read_bend_lines

    if len(com(drawing, "GetSheetNames") or ()) != 1:
        raise ValueError("Standardized CAD export currently requires a single-sheet drawing")
    sheet = com(drawing, "GetCurrentSheet")
    properties = com(sheet, "GetProperties2")
    scale = properties[2] / properties[3]
    ext = com(drawing, "Extension")
    bends = []
    if com(ext, "GetUserPreferenceToggle", 771, 0):
        view = com(com(drawing, "GetFirstView"), "GetNextView")
        while view is not None:
            if _is_flat_view(view):
                transform = com(com(view, "ModelToViewTransform"), "ArrayData")
                view_scale = com(view, "ScaleDecimal")
                for edge in _read_bend_lines(view, _projection(view)):
                    bends.append(tuple(tuple(view_scale * anchor.xy[i] + 1000 * transform[9 + i] for i in (0, 1))
                                       for anchor in (edge.start, edge.end)))
            view = com(view, "GetNextView")
    return bends, scale


def _export_standard_dxf(drawing, sw, folder, config):
    raw, corrected = folder / "native.dxf", folder / "standard.dxf"
    bends, scale = _paper_bends(drawing)
    export_mapped(drawing, sw, raw, CAD_MAP)
    # SolidWorks may write sheet units or rescale view geometry to 1:1.
    # Every native bend must uniquely match the emitted geometry.
    candidates = dict.fromkeys((1 / scale, 1.0) if bends else (1.0,))
    successful = []
    failure = None
    for i, multiplier in enumerate(candidates):
        trial = folder / f"checked-{i}.dxf"
        coordinates = [tuple(tuple(value * multiplier for value in point) for point in bend)
                       for bend in bends]
        try:
            evidence = correct_dxf_export(raw, trial, config, bends_dxf=coordinates,
                                          width_roles=config["layers"])
        except BendExportMatchError as error:
            failure = error
            continue
        successful.append((trial, evidence, multiplier))
    if not successful:
        raise RuntimeError(f"Native bend export could not be verified: {failure}") from failure
    if len(successful) > 1 and successful[0][1]["bend_matches"] != successful[1][1]["bend_matches"]:
        raise RuntimeError("Native bend export scale is ambiguous")
    selected, evidence, multiplier = successful[0]
    selected.rename(corrected)
    return corrected, {**evidence, "bend_count": len(bends), "paper_to_dxf_scale": multiplier}


def drawing_layer_operation(action, source, destination, *, font_aliases=None):
    """Operate on one saved file. Only publish verified results to a new path."""
    suffixes = {"normalize_drawing": {".slddrw"}, "optimize_template": {".drwdot"},
                "export_cad": {".dxf", ".dwg"}}
    if action not in suffixes:
        raise ValueError("Unknown drawing layer operation")
    destination = _new_output(destination, suffixes[action])
    source = Path(source).resolve(strict=True)
    if not source.is_file() or source.suffix.casefold() != (".drwdot" if action == "optimize_template" else ".slddrw"):
        raise ValueError("Expected a saved SLDDRW or, for template optimization, DRWDOT")
    wants_dwg = action == "export_cad" and destination.suffix.casefold() == ".dwg"
    if wants_dwg:
        from scripts.sw_drawing_dwg import find_converter

        converter = find_converter()
        if converter is None:
            return {"status": "blocked", "error_code": "DRAWING_DWG_CONVERTER_UNAVAILABLE",
                    "message": "可先导出标准 DXF。标准 DWG 需要可用的可选转换环境。"}
    else:
        if font_aliases:
            raise ValueError("DWG conversion options are only applicable when exporting DWG")
    config = load_config()
    digest = hashlib.sha256(source.read_bytes()).hexdigest()
    with SolidWorksSession(max_documents=12) as session:
        if action == "optimize_template":
            report = optimize_template(session, source, destination, config)
            return {"status": "ok", "output": report["output"], "source_sha256": digest,
                    "layers": sorted(report["reopened"]["layers"]), "retained": report["retained"],
                    "rejected_defaults": report["rejected_defaults"], "reopened": True}
        destination.parent.mkdir(parents=True, exist_ok=True)
        with TemporaryDirectory(dir=destination.parent) as directory:
            folder = Path(directory)
            staged = folder / f"layers-{uuid4().hex}.slddrw"
            if action == "normalize_drawing":
                shutil.copy2(source, staged)
                drawing = activate_document(session.sw, session.open(str(staged), silent=True))
                try:
                    refs = _drawing_refs(drawing)
                    report = normalize_existing(drawing, config)
                    if report["rejected_defaults"]:
                        raise RuntimeError(f"Drawing layer defaults rejected: {report['rejected_defaults']}")
                    if not save_document(drawing):
                        raise RuntimeError("SLDDRW save failed")
                finally:
                    session.close(drawing)
                drawing = session.open(str(staged), read_only=True, silent=True)
                try:
                    reopened = inspect(drawing)
                    if reopened != report["after"] or _drawing_refs(drawing) != refs:
                        raise RuntimeError("Drawing layer settings or references changed on reopen")
                finally:
                    session.close(drawing)
                evidence = {"layers": sorted(reopened["layers"]), "reopened": True,
                            "retained": report["retained"]}
            else:
                # A copy guarantees the run reads the saved state even when the source is open.
                shutil.copy2(source, staged)
                drawing = activate_document(session.sw, session.open(str(staged), read_only=True, silent=True))
                try:
                    _drawing_refs(drawing)
                    if not set(row["name"] for row in config["layers"].values()) <= inspect(drawing)["layers"].keys():
                        raise ValueError("Normalize the drawing layers before standardized export")
                    dxf, evidence = _export_standard_dxf(drawing, session.sw, folder, config)
                finally:
                    session.close(drawing)
                staged = dxf
                if wants_dwg:
                    from scripts.sw_drawing_dwg import convert_dxf_to_dwg

                    staged, evidence["dwg_readback"] = convert_dxf_to_dwg(dxf, converter, font_aliases or {})
            if hashlib.sha256(source.read_bytes()).hexdigest() != digest:
                raise RuntimeError("Source document changed during the operation")
            os.link(staged, destination)
    return {"status": "ok", "output": str(destination), "source_sha256": digest, **evidence}
