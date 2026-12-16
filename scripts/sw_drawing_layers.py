"""Configure native drawing layers on a caller-owned SolidWorks 2025 document."""

import argparse
from contextlib import contextmanager
import hashlib
import json
import math
import os
import shutil
from pathlib import Path
from tempfile import TemporaryDirectory

from scripts.sw_connect import activate_document, get_com_member as com, save_document
from scripts.sw_session import SolidWorksSession

CONFIG = Path(__file__).resolve().parents[1] / "config" / "drawing_layer_standard.json"
CAD_MAP = CONFIG.with_suffix(".map")
# Values from the SolidWorks 2025 swconst type library.
STYLES = {"solid": 0, "dashed": 1, "phantom": 2, "chain": 3, "center": 4}
ITEM_TYPES = {"annotations": 1, "segments": 2, "blocks": 4, "points": 8, "hatches": 16}
OPTIONS = {
    "annotation": 100, "balloon": 101, "datum": 102, "gtol": 103, "note": 104,
    "surface_finish": 105, "weld": 106, "revision_cloud": 107, "general_table": 151,
    "bom": 152, "hole_table": 153, "revision_table": 154, "dimension": 200,
    "angle": 201, "arc_length": 202, "chamfer": 203, "diameter": 204, "hole": 205,
    "linear": 206, "ordinate": 207, "radius": 208, "angular_running": 209,
    "detail_view": 301, "section_view": 302, "auxiliary_view": 303, "ortho_view": 304,
    "bend_table": 305, "punch_table": 306, "weld_table": 307, "misc_view": 308,
    "location_label": 309,
}
PREFERENCES = {name: (63, option) for name, option in OPTIONS.items()}
PREFERENCES.update(centerline=(87, 0), center_mark=(88, 0), bend_note=(89, 0), border=(106, 0))
UNSEPARATED_DEFAULTS = ("datum_target", "chain_dimension")
ANNOTATION_ROLES = {
    2: "dimension", 3: "dimension", 4: "dimension", 5: "dimension",
    6: "text", 7: "dimension", 8: "dimension", 9: "dimension",
    13: "center", 14: "text", 15: "center", 17: "dimension", 18: "dimension",
}


def load_config(path=CONFIG):
    config = json.loads(Path(path).read_text(encoding="utf-8-sig"))
    layers = config["layers"]
    names = [row["name"] for row in layers.values()]
    if len(names) != len(set(name.casefold() for name in names)) or any(not name.strip() or name.startswith("-") for name in names):
        raise ValueError("Duplicate, empty or reserved layer name")
    for row in layers.values():
        rgb = row["rgb"]
        if rgb is not None and (len(rgb) != 3 or any(type(n) is not int or not 0 <= n <= 255 for n in rgb)):
            raise ValueError("Layer RGB must contain three integers between 0 and 255")
        if row["style"] not in STYLES or not math.isfinite(row["width_mm"]) or row["width_mm"] <= 0:
            raise ValueError("Invalid layer style or width")
    targets = [key for keys in config["defaults"].values() for key in keys]
    if len(targets) != len(set(targets)) or set(targets) - PREFERENCES.keys():
        raise ValueError("Invalid or repeated document preference")
    if (config["defaults"].keys() - layers.keys()
        or set(config["legacy_layers"].values()) - (layers.keys() | {"by_line_style"})):
        raise ValueError("Unknown target layer role")
    return config


def template_locations(sw):
    configured = com(sw, "GetUserPreferenceStringValue", 6) or ""
    directories = [str(Path(os.path.expandvars(directory.strip()))) for directory in configured.split(";") if directory.strip()]
    return {
        "directories": directories,
        "default_drawing": com(sw, "GetUserPreferenceStringValue", 10),
        "drwdot": [str(path) for directory in directories for path in sorted(Path(directory).glob("*"))
                   if path.is_file() and path.suffix.lower() == ".drwdot"],
    }


def _layer_items(layer, group):
    return tuple(com(layer, "GetItems", ITEM_TYPES[group]) or ())


def inspect(drawing):
    if com(drawing, "GetType") != 3:
        raise ValueError("A drawing document is required")
    manager = com(drawing, "GetLayerManager")
    ext = com(drawing, "Extension")
    widths = [com(ext, "GetUserPreferenceDouble", 48 + index, 0) * 1000 for index in range(8)]
    layers = {}
    for name in com(manager, "GetLayerList") or ():
        layer = com(manager, "GetLayer", name)
        color = com(layer, "Color")
        width = com(layer, "Width")
        layers[name] = {
            "rgb": [(color >> (8 * index)) & 255 for index in range(3)],
            "style": com(layer, "Style"), "width_enum": width,
            "width_mm": widths[width] if 0 <= width < len(widths) else None,
            "visible": com(layer, "Visible"), "printable": com(layer, "Printable"),
            "items": {group: len(_layer_items(layer, group)) for group in ITEM_TYPES},
        }
    return {"layers": layers, "width_slots_mm": widths,
            "current_layer": com(manager, "GetCurrentLayer"),
            "defaults": {name: com(ext, "GetUserPreferenceString", *selector) for name, selector in PREFERENCES.items()}}


def configure(drawing, config, *, normalize=False, delete_aliases=True):
    before = inspect(drawing)
    manager = com(drawing, "GetLayerManager")
    ext = com(drawing, "Extension")
    specs = config["layers"]
    names = {role: row["name"] for role, row in specs.items()}
    styles = {role: STYLES[row["style"]] for role, row in specs.items()}
    widths = {
        role: next((i for i, actual in enumerate(before["width_slots_mm"])
                    if math.isclose(actual, row["width_mm"], abs_tol=0.0001)), None)
        for role, row in specs.items()
    }
    if None in widths.values():
        raise ValueError(f"Requested widths absent from document line-weight table: {widths}")
    colors = {}
    for role, row in specs.items():
        name = names[role]
        rgb = row["rgb"] or before["layers"].get(name, {}).get("rgb", (0, 0, 0))
        colors[role] = tuple(rgb)
        color = sum(channel << (8 * i) for i, channel in enumerate(rgb))
        layer = com(manager, "GetLayer", name)
        if layer is None:
            com(manager, "AddLayer", name, "", color, styles[role], widths[role])
            layer = com(manager, "GetLayer", name)
        for attr, value in (("Color", color), ("Style", styles[role]), ("Width", widths[role])):
            if com(layer, attr) != value:
                setattr(layer, attr, value)
        # Preserve the existing layer visibility and printing flags.
    preferences = {key: names[role] for role, keys in config["defaults"].items() for key in keys}
    rejected = {}
    for key, target in preferences.items():
        selector = PREFERENCES[key]
        if before["defaults"][key] != target:
            com(ext, "SetUserPreferenceString", *selector, target)
        actual = com(ext, "GetUserPreferenceString", *selector)
        if actual != target:
            rejected[key] = {"requested": target, "readback": actual}
    standard_names = ("-依照标准-", "-Per Standard-")
    for name in standard_names:
        if com(manager, "GetCurrentLayer") in standard_names:
            break
        com(manager, "SetCurrentLayer", name)
    if com(manager, "GetCurrentLayer") not in standard_names:
        raise RuntimeError("SolidWorks did not report the Per Standard layer mode")
    moved, removed = {}, []
    if normalize:
        for alias, role in config["legacy_layers"].items():
            if alias not in before["layers"] or alias in names.values():
                continue
            source = com(manager, "GetLayer", alias)
            moved[alias] = 0
            for segment in _layer_items(source, "segments"):
                target_role = role
                if role == "by_line_style":
                    style = com(segment, "Style")
                    target_role = {1: "hidden", 3: "center", 4: "center"}.get(style)
                if target_role not in names or com(segment, "IsBendLine"):
                    continue
                segment.Layer = names[target_role]
                if com(segment, "Layer") != names[target_role]:
                    raise RuntimeError(f"Sketch segment layer migration failed: {alias}")
                moved[alias] += 1
            references = [key for key, selector in PREFERENCES.items()
                          if com(ext, "GetUserPreferenceString", *selector) == alias]
            if delete_aliases and not references and not any(_layer_items(source, group) for group in ITEM_TYPES):
                com(manager, "DeleteLayer", alias)
                if alias not in (com(manager, "GetLayerList") or ()):
                    removed.append(alias)
    after = inspect(drawing)
    for role, name in names.items():
        layer = after["layers"][name]
        if (tuple(layer["rgb"]), layer["style"], layer["width_enum"]) != (colors[role], styles[role], widths[role]):
            raise RuntimeError(f"Layer readback mismatch: {name}")
    retained = {name: {"items": row["items"],
                       "preferences": [key for key, value in after["defaults"].items() if value == name],
                       "reason": "legacy reference or remaining entities" if name in config["legacy_layers"]
                       else "unclassified or template-specific layer"}
                for name, row in after["layers"].items() if name not in names.values()}
    return {"before": before, "after": after, "rejected_defaults": rejected,
            "no_separate_default_verified": UNSEPARATED_DEFAULTS,
            "moved_segments": moved, "removed": removed, "retained": retained}


def normalize_existing(drawing, config):
    """Normalize an owned drawing while restoring its original current layer."""
    manager = com(drawing, "GetLayerManager")
    active = com(manager, "GetCurrentLayer")
    try:
        report = configure(drawing, config)
        report["cleanup"] = _clean_business_layers(drawing, config)
    finally:
        if active in (com(manager, "GetLayerList") or ()) or active in ("", "-无-", "-None-"):
            com(manager, "SetCurrentLayer", active)
            if com(manager, "GetCurrentLayer") != active:
                raise RuntimeError("Original current layer could not be restored")
    report["after"] = inspect(drawing)
    report["retained"] = report["cleanup"]["retained"]
    return report


def apply_drawing_standard(drawing, spec):
    """Set defaults before annotations are created, unless the template is authoritative."""
    mode = spec.get("layerStandard", "project")
    if mode == "template":
        return {"mode": mode}
    if mode != "project":
        raise ValueError("layerStandard must be project or template")
    config = load_config()
    report = configure(drawing, config)
    if report["rejected_defaults"]:
        raise RuntimeError(f"Drawing layer defaults rejected: {report['rejected_defaults']}")
    cleanup = _clean_business_layers(drawing, config)
    after = inspect(drawing)
    return {"mode": mode, "layers": [row["name"] for row in config["layers"].values()],
            "current_layer": after["current_layer"], "cleanup": cleanup}


def _clean_business_layers(drawing, config):
    """Check format entities separately since GetItems omits sheet-format geometry."""
    from collections import Counter
    from pywintypes import com_error
    from win32com.client import Dispatch

    manager = com(drawing, "GetLayerManager")
    old_sheet = com(com(drawing, "GetCurrentSheet"), "GetName")
    names = {role: row["name"] for role, row in config["layers"].items()}
    snapshot = inspect(drawing)
    candidates = set(snapshot["layers"]) - set(names.values())
    moved, format_moved, blocked, deleted = Counter(), Counter(), {}, {}
    format_refs = set()
    ext = com(drawing, "Extension")
    if snapshot["defaults"]["bend_note"] in candidates:
        selector = PREFERENCES["bend_note"]
        com(ext, "SetUserPreferenceString", *selector, names["text"])

    def move(item, group, *, in_format=False):
        old = com(item, "Layer")
        if old not in candidates:
            return
        source = snapshot["layers"][old]
        if group == "segments" and com(item, "IsBendLine"):
            blocked[old] = "native bend segment"
            return
        if in_format:
            role = "border"
        elif group == "annotations":
            role = ANNOTATION_ROLES.get(com(item, "GetType"))
        else:
            role = config["legacy_layers"].get(old)
            if role == "by_line_style":
                role = {1: "hidden", 3: "center", 4: "center"}.get(com(item, "Style", default=source["style"]))
        if role not in names:
            blocked[old] = f"remaining {group} have no safe standard role"
            return
        target = names[role]
        if any(source[key] != snapshot["layers"][target][key] for key in ("visible", "printable")):
            blocked[old] = "destination would change visibility or printability"
            return
        try:
            item.Layer = target
            if com(item, "Layer") != target:
                blocked[old] = f"{group} layer assignment did not read back"
                return
            if in_format and group == "segments":
                # Keep border strokes' existing appearance when business layers are merged.
                for attr, key in (("Color", "rgb"), ("Style", "style"), ("Width", "width_enum")):
                    bit = {"Color": 1, "Style": 2, "Width": 4}[attr]
                    if not com(item, "LayerOverride") & bit and source[key] != snapshot["layers"][target][key]:
                        value = source[key]
                        if key == "rgb":
                            value = sum(channel << (8 * index) for index, channel in enumerate(value))
                        setattr(item, attr, value)
                format_moved[old] += 1
            moved[old] += 1
        except (AttributeError, com_error) as error:
            if com(item, "Layer") != old:
                raise
            blocked[old] = f"{group} layer assignment rejected: {error}"

    try:
        for sheet_name in com(drawing, "GetSheetNames") or ():
            if not com(drawing, "ActivateSheet", sheet_name):
                raise RuntimeError(f"Cannot inspect sheet {sheet_name}")
            com(drawing, "EditTemplate")
            try:
                sketch = com(com(drawing, "SketchManager"), "ActiveSketch")
                if sketch is None:
                    raise RuntimeError(f"Cannot inspect format sketch for {sheet_name}")
                for group, getter in (("segments", "GetSketchSegments"), ("points", "GetSketchPoints2"),
                                      ("blocks", "GetSketchBlockInstances"), ("hatches", "GetSketchHatches")):
                    for raw in com(sketch, getter) or ():
                        item = Dispatch(raw)
                        move(item, group, in_format=True)
                        format_refs.add(com(item, "Layer"))
                view = com(drawing, "GetFirstView")
                for note in com(view, "GetNotes") or ():
                    item = com(Dispatch(note), "GetAnnotation")
                    move(item, "annotations", in_format=True)
                    format_refs.add(com(item, "Layer"))
            finally:
                com(drawing, "EditSheet")
    finally:
        com(drawing, "ActivateSheet", old_sheet)
    for name in sorted(candidates):
        for group in ITEM_TYPES:
            for item in _layer_items(com(manager, "GetLayer", name), group):
                move(Dispatch(item), group)
    after = inspect(drawing)
    removed = []
    retained = {}
    for name in sorted(candidates):
        items = after["layers"][name]["items"]
        references = [key for key, layer in after["defaults"].items() if layer == name]
        if name in format_refs or references or any(items.values()):
            retained[name] = {"items": items, "preferences": references, "format_reference": name in format_refs,
                              "reason": blocked.get(name, "remaining native references")}
            continue
        try:
            deleted[name] = bool(com(manager, "DeleteLayer", name))
        except com_error as error:
            deleted[name] = str(error)
        if name not in (com(manager, "GetLayerList") or ()):
            removed.append(name)
        else:
            retained[name] = {"reason": "native DeleteLayer left layer in GetLayerList", "native_result": deleted[name]}
    return {"moved": dict(moved), "format_segments_moved": sum(format_moved.values()),
            "removed": removed, "format_layers": sorted(format_refs), "delete_results": deleted, "retained": retained}


def write_cad_mapping(path, config, *, encoding="mbcs"):
    """Write a native SW990001 map. Existing explicit drawing layers are retained at export."""
    mapping = config["cad_export"]
    roles = mapping["entities"]
    # The numeric IDs identify semantic export categories, never geometric linetypes.
    labels = {"0": "Geometry", "15": "Hidden Lines",
              "31": "Bend Lines - Up Direction", "32": "Bend Lines - Down Direction"}
    labels.update(mapping.get("entity_labels", {}))
    palette = {tuple(row["rgb"]): row["aci"] for row in mapping["palette"]}
    layers = []
    for role in sorted(set(roles.values())):
        row = config["layers"][role]
        name = row["name"]
        if any(mark in name for mark in ("=", "\n", "\r", ",", "[", "]")):
            raise ValueError(f"Layer name cannot be represented in an SW990001 map: {name}")
        color = 7 if row["rgb"] is None else palette[tuple(row["rgb"])]
        layers.append(f"{name} = {color}, {mapping['line_styles'][row['style']]}")
    entities = [f"{labels[key]} [{key}] = BYLAYER, BYLAYER, {config['layers'][role]['name']}"
                for key, role in roles.items()]
    with Path(path).open("x", encoding=encoding, newline="\r\n") as stream:
        stream.write("\n".join(["[Version]", "SW990001", "", "[Layers]", "0 = 7, 0", *layers,
                                "", "[Entities]", *entities, "", "[Colors]", ""]))


@contextmanager
def cad_mapping(sw, path):
    """Scope SolidWorks export preferences to one serial, synchronous export."""
    path = Path(path).resolve(strict=True)
    settings = [
        ("UserPreferenceStringListValue", 0, str(path) + "\n"),
        ("UserPreferenceIntegerValue", 2, 0),
        ("UserPreferenceToggle", 305, True),
        ("UserPreferenceToggle", 21, True),
        ("UserPreferenceToggle", 8, True),
    ]
    previous = [(key, index, com(sw, "Get" + key, index)) for key, index, _ in settings]
    try:
        for key, index, value in settings:
            com(sw, "Set" + key, index, value)
            if com(sw, "Get" + key, index) != value:
                raise RuntimeError(f"Failed to activate export preference {key}/{index}")
        yield
    finally:
        # Restore the list before restoring the selected map index.
        failures = []
        for key, index, value in previous:
            try:
                com(sw, "Set" + key, index, value)
                if com(sw, "Get" + key, index) != value:
                    failures.append(f"{key}/{index}: readback mismatch")
            except Exception as error:
                failures.append(f"{key}/{index}: {error}")
        if failures:
            raise RuntimeError("SolidWorks export preferences could not be fully restored: " + "; ".join(failures))


def export_mapped(drawing, sw, destination, map_file):
    from scripts.sw_export import export_to_dxf

    destination = Path(destination).resolve()
    if com(drawing, "GetType") != 3 or destination.suffix.lower() not in {".dxf", ".dwg"} or destination.exists():
        raise ValueError("Expected a drawing and a new DXF or DWG output path")
    with cad_mapping(sw, map_file):
        if not export_to_dxf(drawing, destination) or not destination.is_file():
            raise RuntimeError(f"Mapped CAD export failed: {destination}")


class BendExportMatchError(ValueError):
    """The projected native bend could not be identified unambiguously."""


def correct_dxf_export(source, destination, config, *, bends_dxf, width_roles, tolerance=0.002):
    """Correct confirmed native export gaps. Bend endpoints must be in DXF coordinates.

    The caller derives endpoints from IView.GetBendLines and the verified export
    transform. No entities are recreated and only eligible layer-0 lines can move.
    """
    import ezdxf

    destination = Path(destination)
    if destination.exists() or destination.suffix.lower() != ".dxf":
        raise ValueError("Specify a new DXF output path")
    document = ezdxf.readfile(source)
    bend_layer = config["layers"]["bend"]["name"]
    document.layers.get(bend_layer)
    eligible = [entity for entity in document.modelspace().query("LINE")
                if entity.dxf.layer in ("0", bend_layer)]
    matches = []
    for a, b in bends_dxf:
        candidates = []
        for entity in eligible:
            start, end = tuple(entity.dxf.start)[:2], tuple(entity.dxf.end)[:2]
            if min(max(math.dist(start, a), math.dist(end, b)),
                   max(math.dist(start, b), math.dist(end, a))) <= tolerance:
                candidates.append(entity)
        if len(candidates) != 1 or candidates[0] in matches:
            raise BendExportMatchError(f"Bend line did not match a unique native export entity: {a}, {b}")
        matches.append(candidates[0])
    changed_bends = []
    for entity in matches:
        if entity.dxf.layer == bend_layer:
            continue
        if entity.dxf.linetype.upper() == "CONTINUOUS":
            # The writer emitted explicit solid strokes on 0. Inherit the
            # configured bend linetype only for these positively identified strokes.
            entity.dxf.linetype = "BYLAYER"
        entity.dxf.layer = bend_layer
        changed_bends.append(entity.dxf.handle)
    corrected_widths = {}
    for role in width_roles:
        row = config["layers"][role]
        layer = document.layers.get(row["name"])
        width = round(row["width_mm"] * 100)
        if layer.dxf.lineweight != width:
            corrected_widths[row["name"]] = [layer.dxf.lineweight, width]
            layer.dxf.lineweight = width
    if document.audit().errors:
        raise RuntimeError("Corrected DXF has audit errors")
    with destination.open("x", encoding=document.output_encoding, errors="dxfreplace", newline="") as stream:
        document.write(stream)
    return {"bends": changed_bends, "bend_matches": [entity.dxf.handle for entity in matches],
            "widths": corrected_widths}


def _new_drawing(session, template):
    drawing = session.new_drawing(template_path=str(template))
    if drawing is None:
        raise RuntimeError(f"Cannot create drawing from {template}")
    return activate_document(session.sw, drawing)


def _sheet_signature(drawing):
    """Check sheet setup and note links without changing the active sheet."""
    from win32com.client import Dispatch

    signature = []
    active = com(com(drawing, "GetCurrentSheet"), "GetName")
    try:
        for name in com(drawing, "GetSheetNames") or ():
            if not com(drawing, "ActivateSheet", name):
                raise RuntimeError(f"Cannot inspect sheet {name}")
            sheet = com(drawing, "GetCurrentSheet")
            sheet_view = com(drawing, "GetFirstView")
            notes = []
            for note in com(sheet_view, "GetNotes") or ():
                note = Dispatch(note)
                linked = com(note, "PropertyLinkedText")
                notes.append(linked or com(note, "GetText") or "")
            signature.append((name, tuple(com(sheet, "GetProperties2")), sorted(notes)))
    finally:
        com(drawing, "ActivateSheet", active)
    return signature


def optimize_template(session, source, destination, config):
    source, destination = Path(source).resolve(strict=True), Path(destination).resolve()
    if source.suffix.lower() != ".drwdot" or destination.suffix.lower() != ".drwdot":
        raise ValueError("Template input and output must be DRWDOT files")
    if not source.is_file() or destination.exists():
        raise ValueError("A source file and a new destination are required")
    digest = hashlib.sha256(source.read_bytes()).digest()
    destination.parent.mkdir(parents=True, exist_ok=True)
    with TemporaryDirectory(dir=destination.parent) as folder:
        directory = Path(folder)
        copy = directory / source.name
        shutil.copy2(source, copy)
        staged = directory / "standardized" / destination.name
        document = _new_drawing(session, copy)
        try:
            signature = _sheet_signature(document)
            report = configure(document, config)
            report["cleanup"] = _clean_business_layers(document, config)
            report["retained"] = report["cleanup"]["retained"]
            report["after"] = inspect(document)
            if not save_document(document, str(staged)):
                raise RuntimeError("DRWDOT save failed")
        finally:
            session.close(document)
        document = _new_drawing(session, staged)
        try:
            reopened = inspect(document)
            if reopened != report["after"] or _sheet_signature(document) != signature:
                raise RuntimeError("DRWDOT layer settings differed on reinstantiation")
        finally:
            session.close(document)
        if hashlib.sha256(source.read_bytes()).digest() != digest:
            raise RuntimeError("Source template changed during optimization")
        # Publish without replacing an existing destination, even if it appeared during COM work.
        os.link(staged, destination)
    report.update(output=str(destination), reopened=reopened)
    return report


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("mode", choices=("list_templates", "inspect", "configure", "normalize", "optimize_template"))
    parser.add_argument("source", nargs="?", type=Path)
    parser.add_argument("output", nargs="?", type=Path)
    parser.add_argument("--config", type=Path, default=CONFIG)
    args = parser.parse_args()
    if args.mode != "list_templates" and args.source is None:
        parser.error("Specify an input path")
    if args.source and args.source.suffix.lower() not in (".drwdot", ".slddrw"):
        parser.error("Input must be DRWDOT or SLDDRW")
    if args.mode in ("configure", "normalize", "optimize_template") and (
            args.output is None or args.output.exists() or args.source.resolve() == args.output.resolve()):
        parser.error("Specify a new output path")
    with SolidWorksSession(version=2025, max_documents=12) as session:
        if args.mode == "list_templates":
            report = template_locations(session.sw)
        elif args.mode == "optimize_template":
            report = optimize_template(session, args.source, args.output, load_config(args.config))
        elif args.mode == "inspect":
            if args.source.suffix.lower() == ".drwdot":
                report = inspect(_new_drawing(session, args.source.resolve(strict=True)))
            else:
                report = inspect(session.open(str(args.source.resolve(strict=True)), read_only=True, silent=True))
        else:
            if args.source.suffix.lower() != ".slddrw" or args.output.suffix.lower() != ".slddrw":
                parser.error("Use optimize_template for DRWDOT, or supply two SLDDRW paths")
            args.output.parent.mkdir(parents=True, exist_ok=True)
            with TemporaryDirectory(dir=args.output.parent) as folder:
                copy = Path(folder) / args.output.name
                shutil.copy2(args.source, copy)
                document = activate_document(session.sw, session.open(str(copy), read_only=False, silent=True))
                try:
                    config = load_config(args.config)
                    report = (normalize_existing(document, config) if args.mode == "normalize"
                              else configure(document, config))
                    if not save_document(document):
                        raise RuntimeError("SLDDRW save failed")
                finally:
                    session.close(document)
                os.link(copy, args.output)
            report["output"] = str(args.output.resolve())
    print(json.dumps(report, ensure_ascii=False, indent=2))


if __name__ == "__main__":
    main()
