"""工程图 MCP 工具注册和输入契约测试。"""
from __future__ import annotations

import json
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
MCP_SERVER = ROOT / "mcp-server"
if str(MCP_SERVER) not in sys.path:
    sys.path.insert(0, str(MCP_SERVER))

import server  # noqa: E402
from scripts.drawing_spec import validate_drawing_spec  # noqa: E402
from scripts.sw_drawing import generate_drawing_package  # noqa: E402
from scripts.validate_mcp import REQUIRED_TOOLS  # noqa: E402


def test_drawing_mcp_tools_are_registered():
    tools = server.mcp._tool_manager._tools

    assert {"solidworks_generate_drawing", "solidworks_review_drawing", "solidworks_inspect_drawing"} <= set(tools)


def test_release_mcp_gate_requires_drawing_tools():
    """@brief 发布验证清单必须覆盖三个工程图 MCP 工具。"""
    assert {"solidworks_generate_drawing", "solidworks_review_drawing", "solidworks_inspect_drawing"} <= REQUIRED_TOOLS


def test_layer_tool_policy_and_explicit_paths(tmp_path, monkeypatch):
    from policy import Effect, classify
    from scripts import sw_drawing_layer_workflow

    name = "solidworks_drawing_layers"
    assert name in REQUIRED_TOOLS
    assert server._gate.describe(name) is not None
    assert classify(name)[0] is Effect.WRITE
    monkeypatch.setattr(server, "_run_locked", lambda operation, response_format: operation())
    args = server.SolidWorksDrawingLayersInput(action="export_cad", source_path=str(tmp_path / "a.SLDDRW"),
                                              output_path=str(tmp_path / "a.dwg"))
    monkeypatch.setattr(sw_drawing_layer_workflow, "drawing_layer_operation",
                        lambda action, source, destination, **options: {"action": action, "output": destination})
    result = server.solidworks_drawing_layers(args)
    assert result["action"] == "export_cad"
    assert result["output"] == args.output_path
    assert result["execution"]["loaded_code_sha256"]
    with pytest.raises(ValueError, match="绝对路径"):
        server.solidworks_drawing_layers(args.model_copy(update={"source_path": "a.slddrw"}))


def test_layer_standard_can_preserve_explicit_template():
    from scripts.sw_drawing_layers import apply_drawing_standard

    assert apply_drawing_standard(None, {"layerStandard": "template"}) == {"mode": "template"}


def test_optional_dwg_converter_unavailable_before_com(tmp_path, monkeypatch):
    from scripts import sw_drawing_dwg, sw_drawing_layer_workflow

    source = tmp_path / "a.SLDDRW"
    source.touch()
    monkeypatch.setattr(sw_drawing_dwg, "find_converter", lambda: None)
    result = sw_drawing_layer_workflow.drawing_layer_operation("export_cad", source, tmp_path / "out.dwg")
    assert result["error_code"] == "DRAWING_DWG_CONVERTER_UNAVAILABLE"
    assert not (tmp_path / "out.dwg").exists()


def test_generate_drawing_input_rejects_non_drawing_spec(tmp_path: Path):
    source = tmp_path / "spec.txt"
    source.write_text("{}", encoding="utf-8")

    with pytest.raises(ValueError, match="DrawingSpec"):
        server.SolidWorksGenerateDrawingInput(spec_path=str(source), output_dir=str(tmp_path / "out"))


def test_drawing_spec_validation_can_be_used_without_loading_com(tmp_path: Path):
    source = tmp_path / "drawing.json"
    source.write_text(json.dumps({"schemaVersion": "1.0"}), encoding="utf-8")

    result = validate_drawing_spec(str(source))

    assert result["status"] == "blocked"


def test_generate_tool_routes_to_managed_package_without_new_tool_name(tmp_path, monkeypatch):
    source = tmp_path / "spec.json"
    source.write_text("{}", encoding="utf-8")
    calls = []
    monkeypatch.setattr(server, "_run_locked", lambda operation, response_format: operation())

    def backend(spec_path, output_dir, drawing_filename, *, overwrite, drawing_template_path=None):
        calls.append((spec_path, output_dir, drawing_filename, overwrite, drawing_template_path))
        return {"status": "review_required", "native_validation": "pass"}

    monkeypatch.setattr(server, "drawing_generate_package", backend, raising=False)
    result = server.solidworks_generate_drawing(server.SolidWorksGenerateDrawingInput(spec_path=str(source), output_dir=str(tmp_path / "out")))
    assert result["native_validation"] == "pass"
    assert len(calls) == 1


def test_generate_tool_forwards_explicit_drawing_template(tmp_path, monkeypatch):
    source = tmp_path / "spec.json"
    source.write_text("{}", encoding="utf-8")
    calls = []
    monkeypatch.setattr(server, "_run_locked", lambda operation, response_format: operation())

    def backend(spec_path, output_dir, drawing_filename, *, overwrite, drawing_template_path=None):
        calls.append(drawing_template_path)
        return {"status": "blocked"}

    monkeypatch.setattr(server, "drawing_generate_package", backend, raising=False)
    server.solidworks_generate_drawing(server.SolidWorksGenerateDrawingInput(
        spec_path=str(source),
        output_dir=str(tmp_path / "out"),
        drawing_template_path=r"C:\templates\gb_a3.drwdot",
    ))

    assert calls == [r"C:\templates\gb_a3.drwdot"]


def test_compat_package_entry_forwards_explicit_drawing_template(tmp_path, monkeypatch):
    """@brief MCP 使用的兼容入口也必须把显式模板传给底层出图包。"""
    import scripts.sw_drawing_package as package

    calls = []

    def backend(spec_path, output_dir, drawing_filename, *, overwrite, drawing_template_path=None):
        calls.append({
            "spec_path": spec_path,
            "output_dir": output_dir,
            "drawing_filename": drawing_filename,
            "overwrite": overwrite,
            "drawing_template_path": drawing_template_path,
        })
        return {"status": "blocked"}

    monkeypatch.setattr(package, "generate_package", backend)
    result = generate_drawing_package(
        str(tmp_path / "spec.json"),
        str(tmp_path / "out"),
        "user.drwdrw",
        drawing_template_path=r"C:\templates\gb_a3.drwdot",
    )

    assert result["status"] == "blocked"
    assert calls == [{
        "spec_path": str(tmp_path / "spec.json"),
        "output_dir": str(tmp_path / "out"),
        "drawing_filename": "user.drwdrw",
        "overwrite": False,
        "drawing_template_path": r"C:\templates\gb_a3.drwdot",
    }]


@pytest.mark.parametrize("detail_level", ["summary", "full"])
def test_flat_drawing_response_preserves_saved_report_without_inline_geometry(tmp_path, monkeypatch, detail_level):
    from scripts import sw_drawing_flat_existing

    spec = tmp_path / "drawing.json"
    spec.write_text("{}", encoding="utf-8")
    report = tmp_path / "review_report.json"
    report.write_text('{"outline": [[1, 2]]}', encoding="utf-8")
    payload = {
        "mode": "planar_part", "status": "review_required", "manual_review_required": True,
        "outputs": {"report": str(report)}, "paper": "A3", "scale": 2,
        "native_audit": {"native_dimensions": {"A": {"precision": 3}}, "issues": []},
        "slot_center_marks": {"S": {}}, "feature_annotation_groups": {"S": {}},
        "created": [{"category": "center-chain"}], "failed": [],
        "pdf_rendering": {"collisions": []}, "slot_layout_audit": {"findings": []},
        "reopened_slot_refinement": {"before": 2, "after": 0, "accepted": True},
        "outline": [[1, 2]],
    }
    monkeypatch.setattr(server, "_run_locked", lambda operation, response_format: operation())
    monkeypatch.setattr(server, "drawing_generate_package", lambda *args, **kwargs: payload, raising=False)

    result = server.solidworks_generate_drawing(server.SolidWorksGenerateDrawingInput(
        spec_path=str(spec), output_dir=str(tmp_path), detail_level=detail_level))

    assert result["outputs"]["report"] == str(report)
    assert result["execution"]["module"] == sw_drawing_flat_existing.__name__
    assert ("outline" in result) == (detail_level == "full")
    if detail_level == "summary":
        assert result["verification"]["dimension_precision"] == [3]
        assert result["verification"]["center_chain_dimensions"] == 1
        assert result["verification"]["reopened_slot_refinement"]["accepted"]
    assert json.loads(report.read_text(encoding="utf-8")) == {"outline": [[1, 2]]}
