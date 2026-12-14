"""Place slot specifications using rendered SolidWorks dimensions on the sheet."""
from __future__ import annotations

from collections import Counter, defaultdict
from dataclasses import dataclass
from itertools import combinations, product
import math

from scripts.sw_connect import get_com_member as read


@dataclass(frozen=True)
class Ink:
    lines: tuple = ()
    arrows: tuple = ()
    labels: tuple = ()
    arrow_tips: tuple = ()


def _box(points):
    x, y = zip(*points)
    return min(x), min(y), max(x), max(y)


def _polygon_edges(points):
    return tuple(zip(points, points[1:] + points[:1]))


def _inside(point, box, margin=0):
    return all(box[i] + margin < point[i] < box[i + 2] - margin for i in (0, 1))


def _overlaps(a, b, slack=.15):
    return all(min(a[i + 2], b[i + 2]) - max(a[i], b[i]) > slack for i in (0, 1))


def _crosses(first, second, margin=.02):
    """Count intersections in the interiors of both strokes, not a shared chain endpoint."""
    a, b = first
    c, d = second
    u = b[0] - a[0], b[1] - a[1]
    v = d[0] - c[0], d[1] - c[1]
    det = u[0] * v[1] - u[1] * v[0]
    if abs(det) < 1e-7:
        return False
    w = c[0] - a[0], c[1] - a[1]
    t = (w[0] * v[1] - w[1] * v[0]) / det
    s = (w[0] * u[1] - w[1] * u[0]) / det
    return margin < t < 1 - margin and margin < s < 1 - margin


def stroke_in_box(stroke, box, margin=.15):
    """Test contact with the interior of a rectangular occupied area."""
    low, high = 0., 1.
    a, b = stroke
    for i in (0, 1):
        delta = b[i] - a[i]
        lower, upper = box[i] + margin, box[i + 2] - margin
        if lower >= upper:
            return False
        if abs(delta) < 1e-9:
            if not lower < a[i] < upper:
                return False
        else:
            p, q = sorted(((lower - a[i]) / delta, (upper - a[i]) / delta))
            low, high = max(low, p), min(high, q)
            if low >= high:
                return False
    return True


def _ink_conflicts(a, b):
    labels = any(_overlaps(x, y) for x in a.labels for y in b.labels)
    labels |= any(stroke_in_box(line, label, .35) for line in a.lines for label in b.labels)
    labels |= any(stroke_in_box(line, label, .35) for line in b.lines for label in a.labels)
    arrows = any(_overlaps(x, y) for x in a.arrows for y in (*b.labels, *b.arrows))
    arrows |= any(_overlaps(x, y) for x in b.arrows for y in a.labels)
    arrows |= any(stroke_in_box(line, box, .25) for line in a.lines for box in b.arrows)
    arrows |= any(stroke_in_box(line, box, .25) for line in b.lines for box in a.arrows)
    lines = any(_crosses(x, y) for x in a.lines for y in b.lines)
    return tuple(label for label, found in (("text", labels), ("arrow", arrows), ("line", lines)) if found)


def _foreign_opening(ink, bounds, *, own=False):
    problems = []
    if any(_overlaps(box, bounds) for box in ink.labels):
        problems.append("text")
    if not own:
        if any(stroke_in_box(line, bounds) for line in ink.lines):
            problems.append("dimension_or_extension_line")
        if any(_overlaps(a, bounds) for a in ink.arrows):
            problems.append("arrow")
    return problems


def _display_ink(data):
    lines, arrows, labels, arrow_tips = [], [], [], []
    for i in range(read(data, "GetLineCount")):
        _, x, y, _, ex, ey, _ = read(data, "GetLineAtIndex", i)
        lines.append(((x * 1000, y * 1000), (ex * 1000, ey * 1000)))
    for i in range(read(data, "GetArrowHeadCount")):
        x, y, _, dx, dy, _, length, width, _ = read(data, "GetArrowHeadAtIndex", i)
        x, y, length, width = [v * 1000 for v in (x, y, length, width)]
        arrow_tips.append((x, y))
        arrows.append(_box(((x, y), (x + dx * length - dy * width / 2, y + dy * length + dx * width / 2),
                            (x + dx * length + dy * width / 2, y + dy * length - dx * width / 2))))
    for i in range(read(data, "GetTextCount")):
        x, y, _ = read(data, "GetTextPositionAtIndex", i)
        angle = read(data, "GetTextAngleAtIndex", i)
        h = read(data, "GetTextHeightAtIndex", i) * 1000
        # The glyph bounds in the exported PDF include ascenders/descenders
        # beyond the nominal CAD character height.
        width = h * .81 * len((read(data, "GetTextAtIndex", i) or "").strip())
        ux, uy = math.cos(angle), math.sin(angle)
        labels.append(_box(tuple((x * 1000 + ux * a - uy * b, y * 1000 + uy * a + ux * b)
                                 for a in (0, width) for b in (-.55, h * 1.65))))
    return Ink(tuple(lines), tuple(arrows), tuple(labels), tuple(arrow_tips))


def _annotations(view):
    display = read(view, "GetFirstDisplayDimension5")
    while display is not None:
        yield read(display, "GetAnnotation"), display
        display = read(display, "GetNext5")


def _sheet_openings(view, openings):
    transform = read(read(view, "ModelToViewTransform"), "ArrayData")
    scale = transform[12]
    return {f.id: tuple((f.center[i % 2] + (-1 if i < 2 else 1) * f.size[i % 2] / 2) * scale + transform[9 + i % 2] * 1000
                        for i in range(4)) for f in openings}


def _centerlines(view, feature_groups):
    angle = read(view, "Angle")
    cosine, sine = math.cos(angle), math.sin(angle)
    scale = read(view, "ScaleDecimal") * 1000
    pos = tuple(v * 1000 for v in read(view, "Position")[:2])

    def to_sheet(point):
        x, y = point
        return pos[0] + scale * (cosine * x - sine * y), pos[1] + scale * (sine * x + cosine * y)

    return {key: Ink(lines=tuple(tuple(map(to_sheet, arm))
                                 for arm in group["center_lines_local_m"].values()))
            for key, group in feature_groups.items()}


def _candidates(bounds, axis):
    other = 1 - axis
    middle = (bounds[axis] + bounds[axis + 2]) / 2
    for gap in (5., 8., 12., 17., 24., 34.):
        for sign in (-1, 1):
            offset = bounds[other + (2 if sign == 1 else 0)] + sign * gap
            stations = (middle, bounds[axis] - 6, bounds[axis + 2] + 6, bounds[axis] - 12, bounds[axis + 2] + 12)
            for along in stations:
                yield (along, offset) if axis == 0 else (offset, along)


def _score(ink, position, owner, openings, other_ink, centers, obstacles, frame):
    major = sum(len(_foreign_opening(ink, box, own=name == owner)) for name, box in openings.items())
    major += sum(not _inside(p, frame) for l in ink.lines for p in l)
    major += sum(not (_inside(box[:2], frame) and _inside(box[2:], frame)) for box in (*ink.labels, *ink.arrows))
    major += sum(len(_foreign_opening(ink, box)) for box in obstacles)
    cross = sum(sum(4 if k != "line" else 1 for k in _ink_conflicts(ink, other)) for other in other_ink)
    cross += sum(len(_ink_conflicts(ink, other)) for key, other in centers.items() if key != owner)
    bounds = openings[owner]
    center = tuple((bounds[i] + bounds[i + 2]) / 2 for i in (0, 1))
    labels_distance = sum(math.dist(center, ((b[0] + b[2]) / 2, (b[1] + b[3]) / 2)) for b in ink.labels)
    return major, cross, math.dist(position, center) + .25 * labels_distance + .06 * sum(math.dist(*l) for l in ink.lines)


def _obstacles(view):
    other = []
    ann = read(view, "GetFirstAnnotation3")
    while ann is not None:
        # Dimensions and native center marks have their own exact geometry readers.
        if read(ann, "GetType") not in (4, 13):
            data = read(ann, "GetDisplayData")
            if data is not None:
                other.append(_display_ink(data))
        ann = read(ann, "GetNext3")
    return other


def optimize_slot_layout(view, created, openings, feature_groups, paper_mm):
    """Pack specifications and independent edge offsets without splitting the location chains."""
    rows = {"CAD_SM_DIM_" + row["id"]: row for row in created}
    entities = {read(a, "GetName"): (a, d) for a, d in _annotations(view)}
    transient = {key: _display_ink(read(d, "GetDisplayData")) for key, (_, d) in entities.items()}
    boxes = _sheet_openings(view, openings)
    centers = _centerlines(view, feature_groups)
    others = _obstacles(view)
    w, h = paper_mm
    frame = (18., 10., w - 10, h - 10)
    title = ((w - 190, 10, w - 10, 66),)
    local = sorted((key for key, row in rows.items() if row.get("owner_id")),
                   key=lambda key: (rows[key]["owner_id"], rows[key]["category"] == "slot-width"))
    independent = [key for key, row in rows.items() if row["category"] == "opening-cross-edge"
                   and len(row.get("slot_references", [])) == 1]
    moves = []
    for key in local + independent:
        row = rows[key]
        ann, display = entities[key]
        owner = row.get("owner_id") or row["slot_references"][0]["slot_id"]
        previous = tuple(v * 1000 for v in read(ann, "GetPosition")[:2])
        occupied = [ink for name, ink in transient.items() if name != key] + others

        def score(ink, pos):
            return _score(ink, pos, owner, boxes, occupied, centers, title, frame)

        best = (score(transient[key], previous), previous, transient[key])
        # Closest candidates are tried first. Continue to outer lanes if the local lanes are blocked.
        for index, point in enumerate(_candidates(boxes[owner], row["axis"])):
            if index >= 30 and best[0][0] == 0:
                break
            if not _inside(point, frame) or any(_inside(point, b) for b in title):
                continue
            if not read(ann, "SetPosition2", point[0] / 1000, point[1] / 1000, 0.):
                continue
            ink = _display_ink(read(display, "GetDisplayData"))
            metrics = score(ink, point)
            if metrics < best[0]:
                best = metrics, point, ink
            if not any(best[0][:2]) and point == best[1]:
                break
        metrics, point, _ = best
        if not read(ann, "SetPosition2", point[0] / 1000, point[1] / 1000, 0.):
            raise RuntimeError(f"Could not restore selected position for {key}")
        transient[key] = _display_ink(read(display, "GetDisplayData"))
        moves.append({"dimension": key, "slot": owner, "initial_mm": previous, "selected_mm": point, "score": metrics})

    moves.extend(refine_slot_pairs(view, created, openings, feature_groups, paper_mm))
    return moves


def refine_slot_pairs(view, created, openings, feature_groups, paper_mm):
    """Score the two slot dimensions jointly when independent moves leave a crossing."""
    rows = {"CAD_SM_DIM_" + row["id"]: row for row in created if row.get("owner_id")}
    entities = {read(a, "GetName"): (a, d) for a, d in _annotations(view)}
    inks = {key: _display_ink(read(d, "GetDisplayData")) for key, (_, d) in entities.items()}
    boxes = _sheet_openings(view, openings)
    centers = _centerlines(view, feature_groups)
    others = _obstacles(view)
    w, h = paper_mm
    frame = (18., 10., w - 10, h - 10)
    title = ((w - 190, 10, w - 10, 66),)
    moves = []

    def set_position(annotation, point):
        if not read(annotation, "SetPosition2", point[0] / 1000, point[1] / 1000, 0.):
            raise RuntimeError("Could not apply candidate slot dimension position")

    def set_gap(display, witness):
        for side in (0, 1):
            if not read(display, "SetWitnessLineGap", side, side != witness, .0038 if side == witness else 0.):
                raise RuntimeError("Could not apply a native witness-line gap")

    for owner in feature_groups:
        pair = sorted((name for name, row in rows.items() if row["owner_id"] == owner),
                      key=lambda name: rows[name]["category"])
        if len(pair) != 2 or not _ink_conflicts(*(inks[name] for name in pair)):
            continue
        occupied = [ink for name, ink in inks.items() if name not in pair] + others
        choices = []
        for name in pair:
            ann, display = entities[name]
            previous = tuple(v * 1000 for v in read(ann, "GetPosition")[:2])
            baseline = inks[name]
            axis = rows[name]["axis"]
            candidates = [(previous, baseline, None, _score(baseline, previous, owner, boxes, occupied, centers, title, frame))]
            points = [p for i, p in enumerate(_candidates(boxes[owner], axis)) if i < 30 and i % 5 < 3]
            gaps = (None, 0, 1)
            for gap in gaps:
                set_gap(display, gap)
                for point in points:
                    if not _inside(point, frame):
                        continue
                    set_position(ann, point)
                    ink = _display_ink(read(display, "GetDisplayData"))
                    score = _score(ink, point, owner, boxes, occupied, centers, title, frame)
                    candidates.append((point, ink, gap, score))
            set_gap(display, None)
            set_position(ann, previous)
            choices.append(candidates)

        def pair_score(a, b):
            return (a[3][0] + b[3][0], a[3][1] + b[3][1] + sum(4 if x != "line" else 1 for x in _ink_conflicts(a[1], b[1])),
                    a[3][2] + b[3][2] + int(a[2] is not None) + int(b[2] is not None))

        best = min(((a, b) for a in choices[0] for b in choices[1]), key=lambda p: pair_score(*p))
        for name, (point, _, gap, score), baseline in zip(pair, best, (c[0] for c in choices)):
            ann, display = entities[name]
            set_gap(display, gap)
            set_position(ann, point)
            inks[name] = _display_ink(read(display, "GetDisplayData"))
            moves.append({"dimension": name, "slot": owner, "initial_mm": baseline[0], "selected_mm": point,
                          "score": score, "witness_gap_mm": 3.8 if gap is not None else None, "witness_index": gap})
    return moves


def _stroke_role(stroke, row):
    """Infer the role for straight horizontal/vertical linear annotations only."""
    axis = row.get("axis")
    if row.get("kind") != "linear" or axis not in (0, 1):
        return "unknown"
    a, b = stroke
    delta = abs(b[0] - a[0]), abs(b[1] - a[1])
    if min(delta) > .01 or max(delta) <= .01:
        return "unknown"
    return "dimension" if delta[axis] > delta[1 - axis] else "extension"


def _crossing_kind(first, second, first_row, second_row):
    roles = {(_stroke_role(a, first_row), _stroke_role(b, second_row))
             for a in first.lines for b in second.lines if _crosses(a, b)}
    if any("dimension" in pair and "unknown" not in pair for pair in roles):
        return "dimension_crossing"
    if roles == {("extension", "extension")}:
        return "extension_crossing"
    return "unclassified_crossing"


def _pair_finding(kind, names, first, second, rows, pdf_boxes, pdf_pairs):
    if kind == "line":
        return _crossing_kind(first, second, *(rows.get(name, {}) for name in names))
    if kind == "text" and all(name in pdf_boxes for name in names):
        if frozenset(names) in pdf_pairs:
            return "pdf_text_overlap"
        if any(stroke_in_box(line, pdf_boxes[name], .35)
               for name, other in zip(names, (second, first)) for line in other.lines):
            return "stroke_through_pdf_text_box"
        return "estimated_text_only"
    return "estimated_text" if kind == "text" else kind


def _pdf_ink_contacts(first, second, names, pdf_boxes):
    pairs = [(ink, pdf_boxes[name]) for ink, name in zip((first, second), reversed(names)) if name in pdf_boxes]
    contacts = []
    if any(_overlaps(arrow, box) for ink, box in pairs for arrow in ink.arrows):
        contacts.append(("arrow", "arrow_over_pdf_text_box"))
    if any(stroke_in_box(line, box, .35) for ink, box in pairs for line in ink.lines):
        contacts.append(("text", "stroke_through_pdf_text_box"))
    return contacts


def new_pdf_text_contacts(before, after):
    def contacts(layout):
        return {(frozenset((f["dimension"], f.get("other"))), f["classification"])
                for f in layout["findings"]
                if f.get("classification") in {"arrow_over_pdf_text_box", "stroke_through_pdf_text_box"}}
    return contacts(after) - contacts(before)


def unaffected_joint_moves(moves, new_contacts):
    """Exclude every group involved in a new contact, including both sides of group interactions."""
    affected = set().union(*(names for names, _ in new_contacts))
    rejected = {tuple(move["group"]) for move in moves if affected.intersection(move["group"])}
    return [move for move in moves if tuple(move["group"]) not in rejected] if rejected else []


def layout_quality(native, layout, pdf):
    """Return guardrails, serious findings and a lower-priority score in that order."""
    findings = Counter(item.get("classification", "unclassified") for item in layout["findings"])
    guards = tuple(frozenset(items) for items in (
        native["issues"], pdf["unmatched"], pdf["out_of_frame"], pdf["title_block_intrusions"],
    )) + (frozenset(f["dimension"] for f in layout["findings"]
                    if f["collision"] == "frame_or_titleblock"),)
    serious = (len(pdf["collisions"]), findings["opening_dimension_line"], findings["ownership"])
    informational = {"pdf_text_overlap", "opening_dimension_line", "ownership", "estimated_text_only",
                     "extension_crossing", "frame_or_titleblock"}
    secondary = sum((3 if kind in {"dimension_crossing", "stroke_through_pdf_text_box"} else 1) * count
                    for kind, count in findings.items() if kind not in informational)
    return guards, serious, secondary


def layout_improves(before, after):
    old_guards, old_serious, old_secondary = before
    new_guards, new_serious, new_secondary = after
    return (all(new <= old for new, old in zip(new_guards, old_guards))
            and all(new <= old for new, old in zip(new_serious, old_serious))
            and (sum(map(len, new_guards)), new_serious, new_secondary)
            < (sum(map(len, old_guards)), old_serious, old_secondary))


_LOCAL_DIMENSIONS = {"slot-size", "slot-width", "opening-cross-edge", "opening-edge", "array-edge",
                     "array-pitch", "bend-edge", "bend-end"}
_OUTER_DIMENSIONS = {"overall", "outline-width"}


def _preview_offset(ink, row, delta):
    """Estimate a normal offset while keeping the feature ends of witness lines fixed."""
    if not delta:
        return ink
    cross = 1 - row["axis"]
    roles = [_stroke_role(line, row) for line in ink.lines]
    lanes = {round(line[0][cross], 3) for line, role in zip(ink.lines, roles) if role == "dimension"}
    if len(lanes) != 1 or "unknown" in roles:
        return None
    lane = next(iter(lanes))

    def shift(point):
        return tuple(v + (delta if i % 2 == cross else 0) for i, v in enumerate(point))

    lines = []
    for line, role in zip(ink.lines, roles):
        if role == "dimension":
            lines.append(tuple(map(shift, line)))
            continue
        near, far = sorted(range(2), key=lambda i: abs(line[i][cross] - lane))
        if abs(line[near][cross] - lane) > 3 or (lane - line[far][cross]) * (lane + delta - line[far][cross]) <= 0:
            return None
        moved = list(line)
        moved[near] = shift(line[near])
        lines.append(tuple(moved))
    return Ink(tuple(lines), tuple(map(shift, ink.arrows)), tuple(map(shift, ink.labels)),
               tuple(map(shift, ink.arrow_tips)))


def _preview_external_label(ink, row, delta):
    """Slide text on an external dimension landing without moving arrows or witness lines."""
    axis = row["axis"]
    if len(ink.arrow_tips) != 2 or len(ink.arrows) != 2 or len(ink.labels) != 1:
        return None
    box = ink.labels[0]
    ends = [tip[axis] for tip in ink.arrow_tips]
    side = -1 if box[axis + 2] < min(ends) else 1 if box[axis] > max(ends) else 0
    if not side:
        return None
    edge = box[axis if side < 0 else axis + 2]
    arrow_extent = min(b[axis] for b in ink.arrows) if side < 0 else max(b[axis + 2] for b in ink.arrows)
    inner_label = box[axis + 2 if side < 0 else axis] + delta
    if side * (inner_label - arrow_extent) < .25:
        return None
    landings = [(i, end) for i, line in enumerate(ink.lines) if _stroke_role(line, row) == "dimension"
                for end in (0, 1) if abs(line[end][axis] - edge) < 1.
                and any(math.dist(line[1 - end], tip) < .15 for tip in ink.arrow_tips)]
    if len(landings) != 1:
        return None
    i, end = landings[0]
    moved = list(ink.lines[i])
    moved[end] = tuple(v + (delta if j == axis else 0) for j, v in enumerate(moved[end]))
    lines = list(ink.lines)
    lines[i] = tuple(moved)
    label = tuple(v + (delta if j % 2 == axis else 0) for j, v in enumerate(box))
    return Ink(tuple(lines), ink.arrows, (label,), ink.arrow_tips)


def _preview_diameter(ink, delta):
    """Approximate a one-arrow elbow leader; its tip stays on the native hole."""
    if not 2 <= len(ink.lines) <= 3 or len(ink.arrows) != 1 or len(ink.arrow_tips) != 1:
        return None
    landings = [i for i, (a, b) in enumerate(ink.lines) if abs(a[1] - b[1]) < .05]
    if len(landings) != 1:
        return None
    landing = ink.lines[landings[0]]
    tip = ink.arrow_tips[0]
    legs = [stroke for i, stroke in enumerate(ink.lines) if i != landings[0]]
    leaders = [stroke for stroke in legs if any(math.dist(a, b) <= .15 for a in stroke for b in landing)]
    if len(leaders) != 1:
        return None
    near, elbow = sorted(leaders[0], key=lambda p: math.dist(p, tip))
    stem = tuple(stroke for stroke in legs if stroke != leaders[0])
    if math.dist(near, tip) > .5 or any(
            min(math.dist(p, tip) for p in line) > .15 or math.dist(*line) >= math.dist(near, elbow)
            for line in stem):
        return None

    def shift(point):
        return tuple(x + delta[i % 2] for i, x in enumerate(point))

    old = (elbow[0] - tip[0], elbow[1] - tip[1])
    target = shift(elbow)
    new = (target[0] - tip[0], target[1] - tip[1])
    if math.hypot(*new) < 2 or sum(a * b for a, b in zip(old, new)) <= .7 * math.hypot(*old) * math.hypot(*new):
        return None
    if old[0] * new[0] <= 0:
        return None
    angle = math.atan2(new[1], new[0]) - math.atan2(old[1], old[0])
    cosine, sine = math.cos(angle), math.sin(angle)

    def rotate(point):
        x, y = point[0] - tip[0], point[1] - tip[1]
        return tip[0] + x * cosine - y * sine, tip[1] + x * sine + y * cosine

    x0, y0, x1, y1 = ink.arrows[0]
    arrow = _box(tuple(rotate(p) for p in ((x0, y0), (x0, y1), (x1, y0), (x1, y1))))
    return Ink((*stem, (rotate(near), target), tuple(map(shift, landing))), (arrow,),
               tuple(map(shift, ink.labels)), ink.arrow_tips)


def _text_contacts(first, second):
    kinds = set()
    if any(_overlaps(x, y) for x in first.labels for y in second.labels):
        kinds.add(("labels", 0))
    for i, (ink, other) in enumerate(((first, second), (second, first))):
        for label in other.labels:
            if any(_overlaps(a, label) for a in ink.arrows):
                kinds.add(("arrow", i))
            if any(stroke_in_box(line, label, .35) for line in ink.lines):
                kinds.add(("stroke", i))
    return kinds


def _conflict_groups(eligible, ink, findings, pdf_pairs):
    """Build small deterministic groups, prioritizing the pairs seen in the PDF."""
    pdf_neighbors = {frozenset(pair) for pair in pdf_pairs}
    pairs = [tuple(pair) for pair in pdf_pairs]
    for item in findings:
        if item.get("other") and item.get("classification") not in {"extension_crossing", "estimated_text_only"}:
            pairs.append((item["dimension"], item["other"]))
        elif item.get("opening") and item.get("classification") in {"opening_dimension_line", "text_over_opening"}:
            pairs.append((item["dimension"],))
    active = set(eligible).intersection(name for pair in pairs for name in pair)
    neighbors = {name: set() for name in eligible}
    for pair in pairs:
        if len(pair) != 2:
            continue
        a, b = pair
        if a in eligible and b in eligible and a != b:
            neighbors[a].add(b)
            neighbors[b].add(a)
    # Nearby labels compete for the same usable lanes even when their current ink clears.
    for a, b in combinations(sorted(eligible), 2):
        if (a in active or b in active) and any(_overlaps(
                (x[0]-5, x[1]-5, x[2]+5, x[3]+5), y) for x in ink[a].labels for y in ink[b].labels):
            neighbors[a].add(b)
            neighbors[b].add(a)
    used = set()
    for seed in dict.fromkeys(name for pair in pairs for name in pair):
        if seed not in active or seed in used:
            continue
        group = (seed, *sorted(neighbors[seed] - used, key=lambda n: (
            frozenset((seed, n)) not in pdf_neighbors, n not in active, n))[:2])
        used.update(group)
        yield group


def _joint_pair_score(first, second, first_row, second_row):
    kinds = _ink_conflicts(first, second)
    crosses_text = "text" in kinds
    crosses_text |= any(_overlaps(arrow, label) for a, b in ((first, second), (second, first))
                        for arrow in a.arrows for label in b.labels)
    if "line" in kinds and _crossing_kind(first, second, first_row, second_row) == "extension_crossing":
        kinds = tuple(k for k in kinds if k != "line")
    return int(crosses_text), len(kinds)


def _rounded_opening_hit(stroke, bounds):
    """Test a stroke against a round hole or axis-aligned capsule."""
    center = tuple((bounds[i] + bounds[i + 2]) / 2 for i in range(2))
    spans = tuple(bounds[i + 2] - bounds[i] for i in range(2))
    radius = min(spans) / 2
    reach = tuple(span / 2 - radius for span in spans)
    spine = tuple(tuple(c + sign * d for c, d in zip(center, reach)) for sign in (-1, 1))

    def distance(point, segment):
        a, b = segment
        delta = tuple(y - x for x, y in zip(a, b))
        norm = sum(v * v for v in delta)
        t = max(0, min(1, sum((p - x) * v for p, x, v in zip(point, a, delta)) / norm)) if norm else 0
        return math.dist(point, tuple(x + t * v for x, v in zip(a, delta)))

    return _crosses(stroke, spine, margin=0) or min(
        *(distance(p, spine) for p in stroke), *(distance(p, stroke) for p in spine)) < radius - .15


def _choose_joint_offsets(options, rows):
    """Enumerate bounded options using cached pair scores, with the baseline first."""
    pair_scores = {}
    for a, b in combinations(options, 2):
        original = _text_contacts(options[a][0][1], options[b][0][1])
        for ai, x in enumerate(options[a]):
            for bi, y in enumerate(options[b]):
                pair_scores[a, ai, b, bi] = (
                    None if _text_contacts(x[1], y[1]) - original
                    else _joint_pair_score(x[1], y[1], rows[a], rows[b]))

    def score(indices):
        chosen = [options[name][index] for name, index in zip(options, indices)]
        pairs = [pair_scores[a, ai, b, bi] for (a, ai), (b, bi) in combinations(zip(options, indices), 2)]
        if any(p is None for p in pairs):
            return (math.inf,) * 4
        return (sum(x[2][0] for x in chosen),
                sum(x[2][1] for x in chosen) + sum(p[0] for p in pairs),
                sum(x[2][2] for x in chosen) + sum(p[1] for p in pairs),
                sum(_offset_distance(x[0]) for x in chosen))

    baseline = (0,) * len(options)
    best = min(product(*(range(len(items)) for items in options.values())), key=score)
    return ({name: options[name][i][:2] for name, i in zip(options, best)}, score(baseline), score(best))


def _offset_distance(offset):
    return math.hypot(*offset) if isinstance(offset, tuple) else abs(offset)


def _joint_options(row, drawn, position, owner_bounds, obstacles, rows, opening_boxes,
                   rounded_openings, frame, reserved):
    cross = 1 - row["axis"]
    associated = {ref["slot_id"] for ref in row.get("slot_references", [])}
    associated.update(row.get("direct_openings", []))
    if row.get("owner_id"):
        associated.add(row["owner_id"])

    def score(option):
        hard = 0
        for key, box in opening_boxes.items():
            hits = _foreign_opening(option, box, own=key in associated)
            if key in rounded_openings and "dimension_or_extension_line" in hits:
                if not any(_rounded_opening_hit(line, box) for line in option.lines):
                    hits.remove("dimension_or_extension_line")
            hard += len(hits)
        hard += sum(len(_foreign_opening(option, box)) for box in reserved)
        hard += sum(not _inside(p, frame) for line in option.lines for p in line)
        hard += sum(not (_inside(b[:2], frame) and _inside(b[2:], frame)) for b in (*option.labels, *option.arrows))
        contacts = [_joint_pair_score(option, other, row, rows.get(key, {})) for key, other in obstacles.items()]
        return hard, sum(x[0] for x in contacts), sum(x[1] for x in contacts)

    base = score(drawn)
    choices = [(0., drawn, base)]
    original_contacts = {key: _text_contacts(drawn, other) for key, other in obstacles.items()}
    if row["kind"] == "diameter":
        deltas = [(x, y) for x, y in product((-8., -4., 0., 4., 8.), repeat=2)
                  if 0 < math.hypot(x, y) <= 9.]
    else:
        deltas = [-2., 2., -4., 4., -8., 8., -12., 12.]
        if _preview_external_label(drawn, row, 0.) is not None:
            deltas.extend(tuple(step if i == row["axis"] else lane for i in (0, 1))
                          for step in (-4., 4., -8., 8., -12., 12., -16., 16.)
                          for lane in (0., -2., 2., -4., 4.))
    if owner_bounds and row["kind"] == "linear":
        deltas.extend(round(p[cross] - position[cross], 3) for p in _candidates(owner_bounds, row["axis"])
                      if 1 < abs(p[cross] - position[cross]) <= 24)
    for delta in dict.fromkeys(deltas):
        if row["kind"] == "diameter":
            preview = _preview_diameter(drawn, delta)
        elif isinstance(delta, tuple):
            shifted = _preview_offset(drawn, row, delta[cross])
            preview = shifted and _preview_external_label(shifted, row, delta[row["axis"]])
        else:
            preview = _preview_offset(drawn, row, delta)
        if preview is not None and not any(_text_contacts(preview, other) - original_contacts[key]
                                           for key, other in obstacles.items()):
            quality = score(preview)
            if quality[0] <= base[0] and quality[1] <= base[1]:
                choices.append((delta, preview, quality))
    return choices[:1] + sorted(choices[1:], key=lambda c: (*c[2], _offset_distance(c[0])))[:6]


def plan_joint_layout(rows, ink, positions, opening_boxes, paper_mm, findings, pdf_pairs,
                      obstacles=(), centers=None, rounded_openings=()):
    """Plan a bounded set of local annotation moves. All inputs are sheet-mm snapshots."""
    ink = dict(ink)
    eligible = {n for n, row in rows.items() if n in positions and ink[n].labels and (
        (row["kind"] == "linear" and row["category"] in _LOCAL_DIMENSIONS)
        or (row["kind"] == "diameter" and row["category"] == "hole-size"
            and len(row.get("direct_openings", ())) == 1
            and row["direct_openings"][0] in rounded_openings
            and _preview_diameter(ink[n], (0., 0.)) is not None))}
    w, h = paper_mm
    frame = (18., 10., w - 10, h - 10)
    reserved = [(w - 190, 10, w - 10, 66)]
    for name, row in rows.items():
        if row["category"] in _OUTER_DIMENSIONS and name in ink:
            reserved.extend(ink[name].labels)
            for line in ink[name].lines:
                if _stroke_role(line, row) == "dimension":
                    x0, y0, x1, y1 = _box(line)
                    reserved.append((x0 - 1, y0 - 1, x1 + 1, y1 + 1))
    moves = []
    for group in _conflict_groups(eligible, ink, findings, pdf_pairs):
        fixed = {n: item for n, item in ink.items() if n not in group}
        fixed.update({f"annotation-{i}": item for i, item in enumerate(obstacles)})
        options = {}
        for name in group:
            row = rows[name]
            owner = row.get("owner_id") or next((ref["slot_id"] for ref in row.get("slot_references", [])), None)
            if row["kind"] == "diameter":
                owner = row["direct_openings"][0]
            neighbors = {**fixed, **{n: item for n, item in (centers or {}).items() if n != owner}}
            options[name] = _joint_options(row, ink[name], positions[name], opening_boxes.get(owner),
                                           neighbors, rows, opening_boxes, rounded_openings, frame, reserved)
        chosen, before, after = _choose_joint_offsets(options, rows)
        if after[:3] >= before[:3] or any(new > old for new, old in zip(after[:2], before[:2])):
            continue
        for name, (delta, preview) in chosen.items():
            if delta:
                pos = positions[name]
                cross = 1 - rows[name]["axis"]
                offset = delta if isinstance(delta, tuple) else tuple(delta if i == cross else 0 for i in range(2))
                ink[name] = preview
                moves.append({"dimension": name, "group": group, "initial_mm": pos,
                              "selected_mm": tuple(v + d for v, d in zip(pos, offset)),
                              "predicted_before": before[:3], "predicted_after": after[:3]})
    return moves


def _focused_findings(findings, pairs):
    if pairs is None:
        return findings
    pairs = {frozenset(pair) for pair in pairs}
    return [item for item in findings if frozenset((item["dimension"], item.get("other"))) in pairs]


def apply_joint_layout(view, created, openings, feature_groups, paper_mm, layout, rendering, *, focus_pairs=None):
    entities = {read(ann, "GetName"): (ann, display) for ann, display in _annotations(view)}
    rows = {"CAD_SM_DIM_" + row["id"]: row for row in created}
    ink = {n: _display_ink(read(display, "GetDisplayData")) for n, (_, display) in entities.items()}
    positions = {n: tuple(v * 1000 for v in read(ann, "GetPosition")[:2]) for n, (ann, _) in entities.items()}
    pdf_boxes = {item["dimension_name"]: item.get("ink_box_mm", item["box_mm"]) for item in rendering["matched"]}
    ink = {n: Ink(i.lines, i.arrows, (pdf_boxes[n],) if n in pdf_boxes else i.labels, i.arrow_tips)
           for n, i in ink.items()}
    moves = plan_joint_layout(rows, ink, positions, _sheet_openings(view, openings), paper_mm,
                              _focused_findings(layout["findings"], focus_pairs),
                              rendering["collisions"], _obstacles(view),
                              _centerlines(view, feature_groups),
                              {f.id for f in openings if f.kind in {"hole", "obround"}})
    _apply_joint_moves({n: entity[0] for n, entity in entities.items()}, moves)
    return moves


def _apply_joint_moves(annotations, moves):
    for move in moves:
        x, y = move["selected_mm"]
        if not read(annotations[move["dimension"]], "SetPosition2", x / 1000, y / 1000, 0.):
            raise RuntimeError(f"Could not apply joint annotation position for {move['dimension']}")


def reapply_joint_moves(view, moves):
    _apply_joint_moves({read(ann, "GetName"): ann for ann, _ in _annotations(view)}, moves)


# swDimensionArrowsSide_e, verified with the 2025 type library.
_INSIDE, _OUTSIDE = 0, 1


def _arrow_options(drawn):
    """Reconstruct both native placements from the two measured arrow heads."""
    if len(drawn.arrows) != 2 or len(drawn.arrow_tips) != 2:
        return
    tips = sorted(drawn.arrow_tips)
    if abs(tips[0][1] - tips[1][1]) > .01:
        return
    length = max(b[2] - b[0] for b in drawn.arrows)
    half = max(b[3] - b[1] for b in drawn.arrows) / 2
    for mode in (_INSIDE, _OUTSIDE):
        if mode == _INSIDE and tips[1][0] - tips[0][0] < 2 * length + .25:
            continue
        dx = length if mode == _INSIDE else -length
        yield mode, tuple((min(x, x + d), y - half, max(x, x + d), y + half)
                          for (x, y), d in zip(tips, (dx, -dx)))


def _fan_positions(items, gap=3.):
    """Separate consecutive labels, keeping their order and group centroid."""
    positions = []
    for center, width in items:
        if positions:
            center = max(center, positions[-1] + (items[len(positions)-1][1] + width) / 2 + gap)
        positions.append(center)
    # Balance only runs that actually competed for space.
    start = 0
    for end in range(1, len(items) + 1):
        if end < len(items) and positions[end] - positions[end-1] <= (items[end][1] + items[end-1][1])/2 + gap + .01:
            continue
        shift = sum(positions[i] - items[i][0] for i in range(start, end)) / (end - start)
        for i in range(start, end):
            positions[i] -= shift
        start = end
    return positions


def plan_chain_displays(rows, ink, positions, paper_mm, common_rows=(), conflicts=(), opening_boxes=()):
    """Plan native display edits on existing annotation identities, in sheet millimetres."""
    width, height = paper_mm
    frame = (19., 12., width-12., height-12.)
    reserved = [(width-190, 10, width-10, 67), *opening_boxes]
    groups = defaultdict(list)
    def midpoint(n):
        return tuple(sum(x)/2 for x in zip(*ink[n].arrow_tips))

    def label_width(n):
        return max(8., sum(b[2] - b[0] for b in ink[n].labels))

    for n, row in rows.items():
        if n not in ink or not ink[n].labels or len(ink[n].arrow_tips) != 2 or row["axis"] != 0:
            continue
        if row["category"] in {"opening-edge", "center-chain"} and row["group"]:
            groups[row["group"]].append(n)

    edits = {}
    occupied = []
    planned_ink = {}
    def candidate_cost(label, leaders, fixed):
        if not (_inside(label[:2], frame) and _inside(label[2:], frame)):
            return math.inf
        if any(_overlaps(label, b, -.8) for b in (*reserved, *occupied)):
            return math.inf
        preview = Ink(lines=leaders, labels=(label,))
        if any(_text_contacts(preview, other) for other in fixed):
            return math.inf
        return sum("line" in _ink_conflicts(preview, other) for other in fixed)

    for group in groups.values():
        group.sort(key=lambda n: midpoint(n)[0])
        short = [n for n in group if math.dist(*ink[n].arrow_tips) < label_width(n) + 6.]
        if len(short) < 3 or max(midpoint(n)[1] for n in group) - min(midpoint(n)[1] for n in group) > 4:
            continue
        lane = midpoint(group[0])[1]
        sign = 1 if lane > height/2 else -1
        # Open a corridor by shifting the parallel outer channels together.
        outer = {n for n in rows if n not in group and n in ink and rows[n]["axis"] == 0
                 and rows[n]["kind"] == "linear" and len(ink[n].arrow_tips) == 2
                 and (midpoint(n)[1] - lane) * sign > 4}
        distance = 30.
        if any(not _inside((positions[n][0], positions[n][1]+sign*distance), frame) for n in outer):
            continue
        shifted = {n: _preview_offset(ink[n], rows[n], sign*distance) for n in outer}
        if any(item is None or any(set(_foreign_opening(item, b)) - set(_foreign_opening(ink[n], b))
                                   for b in reserved) for n, item in shifted.items()):
            continue
        fixed = [shifted.get(n, planned_ink.get(n, item)) for n, item in ink.items() if n not in short]
        if any(_text_contacts(item, peer) - _text_contacts(ink[n], peer)
               for n, item in shifted.items() for k, peer in ink.items() if k not in outer and k not in short):
            continue
        points = [(midpoint(n)[0], label_width(n)) for n in short]
        targets = _fan_positions(points)
        planned, leaders, labels, previews = {}, [], [], {}
        for n, target in zip(short, targets):
            x, y = midpoint(n)
            half = label_width(n)/2
            choices = []
            for level, direction in product((0., 6.), _arrow_options(ink[n])):
                mode, arrows = direction
                dy = sign*level
                arrows = tuple((a, b+dy, c, d+dy) for a,b,c,d in arrows)
                obstruction = sum(_overlaps(a,b) for a in arrows for other in fixed for b in other.arrows)
                for shift, rise in product((0., -2., 2., -5., 5., 10., 15., 20., 25.), (21., 27., 16.)):
                    tx, ty = target+shift, lane+sign*rise
                    if tx-half < max((b[2] for b in labels), default=0.)+1:
                        continue
                    label = (tx-half, ty-3.2, tx+half, ty+3.2)
                    elbow = (tx + (half if tx < x else -half), ty-2.85)
                    line = ((x, y+dy), elbow)
                    if any(_crosses(line, prev) for prev in leaders):
                        continue
                    cost = candidate_cost(label, (line,), fixed)
                    if math.isfinite(cost):
                        choices.append(((obstruction, cost, mode, level, abs(shift), abs(rise-21.)),
                                        mode, dy, line, label, arrows, (tx, ty)))
            if not choices:
                break
            _, mode, dy, line, label, arrows, text = min(choices)
            planned[n] = dict(side=mode, offset=True, lane_mm=(positions[n][0], y+dy), text_mm=text)
            labels.append(label)
            leaders.append(line)
            previews[n] = Ink(lines=(line,), arrows=arrows, labels=(label,))
            fixed.append(previews[n])
        if len(planned) != len(short):
            continue
        edits.update(planned)
        planned_ink.update(shifted)
        planned_ink.update(previews)
        for n in outer:
            edits[n] = dict(lane_mm=(positions[n][0], positions[n][1]+sign*distance))
        occupied.extend(labels)

    # A conflicting external label can use blank space beyond the witness lines.
    targets = set(common_rows) | {n for pair in conflicts for n in pair}
    for n in sorted(targets):
        if n not in rows or n in edits or len(ink[n].arrow_tips) != 2 or rows[n]["kind"] != "linear":
            continue
        x, y = midpoint(n)
        side = 1 if x > width/2 else -1
        outward = 1 if y > height/2 else -1
        fixed = [planned_ink.get(k, i) for k, i in ink.items() if k != n]
        # The row prefix is horizontal even for an originally vertical dimension.
        half = max(label_width(n)/2, 17. if n in common_rows else 6.)
        options = []
        directions = (side, -side) if n in common_rows else (side,)
        for direction, reach, rise in product(directions, range(20, 108, 4), (10, 18, 26, 34, 42, -12, -22, -34, -46, -60)):
            tx, ty = x+direction*reach, y+outward*rise
            if n in common_rows and any(
                    min(abs(tx - v) for v in (b[0], b[2])) < half+2 and
                    min(abs(ty - v) for v in (b[1], b[3])) < 26 for b in occupied):
                continue
            label = (tx-half, ty-4, tx+half, ty+4)
            line = ((x,y), (tx-direction*half, ty-2.85))
            if any(_crosses(line, other) for preview in planned_ink.values()
                   for other in preview.lines if abs(other[0][0]-other[1][0]) > .01
                   and abs(other[0][1]-other[1][1]) > .01):
                continue
            cost = candidate_cost(label, (line,), fixed)
            if math.isfinite(cost):
                options.append((cost, reach+abs(rise), label, (tx,ty), line))
        if options:
            _, _, label, text, line = min(options)
            edits[n] = dict(offset=True, text_mm=text)
            planned_ink[n] = Ink(lines=(line,), labels=(label,))
            occupied.append(label)
    return edits


def apply_chain_displays(entities, edits):
    """Move the dimension lane first. OffsetText then moves only the native leader endpoint."""
    for name, edit in edits.items():
        ann, display = entities[name]
        for field in ("lane_mm", "text_mm"):
            if field not in edit:
                continue
            if field == "text_mm":
                if "side" in edit:
                    display.ArrowSide = edit["side"]
                display.OffsetText = True
            x, y = edit[field]
            if not read(ann, "SetPosition2", x/1000, y/1000, 0.):
                raise RuntimeError(f"Cannot position {name} at {field}")
            if field == "text_mm" and (not read(display, "OffsetText") or
                    ("side" in edit and read(display, "ArrowSide") != edit["side"])):
                raise RuntimeError(f"Native display setting rejected for {name}")


def audit_slot_layout(view, created, openings, feature_groups, paper_mm, rendering=None):
    rows = {"CAD_SM_DIM_" + row["id"]: row for row in created}
    boxes = _sheet_openings(view, openings)
    centers = _centerlines(view, feature_groups)
    ink = {read(a, "GetName"): _display_ink(read(d, "GetDisplayData")) for a, d in _annotations(view)}
    other = _obstacles(view)
    pdf_boxes = {item["dimension_name"]: item.get("ink_box_mm", item["box_mm"])
                 for item in (rendering or {}).get("matched", [])}
    pdf_pairs = {frozenset(pair) for pair in (rendering or {}).get("collisions", [])}
    w, h = paper_mm
    findings = []
    for name, drawn in ink.items():
        row = rows.get(name, {})
        owner = row.get("owner_id")
        associated = {ref.get("slot_id") for ref in row.get("slot_references", [])}
        if owner:
            associated.add(owner)
        associated.update(row.get("direct_openings", []))
        if row.get("category") in {"slot-size", "slot-width", "hole-size"} and (
                not associated or not associated <= boxes.keys()):
            findings.append({"dimension": name, "collision": "ownership", "classification": "ownership"})
        for key, bounds in boxes.items():
            for kind in _foreign_opening(drawn, bounds, own=key in associated):
                classification = kind
                if kind == "dimension_or_extension_line":
                    roles = {_stroke_role(line, row) for line in drawn.lines if stroke_in_box(line, bounds)}
                    if "dimension" in roles:
                        classification = "opening_dimension_line"
                    elif roles == {"extension"}:
                        classification = "opening_extension_line"
                elif kind == "text":
                    classification = ("estimated_text" if name not in pdf_boxes else
                                      "text_over_opening" if _overlaps(pdf_boxes[name], bounds) else "estimated_text_only")
                findings.append({"dimension": name, "opening": key, "collision": kind, "classification": classification})
        for key, center in centers.items():
            if key not in associated and _ink_conflicts(drawn, center):
                findings.append({"dimension": name, "opening": key, "collision": "centerline", "classification": "centerline"})
        if _foreign_opening(drawn, (w - 190, 10, w - 10, 66)) or any(
            not _inside(p, (17, 9, w - 9, h - 9)) for line in drawn.lines for p in line
        ):
            findings.append({"dimension": name, "collision": "frame_or_titleblock", "classification": "frame_or_titleblock"})
        if any(_ink_conflicts(drawn, annotation) for annotation in other):
            findings.append({"dimension": name, "collision": "annotation", "classification": "annotation"})
        for key, second in ink.items():
            if key <= name:
                continue
            names = (name, key)
            contacts = _pdf_ink_contacts(drawn, second, names, pdf_boxes)
            confirmed = set(contacts)
            for kind in _ink_conflicts(drawn, second):
                classification = _pair_finding(kind, names, drawn, second, rows, pdf_boxes, pdf_pairs)
                if kind != "arrow" or ("arrow", "arrow_over_pdf_text_box") not in confirmed:
                    confirmed.add((kind, classification))
            for kind, classification in sorted(confirmed):
                findings.append({"dimension": name, "other": key, "collision": kind, "classification": classification})
    return {"findings": findings, "classification_counts": dict(Counter(f["classification"] for f in findings)),
            "checked_dimensions": len(ink),
            "checked_openings": len(boxes), "checked_center_marks": len(centers)}
