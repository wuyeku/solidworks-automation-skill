from scripts.sw_drawing_flat_layout import (
    Anchor, Dimension, Edge, Opening, _outer_stations, _planning_text_width, arrange_dimensions,
)


def _dimension(category, axis, points, *, side=-1, group="", kind="linear", owner=None):
    return Dimension(category, axis, tuple(Anchor(point, object()) for point in points),
                     12.345, side, group=group, kind=kind, owner_id=owner)


def test_global_planner_keeps_native_order_and_chain_alignment_with_outer_dimension():
    chain_a = _dimension("opening-edge", 0, ((0, 12), (42, 12)), group="row")
    chain_b = _dimension("center-chain", 0, ((42, 12), (72, 12)), group="row")
    overall = _dimension("overall", 0, ((0, 0), (160, 0)))
    hole = _dimension("hole-size", 0, ((42, 12),), kind="diameter", owner="H")
    opening = Opening("H", (42, 12), (8, 8), "hole", ())
    result = arrange_dimensions(iter([overall, chain_a, hole, chain_b]), (0, 0, 160, 70), (420, 297), 1, [opening])
    actual = result["placed"]
    assert all(d is expected for (d, _), expected in zip(actual, [hole, chain_a, chain_b, overall], strict=True))
    assert actual[1][1][1] == actual[2][1][1]
    assert actual[3][1][1] < actual[1][1][1] < result["bounds_mm"][1]
    assert result["conflicts"] == []


def test_chain_moves_as_one_unit_to_a_clear_region_when_title_blocks_preferred_side():
    a = _dimension("opening-edge", 0, ((150, 0), (210, 0)), group="chain")
    b = _dimension("center-chain", 0, ((210, 0), (250, 0)), group="chain")
    layout = arrange_dimensions([a, b], (0, 0, 260, 96), (400, 220), 1)
    y = [point[1] for _, point in layout["placed"]]
    assert y[0] == y[1] > layout["bounds_mm"][3]
    assert layout["conflicts"] == []


def test_close_sections_share_a_lane_with_separated_label_stations():
    a = _dimension("opening-edge", 0, ((35, 5), (38, 5)), group="chain")
    b = _dimension("center-chain", 0, ((38, 5), (40, 5)), group="chain")
    layout = arrange_dimensions([a, b], (0, 0, 160, 70), (420, 297), 1)
    (_, pa), (_, pb) = layout["placed"]
    assert pa[1] == pb[1]
    assert abs(pa[0] - pb[0]) >= (_planning_text_width(a) + _planning_text_width(b)) / 2 + 1


def test_four_sided_allocation_for_groups_and_local_callouts_keep_own_reference():
    rows = [
        _dimension("center-chain", 0, ((20, 10), (67, 10)), side=-1, group="bottom"),
        _dimension("center-chain", 0, ((90, 65), (139, 65)), side=1, group="top"),
        _dimension("center-chain", 1, ((12, 13), (12, 53)), side=-1, group="left"),
        _dimension("center-chain", 1, ((150, 17), (150, 55)), side=1, group="right"),
        _dimension("slot-width", 0, ((35, 37), (43, 37)), owner="S"),
        _dimension("slot-size", 1, ((37, 32), (37, 46)), owner="S"),
        _dimension("chamfer", 0, ((0, 50), (5, 55))),
    ]
    opening = Opening("S", (39, 39), (8, 14), "obround", ())
    layout = arrange_dimensions(rows, (0, 0, 160, 75), (420, 297), 1, [opening])
    locations = {id(d): xy for d, xy in layout["placed"]}
    left, bottom, right, top = layout["bounds_mm"]
    assert locations[id(rows[0])][1] < bottom
    assert locations[id(rows[1])][1] > top
    assert locations[id(rows[2])][0] < left
    assert locations[id(rows[3])][0] > right
    assert all(d.owner_id == "S" for d, _ in layout["placed"] if d.category.startswith("slot-"))
    assert layout["conflicts"] == []


def test_outline_station_follows_taper_instead_of_bounding_box():
    outline = (((0, 0), (100, 5)), ((0, 60), (100, 50)))
    assert _outer_stations(0, 40, outline, (0, 0, 100, 60)) == (2., 56.)
