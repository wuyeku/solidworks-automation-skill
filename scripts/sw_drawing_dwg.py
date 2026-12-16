"""Optional AutoCAD Core Console round trip for already standardized DXF files."""

from collections import Counter
import os
from pathlib import Path, PureWindowsPath
import re
import subprocess


def find_converter():
    if os.name != "nt":
        return None
    import winreg

    def children(key):
        return (winreg.EnumKey(key, index) for index in range(winreg.QueryInfoKey(key)[0]))

    try:
        with winreg.OpenKey(winreg.HKEY_LOCAL_MACHINE, r"SOFTWARE\Autodesk\AutoCAD") as root:
            # Use the accepted AutoCAD 2025 backend. Additional versions need their own verification.
            with winreg.OpenKey(root, "R25.0") as release:
                for name in sorted(children(release)):
                    with winreg.OpenKey(release, name) as product:
                        try:
                            directory = winreg.QueryValueEx(product, "AcadLocation")[0]
                        except FileNotFoundError:
                            continue
                    path = Path(directory) / "accoreconsole.exe"
                    if path.is_file():
                        return path
    except OSError:
        return None
    return None


def _run(converter, drawing, script_text, script_name, expected):
    script = drawing.parent / script_name
    script.write_text(script_text, encoding="ascii")
    result = subprocess.run([str(converter), "/i", str(drawing), "/s", str(script), "/l", "en-US"],
                            cwd=drawing.parent, stdin=subprocess.DEVNULL,
                            stdout=subprocess.PIPE, stderr=subprocess.STDOUT, timeout=120,
                            creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
    if result.returncode or not expected.is_file() or not expected.stat().st_size:
        raise RuntimeError(f"DWG conversion or readback failed during {script_name}")


def _style_fonts(document):
    return {style.dxf.name: PureWindowsPath(style.dxf.font).name for style in document.styles}


def _font_commands(document, aliases):
    expected = {}
    commands = []
    for name, original in _style_fonts(document).items():
        font = aliases.get(original, original)
        expected[name.casefold()] = font.casefold()
        # Readback will reject changes to styles that cannot safely be scripted.
        if font and re.fullmatch(r"[A-Za-z0-9_ .+()-]+", name) and re.fullmatch(r"[A-Za-z0-9_ .+()-]+", font):
            commands.append(f'(layer-font "{name}" "{font}")')
    if aliases.keys() - set(_style_fonts(document).values()):
        raise ValueError("A DWG font alias does not match any input style font")
    return expected, commands


def _layers(document):
    return {layer.dxf.name.casefold(): (layer.dxf.color, layer.dxf.linetype.casefold(),
                                      layer.dxf.lineweight, layer.dxf.get("true_color"))
            for layer in document.layers}


def _entity_signature(document):
    """Read effective geometry and annotation fields, independent of regenerated handles."""
    fields = {
        "LINE": ("start", "end"), "ARC": ("center", "radius", "start_angle", "end_angle"),
        "CIRCLE": ("center", "radius"), "POINT": ("location",),
        "DIMENSION": ("dimtype", "defpoint", "defpoint2", "defpoint3", "text", "dimstyle"),
        "TEXT": ("text", "insert", "height", "rotation", "style"),
        "MTEXT": ("text", "insert", "char_height", "style"),
        "INSERT": ("name", "insert", "rotation", "xscale", "yscale", "zscale"),
    }

    def value(item):
        if isinstance(item, float):
            return round(item, 6)
        if hasattr(item, "xyz"):
            return tuple(round(axis, 6) for axis in item)
        return item

    return Counter((entity.dxftype(), entity.dxf.layer.casefold(),
                    tuple(value(getattr(entity.dxf, name)) for name in fields.get(entity.dxftype(), ())),
                    value(float(entity.get_measurement())) if entity.dxftype() == "DIMENSION" else None)
                   for entity in document.modelspace())


def convert_dxf_to_dwg(source, converter, aliases):
    import ezdxf

    directory = source.parent
    output, readback = directory / "converted.dwg", directory / "dwg-readback.dxf"
    original = ezdxf.readfile(source)
    expected_fonts, commands = _font_commands(original, aliases)
    font_lisp = ('(defun layer-font (name file / obj data old) '
                 '(setq obj (tblobjname "STYLE" name)) '
                 '(if obj (progn (setq data (entget obj \'("*")) old (assoc 3 data)) '
                 '(if old (entmod (subst (cons 3 file) old data))))) (princ))')
    _run(converter, source, "\n".join([font_lisp, *commands, '(setvar "FILEDIA" 0)',
                                       "_.SAVEAS", "", output.name, "_.QUIT", ""]), "convert.scr", output)
    _run(converter, output, f'(setvar "FILEDIA" 0)\n_.DXFOUT\n{readback.name}\n\n_.QUIT\n',
         "readback.scr", readback)
    converted = ezdxf.readfile(readback)
    if converted.audit().errors or _entity_signature(original) != _entity_signature(converted):
        raise RuntimeError("DWG round trip did not preserve checked model-space entities")
    for name, attrs in _layers(original).items():
        if _layers(converted).get(name) != attrs:
            raise RuntimeError(f"DWG round trip changed layer attributes: {name}")
    actual_fonts = {name.casefold(): font.casefold() for name, font in _style_fonts(converted).items()}
    mismatches = [name for name, font in expected_fonts.items() if actual_fonts.get(name) != font]
    if mismatches:
        raise RuntimeError(f"DWG style font references require review or explicit font aliases: {mismatches}")
    return output, {"model_space_entities": len(converted.modelspace()), "layer_attributes": True,
                    "font_references": True, "font_aliases": aliases}
