from types import SimpleNamespace

from scripts.sw_drawing_flat_layout import review_dimension_plan
from scripts.sw_drawing_slot_layout import Ink, _arrow_options, _fan_positions, _text_contacts, plan_chain_displays


def location(identifier, category, x, y, members, start=0):
    return dict(id=identifier, category=category, group=identifier, members=members,
                axis=1, kind="linear", anchor_mm=[(x, start), (x, y)],
                value_mm=abs(y-start), prefix="", native_refs=[identifier, "board"])


def test_same_reference_required_for_unconditional_duplicate():
    first = location("a", "opening-edge", 1, 8, ["p"])
    second = dict(first, id="b", native_refs=["board", "a"])
    other = location("c", "opening-edge", 1, 8, ["q"])
    rows = [first, second, other]
    assert [r["id"] for r in review_dimension_plan(rows, [])["reductions"]] == ["b"]
    assert not review_dimension_plan(rows, [], protected=["b"])["reductions"]
    for field in ("functional", "tolerance", "precision_setting"):
        assert not review_dimension_plan([first, dict(second, **{field: 1})], [])["reductions"]


def test_common_rows_require_geometry_and_both_row_witnesses():
    features = [SimpleNamespace(id=i, center=(i % 4, 10 + (i // 4)*70), size=(3, 3)) for i in range(8)]
    rows = [location("base", "opening-cross-edge", 0, 10, [0, 1, 2]),
            location("top", "opening-cross-edge", 0, 80, [4, 5, 6], 90),
            location("grid", "array-pitch", 1, 80, [1, 5], 10),
            location("repeat", "array-edge", 3, 10, [3, 7]),
            location("span", "center-chain", 3, 80, [3, 7], 10),
            location("bend", "bend-edge", 3, 10, [])]
    review = review_dimension_plan(rows, features)
    assert {r["id"]: r["covered_by"] for r in review["reductions"]} == {
        "repeat": ["base"], "span": ["grid", "base", "top"]}
    features[2].center = (2, 11)
    assert not review_dimension_plan(rows, features)["reductions"]


def test_parallel_rows_require_independent_location():
    a = location("one", "center-chain", 1, 20, ["a", "b"])
    b = location("two", "center-chain", 8, 20, ["c", "d"])
    review = review_dimension_plan([a, b], [])
    assert review["parallel_review"] == [["one", "two"]]
    assert not review["reductions"]


def test_arrow_modes_use_measured_lengths_and_ordered_leaders():
    ink = Ink(arrows=((6, 12, 10, 13), (14, 12, 18, 13)), arrow_tips=((10, 12.5), (14, 12.5)))
    assert [mode for mode, _ in _arrow_options(ink)] == [1]
    assert [mode for mode, _ in _arrow_options(Ink(arrows=ink.arrows, arrow_tips=((10, 12), (24, 12))))] == [0, 1]
    x = _fan_positions([(60, 12), (65, 12), (70, 12), (120, 12)])
    assert x == [50, 65, 80, 120]


def test_dense_chain_plans_offset_text_and_keeps_guarded_frame():
    rows, ink, positions = {}, {}, {}
    for i, (a, b) in enumerate(((90, 95), (95, 106), (106, 111))):
        rows[i] = dict(kind="linear", axis=0, category="center-chain", group="g")
        positions[i] = (a, 150)
        ink[i] = Ink(arrows=((a-4, 149, a, 151), (b, 149, b+4, 151)),
                     labels=((a, 150, a+14, 155),), arrow_tips=((a, 150), (b, 150)))
    edits = plan_chain_displays(rows, ink, positions, (420, 210))
    assert [edits[i]["side"] for i in rows] == [1, 0, 1]
    assert all(edit["offset"] for edit in edits.values())
    assert not plan_chain_displays(rows, ink, positions, (420, 163))


def test_offset_leaders_respect_already_placed_text():
    rows = {k: dict(kind="linear", axis=0, category="opening-cross-edge", group=k) for k in ("a", "b")}
    ink = {k: Ink(arrow_tips=((x-2, y), (x+2, y)), labels=((x-7, y-3, x+7, y+3),))
           for k, x, y in (("a", 118, 104), ("b", 116, 101))}
    edits = plan_chain_displays(rows, ink, {}, (420, 297), conflicts=[("a", "b")])
    assert edits
    for n, edit in edits.items():
        a, b = ink[n].arrow_tips
        x, y = edit["text_mm"]
        line = (((a[0]+b[0])/2, a[1]), (x+7, y-2.85))
        ink[n] = Ink(lines=(line,), labels=((x-7, y-4, x+7, y+4),))
    assert not _text_contacts(ink["a"], ink["b"])
