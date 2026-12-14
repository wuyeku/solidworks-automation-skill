import pytest

from scripts.sw_drawing_slot_layout import (
    Ink, _choose_joint_offsets, _preview_diameter, _text_contacts,
    plan_joint_layout, unaffected_joint_moves,
)


def _leader():
    return Ink(lines=(((49, 98), (50, 100)), ((50, 100), (54, 112)), ((54, 112), (74, 112))),
               arrows=((49.5, 100, 52, 104),), labels=((55, 113, 73, 117),), arrow_tips=((50, 100),))


def test_diameter_preview_preserves_anchor_and_predicts_the_leader_arrow_and_text():
    ink = _leader()
    moved = _preview_diameter(ink, (4, 0))
    assert moved.arrow_tips == ink.arrow_tips
    assert moved.lines[0] == ink.lines[0]
    assert moved.lines[1][0] == pytest.approx((50, 100))
    assert moved.lines[1][1] == (58, 112)
    assert moved.lines[2] == ((58, 112), (78, 112))
    assert moved.arrows != ink.arrows
    assert moved.labels == ((59, 113, 77, 117),)
    assert _preview_diameter(ink, (-8, 0)) is None


def test_joint_plan_allows_a_round_hole_callout_to_move_while_other_dimensions_stay_fixed():
    rows = {"diameter": {"kind": "diameter", "axis": 0, "category": "hole-size", "direct_openings": ["hole"]},
            "linear": {"kind": "linear", "axis": 0, "category": "slot-width"}}
    ink = {"diameter": _leader(), "linear": Ink(labels=((59, 115, 71, 119),))}
    moves = plan_joint_layout(rows, ink, {"diameter": (55, 114), "linear": (60, 117)},
                              {"hole": (48, 97, 52, 101)}, (300, 180), [], [("diameter", "linear")],
                              rounded_openings={"hole"})
    assert [m["dimension"] for m in moves] == ["diameter"]
    assert set(moves[0]["group"]) == {"diameter", "linear"}
    assert moves[0]["predicted_before"][1] == 1 and moves[0]["predicted_after"][1] == 0


def test_joint_plan_refuses_to_trade_text_overlap_for_an_arrow_or_stroke_contact():
    baseline = Ink(labels=((10, 10, 14, 14),))
    fixed = Ink(labels=((12, 10, 17, 14),))
    unsafe = Ink(lines=(((10, 11), (20, 11)),), arrows=((12, 10, 15, 13),), labels=((20, 10, 24, 14),))
    assert _text_contacts(baseline, fixed) == {("labels", 0)}
    assert _text_contacts(unsafe, fixed) == {("arrow", 0), ("stroke", 0)}
    safe = Ink(labels=((20, 10, 24, 14),))
    clean = (0, 0, 0)
    options = {"a": [(0, baseline, clean), (4, unsafe, clean), (8, safe, clean)], "b": [(0, fixed, clean)]}
    chosen, _, _ = _choose_joint_offsets(options, {"a": {}, "b": {}})
    assert chosen["a"][0] == 8


def test_partial_retry_excludes_all_groups_involved_in_intergroup_contacts():
    moves = [{"dimension":"a", "group":("a", "b")}, {"dimension":"c", "group":("c",)},
             {"dimension":"d", "group":("d", "e")}]
    assert unaffected_joint_moves(moves, {(frozenset(("b", "c")), "arrow")}) == [moves[2]]
    assert unaffected_joint_moves(moves, {(frozenset(("outside", "other")), "arrow")}) == []
    assert unaffected_joint_moves(moves, {(frozenset(("c", "fixed")), "stroke")}) == [moves[0], moves[2]]
