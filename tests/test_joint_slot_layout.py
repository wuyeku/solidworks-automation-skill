import pytest

from scripts.sw_drawing_flat_existing import _same_native_dimensions
from scripts.sw_drawing_slot_layout import (
    Ink, _choose_joint_offsets, _conflict_groups, _joint_pair_score,
    _pdf_ink_contacts, _preview_offset, _rounded_opening_hit,
    new_pdf_text_contacts, plan_joint_layout,
)


LINEAR = {"kind": "linear", "axis": 0, "category": "slot-width"}


def test_joint_move_clears_overlap_that_neither_single_move_clears():
    a0 = Ink(labels=((20, 30, 29, 34),))
    b0 = Ink(labels=((20, 32, 29, 36),))
    a1 = Ink(labels=((20, 34, 29, 38),))
    b1 = Ink(labels=((20, 28, 29, 32),))
    assert _joint_pair_score(a1, b0, LINEAR, LINEAR)[0] == 1
    assert _joint_pair_score(a0, b1, LINEAR, LINEAR)[0] == 1
    zero = (0, 0, 0)
    options = {"a": [(0, a0, zero), (4, a1, zero)], "b": [(0, b0, zero), (-4, b1, zero)]}
    chosen, before, after = _choose_joint_offsets(options, {"a": LINEAR, "b": LINEAR})
    assert before[:3] == (0, 1, 1)
    assert after[:3] == (0, 0, 0)
    assert [chosen[name][0] for name in ("a", "b")] == [4, -4]


def test_preview_keeps_witness_attachment_station_and_rejects_crossing_it():
    ink = Ink(lines=(((20, 40), (30, 40)), ((20, 20), (20, 41))),
              arrows=((20, 39, 23, 41),), labels=((23, 42, 29, 45),))
    expected = Ink(lines=(((20, 48), (30, 48)), ((20, 20), (20, 49))),
                   arrows=((20, 47, 23, 49),), labels=((23, 50, 29, 53),))
    assert _preview_offset(ink, LINEAR, 8) == expected
    assert _preview_offset(ink, LINEAR, -22) is None
    assert _preview_offset(ink, LINEAR, 0) is ink


def test_planner_keeps_overall_dimension_fixed_and_moves_only_across_axis():
    rows = {"local": {**LINEAR, "owner_id": "slot"},
            "overall": {**LINEAR, "category": "overall"}}
    ink = {"local": Ink(lines=(((45, 80), (52, 80)),), labels=((45, 81, 53, 84),)),
           "overall": Ink(lines=(((35, 80), (110, 80)),), labels=((45, 81, 53, 84),))}
    original = dict(ink)
    result = plan_joint_layout(rows, ink, {"local": (49, 80), "overall": (70, 80)},
                               {"slot": (45, 57, 53, 60)}, (300, 160), [], [("local", "overall")])
    assert [m["dimension"] for m in result] == ["local"]
    assert result[0]["selected_mm"][0] == 49
    assert result[0]["predicted_after"] < result[0]["predicted_before"]
    assert ink == original


def test_joint_planner_uses_two_moves_in_space_between_fixed_labels():
    rows = {"a": LINEAR, "b": LINEAR, "lower": {**LINEAR, "category": "overall"},
            "upper": {**LINEAR, "category": "outline-width"}}
    ink = {"a": Ink(lines=(((45, 74), (53, 74)),), labels=((45, 75, 53, 82),)),
           "b": Ink(lines=(((45, 76), (53, 76)),), labels=((45, 77, 53, 84),)),
           "lower": Ink(labels=((42, 64, 57, 69),)), "upper": Ink(labels=((42, 88, 57, 97),))}
    positions = {"a": (49, 74), "b": (49, 76), "lower": (49, 68), "upper": (49, 91)}
    result = plan_joint_layout(rows, ink, positions, {}, (300, 160), [], [("a", "b")])
    moves = {move["dimension"]: move["selected_mm"] for move in result}
    assert set(moves) == {"a", "b"}
    shifted = dict(ink)
    for name, (x, y) in moves.items():
        assert x == positions[name][0]
        assert y != positions[name][1]
        shifted[name] = _preview_offset(ink[name], rows[name], y - positions[name][1])
    for name, other in (("a", "b"), ("a", "lower"), ("a", "upper"), ("b", "lower"), ("b", "upper")):
        assert _joint_pair_score(shifted[name], shifted[other], rows[name], rows[other]) == (0, 0)
    assert all(m["predicted_before"] == (0, 1, 1) and m["predicted_after"] == (0, 0, 0) for m in result)


def test_groups_ignore_pure_extension_crossings_and_include_nearby_competition():
    ink = {"a": Ink(labels=((20, 30, 29, 34),)),
           "b": Ink(labels=((20, 32, 29, 36),)),
           "c": Ink(labels=((30, 30, 39, 34),)),
           "d": Ink(labels=((80, 30, 89, 34),))}
    findings = [{"dimension": "c", "other": "d", "classification": "extension_crossing"}]
    assert list(_conflict_groups(set(ink), ink, findings, [("a", "b")])) == [("a", "b", "c")]


def test_rounded_opening_distinguishes_a_clear_corner_from_penetration():
    assert not _rounded_opening_hit(((.2, .3), (1, .3)), (0, 0, 10, 10))
    assert _rounded_opening_hit(((-2, 5), (12, 5)), (0, 0, 10, 10))
    assert _rounded_opening_hit(((10, 0), (10, 6)), (2, 2, 18, 5))


def test_new_pdf_contact_remains_a_regression_when_another_contact_is_removed():
    ink = Ink(arrows=((2, 2, 4, 4),), lines=(((0, 3), (6, 3)),))
    found = _pdf_ink_contacts(ink, Ink(), ("new", "label"), {"label": (1, 1, 5, 5)})
    assert found == [("arrow", "arrow_over_pdf_text_box"), ("text", "stroke_through_pdf_text_box")]
    prior = {"findings": [{"dimension": "old", "other": "label", "classification": found[0][1]}]}
    current = {"findings": [{"dimension": "new", "other": "label", "classification": kind} for _, kind in found]}
    assert new_pdf_text_contacts(prior, current) == {
        (frozenset(("new", "label")), kind) for _, kind in found
    }


@pytest.mark.parametrize("change", [
    {"number_mm": 8.001}, {"precision": 3}, {"references_match": False},
    {"slot_mark_attachments": ["other"]},
])
def test_native_guard_only_allows_position_change(change):
    row = {"number_mm": 8., "precision": 2, "attached": 2, "references_match": True,
           "slot_mark_attachments": ["slot"], "position_mm": [10, 13]}
    wrap = lambda data: {"native_dimensions": {"d": data}}
    assert _same_native_dimensions(wrap(row), wrap({**row, "position_mm": [10, 18]}))
    assert not _same_native_dimensions(wrap(row), wrap({**row, **change}))
