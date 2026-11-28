"""Dimension selection and paper layout for a single existing-flat projection."""
from __future__ import annotations

from collections import defaultdict
from dataclasses import dataclass
import math

from scripts.sheet_metal_geometry import group_feature_patterns


@dataclass(frozen=True)
class Anchor:
    xy: tuple[float, float]
    ref: object
    slot_id: str | None = None


@dataclass(frozen=True)
class Edge:
    start: Anchor | None
    end: Anchor | None
    ref: object
    center: Anchor | None = None
    radius: float = 0


@dataclass(frozen=True)
class Opening:
    id: str
    center: tuple[float, float]
    size: tuple[float, float]
    kind: str
    edges: tuple[Edge, ...]

    @property
    def key(self):
        radii = tuple(sorted(round(edge.radius, 3) for edge in self.edges if edge.radius))
        return self.kind, *(round(value, 3) for value in self.size), radii

    def anchor(self, axis):
        arcs = [edge.center for edge in self.edges if edge.center]
        anchors = arcs or [edge.start for edge in self.edges]
        return min(anchors, key=lambda a: (round(abs(a.xy[1 - axis] - self.center[1 - axis]), 4),
                                           a.xy[axis], a.xy[1 - axis]))


@dataclass(frozen=True)
class Dimension:
    category: str
    axis: int
    anchors: tuple[Anchor, ...]
    value: float
    side: int
    group: str = ""
    prefix: str = ""
    arc_conditions: tuple = ()
    kind: str = "linear"
    members: tuple[str, ...] = ()
    owner_id: str | None = None


def select_dimensions(outline, openings, bends, bounds, *, slot_centers=False):
    dimensions = []
    unsupported = []
    rows = []
    limits = [(bounds[0], bounds[2]), (bounds[1], bounds[3])]
    points = [point for edge in outline for point in (edge.start, edge.end) if point]

    def locate(opening, axis):
        if slot_centers and opening.kind == "obround":
            return Anchor(opening.center, None, opening.id)
        return opening.anchor(axis)
    datums = [defaultdict(list), defaultdict(list)]
    for edge in outline:
        if edge.center or not (edge.start and edge.end):
            continue
        for axis in (0, 1):
            if abs(edge.start.xy[axis] - edge.end.xy[axis]) < 0.01:
                datums[axis][round(edge.start.xy[axis], 4)].append(edge)

    def boundary(axis, anchor, eligible=None):
        lines = [(value, edges) for value, edges in datums[axis].items()
                 if (eligible is None or value in eligible) and abs(value - anchor.xy[axis]) > 0.01]
        if not lines:
            raise ValueError(f"No datum edge for axis {axis} at {anchor.xy}")
        at = anchor.xy[1 - axis]
        def score(edge):
            lo, hi = sorted(p.xy[1 - axis] for p in (edge.start, edge.end))
            outside = max(lo - at, at - hi, 0)
            return abs(edge.start.xy[axis] - anchor.xy[axis]) + outside * 1.25, outside
        edge = min((edge for _, edges in lines for edge in edges), key=score)
        return min((edge.start, edge.end), key=lambda p: abs(p.xy[1 - axis] - at))

    def nearest_side(axis, point):
        lo, hi = limits[1 - axis]
        return -1 if point[1 - axis] < (lo + hi) / 2 else 1

    def add(category, axis, pair, *, group="", prefix="", side=None, members=(), conditions=(), value=None, owner_id=None):
        if value is None:
            value = abs(pair[1].xy[axis] - pair[0].xy[axis])
        if value > 0.009:
            if side is None:
                side = nearest_side(axis, pair[-1].xy)
            dimensions.append(Dimension(category, axis, tuple(pair), round(value, 5), side,
                                        group, prefix, conditions, members=tuple(members), owner_id=owner_id))

    for axis in (0, 1):
        side = -1
        extremes = []
        for target in limits[axis]:
            candidates = [p for p in points if abs(p.xy[axis] - target) < 0.01]
            if candidates:
                extremes.append(min(candidates, key=lambda p: p.xy[1 - axis]))
            else:
                arcs = [e for e in outline if e.center and abs(abs(e.center.xy[axis] - target) - e.radius) < .01]
                if not arcs:
                    raise ValueError("Cannot associate exterior envelope")
                extremes.append(arcs[0].center)
        conditions = tuple((i, 3) for i, p in enumerate(extremes, 1) if p.xy[axis] not in limits[axis]
                           and abs(p.xy[axis] - limits[axis][i - 1]) > .01)
        add("overall", axis, extremes, side=side, conditions=conditions,
            value=limits[axis][1] - limits[axis][0])
        keys = sorted(datums[axis])
        if len(keys) > 2:
            middle = keys[1:-1]
            if len(middle) > 1:
                pair = tuple(min((p for e in datums[axis][v] for p in (e.start, e.end)),
                                 key=lambda p: p.xy[1 - axis]) for v in (middle[0], middle[-1]))
                add("outline-width", axis, pair, side=-1)
            for value in middle[:-1] if len(middle) == 2 else middle:
                edge = datums[axis][value][0]
                point = edge.start
                reference = boundary(axis, point, {keys[0], keys[-1]})
                add("outline-step", axis, (reference, point), group=f"outline-{axis}")

    chamfers = defaultdict(list)
    radii = defaultdict(list)
    for edge in outline:
        if edge.center:
            radii[round(edge.radius, 4)].append(edge)
        elif edge.start and edge.end:
            dx, dy = (abs(edge.start.xy[i] - edge.end.xy[i]) for i in (0, 1))
            if min(dx, dy) > .01:
                if abs(dx - dy) < .01:
                    chamfers[round(dx, 4)].append(edge)
                else:
                    for axis in (0, 1):
                        add("outline-oblique", axis, (edge.start, edge.end))
    for edges in chamfers.values():
        edge = min(edges, key=lambda e: e.start.xy[0])
        add("chamfer", 0, (edge.start, edge.end), prefix=f"{len(edges)}×C" if len(edges) > 1 else "C")
    for radius, edges in radii.items():
        dimensions.append(Dimension("fillet", 0, (edges[0].center,), radius, -1,
                                    prefix=f"{len(edges)}×" if len(edges) > 1 else "", kind="radius"))

    families = defaultdict(list)
    location_families = []
    center_locations = []
    for opening in openings:
        families[opening.key].append(opening)
    for family_index, (key, family) in enumerate(sorted(families.items()), 1):
        family_id = f"F{family_index}"
        origin = min(family, key=lambda f: (f.center[0], f.center[1]))
        members = tuple(f.id for f in family)
        if origin.kind == "hole":
            dimensions.append(Dimension("hole-size", 0, (origin.edges[0].center,), origin.size[0],
                                        nearest_side(0, origin.center), family_id,
                                        f"{len(family)}×" if len(family) > 1 else "", kind="diameter", members=members))
        elif origin.kind in ("obround", "rectangle", "rounded_rectangle"):
            major = int(origin.size[1] > origin.size[0])
            for axis in (major, 1 - major):
                conditions = ()
                if origin.kind == "obround" and axis == major:
                    pair = sorted((e.center for e in origin.edges if e.center), key=lambda p: p.xy[axis])
                    conditions = ((1, 3), (2, 3))
                elif origin.kind == "obround":
                    straight = [e for e in origin.edges if not e.center]
                    pair = [Anchor(tuple((a + b) / 2 for a, b in zip(e.start.xy, e.end.xy)), e.ref) for e in straight]
                else:
                    vertices = [p for e in origin.edges for p in (e.start, e.end) if p]
                    pair = (min(vertices, key=lambda p: (p.xy[axis], p.xy[1 - axis])),
                            min(vertices, key=lambda p: (-p.xy[axis], p.xy[1 - axis])))
                add("slot-size" if axis == major else "slot-width", axis, pair, group=family_id, side=nearest_side(axis, origin.center),
                    prefix=f"{len(family)}×" if axis == major and len(family) > 1 else "",
                    conditions=conditions, value=origin.size[axis], members=members,
                    owner_id=origin.id if slot_centers and origin.kind == "obround" else None)
            if origin.kind == "rounded_rectangle":
                radii = {round(e.radius, 4): e.center for e in origin.edges if e.center}
                for radius, anchor in radii.items():
                    dimensions.append(Dimension("cutout-radius", 0, (anchor,), radius, -1, family_id,
                                                kind="radius", members=members))
        else:
            unsupported.append({"family": family_id, "members": members, "reason": "unsupported cutout contour"})

        pattern = group_feature_patterns([
            {"id": f.id, "x_mm": f.center[0], "y_mm": f.center[1], "family": f.kind,
             "direction": "projected", "specification": str(key),
             "geometry": {"width_mm": f.size[0], "height_mm": f.size[1],
                          "radii_mm": sorted({edge.radius for edge in f.edges if edge.radius})}}
            for f in family
        ])
        grid = next((p for p in pattern if len(p["ids"]) == len(family) and min(p["counts"]) > 1), None)
        if grid:
            first = min(family, key=lambda f: (f.center[1], f.center[0]))
            for axis, count in enumerate(grid["counts"]):
                other = 1 - axis
                row = [f for f in family if abs(f.center[other] - first.center[other]) < .01]
                last = max(row, key=lambda f: f.center[axis])
                a, b = locate(first, axis), locate(last, axis)
                span_prefix = f"{count - 1}×{grid['pitch_mm'][axis]:g} = " if count > 2 else ""
                add("array-pitch", axis, (a, b), group=family_id,
                    prefix=span_prefix, side=-1, members=members)
                end = min((a, b), key=lambda anchor: abs(anchor.xy[axis] - boundary(axis, anchor).xy[axis]))
                ref = boundary(axis, end)
                add("array-edge", axis, (ref, end), group=family_id, members=members)
            rows.append({"kind": "rectangular_array", "members": members, "columns": grid["counts"][0],
                         "rows": grid["counts"][1], "pitch_mm": grid["pitch_mm"]})
            continue

        if slot_centers and origin.kind in ("obround", "hole"):
            center_locations.extend(family)
        else:
            location_families.append((family_id, family))

    if center_locations:
        location_families.append(("C", center_locations))
    for family_id, family in location_families:
        for index, (axis, line) in enumerate(_aligned_runs(family), 1):
            row_id = f"{family_id}-{index}"
            line_members = tuple(f.id for f in line)
            lo, hi = limits[axis]
            anchor_feature = min((line[0], line[-1]), key=lambda f: min(f.center[axis] - lo, hi - f.center[axis]))
            along = locate(anchor_feature, axis)
            across = locate(anchor_feature, 1 - axis)
            add("opening-edge", axis, (boundary(axis, along), along), group=row_id, members=line_members)
            add("opening-cross-edge", 1 - axis, (boundary(1 - axis, across), across), group=row_id, members=line_members)
            spacings = [round(b.center[axis] - a.center[axis], 3) for a, b in zip(line, line[1:])]
            first = 0
            while first < len(spacings):
                end = first + 1
                while end < len(spacings) and abs(spacings[end] - spacings[first]) < .01:
                    end += 1
                pair = (locate(line[first], axis), locate(line[end], axis))
                count = end - first
                category = "equal-pitch-span" if count > 1 else "center-chain"
                prefix = f"{count}×{spacings[first]:g} = " if count > 1 else ""
                add(category, axis, pair, group=row_id, prefix=prefix, members=line_members[first:end + 1])
                first = end
            rows.append({"kind": "aligned", "axis": axis, "group": row_id, "members": line_members,
                         "pitch_mm": _pitch([f.center[axis] for f in line]),
                         "spacings_mm": spacings, "symmetric_spacing": len(spacings) > 1 and spacings == spacings[::-1]})

    for index, edge in enumerate(bends, 1):
        dx, dy = (abs(edge.start.xy[i] - edge.end.xy[i]) for i in (0, 1))
        if min(dx, dy) > .01:
            for point in (edge.start, edge.end):
                for axis in (0, 1):
                    add("bend-end", axis, (boundary(axis, point), point), group=f"B{index}")
        else:
            axis = int(dx > dy)
            point = min((edge.start, edge.end), key=lambda p: p.xy[1 - axis])
            datum = boundary(axis, point)
            add("bend-edge", axis, (datum, point), group=f"B{index}")
    return dimensions, rows, unsupported


def _pitch(values):
    if len(values) < 2:
        return None
    step = (values[-1] - values[0]) / (len(values) - 1)
    if step > 0.01 and all(abs(value - values[0] - i * step) < .01 for i, value in enumerate(values)):
        return round(step, 5)
    return None


def _aligned_runs(family):
    remaining = {f.id: f for f in family}
    while remaining:
        choices = []
        for axis in (0, 1):
            lines = defaultdict(list)
            for f in remaining.values():
                lines[round(f.center[1 - axis], 3)].append(f)
            choices.extend((axis, line) for line in lines.values())
        axis, line = max(choices, key=lambda c: (len(c[1]), -c[0]))
        for f in line:
            remaining.pop(f.id)
        yield axis, sorted(line, key=lambda f: f.center[axis])


def arrange_dimensions(dimensions, bounds, paper_mm, scale, openings=()):
    """Pack aligned runs in shared lanes and reserve inner space for local callouts."""
    w, h = paper_mm
    x0, y0, x1, y1 = bounds
    offset = ((w - (x1 - x0) * scale) / 2 - x0 * scale,
              (h - (y1 - y0) * scale) / 2 + 12 - y0 * scale)
    paper_bounds = tuple(v * scale + offset[i % 2] for i, v in enumerate(bounds))
    lanes = defaultdict(list)
    inner_boxes = []
    inner_lines = []
    feature_boxes = [tuple((f.center[i % 2] + (-1 if i < 2 else 1) * f.size[i % 2] / 2) * scale
                           + offset[i % 2] for i in range(4)) for f in openings]
    placed = []
    bundles = defaultdict(list)
    for d in dimensions:
        aligned = d.category in ("center-chain", "equal-pitch-span", "opening-edge") and d.group
        key = (d.axis, d.side, d.group, "run") if aligned else (d.axis, d.side, len(bundles), d.category)
        bundles[key].append(d)
    priority = {"slot-size": 0, "slot-width": 0, "hole-size": 0, "array-pitch": 0, "array-edge": 1, "opening-cross-edge": 1,
                "bend-edge": 1, "bend-end": 1, "outline-step": 2, "outline-width": 4, "overall": 5}
    for (axis, side, _, _), bundle in sorted(bundles.items(), key=lambda item: min(priority.get(d.category, 3) for d in item[1])):
        cross = 1 - axis
        low, high = paper_bounds[axis], paper_bounds[axis + 2]
        inner = len(bundle) == 1 and bundle[0].category in (
            "hole-size", "slot-size", "slot-width", "array-pitch", "array-edge", "opening-cross-edge", "bend-edge", "bend-end", "fillet", "cutout-radius")
        intervals = []
        bundle_min = min(a.xy[axis] for d in bundle for a in d.anchors) * scale + offset[axis]
        bundle_max = max(a.xy[axis] for d in bundle for a in d.anchors) * scale + offset[axis]
        for d in bundle:
            points = [a.xy[axis] * scale + offset[axis] for a in d.anchors]
            mid = sum(points) / len(points)
            text_w = max(8, 2.2 * (len(d.prefix) + len(f"{d.value:g}") + 1))
            position = mid
            if len(points) == 2 and abs(points[0] - points[-1]) < text_w + 3:
                margin = 5 + text_w / 2
                near_lower = d.category == "slot-width" and axis == 0 and mid < (low + high) / 2
                if near_lower or (len(bundle) > 1 and mid - bundle_min < bundle_max - mid):
                    position = max(min(points) - margin, 18 + text_w / 2)
                else:
                    position = min(max(points) + margin, (w, h)[axis] - 17 - text_w / 2)
            intervals.append((d, min(min(points), position - text_w / 2), max(max(points), position + text_w / 2), position, text_w))
        if inner:
            d, start, end, along, text_w = intervals[0]
            location = sum(a.xy[cross] for a in d.anchors) / len(d.anchors) * scale + offset[cross]
            base = d.anchors[-1].xy[cross] * scale + offset[cross]
            if d.category in ("hole-size", "fillet", "cutout-radius"):
                along += 17 if along < (low + high) / 2 else -17
            if d.category in ("array-edge", "opening-cross-edge", "bend-edge", "bend-end"):
                location = base
            local_direction = side if d.category == "array-pitch" else -side
            primary = 27 if d.category == "slot-width" else 14
            for delta in (local_direction * primary, local_direction * (primary + 11), local_direction * (primary + 22), local_direction * (primary + 33),
                          -local_direction * 13, -local_direction * 24, local_direction * 58,
                          -local_direction * 35, local_direction * 69, -local_direction * 46):
                across = location + delta
                xy = (along, across) if axis == 0 else (across, along)
                half_x, half_y = (text_w / 2, 3.5) if axis == 0 else (3.5, text_w / 2)
                box = (xy[0] - half_x, xy[1] - half_y, xy[0] + half_x, xy[1] + half_y)
                line = (start, across - .25, end, across + .25) if axis == 0 else (across - .25, start, across + .25, end)
                if (paper_bounds[cross] + 5 < across < paper_bounds[cross + 2] - 5
                        and low + 5 < along < high - 5
                        and not any(_intersects(box, b, 2) or _intersects(line, b, 1) for b in inner_boxes)
                        and not any(_intersects(box, b, 1) for b in inner_lines)
                        and not any(_intersects(box, b, 1) or (d.category != "hole-size" and _intersects(line, b, .5))
                                    for b in feature_boxes)):
                    inner_boxes.append(box)
                    inner_lines.append(line)
                    placed.append((d, xy))
                    break
            else:
                inner = False
        if inner:
            continue
        start = min(row[1] for row in intervals)
        end = max(row[2] for row in intervals)
        ledger = lanes[axis, side]
        outside = paper_bounds[cross + (2 if side > 0 else 0)]
        level = 0
        for level, used in enumerate(ledger):
            if all(end + 3 < a or start - 3 > b for a, b in used):
                break
        else:
            level = len(ledger)
            ledger.append([])
        if bundle[0].category in ("overall", "outline-width"):
            level = len(ledger) - int(not ledger[-1])
            if level == len(ledger):
                ledger.append([])
        ledger[level].append((start, end))
        across = outside + side * (9 + level * 9)
        for d, _, _, along, _ in intervals:
            placed.append((d, (along, across) if axis == 0 else (across, along)))
    conflicts = []
    for d, (x, y) in placed:
        if not (19 <= x <= w - 13 and 14 <= y <= h - 13):
            conflicts.append(f"{d.category}: outside usable sheet")
        if x >= w - 190 and y < 67:
            conflicts.append(f"{d.category}: title block reservation")
    return {"placed": placed, "conflicts": conflicts, "bounds_mm": paper_bounds,
            "center_mm": ((paper_bounds[0] + paper_bounds[2]) / 2, (paper_bounds[1] + paper_bounds[3]) / 2)}


def _intersects(a, b, gap):
    return not (a[2] + gap < b[0] or b[2] + gap < a[0] or a[3] + gap < b[1] or b[3] + gap < a[1])
