from pathlib import Path

from scripts.drawing_spec import validate_drawing_spec
from scripts.sw_drawing_flat_layout import Anchor, Edge, Opening, arrange_dimensions, select_dimensions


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
