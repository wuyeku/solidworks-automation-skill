"""Place slot specifications using rendered SolidWorks dimensions on the sheet."""
from __future__ import annotations

from dataclasses import dataclass
import math

from scripts.sw_connect import get_com_member as read


@dataclass(frozen=True)
class Ink:
    lines: tuple = ()
    arrows: tuple = ()
    labels: tuple = ()


def _box(points):
    x, y = zip(*points)
    return min(x), min(y), max(x), max(y)


def _polygon_edges(points):
    return tuple(zip(points, points[1:] + points[:1]))


def _inside(point, box, margin=0):
    return all(box[i] + margin < point[i] < box[i + 2] - margin for i in (0, 1))


def _overlaps(a, b, slack=.15):
    return all(min(a[i + 2], b[i + 2]) - max(a[i], b[i]) > slack for i in (0, 1))


def _crosses(first, second):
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
    return .02 < t < .98 and .02 < s < .98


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
    lines, arrows, labels = [], [], []
    for i in range(read(data, "GetLineCount")):
        _, x, y, _, ex, ey, _ = read(data, "GetLineAtIndex", i)
        lines.append(((x * 1000, y * 1000), (ex * 1000, ey * 1000)))
    for i in range(read(data, "GetArrowHeadCount")):
        x, y, _, dx, dy, _, length, width, _ = read(data, "GetArrowHeadAtIndex", i)
        x, y, length, width = [v * 1000 for v in (x, y, length, width)]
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
    return Ink(tuple(lines), tuple(arrows), tuple(labels))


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
    scale = read(view, "ScaleDecimal") * 1000
    pos = tuple(v * 1000 for v in read(view, "Position")[:2])
    return {key: Ink(lines=tuple(tuple(tuple(v * scale + off for v, off in zip(p, pos)) for p in arm)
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


def audit_slot_layout(view, created, openings, feature_groups, paper_mm):
    rows = {"CAD_SM_DIM_" + row["id"]: row for row in created}
    boxes = _sheet_openings(view, openings)
    centers = _centerlines(view, feature_groups)
    ink = {read(a, "GetName"): _display_ink(read(d, "GetDisplayData")) for a, d in _annotations(view)}
    other = _obstacles(view)
    w, h = paper_mm
    findings = []
    for name, drawn in ink.items():
        row = rows.get(name, {})
        owner = row.get("owner_id")
        associated = {ref.get("slot_id") for ref in row.get("slot_references", [])}
        if owner:
            associated.add(owner)
        associated.update(row.get("direct_openings", []))
        for key, bounds in boxes.items():
            for kind in _foreign_opening(drawn, bounds, own=key in associated):
                findings.append({"dimension": name, "opening": key, "collision": kind})
        for key, center in centers.items():
            if key not in associated and _ink_conflicts(drawn, center):
                findings.append({"dimension": name, "opening": key, "collision": "centerline"})
        if _foreign_opening(drawn, (w - 190, 10, w - 10, 66)) or any(
            not _inside(p, (17, 9, w - 9, h - 9)) for line in drawn.lines for p in line
        ):
            findings.append({"dimension": name, "collision": "frame_or_titleblock"})
        if any(_ink_conflicts(drawn, annotation) for annotation in other):
            findings.append({"dimension": name, "collision": "annotation"})
        for key, second in ink.items():
            if key <= name:
                continue
            for kind in _ink_conflicts(drawn, second):
                findings.append({"dimension": name, "other": key, "collision": kind})
    return {"findings": findings, "checked_dimensions": len(ink),
            "checked_openings": len(boxes), "checked_center_marks": len(centers)}
