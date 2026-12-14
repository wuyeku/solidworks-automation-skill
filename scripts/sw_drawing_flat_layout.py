"""Dimension selection and paper layout for a single existing-flat projection."""
from __future__ import annotations

from collections import defaultdict, deque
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


def review_dimension_plan(rows, openings, *, protected=()):
    """Find recoverable constraints. Shared stations require explicit row labels on the drawing."""
    protected = set(protected)
    features = {f.id: f for f in openings}
    seen, shared, graph = {}, {}, defaultdict(list)
    reductions, repeats = [], []
    locations = {"opening-cross-edge", "opening-edge", "array-edge"}
    sizes = {"slot-size", "slot-width", "hole-size", "array-pitch", "equal-pitch-span"}

    def guarded(row):
        return (row["id"] in protected or row.get("tolerance") or row.get("functional")
                or row.get("precision_setting", -2) != -2 or row["category"].startswith("bend-"))

    def stations(row):
        axis = row["axis"]
        return tuple((axis, round(p[axis], 6)) for p in row["anchor_mm"])

    # An explicit common row must cover a run of centres, not just two coincident ordinates.
    for row in rows:
        if row["category"] != "opening-cross-edge" or guarded(row) or row.get("prefix") or not row["members"]:
            continue
        axis = row["axis"]
        members = [features.get(m) for m in row["members"]]
        datum, station = stations(row)
        if len(members) < 3 or not all(f and abs(f.center[axis] - station[1]) < 1e-6 for f in members):
            continue
        if len({round(f.center[1-axis], 6) for f in members}) != len(members):
            continue
        shared.setdefault(station, (datum, row))

    def record(row, reason, witnesses):
        reductions.append({"id": row["id"], "reason": reason, "covered_by": witnesses,
                           "axis": row["axis"], "members": row["members"],
                           "anchor_mm": row["anchor_mm"], "value_mm": row["value_mm"]})

    def path(start, end):
        queue = deque([(start, [])])
        visited = {start}
        while queue:
            node, route = queue.popleft()
            for nxt, key in graph[node]:
                if nxt == end:
                    return route + [key]
                if nxt not in visited:
                    visited.add(nxt)
                    queue.append((nxt, route + [key]))
        return []

    # Keep the full outline and array spans ahead of companion row distances.
    ordered = sorted(rows, key=lambda d: (d["category"] == "center-chain", d["category"] in locations))
    for row in ordered:
        kind = row["category"]
        if guarded(row):
            continue
        refs = row.get("native_refs") or ()
        key = (kind, row["axis"], tuple(sorted(refs)) if refs and all(refs) else (),
               row.get("prefix", ""), tuple(sorted(row["members"])))
        if key[2] and (kind in locations | sizes or kind == "center-chain"):
            previous = seen.setdefault(key, row)
            if previous is not row and abs(previous["value_mm"] - row["value_mm"]) < 1e-6:
                record(row, "same_native_entities", [previous["id"]])
                continue
        if row["kind"] != "linear" or len(row["anchor_mm"]) != 2 or row.get("prefix"):
            continue
        a, b = stations(row)
        if a == b or abs(abs(a[1] - b[1]) - row["value_mm"]) > 1e-5:
            continue
        if kind in locations and b in shared:
            datum, keeper = shared[b]
            if (a == datum and keeper is not row and row["members"]
                    and all(m in features for m in row["members"])
                    and any(math.dist(features[m].center, row["anchor_mm"][1]) <= max(features[m].size)/2
                            and abs(features[m].center[row["axis"]] - b[1]) < 1e-6 for m in row["members"])):
                record(row, "common_row_datum", [keeper["id"]])
                continue
        if kind in {"center-chain", "array-pitch"} and a in shared and b in shared:
            witnesses = [shared[node][1]["id"] for node in (a, b)]
            route = path(a, b)
            if route and kind == "center-chain" and len(row["members"]) == 2 and all(
                    m in features and abs(features[m].center[row["axis"]] - node[1]) < 1e-6
                    for m, node in zip(row["members"], (a, b))):
                record(row, "closed_chain_common_rows", list(dict.fromkeys(route + witnesses)))
                continue
        if kind in {"overall", "outline-width", "outline-step", "array-pitch"} or (
                b in shared and shared[b][1] is row):
            graph[a].append((b, row["id"]))
            graph[b].append((a, row["id"]))

    # Mirrored chains can have distinct machining targets. Record them without deleting their constraints.
    parallels = {}
    for row in rows:
        if row["category"] not in {"center-chain", "equal-pitch-span", "array-pitch"}:
            continue
        key = (row["category"], tuple(sorted(stations(row))), row["prefix"])
        first = parallels.setdefault(key, row)
        if first["group"] != row["group"] and first["members"] != row["members"]:
            repeats.append([first["id"], row["id"]])
    used = {key for item in reductions if item["reason"] != "same_native_entities" for key in item["covered_by"]}
    return {"reductions": reductions, "parallel_review": repeats,
            "common_rows": [row["id"] for _, row in shared.values() if row["id"] in used]}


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


_LOCAL = {"hole-size", "slot-size", "slot-width", "array-pitch", "array-edge",
          "opening-cross-edge", "bend-edge", "bend-end", "fillet", "cutout-radius", "chamfer"}
_OUTER = {"overall", "outline-width"}
_PRIORITY = {"slot-size": 0, "slot-width": 0, "hole-size": 0, "array-pitch": 0, "array-edge": 1,
             "opening-cross-edge": 1, "bend-edge": 1, "bend-end": 1,
             "outline-step": 2, "outline-width": 4, "overall": 5}


def _paper_point(point, scale, offset):
    return tuple(value * scale + origin for value, origin in zip(point, offset))


def _ordered_bundles(dimensions):
    bundles = defaultdict(list)
    for dimension in dimensions:
        aligned = dimension.category in {"center-chain", "equal-pitch-span", "opening-edge"} and dimension.group
        key = ((dimension.axis, dimension.side, dimension.group) if aligned else (len(bundles),))
        bundles[key].append(dimension)
    return sorted(bundles.values(), key=lambda bundle: min(_PRIORITY.get(d.category, 3) for d in bundle))


def _planning_text_width(dimension):
    digits = max(len(f"{dimension.value:.3f}"), len(f"{dimension.value:.5f}".rstrip("0").rstrip(".")))
    return max(8., 2.2 * (len(dimension.prefix) + digits
                          + (dimension.kind != "linear")))


def _paper_marks(dimension, xy, scale, offset, text_width):
    """Estimate initial label, leaders and linework in paper millimetres."""
    x, y = xy
    anchors = [_paper_point(a.xy, scale, offset) for a in dimension.anchors]
    axis, cross = dimension.axis, 1 - dimension.axis
    vertical = dimension.kind == "linear" and axis == 1
    half_x, half_y = (3.2, text_width / 2) if vertical else (text_width / 2, 3.2)
    box = (x - half_x, y - half_y, x + half_x, y + half_y)
    if dimension.kind != "linear":
        direction = 1 if x >= anchors[0][0] else -1
        landing = (x - direction * half_x, y - 3.2)
        return box, ((anchors[0], landing), (landing, (x + direction * half_x, landing[1])))

    def on_lane(value):
        return (value, xy[cross]) if axis == 0 else (xy[cross], value)

    ends = [a[axis] for a in anchors]
    line = (on_lane(min(*ends, xy[axis] - text_width / 2)),
            on_lane(max(*ends, xy[axis] + text_width / 2)))
    return box, (line, *((anchor, on_lane(anchor[axis])) for anchor in anchors))


def _stroke_hits(line, box):
    """Clip a segment to a box padded by a small paper clearance."""
    lower, upper = 0., 1.
    for axis in (0, 1):
        a, b = line[0][axis], line[1][axis]
        lo, hi = box[axis] - .35, box[axis + 2] + .35
        delta = b - a
        if abs(delta) < 1e-7:
            if a < lo or a > hi:
                return False
        else:
            near, far = sorted(((lo - a) / delta, (hi - a) / delta))
            lower, upper = max(lower, near), min(upper, far)
            if lower > upper:
                return False
    return True


def _outer_stations(axis, along, outline, bounds):
    local = []
    for a, b in outline:
        lo, hi = sorted((a[axis], b[axis]))
        if lo <= along <= hi and hi - lo > .001:
            fraction = (along - a[axis]) / (b[axis] - a[axis])
            local.append(a[1 - axis] + fraction * (b[1 - axis] - a[1 - axis]))
    return (min(local), max(local)) if len(local) >= 2 else (bounds[1 - axis], bounds[3 - axis])


def arrange_dimensions(dimensions, bounds, paper_mm, scale, openings=(), outline=()):
    """Allocate four paper regions while preserving dimension objects and their output order."""
    dimensions = tuple(dimensions)
    w, h = paper_mm
    x0, y0, x1, y1 = bounds
    offset = ((w - (x1 - x0) * scale) / 2 - x0 * scale,
              (h - (y1 - y0) * scale) / 2 + 12 - y0 * scale)
    paper_bounds = tuple(v * scale + offset[i % 2] for i, v in enumerate(bounds))
    contour = [(_paper_point(edge.start.xy, scale, offset), _paper_point(edge.end.xy, scale, offset))
               for edge in outline if edge.start and edge.end]
    features = {f.id: tuple((f.center[i % 2] + (-1 if i < 2 else 1) * f.size[i % 2] / 2) * scale
                            + offset[i % 2] for i in range(4)) for f in openings}
    frame = (19., 14., w - 13., h - 13.)
    title = (w - 190., 0., w, 67.)
    bundles = _ordered_bundles(dimensions)
    intervals = []
    for bundle in bundles:
        axis = bundle[0].axis
        rows = []
        occupied = []
        lo, hi = paper_bounds[axis], paper_bounds[axis + 2]
        for d in bundle:
            points = [_paper_point(a.xy, scale, offset)[axis] for a in d.anchors]
            text_width = _planning_text_width(d)
            along = sum(points) / len(points)
            if len(points) == 2 and abs(points[0] - points[-1]) < text_width + 3:
                sign = -1 if along < (lo + hi) / 2 else 1
                along = (min(points) if sign < 0 else max(points)) + sign * (5 + text_width / 2)
            half = text_width / 2
            low, high = frame[axis] + half, frame[axis + 2] - half
            along = min(max(along, low), high)
            if occupied:
                stations = [along, *(p for a, b in occupied for p in (a - half - 1.5, b + half + 1.5)
                                     if low <= p <= high)]
                along = min(stations, key=lambda p: (
                    sum(p + half + 1 >= a and p - half - 1 <= b for a, b in occupied), abs(p - along)))
            occupied.append((along - half, along + half))
            rows.append((d, along, text_width))
        intervals.append(rows)

    marks = []
    placements = {}
    lane_max = defaultdict(lambda: -1)
    outer_limits = {}
    owners_by_dimension = {}
    for d in dimensions:
        points = [_paper_point(a.xy, scale, offset) for a in d.anchors]
        owners = {a.slot_id for a in d.anchors if a.slot_id}
        if d.owner_id:
            owners.add(d.owner_id)
        for key in d.members:
            if key in features and any(all(features[key][i] - .1 <= xy <= features[key][i + 2] + .1
                                           for i, xy in enumerate(point)) for point in points):
                owners.add(key)
        owners_by_dimension[id(d)] = owners

    def estimate(rows, positions):
        result = []
        for (d, _, text), point in zip(rows, positions):
            box, strokes = _paper_marks(d, point, scale, offset, text)
            result.append((box, strokes, owners_by_dimension[id(d)]))
        return result

    def quality(proposed):
        outside = labels = intrusions = 0
        for index, (box, strokes, owners) in enumerate(proposed):
            outside += int(any(box[i] < frame[i] or box[i + 2] > frame[i + 2] for i in (0, 1))
                           or _intersects(box, title, 0)
                           or any(_stroke_hits(stroke, title) for stroke in strokes))
            for prior, prior_strokes, _ in (*marks, *proposed[:index]):
                labels += int(_intersects(box, prior, 1))
                intrusions += int(any(_stroke_hits(stroke, prior) for stroke in strokes))
                intrusions += int(any(_stroke_hits(stroke, box) for stroke in prior_strokes))
            for key, feature in features.items():
                intrusions += int(_intersects(box, feature, .6))
                if key not in owners:
                    intrusions += int(any(_stroke_hits(stroke, feature) for stroke in strokes))
        return outside, labels, intrusions

    def lane_positions(rows, side, level):
        axis = rows[0][0].axis
        edge = paper_bounds[1 - axis + (2 if side > 0 else 0)]
        across = edge + side * (9 + 9 * level)
        return tuple((along, across) if axis == 0 else (across, along) for _, along, _ in rows)

    # Locate chains as units, then assign overall dimensions farther out on their selected sides.
    local = [i for i, rows in enumerate(intervals) if len(rows) == 1 and rows[0][0].category in _LOCAL]
    for index in sorted((i for i in range(len(bundles)) if i not in local),
                        key=lambda i: (bundles[i][0].category in _OUTER, i)):
        rows = intervals[index]
        dimension = rows[0][0]
        axis, preferred = dimension.axis, dimension.side
        outer = dimension.category in _OUTER
        candidates = []
        for side in (preferred, -preferred):
            start = lane_max[axis, side] + 1 if outer else 0
            for level in range(start, max(start + 1, min(12, lane_max[axis, side] + 3))):
                positions = lane_positions(rows, side, level)
                ink = estimate(rows, positions)
                fit, clash, intrusion = quality(ink)
                # Avoid flipping a chain for a marginal gain in an estimated stroke.
                score = (fit, clash, intrusion + 2 * (side != preferred), level, side != preferred)
                candidates.append((score, side, level, positions, ink))
        _, side, level, positions, ink = min(candidates, key=lambda item: item[0])
        placements[index] = positions
        marks.extend(ink)
        lane_max[axis, side] = max(lane_max[axis, side], level)
        if outer:
            outer_limits.setdefault((axis, side), positions[0][1-axis])

    # Spread local callouts across nearby spaces. Dense neighborhoods may use either side.
    for index in local:
        rows = intervals[index]
        dimension, along, text = rows[0]
        axis, cross = dimension.axis, 1 - dimension.axis
        points = [_paper_point(a.xy, scale, offset) for a in dimension.anchors]
        center = tuple(sum(p[i] for p in points) / len(points) for i in (0, 1))
        if dimension.category in {"array-edge", "opening-cross-edge", "bend-edge", "bend-end"}:
            center = points[-1]
        edge = _outer_stations(axis, center[axis], contour, paper_bounds)
        if dimension.kind != "linear":
            stations = (along + text / 2 + 7, along - text / 2 - 7)
        else:
            stations = (along, along - 8, along + 8)
        candidates = []
        reserve = tuple(outer_limits.items())
        for side in (dimension.side, -dimension.side):
            outside = edge[int(side > 0)]
            across_values = [center[cross] + side * gap for gap in (8., 14., 22., 32.)]
            if abs(outside - center[cross]) <= 42:
                across_values.append(outside + side * 6)
            for across in across_values:
                for station in stations:
                    point = (station, across) if axis == 0 else (across, station)
                    ink = estimate(rows, (point,))
                    box = ink[0][0]
                    belt = sum((side > 0 and box[3 - a] >= limit - 4)
                               or (side < 0 and box[1 - a] <= limit + 4) for (a, side), limit in reserve)
                    fit, clash, intrusion = quality(ink)
                    crowd = sum(_intersects(box, prior, 9) for prior, _, _ in marks)
                    score = fit, belt, clash, intrusion, math.dist(point, center) + crowd * 3
                    candidates.append((score, point, ink))
        _, point, ink = min(candidates, key=lambda item: item[0])
        placements[index] = (point,)
        marks.extend(ink)

    placed = [(dimension, point) for index, bundle in enumerate(bundles)
              for dimension, point in zip(bundle, placements[index])]
    conflicts = []
    for d, point in placed:
        box, strokes = _paper_marks(d, point, scale, offset, _planning_text_width(d))
        if any(box[i] < frame[i] or box[i + 2] > frame[i + 2] for i in (0, 1)):
            conflicts.append(f"{d.category}: outside usable sheet")
        if _intersects(box, title, 0) or any(_stroke_hits(stroke, title) for stroke in strokes):
            conflicts.append(f"{d.category}: title block reservation")
    return {"placed": placed, "conflicts": conflicts, "bounds_mm": paper_bounds,
            "center_mm": ((paper_bounds[0] + paper_bounds[2]) / 2, (paper_bounds[1] + paper_bounds[3]) / 2)}


def _intersects(a, b, gap):
    return not (a[2] + gap < b[0] or b[2] + gap < a[0] or a[3] + gap < b[1] or b[3] + gap < a[1])
