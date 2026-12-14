import math
from pathlib import Path
from types import SimpleNamespace

import pytest

from scripts.drawing_spec import validate_drawing_spec
from scripts.sw_drawing_flat_existing import _CenterMarkFrame, _bend_attachments_match, _validate_slot_center
from scripts.sw_drawing_flat_layout import Anchor, Edge, Opening, arrange_dimensions, select_dimensions


@pytest.mark.parametrize("point_id,point_x,point_type,vertex_ref,expected", [
    ((1, 2), 1.171, 25, "01", True),
    ((2, 3), 1.171, 25, "01", False),
    ((1, 2), 1.172, 25, "01", False),
    ((1, 2), 1.171, 24, "01", False),
    ((1, 2), 1.171, 25, "03", False),
])
def test_bend_reference_checks_native_endpoint_and_board_vertex(point_id, point_x, point_type, vertex_ref, expected):
    point = SimpleNamespace(GetID=(1, 2), X=1.171, Y=-.198625, Z=0.)
    other = SimpleNamespace(GetID=(0, 1), X=-1.171, Y=-.198625, Z=0.)
    bend = Edge(Anchor((-1171., 198.625), point), Anchor((1171., 198.625), other), None)
    attached = SimpleNamespace(GetID=point_id, X=point_x, Y=point.Y, Z=point.Z)
    row = {"anchor_mm": [(-1171., 175.), bend.start.xy], "native_refs": ["01", "00"]}
    assert _bend_attachments_match(None, row, ["02", vertex_ref], [attached, object()],
                                   [point_type, 3], [bend]) is expected


@pytest.mark.parametrize("angle,projected,expected,vertical_arm_axis", [
    (0, (-1161, -125), (-1.1285, -0.149875), 0),
    (math.pi / 2, (125, -1161), (-1.185875, -0.1575), 1),
    (math.pi, (-1161, -125), (1.1285, 0.149875), 0),
])
def test_center_mark_frame_matches_native_sketch_and_sheet(angle, projected, expected, vertical_arm_axis):
    view = SimpleNamespace(Angle=angle, ScaleDecimal=.25, Position=(.4205, .309),
                           ModelToViewTransform=SimpleNamespace(ArrayData=(0,) * 9 + (.428625, .30278125)))
    frame = _CenterMarkFrame(view)
    assert frame.from_projected(projected) == pytest.approx(expected)
    assert frame.to_sheet(expected) == pytest.approx((.428625 + projected[0] / 4000,
                                                    .30278125 + projected[1] / 4000))
    assert frame.arm_axis((0, 0), (0, 1)) == vertical_arm_axis


@pytest.mark.parametrize("actual,kind,count,dangling,check", [
    ((.1, -.21), 13, 1, False, "position"),
    ((.1, -.2), 4, 1, False, "annotation_type"),
    ((.1, -.2), 13, 0, False, "attachment_count"),
    ((.1, -.2), 13, 1, True, "dangling"),
])
def test_slot_center_reports_the_failed_check(actual, kind, count, dangling, check):
    annotation = SimpleNamespace(GetType=kind, GetAttachedEntityCount3=count, IsDangling=dangling)
    with pytest.raises(RuntimeError, match=rf"P003: .*\[{check}\]") as error:
        _validate_slot_center("P003", annotation, (.1, -.2), actual)
    assert "expected_local_m=(0.1, -0.2)" in str(error.value)
    assert f"actual_local_m={actual}" in str(error.value)
    assert "distance_m=" in str(error.value)
    assert "tolerance_m=1e-05" in str(error.value)


def test_slot_center_accepts_native_mark_within_tolerance():
    annotation = SimpleNamespace(GetType=13, GetAttachedEntityCount3=1, IsDangling=False)
    _validate_slot_center("P003", annotation, (1.1285, .149875), (1.128501, .149875))


def _fixture(points):
    vertices = [Anchor(xy, str(xy)) for xy in ((0, 0), (160, 0), (160, 75), (0, 75))]
    outline = [Edge(a, b, a.ref) for a, b in zip(vertices, vertices[1:] + vertices[:1])]
    openings = []
    for i, xy in enumerate(points):
        name = f"H{i}"
        center = Anchor(xy, name)
        openings.append(Opening(name, xy, (5, 5), "hole", (Edge(None, None, name, center, 2.5),)))
    return outline, openings, (0, 0, 160, 75)


def test_existing_flat_plans_associative_edge_offsets_and_symmetric_hole_chain():
    outline, holes, bounds = _fixture([(16, 13), (35, 13), (66, 13), (85, 13)])
    dims, groups, unsupported = select_dimensions(outline, holes, [], bounds)
    assert not unsupported
    assert groups[0]["symmetric_spacing"] is True
    assert [d.value for d in dims if d.category == "center-chain"] == [19, 31, 19]
    edge_offsets = [d for d in dims if d.category in ("opening-edge", "opening-cross-edge")]
    assert {d.value for d in edge_offsets} == {13, 16}
    assert {d.anchors[-1].ref for d in edge_offsets} == {"H0"}
    packed = arrange_dimensions(dims, bounds, (420, 297), 1, holes)
    assert not packed["conflicts"]
    chain_lanes = {pos[1] for dim, pos in packed["placed"] if dim.category == "center-chain"}
    assert len(chain_lanes) == 1


def test_rectangular_array_requires_every_cell_and_uses_associated_spans():
    grid = [(x, y) for x in (37, 61, 85) for y in (19, 31)]
    outline, holes, bounds = _fixture(grid)
    dims, groups, _ = select_dimensions(outline, holes, [], bounds)
    assert groups[0]["kind"] == "rectangular_array"
    spans = [d for d in dims if d.category == "array-pitch"]
    assert [(d.value, d.prefix) for d in spans] == [(48, "2×24 = "), (12, "")]
    assert all(len(d.members) == 6 for d in spans)
    _, incomplete, _ = select_dimensions(outline, holes[:-1], [], bounds)
    assert all(group["kind"] != "rectangular_array" for group in incomplete)


def test_mode_uses_saved_state_evidence_and_rejects_multi_view_options():
    spec = {"schemaVersion": "1.0", "sourceModel": str(Path("flat.sldprt")),
            "documentType": "sheet_metal", "standard": "GB_T", "projection": "first_angle",
            "modelSizeMm": [100, 75, 2], "views": {"front": {}},
            "outputs": {"slddrw": True, "pdf": True, "report": True},
            "sheetMetal": {"mode": "existing_flat"}}
    assert validate_drawing_spec(spec)["status"] == "pass"
    assert validate_drawing_spec({**spec, "sheetMetal": {}})["status"] == "pilot"
    extras = {**spec, "views": {"front": {}, "top": {}}}
    result = validate_drawing_spec(extras)
    assert result["status"] == "blocked"
    assert any(issue["code"] == "DRAWING_EXISTING_FLAT_OPTIONS_CONFLICT" for issue in result["issues"])


def test_mixed_center_chain_uses_whole_slot_and_keeps_legacy_mode():
    outline, holes, bounds = _fixture([(20, 15)])
    left, right = Anchor((57, 15), "left-cap"), Anchor((63, 15), "right-cap")
    edges = [Edge(None, None, cap.ref, cap, 2) for cap in (left, right)]
    for y in (13, 17):
        edges.append(Edge(Anchor((57, y), "v1"), Anchor((63, y), "v2"), f"side-{y}"))
    slot = Opening("S1", (60, 15), (10, 4), "obround", tuple(edges))
    original, _, _ = select_dimensions(outline, [*holes, slot], [], bounds)
    assert not any(row.category == "center-chain" for row in original)
    native, _, _ = select_dimensions(outline, [*holes, slot], [], bounds, slot_centers=True)
    chain = next(row for row in native if row.category == "center-chain")
    assert chain.value == 40
    assert [a.slot_id for a in chain.anchors] == [None, "S1"]
    assert chain.anchors[0].ref == "H0"
    assert chain.anchors[1].xy == (60, 15)
    length = next(row for row in native if row.category == "slot-size")
    assert [a.ref for a in length.anchors] == ["left-cap", "right-cap"]
    assert length.owner_id == "S1"
    assert chain.owner_id is None


def test_slot_layout_prioritizes_other_openings_over_label_distance():
    from scripts.sw_drawing_slot_layout import Ink, _ink_conflicts, _score, stroke_in_box

    openings = {"owner": (21, 21, 30, 25), "neighbor": (34, 21, 42, 25)}
    bad = Ink(lines=(((28, 23), (42, 23)),))
    clear = Ink(lines=(((26, 31), (30, 31)),))
    frame = (0, 0, 100, 100)
    assert _score(clear, (28, 31), "owner", openings, [], {}, (), frame) < _score(
        bad, (30, 23), "owner", openings, [], {}, (), frame)
    assert stroke_in_box(bad.lines[0], openings["neighbor"])
    assert not stroke_in_box(((26, 21), (45, 21)), openings["neighbor"])
    assert set(_ink_conflicts(Ink(lines=(((10, 10), (20, 10)),)),
                              Ink(lines=(((15, 5), (15, 15)),), labels=((16, 9, 19, 11),)))) == {"text", "line"}


def test_precision_schema_checks_values_and_applicability():
    spec = {"schemaVersion": "1.0", "sourceModel": "plate.sldprt", "documentType": "part",
            "standard": "GB_T", "projection": "first_angle", "modelSizeMm": [100, 75, 2],
            "views": {"front": {}}, "outputs": {"slddrw": True, "pdf": True, "report": True},
            "slotCenterDimensions": True, "dimensionPrecision": {"linear": 3, "trailingZeros": "hide",
                                                                   "overrides": {"P001.slot-size": 2}}}
    assert validate_drawing_spec(spec)["status"] == "pass"
    assert validate_drawing_spec({**spec, "slotCenterDimensions": False})["status"] == "blocked"
    assert validate_drawing_spec({**spec, "dimensionPrecision": {"linear": 4}})["status"] == "blocked"


def test_layout_distinguishes_extension_crossings_and_pdf_text_evidence():
    from scripts.sw_drawing_slot_layout import Ink, _pair_finding

    first = Ink(lines=(((0, 10), (20, 10)),), labels=((10, 9, 16, 13),))
    second = Ink(lines=(((11, 0), (11, 20)),), labels=((10, 9, 15, 13),))
    names = ("a", "b")
    rows = {"a": {"kind": "linear", "axis": 1}, "b": {"kind": "linear", "axis": 0}}
    assert _pair_finding("line", names, first, second, rows, {}, set()) == "extension_crossing"
    rows["a"]["axis"] = 0
    assert _pair_finding("line", names, first, second, rows, {}, set()) == "dimension_crossing"
    assert _pair_finding("line", names, first, second, {}, {}, set()) == "unclassified_crossing"
    pdf_boxes = {"a": (15, 13, 16, 16), "b": (23, 1, 26, 5)}
    assert _pair_finding("text", names, first, second, rows, pdf_boxes, set()) == "estimated_text_only"
    assert _pair_finding("text", names, first, second, rows, {}, set()) == "estimated_text"
    pdf_boxes["a"] = (10, 13, 14, 16)
    assert _pair_finding("text", names, first, second, rows, pdf_boxes, set()) == "stroke_through_pdf_text_box"
    assert _pair_finding("text", names, first, second, rows, pdf_boxes, {frozenset(names)}) == "pdf_text_overlap"


def test_layout_projects_centerline_using_rotated_view():
    from scripts.sw_drawing_slot_layout import _centerlines

    view = SimpleNamespace(Angle=math.pi, ScaleDecimal=.25, Position=(.42, .3))
    groups = {"slot": {"center_lines_local_m": {"x": ((.20, -.01), (.20, .01))}}}
    start, end = _centerlines(view, groups)["slot"].lines[0]
    assert start == pytest.approx((370, 302.5))
    assert end == pytest.approx((370, 297.5))


def test_candidate_acceptance_compares_severity_and_preserves_guards():
    from scripts.sw_drawing_slot_layout import layout_improves, layout_quality

    def quality(*kinds, collisions=(), native_issues=(), unmatched=()):
        layout = {"findings": [{"dimension": "x", "collision": kind, "classification": kind} for kind in kinds]}
        pdf = {"collisions": collisions, "unmatched": unmatched, "out_of_frame": [], "title_block_intrusions": []}
        return layout_quality({"issues": native_issues}, layout, pdf)

    baseline = quality("pdf_text_overlap", collisions=[("x", "y")])
    assert layout_improves(baseline, quality(*(["extension_crossing"] * 8), "estimated_text_only", "arrow"))
    assert not layout_improves(baseline, quality("opening_dimension_line"))
    assert not layout_improves(baseline, quality("ownership"))
    assert not layout_improves(baseline, quality("frame_or_titleblock"))
    assert not layout_improves(baseline, quality(native_issues=["x"]))
    assert not layout_improves(baseline, quality(unmatched=["y"]))
    assert not layout_improves(quality(native_issues=["y"]), quality(native_issues=["x"]))
    assert layout_improves(quality("dimension_crossing"), quality("extension_crossing"))
    assert not layout_improves(quality("extension_crossing"), quality("estimated_text_only"))
