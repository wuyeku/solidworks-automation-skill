"""Create a single-sheet GB drawing from the part's saved, already-flat state."""
from __future__ import annotations

import json
import math
import os
from pathlib import Path
import shutil

from scripts.sheet_metal_geometry import _classify, _component_rows
from scripts.sw_connect import activate_document, create_empty_dispatch_variant, find_template, get_com_member as r, save_document
from scripts.sw_drawing_flat_layout import Anchor, Edge, Opening, arrange_dimensions, review_dimension_plan, select_dimensions
from scripts.sw_drawing_sheet_metal import PAPER_CODES, PAPER_MM, _items, _optional, _place_view, add_associative_sheet_dimension, add_flat_center_marks
from scripts.sw_drawing_slot_layout import (
    apply_joint_layout, audit_slot_layout, layout_improves, layout_quality,
    new_pdf_text_contacts, optimize_slot_layout, reapply_joint_moves,
    refine_slot_pairs, unaffected_joint_moves,
)


# SolidWorks 2025 swconst.tlb: drawing drafting preference and option IDs.
_LINEAR_PRECISION = 24
_LINEAR_OPTIONS = (200, 204, 206, 208)  # dimensions, diameter, linear, radius
_TRAILING_ZEROES = 15
_DOCUMENT_PRECISION = -2
_SLOT_CENTER_TOLERANCE_M = 1e-5
_SKETCH_POINT_ATTACHMENT = 25


def _set_dimension_defaults(drawing, settings):
    ext = r(drawing, "Extension")
    digits = settings.get("linear", 2)
    trailing = 1 if settings.get("trailingZeros", "show") == "show" else 2
    for preference, option, value in [*[(_LINEAR_PRECISION, opt, digits) for opt in _LINEAR_OPTIONS], (_TRAILING_ZEROES, 0, trailing)]:
        if not r(ext, "SetUserPreferenceInteger", preference, option, value):
            raise RuntimeError("Could not set native drawing precision preference")
        if r(ext, "GetUserPreferenceInteger", preference, option) != value:
            raise RuntimeError("Native drawing precision preference did not read back")


def _persistent_ref(ext, entity):
    value = _optional(ext, "GetPersistReference3", entity)
    return bytes(value).hex() if value else None


def _attachments_match(ext, expected, actual):
    remaining = list(actual)
    for reference in expected:
        if not reference:
            return False
        for i, candidate in enumerate(remaining):
            if candidate and (reference == candidate or _optional(ext, "IsSamePersistentID", bytes.fromhex(reference), bytes.fromhex(candidate)) is True):
                remaining.pop(i)
                break
        else:
            return False
    return not remaining


def _bend_point_identity(point):
    return tuple(r(point, "GetID")), tuple(r(point, axis) for axis in "XYZ")


def _bend_attachments_match(ext, row, current, entities, types, bends):
    """Compare the native bend endpoint in the reopened view, where its ID is scoped."""
    if len(current) != 2 or len(entities) != 2 or len(types) != 2:
        return False
    endpoints = {_bend_point_identity(p.ref) for bend in bends for p in (bend.start, bend.end)
                 if math.dist(p.xy, row["anchor_mm"][1]) < .0001}
    if len(endpoints) != 1:
        return False
    for index, (entity, kind) in enumerate(zip(entities, types)):
        if (entity is not None and kind == _SKETCH_POINT_ATTACHMENT
                and _bend_point_identity(entity) in endpoints
                and _attachments_match(ext, row["native_refs"][:1], [current[1 - index]])):
            return True
    return False


def _saved_geometry(model, *, require_sheet_metal=True):
    from scripts.sw_assembly import iter_feature_tree

    active = r(r(r(model, "ConfigurationManager"), "ActiveConfiguration"), "Name")
    box = tuple(r(model, "GetPartBox", True))
    spans = [(box[i + 3] - box[i]) * 1000 for i in range(3)]
    thickness_axis = min(range(3), key=spans.__getitem__)
    flat_features = []
    thickness = None
    for feature, _ in iter_feature_tree(model):
        kind = r(feature, "GetTypeName2")
        if kind == "FlatPattern":
            flat_features.append(not r(feature, "IsSuppressed"))
        if kind == "SheetMetal" and thickness is None:
            thickness = float(r(r(feature, "GetDefinition"), "Thickness")) * 1000
    state = {"configuration": active, "extents_mm": spans, "thickness_mm": thickness,
             "thickness_axis": thickness_axis, "active_flat_patterns": flat_features,
             "dirty": bool(r(model, "GetSaveFlag"))}
    if require_sheet_metal:
        if not flat_features or not all(flat_features) or thickness is None or not math.isclose(spans[thickness_axis], thickness, abs_tol=.02):
            raise ValueError(f"SHEET_METAL_SAVED_GEOMETRY_NOT_FLAT: {state}")
    else:
        bodies = _items(r(model, "GetBodies2", 0, True))
        if len(bodies) != 1:
            raise ValueError("Slot-center drawing requires a single planar plate body")
        faces = sorted(_items(r(bodies[0], "GetFaces")), key=lambda face: r(face, "GetArea"), reverse=True)[:2]
        normals = [r(face, "Normal") for face in faces]
        if (len(normals) != 2 or any(not n or abs(n[thickness_axis]) < .99999 for n in normals)
                or normals[0][thickness_axis] * normals[1][thickness_axis] > 0):
            raise ValueError("Slot-center drawing requires opposing faces normal to a standard view")
        state["thickness_mm"] = spans[thickness_axis]
    return state


def _projection(view):
    matrix = r(r(view, "ModelToViewTransform"), "ArrayData")

    def project(point):
        return tuple(round(1000 * sum(point[k] * matrix[k * 3 + i] for k in range(3)), 6) for i in (0, 1))

    return project


def _edge_anchor(vertex, project):
    return None if vertex is None else Anchor(project(r(vertex, "GetPoint")), vertex)


def _angle(point, center):
    return math.degrees(math.atan2(point[1] - center[1], point[0] - center[0])) % 360


def read_existing_flat_view(view):
    from ezdxf.entities import Arc, Circle, Line

    project = _projection(view)
    mapping = {}
    signatures = set()
    entities = []
    unsupported = []
    for component in _items(r(view, "GetVisibleComponents")):
        for edge in _items(r(view, "GetVisibleEntities2", component, 1)):
            curve = r(edge, "GetCurve")
            start = _edge_anchor(r(edge, "GetStartVertex"), project)
            end = _edge_anchor(r(edge, "GetEndVertex"), project)
            center = None
            radius = 0.
            if r(curve, "IsLine"):
                if start is None or end is None or math.dist(start.xy, end.xy) < .001:
                    continue
                signature = ("line", *sorted((start.xy, end.xy)))
                entity = Line.new(dxfattribs={"start": start.xy, "end": end.xy})
            elif r(curve, "IsCircle"):
                params = r(curve, "CircleParams")
                center = Anchor(project(params[:3]), edge)
                radius = round(params[6] * 1000, 6)
                attribs = {"center": center.xy, "radius": radius}
                if start is None or end is None or math.dist(start.xy, end.xy) < .001:
                    signature = ("circle", center.xy, radius)
                    entity = Circle.new(dxfattribs=attribs)
                else:
                    data = r(edge, "GetCurveParams3")
                    middle = project(r(curve, "Evaluate2", (r(data, "UMinValue") + r(data, "UMaxValue")) / 2, 0)[:3])
                    a, b = _angle(start.xy, center.xy), _angle(end.xy, center.xy)
                    if (_angle(middle, center.xy) - a) % 360 > (b - a) % 360:
                        a, b = b, a
                    signature = ("arc", center.xy, radius, *sorted((start.xy, end.xy)), middle)
                    entity = Arc.new(dxfattribs={**attribs, "start_angle": a, "end_angle": b})
            else:
                unsupported.append("visible non-linear/non-circular edge")
                continue
            if signature not in signatures:
                signatures.add(signature)
                entities.append(entity)
                mapping[entity] = Edge(start, end, edge, center, radius)

    geometry = _classify(_component_rows(entities, include_entities=True))
    outer = geometry["outer_boundary"][0]
    bounds = tuple(outer["dxf_bbox_mm"][k] for k in ("left", "bottom", "right", "top"))
    outline = tuple(mapping[e] for e in outer["entities"])
    openings = []
    rows = sorted(geometry["round_holes"] + geometry["cutouts"], key=lambda row: row["dxf_center_mm"])
    for i, row in enumerate(rows, 1):
        types = row["entity_types"]
        size = row["width_mm"], row["height_mm"]
        edges = tuple(mapping[e] for e in row["entities"])
        center = tuple(row["dxf_center_mm"])
        if "CIRCLE" in types:
            kind = "hole"
        elif types == {"ARC": 2, "LINE": 2} and len(row["radii_mm"]) == 1 and abs(min(size) / 2 - row["radii_mm"][0]) < .01:
            kind = "obround"
            caps = [edge.center.xy for edge in edges if edge.center]
            radius = row["radii_mm"][0]
            size = tuple(round(abs(a - b) + 2 * radius, 6) for a, b in zip(*caps))
            center = tuple(round((a + b) / 2, 6) for a, b in zip(*caps))
        elif types == {"LINE": 4} and all(
            0 in (round(abs(e.start.xy[0] - e.end.xy[0]), 3), round(abs(e.start.xy[1] - e.end.xy[1]), 3))
            for e in (mapping[entity] for entity in row["entities"])
        ):
            kind = "rectangle"
        elif types == {"LINE": 4, "ARC": 4} and all(
            min(abs(e.start.xy[i] - e.end.xy[i]) for i in (0, 1)) < .01 for e in edges if not e.center
        ):
            kind = "rounded_rectangle"
        else:
            kind = "cutout"
        openings.append(Opening(f"P{i:03}", center, size, kind, edges))
    return outline, openings, _read_bend_lines(view, project), bounds, unsupported


def _read_bend_lines(view, project):
    bends = []
    for segment in _items(r(view, "GetBendLines")):
        if not r(segment, "IsBendLine"):
            continue
        sketch = r(segment, "GetSketch")
        matrix = r(r(r(sketch, "ModelToSketchTransform"), "Inverse"), "ArrayData")
        points = []
        for name in ("GetStartPoint2", "GetEndPoint2"):
            point = r(segment, name)
            xyz = [r(point, coordinate) for coordinate in "XYZ"]
            model_point = [sum(xyz[j] * matrix[j * 3 + i] for j in range(3)) * matrix[12] + matrix[9 + i]
                           for i in range(3)]
            points.append(Anchor(project(model_point), point))
        bends.append(Edge(*points, segment))
    return bends


_LANDSCAPE_GB = ("A4", "A3", "A2", "A1", "A0")
_FLAT_SCALES = (5., 2., 1., .5, .4, .25, .2, .125, .1, .05, .02)


def _choose_paper(bounds, dimensions, openings, requested_paper=None, requested_scale=None, *,
                  outline=(), available_formats):
    width, height = bounds[2] - bounds[0], bounds[3] - bounds[1]
    available = ", ".join(available_formats) or "none"
    if requested_paper and requested_paper not in available_formats:
        raise ValueError(f"Native GB sheet format not found for {requested_paper}. Available: {available}")
    candidates = (requested_paper,) if requested_paper else tuple(p for p in _LANDSCAPE_GB if p in available_formats)
    if not candidates:
        raise ValueError("No native GB landscape sheet formats are available")
    if width <= 0 or height <= 0:
        raise ValueError("Existing-flat view has an invalid projected envelope")
    if isinstance(requested_scale, str):
        numerator, denominator = map(float, requested_scale.split(":"))
        if min(numerator, denominator) <= 0:
            raise ValueError("Drawing scale must be positive")
        requested_scale = numerator / denominator
    opening_span = min((min(f.size) for f in openings if min(f.size) > 0), default=math.inf)
    # Keep the narrowest opening at least 0.5 mm wide on paper. For automatic scale,
    # also avoid reductions below half the best envelope fit on an installed format.
    fits = {paper: min((PAPER_MM[paper][0] - 74) / width, (PAPER_MM[paper][1] - 94) / height)
            for paper in candidates}
    minimum_scale = max(.5 / opening_span, min(1., max(fits.values()) / 2) if requested_scale is None else 0.)
    scales = (float(requested_scale),) if requested_scale is not None else _FLAT_SCALES
    if not all(math.isfinite(value) and value > 0 for value in scales):
        raise ValueError("Drawing scale must be positive")
    best_blocked = None
    for paper in candidates:
        for scale in scales:
            if scale > fits[paper] + 1e-8 or scale + 1e-8 < minimum_scale:
                continue
            layout = arrange_dimensions(dimensions, bounds, PAPER_MM[paper], scale, openings, outline)
            if not layout["conflicts"]:
                return paper, scale, layout
            count = len(layout["conflicts"])
            if best_blocked is None or count < best_blocked[0]:
                best_blocked = (count, paper, scale, layout["conflicts"][0])
    detail = (f" Closest layout: {best_blocked[1]} at {best_blocked[2]:g}, "
              f"{best_blocked[0]} conflict(s), including {best_blocked[3]}." if best_blocked
              else f" Envelope {width:.3f} x {height:.3f} mm, minimum readable scale {minimum_scale:.4g}.")
    raise ValueError(f"SHEET_METAL_SINGLE_SHEET_LAYOUT_DOES_NOT_FIT. Available GB formats: {available}.{detail}")


def _gb_formats(sw, sheet):
    current = Path(r(sheet, "GetTemplateName") or ".")
    root = Path(os.environ["ProgramData"]) / "SOLIDWORKS" / f"SOLIDWORKS {int(str(r(sw, 'RevisionNumber')).split('.')[0]) + 1992}" / "lang"
    eastern = root / "Chinese-Simplified" / "sheetformat"
    directories = tuple(dict.fromkeys((current.parent, eastern, *sorted(root.glob("*/sheetformat")))))
    formats = {}
    for paper in PAPER_MM:
        name = f"{paper.lower().removesuffix('p')} - gb.slddrt"
        for directory in directories:
            candidate = directory / name
            if candidate.is_file():
                formats[paper] = candidate
                break
    return formats


def _set_sheet(sw, drawing, paper, scale, template):
    sheet = r(drawing, "GetCurrentSheet")
    sheet.SetName("展开图")
    drawing._FlagAsMethod("SetupSheet6")
    numerator, denominator = (1., 1. / scale) if scale <= 1 else (scale, 1.)
    if not r(drawing, "SetupSheet6", r(sheet, "GetName"), PAPER_CODES[paper], 12,
             numerator, denominator, True, str(template), 0., 0., "", True, 0., 0., 0., 0., 0, 0):
        raise RuntimeError("GB sheet setup failed")
    sheet = r(drawing, "GetCurrentSheet")
    props = r(sheet, "GetProperties2")
    if not (bool(props[4]) and math.isclose(props[2] / props[3], scale, abs_tol=1e-8)
            and all(math.isclose(a * 1000, b, abs_tol=.001) for a, b in zip(props[5:7], PAPER_MM[paper]))):
        raise RuntimeError("GB sheet size, projection or scale mismatch")
    return sheet, template


def _center_mark_entries(view):
    mark = _optional(view, "GetFirstCenterMark2") or _optional(view, "GetFirstCenterMark")
    while mark is not None:
        annotation = r(mark, "GetAnnotation")
        position = _optional(mark, "GetPosition", 0)
        if position is not None and len(position) >= 2:
            yield mark, annotation, tuple(position[:2])
        mark = _optional(mark, "GetNext")


class _CenterMarkFrame:
    """Convert between native center-mark sketch coordinates and the rotated view."""

    def __init__(self, view):
        angle = r(view, "Angle")
        self.cosine, self.sine = math.cos(angle), math.sin(angle)
        self.scale = r(view, "ScaleDecimal")
        self.origin = r(view, "Position")[:2]
        self.translation = r(r(view, "ModelToViewTransform"), "ArrayData")[9:11]

    def _rotate_to_view(self, xy):
        x, y = xy
        return self.cosine * x - self.sine * y, self.sine * x + self.cosine * y

    def from_projected(self, projected_mm):
        # _projection retains the view rotation but omits scale and translation.
        x, y = tuple(v / 1000 + (t - p) / self.scale
                     for v, t, p in zip(projected_mm, self.translation, self.origin))
        return self.cosine * x + self.sine * y, -self.sine * x + self.cosine * y

    def to_sheet(self, local_m):
        return tuple(p + v * self.scale for p, v in zip(self.origin, self._rotate_to_view(local_m)))

    def arm_axis(self, start, end):
        delta_x, delta_y = self._rotate_to_view((end[0] - start[0], end[1] - start[1]))
        # The vertical arm controls X and the horizontal arm controls Y.
        return 0 if abs(delta_x) < abs(delta_y) else 1


def _validate_slot_center(slot_id, annotation, expected, actual):
    distance = math.dist(expected, actual)
    if not distance < _SLOT_CENTER_TOLERANCE_M:
        check, reason = "position", "mark is outside the whole-slot center tolerance"
    elif (annotation_type := r(annotation, "GetType")) != 13:
        check, reason = "annotation_type", f"expected native center mark type 13, got {annotation_type}"
    elif (attached_count := r(annotation, "GetAttachedEntityCount3")) < 1:
        check, reason = "attachment_count", f"expected at least one attached entity, got {attached_count}"
    elif r(annotation, "IsDangling"):
        check, reason = "dangling", "center mark is dangling"
    else:
        return
    raise RuntimeError(
        f"{slot_id}: native slot center validation failed [{check}]: {reason}; "
        f"expected_local_m={expected}, actual_local_m={actual}, "
        f"distance_m={distance:.9g}, tolerance_m={_SLOT_CENTER_TOLERANCE_M:.9g}"
    )


def _slot_arm_geometry(segment, frame):
    start, end = _slot_arm_endpoints(segment)
    return frame.arm_axis(start, end), tuple((u + v) / 2 for u, v in zip(start, end))


def _slot_arm_endpoints(segment):
    a, b = (r(segment, member) for member in ("GetStartPoint2", "GetEndPoint2"))
    return tuple(tuple(r(point, coord) for coord in "XY") for point in (a, b))


def _slot_center_arms(drawing, view, openings, outline):
    slots = [o for o in openings if o.kind == "obround"]
    if not slots:
        return {}, {}
    if not r(drawing, "ActivateView", r(view, "Name")):
        raise RuntimeError("Cannot activate view for native slot centers")
    selection = r(drawing, "SelectionManager")
    data = r(selection, "CreateSelectData")
    data.View = view
    ext = r(drawing, "Extension")
    frame = _CenterMarkFrame(view)
    entries = list(_center_mark_entries(view))
    evidence = {}
    for opening in slots:
        local = frame.from_projected(opening.center)
        matches = [entry for entry in entries if math.dist(local, entry[2]) < _SLOT_CENTER_TOLERANCE_M]
        if not matches:
            cap = next(edge.ref for edge in opening.edges if edge.center)
            r(drawing, "ClearSelection2", True)
            if not r(cap, "Select4", False, data):
                raise RuntimeError(f"{opening.id}: could not select slot cap")
            drawing._FlagAsMethod("InsertCenterMark3")
            mark = r(drawing, "InsertCenterMark3", 0, False, True)
            if mark is None:
                raise RuntimeError(f"{opening.id}: native whole-slot mark not created")
            mark.CenterLineFont = True
            matches = [(mark, r(mark, "GetAnnotation"), tuple(r(mark, "GetPosition", 0)[:2]))]
        if len(matches) != 1:
            raise RuntimeError(f"{opening.id}: ambiguous native slot centers")
        _, ann, pt = matches[0]
        _validate_slot_center(opening.id, ann, local, pt)
        evidence[opening.id] = {"mark_name": r(ann, "GetName"), "center_local_m": pt,
                                "center_projected_mm": opening.center}

    # SolidWorks exposes the shared native mark sketch through a dimension's
    # attachment. Discover it once, then use its real directional arms.
    pt = evidence[slots[0].id]["center_local_m"]
    x, y = frame.to_sheet(pt)
    vertex = max((p for edge in outline for p in (edge.start, edge.end) if p),
                 key=lambda p: abs(p.xy[0] - slots[0].center[0]))
    r(drawing, "ClearSelection2", True)
    if (not r(ext, "SelectByID2", "", "CENTERMARKSYM", x, y, 0., False, 0, create_empty_dispatch_variant(), 0)
            or r(selection, "GetSelectedObjectType3", 1, -1) != 100
            or not r(vertex.ref, "Select4", True, data)):
        raise RuntimeError("Could not inspect the native center-mark sketch")
    probe = r(drawing, "AddHorizontalDimension2", x, y + .015, 0.)
    if probe is None:
        raise RuntimeError("Could not access the native center-mark attachment")
    annotation = r(probe, "GetAnnotation")
    try:
        entities = r(annotation, "GetAttachedEntities3")
        index = list(r(annotation, "GetAttachedEntityTypes")).index(24)
        segments = _items(r(r(entities[index], "GetSketch"), "GetSketchSegments"))
    finally:
        r(drawing, "ClearSelection2", True)
        name = r(probe, "GetNameForSelection")
        if (not r(ext, "SelectByID2", name, "DIMENSION", 0., 0., 0., False, 0, create_empty_dispatch_variant(), 0)
                or not r(ext, "DeleteSelection2", 0)):
            raise RuntimeError("Could not remove temporary native attachment probe")
        r(drawing, "ClearSelection2", True)
    arms = {}
    for segment in segments:
        if r(segment, "GetType") != 0:
            continue
        axis, midpoint = _slot_arm_geometry(segment, frame)
        for slot_id, info in evidence.items():
            if math.dist(midpoint, info["center_local_m"]) < 1e-6:
                if (slot_id, axis) in arms:
                    raise RuntimeError(f"{slot_id}: ambiguous native center mark arm")
                arms[slot_id, axis] = segment
    if len(arms) != len(slots) * 2:
        raise RuntimeError("A slot is missing a native center-mark arm")
    return arms, evidence


def _feature_annotation_groups(drawing, openings, slot_marks, arms):
    ext = r(drawing, "Extension")
    groups = {}
    for f in openings:
        if f.kind != "obround":
            continue
        primary = int(f.size[1] > f.size[0])
        marks = {"x": arms[f.id, 0], "y": arms[f.id, 1]}
        groups[f.id] = {"id": f.id, "center_mm": f.center, "long_axis": "XY"[primary],
                        "length_mm": f.size[primary], "width_mm": f.size[1 - primary],
                        "end_arcs": [{"center_mm": edge.center.xy, "radius_mm": edge.radius,
                                      "native_ref": _persistent_ref(ext, edge.ref)} for edge in f.edges if edge.center],
                        "side_refs": [_persistent_ref(ext, edge.ref) for edge in f.edges if not edge.center],
                        "center_mark": slot_marks[f.id],
                        "center_lines_local_m": {a: _slot_arm_endpoints(arm) for a, arm in marks.items()},
                        "center_line_refs": {a: _persistent_ref(ext, arm) for a, arm in marks.items()}}
    return groups


def _native_dimensions(drawing, view, layout, slot_arms=None, slot_marks=None, *, settings=None, tracked_openings=None):
    created = []
    failed = []
    keys_used = set()
    overrides = (settings or {}).get("overrides", {})
    ext = r(drawing, "Extension") if tracked_openings is not None else None
    by_ref = {id(e.ref): f.id for f in (tracked_openings or []) for e in f.edges}
    for i, (dim, xy) in enumerate(layout["placed"], 1):
        identifier = f"flat-{i:03}-{dim.category}"
        row = {"id": identifier, "category": dim.category, "value_mm": dim.value,
               "position_mm": xy, "prefix": dim.prefix, "group": dim.group, "members": dim.members,
               "anchor_mm": [p.xy for p in dim.anchors], "kind": dim.kind, "axis": dim.axis}
        if dim.owner_id:
            row["owner_id"] = dim.owner_id
        alias = f"{dim.owner_id}.{dim.category}" if dim.owner_id else None
        keys = [key for key in (identifier, alias) if key in overrides]
        if len(keys) > 1:
            raise ValueError(f"Conflicting precision overrides for {identifier}")
        keys_used.update(keys)
        kind = ("horizontal", "vertical")[dim.axis] if dim.kind == "linear" else dim.kind
        try:
            refs = [slot_arms[anchor.slot_id, dim.axis] if anchor.slot_id else anchor.ref for anchor in dim.anchors]
            if any(anchor.slot_id for anchor in dim.anchors):
                row["slot_references"] = [{**slot_marks[anchor.slot_id], "slot_id": anchor.slot_id} for anchor in dim.anchors if anchor.slot_id]
            if ext is not None:
                row["native_refs"] = [_persistent_ref(ext, entity) for entity in refs]
                row["direct_openings"] = sorted({by_ref[id(ref)] for ref in refs if id(ref) in by_ref})
            display = add_associative_sheet_dimension(
                drawing, view, refs, kind=kind, position_mm=xy,
                expected_mm=dim.value, identifier=identifier, prefix=dim.prefix, arc_conditions=dim.arc_conditions)
        except RuntimeError as exc:
            failed.append({**row, "error": str(exc)})
            continue
        font = r(r(display, "GetAnnotation"), "GetTextFormat", 0)
        font.CharHeight = .0035
        font.TypeFaceName = "Microsoft YaHei"
        font.Italic = False
        r(r(display, "GetAnnotation"), "SetTextFormat", 0, False, font)
        precision = next((n for n in range(5) if abs(dim.value - round(dim.value, n)) < .00001), 5)
        if settings is not None:
            precision = overrides[keys[0]] if keys else _DOCUMENT_PRECISION
            row["precision_setting"] = precision
        precision_status = r(display, "SetPrecision3", precision, -1, -1, -1)
        if settings is not None and (precision_status != 0 or r(display, "GetPrimaryPrecision2") != precision):
            raise RuntimeError(f"{identifier}: native precision override did not read back")
        if kind in ("diameter", "radius"):
            _optional(display, "SetBrokenLeader2", False, 2)
        created.append(row)
    if unknown := set(overrides) - keys_used:
        raise ValueError(f"Unknown dimension precision overrides: {', '.join(sorted(unknown))}")
    return created, failed


def _native_title(drawing, requested):
    """Fill existing GB notes via drawing properties, leaving the part read-only."""
    manager = r(drawing, "Extension").CustomPropertyManager("")
    values = {"代号": requested.get("drawingNumber"),
              "名称": requested.get("name"), "第X张": "1", "共X张": "1",
              "材料": requested.get("material")}
    sheet_view = r(drawing, "GetFirstView")
    notes = _items(r(sheet_view, "GetNotes"))
    written = {}
    for note in notes:
        linked = str(r(note, "PropertyLinkedText") or "")
        for key, value in values.items():
            if value and linked == f'$PRPSHEET:"{key}"':
                r(manager, "Add3", key, 30, str(value), 2)
                note.PropertyLinkedText = f'$PRP:"{key}"'
                written[key] = str(value)
    return written


def _audit_drawing(drawing, config, expected, settings=None):
    sheets = _items(r(drawing, "GetSheetNames"))
    if len(sheets) != 1:
        raise RuntimeError("Existing-flat drawing must have exactly one sheet")
    sheet = r(drawing, "GetCurrentSheet")
    views = _items(r(sheet, "GetViews"))
    if len(views) != 1 or r(views[0], "ReferencedConfiguration") != config:
        raise RuntimeError("Existing-flat drawing view/configuration mismatch")
    view = views[0]
    rows_by_name = {"CAD_SM_DIM_" + row["id"]: row for row in expected}
    slot_rows = [row for row in expected if row.get("slot_references")]
    if (slot_rows or any("native_refs" in row for row in expected)) and not r(drawing, "ActivateView", r(view, "Name")):
        raise RuntimeError("Cannot activate the view to verify slot attachments")
    marks_by_name = {r(ann, "GetName"): (ann, pt) for _, ann, pt in _center_mark_entries(view)} if slot_rows else {}
    frame = _CenterMarkFrame(view) if slot_rows else None
    ext = r(drawing, "Extension")
    precision_evidence = None
    if settings is not None:
        options = [r(ext, "GetUserPreferenceInteger", _LINEAR_PRECISION, opt) for opt in _LINEAR_OPTIONS]
        trailing = r(ext, "GetUserPreferenceInteger", _TRAILING_ZEROES, 0)
        precision_evidence = {"linear_settings": options, "trailing_mode": trailing,
                              "valid": all(n == settings.get("linear", 2) for n in options)
                              and trailing == (1 if settings.get("trailingZeros", "show") == "show" else 2)}
    native = {}
    bend_categories = {"bend-edge", "bend-end"}
    bends = (_read_bend_lines(view, _projection(view))
             if any(row.get("native_refs") and row["category"] in bend_categories for row in expected) else ())
    display = r(view, "GetFirstDisplayDimension5")
    while display is not None:
        ann = r(display, "GetAnnotation")
        key = r(ann, "GetName")
        native[key] = {"number_mm": r(r(display, "GetDimension2", 0), "SystemValue") * 1000,
                       "attached": r(ann, "GetAttachedEntityCount3"), "dangling": bool(r(ann, "IsDangling")),
                       "position_mm": [float(v) * 1000 for v in r(ann, "GetPosition")[:2]],
                       "prefix": r(display, "GetText", 1), "precision": _optional(display, "GetPrimaryPrecision2", default=5)}
        row = rows_by_name.get(key, {})
        if settings is not None:
            raw = native[key]["precision"]
            native[key].update(precision_setting=raw, precision=options[0] if raw == _DOCUMENT_PRECISION else raw,
                               show_trailing_zeroes=trailing == 1)
        entities = r(ann, "GetAttachedEntities3") or () if ("native_refs" in row or row.get("slot_references")) else ()
        if "native_refs" in row:
            current = [_persistent_ref(ext, entity) if entity is not None else None for entity in entities]
            if row["category"] in bend_categories:
                types = tuple(r(ann, "GetAttachedEntityTypes") or ())
                match = _bend_attachments_match(ext, row, current, entities, types, bends)
                native[key]["reference_check"] = "persistent_board_vertex_and_native_bend_endpoint"
            else:
                match = _attachments_match(ext, row["native_refs"], current)
            native[key].update(native_refs=current, references_match=match)
        if row.get("slot_references"):
            types = tuple(r(ann, "GetAttachedEntityTypes") or ())
            arms = [_slot_arm_geometry(entity, frame) for entity, kind in zip(entities, types)
                    if kind == 24 and entity is not None]
            matches = []
            for ref in row["slot_references"]:
                entry = marks_by_name.get(ref["mark_name"])
                if entry is None:
                    continue
                mark, pt = entry
                if (math.dist(pt, ref["center_local_m"]) < 1e-5
                        and r(mark, "GetType") == 13 and not r(mark, "IsDangling")
                        and r(mark, "GetAttachedEntityCount3") > 0
                        and any(axis == row["axis"] and math.dist(center, pt) < 1e-6 for axis, center in arms)):
                    matches.append(ref["mark_name"])
            native[key].update(attachment_types=types, slot_mark_attachments=matches)
        display = r(display, "GetNext5")
    problems = []
    for row in expected:
        actual = native.get("CAD_SM_DIM_" + row["id"])
        if (not actual or actual["dangling"] or actual["attached"] != len(row["anchor_mm"])
                or abs(actual["number_mm"] - row["value_mm"]) > .01
                or ("native_refs" in row and not actual.get("references_match"))
                or ("precision_setting" in row and actual.get("precision_setting") != row["precision_setting"])
                or len(actual.get("slot_mark_attachments", [])) != len(row.get("slot_references", []))
                or (row["prefix"] and not str(actual["prefix"]).startswith(row["prefix"]))):
            problems.append(row["id"])
    unplanned = sorted(set(native) - {"CAD_SM_DIM_" + row["id"] for row in expected})
    mark = _optional(view, "GetFirstCenterMark2") or _optional(view, "GetFirstCenterMark")
    mark_groups = []
    while mark is not None and len(mark_groups) < 10000:
        mark_groups.append(max(1, int(_optional(mark, "GroupCount", default=1))))
        mark = _optional(mark, "GetNext")
    return {"sheet": sheets[0], "view": r(view, "Name"), "reference": r(view, "GetReferencedModelName"),
            "configuration": config, "native_dimensions": native, "issues": problems,
            "unexpected_dimensions": unplanned, "bend_line_count": r(view, "GetBendLineCount"),
            "center_mark_group_sizes": mark_groups, "tables": len(_items(r(view, "GetTableAnnotations"))),
            "sheet_properties": r(sheet, "GetProperties2"), "dimension_precision": precision_evidence}


def _coverage(openings, created, groups):
    result = {}
    location_by_id = {}
    for group in groups:
        members = group["members"]
        if group["kind"] == "rectangular_array":
            array_dims = [d for d in created if d["members"] == members]
            axes = {d["axis"] for d in array_dims if d["category"] == "array-edge"} & {
                d["axis"] for d in array_dims if d["category"] == "array-pitch"}
        else:
            chain = [d for d in created if d["group"] == group["group"]]
            axes = {d["axis"] for d in chain if d["category"] in ("opening-edge", "opening-cross-edge")}
            linked = set()
            for d in chain:
                if d["category"] in ("center-chain", "equal-pitch-span"):
                    linked.update(zip(d["members"], d["members"][1:]))
            if linked != set(zip(members, members[1:])):
                axes.discard(group["axis"])
        for member in members:
            location_by_id[member] = axes
    for f in openings:
        rows = [d for d in created if f.id in d["members"]]
        size = sum(d["category"] in ("hole-size", "slot-size", "slot-width") for d in rows)
        location = location_by_id.get(f.id, set())
        result[f.id] = {"size_dimensions": size, "located_axes": sorted(location),
                        "documented": size == (1 if f.kind == "hole" else 2) and location == {0, 1}}
    return result


def _rendering_audit(pdf_path, audit):
    from scripts.sw_review import inspect_pdf_text_layout

    def normalize(text):
        return "".join(str(text or "").lower().split()).replace("ø", "").replace("⌀", "").replace(",", ".")

    pdf = inspect_pdf_text_layout(pdf_path)
    pages = pdf["pages"]
    evidence = {"pdf_pages": len(pages), "matched": [], "unmatched": [], "collisions": [],
                "out_of_frame": [], "title_block_intrusions": [], "error_code": pdf.get("error_code")}
    if len(pages) != 1:
        return evidence
    page = pages[0]
    width, height = (d * 1000 for d in audit["sheet_properties"][5:7])
    kx, ky = width / page["widthPt"], height / page["heightPt"]
    words = page["textSpans"]
    items = [(span["text"], span["bboxPt"], (index,)) for index, span in enumerate(words)]
    for index, first in enumerate(words):
        prefix = first["text"].strip()
        if not prefix.endswith(("×", "R", "C")):
            continue
        for second_index, second in enumerate(words):
            gap = second["bboxPt"][0] - first["bboxPt"][2]
            if abs(first["originPt"][1] - second["originPt"][1]) > 1 or not (-1 < gap < 24):
                continue
            if not normalize(second["text"])[:1].isdigit():
                continue
            a, b = first["bboxPt"], second["bboxPt"]
            items.append((prefix + second["text"], (a[0], min(a[1], b[1]), b[2], max(a[3], b[3])),
                          (index, second_index)))
    candidates = []
    for name, dim in audit["native_dimensions"].items():
        precision = min(8, max(0, dim.get("precision", 5)))
        value = f"{dim['number_mm']:.{precision}f}"
        if "." in value and not dim.get("show_trailing_zeroes"):
            value = value.rstrip("0").rstrip(".")
        prefix = str(dim["prefix"] or "").replace("<MOD-DIAM>", "").replace("<MOD-RADIUS>", "R")
        expected = normalize(prefix + value)
        ex, ey = dim["position_mm"]
        for text, bbox, indexes in items:
            if normalize(text) != expected:
                continue
            x0, y0, x1, y1 = bbox
            box = (x0 * kx, height - y1 * ky, x1 * kx, height - y0 * ky)
            distance = math.dist((ex, ey), ((box[0] + box[2]) / 2, (box[1] + box[3]) / 2))
            if distance < 32:
                candidates.append((distance, name, indexes, text, box))
    names, spans = set(), set()
    for distance, name, indexes, text, box in sorted(candidates):
        if name in names or spans.intersection(indexes):
            continue
        names.add(name)
        spans.update(indexes)
        for other in evidence["matched"]:
            o = other["box_mm"]
            dx = min(box[2], o[2]) - max(box[0], o[0])
            dy = min(box[3], o[3]) - max(box[1], o[1])
            if dx > .15 and dy > .15 and dx * dy > .15:
                evidence["collisions"].append([name, other["dimension_name"]])
        if not (10 <= box[0] and 10 <= box[1] and box[2] <= width - 10 and box[3] <= height - 10):
            evidence["out_of_frame"].append(name)
        if box[2] >= width - 190 and box[1] < 67:
            evidence["title_block_intrusions"].append(name)
        evidence["matched"].append({"dimension_name": name, "text": text, "box_mm": box, "distance_mm": distance})
    evidence["unmatched"] = sorted(set(audit["native_dimensions"]) - names)
    return evidence


def _flag_slot_label_intrusions(rendering, created, openings, bounds, layout, scale):
    boxes = [tuple(layout["bounds_mm"][i % 2] + scale * (
        opening.center[i % 2] - bounds[i % 2] + (-1 if i < 2 else 1) * opening.size[i % 2] / 2)
                   for i in range(4)) for opening in openings]
    slot_size_names = {"CAD_SM_DIM_" + row["id"] for row in created if row["category"] in ("slot-size", "slot-width")}
    rendering["opening_label_intrusions"] = [label["dimension_name"] for label in rendering["matched"]
        if label["dimension_name"] in slot_size_names and any(_boxes_intersect(label["box_mm"], box, -.4) for box in boxes)]
    return boxes


def _boxes_intersect(a, b, gap):
    return not (a[2] + gap < b[0] or b[2] + gap < a[0] or a[3] + gap < b[1] or b[3] + gap < a[1])


def separate_pdf_label_collisions(drawing, created, audit, rendering, opening_boxes=()):
    """Move local native dimensions out of occupied PDF text boxes."""
    sheet = r(drawing, "GetCurrentSheet")
    view = _items(r(sheet, "GetViews"))[0]
    dimensions = {}
    display = r(view, "GetFirstDisplayDimension5")
    while display is not None:
        ann = r(display, "GetAnnotation")
        dimensions[r(ann, "GetName")] = ann
        display = r(display, "GetNext5")
    row_for = {"CAD_SM_DIM_" + dim["id"]: dim for dim in created}
    boxes = {m["dimension_name"]: m["box_mm"] for m in rendering["matched"]}
    width, height = (d * 1000 for d in audit["sheet_properties"][5:7])
    movable = {"opening-cross-edge": 0, "slot-width": 1, "array-edge": 2, "bend-edge": 3,
               "hole-size": 4, "slot-size": 5, "cutout-radius": 6}
    changes = []
    if not r(drawing, "ActivateView", r(view, "Name")):
        return changes
    collisions = rendering["collisions"] + [[name] for name in rendering.get("opening_label_intrusions", [])]
    for pair in collisions:
        for name in sorted(pair, key=lambda key: movable.get(row_for.get(key, {}).get("category"), 99)):
            if name not in row_for or row_for[name]["category"] not in movable or name not in dimensions:
                continue
            axis = 1 - row_for[name]["axis"]
            pos = list(audit["native_dimensions"][name]["position_mm"])
            for delta in (-15., 15., -24., 24., -32., 32.):
                moved = [v + (delta if i % 2 == axis else 0) for i, v in enumerate(boxes[name])]
                x0, y0, x1, y1 = moved
                if x0 < 19 or y0 < 14 or x1 > width - 13 or y1 > height - 13 or (x1 > width - 190 and y0 < 67):
                    continue
                if any(key != name and _boxes_intersect(moved, box, 2) for key, box in boxes.items()):
                    continue
                if any(_boxes_intersect(moved, box, 1) for box in opening_boxes):
                    continue
                new_pos = pos.copy()
                new_pos[axis] += delta
                if r(dimensions[name], "SetPosition2", new_pos[0] / 1000, new_pos[1] / 1000, 0.):
                    boxes[name] = moved
                    changes.append({"id": name, "old_mm": pos, "new_mm": new_pos})
                    break
            else:
                continue
            break
    return changes


def _same_native_dimensions(before, after):
    fields = ("attached", "dangling", "precision", "precision_setting", "show_trailing_zeroes",
              "prefix", "references_match", "slot_mark_attachments")
    a, b = (audit["native_dimensions"] for audit in (before, after))
    return a.keys() == b.keys() and all(
        math.isclose(row["number_mm"], b[name]["number_mm"], rel_tol=0, abs_tol=1e-8)
        and all(row.get(field) == b[name].get(field) for field in fields)
        for name, row in a.items())


def _refine_reopened_slots(session, drawing, drawing_path, pdf_path, config, created,
                           settings, openings, features, paper_mm, baseline, rendering,
                           *, focus_pairs=None):
    """Apply one screened joint candidate and keep the saved baseline on regression."""
    from tempfile import TemporaryDirectory

    from scripts.sw_export import export_to_pdf

    sw = session.sw

    def reopen(read_only):
        return activate_document(sw, session.open(str(drawing_path), read_only=read_only, silent=True))

    def view_of(model):
        return _items(r(r(model, "GetCurrentSheet"), "GetViews"))[0]

    original_view = view_of(drawing)
    original_layout = audit_slot_layout(original_view, created, openings, features, paper_mm, rendering)
    before = layout_quality(baseline, original_layout, rendering)
    original_count = len(original_layout["findings"])
    if not any(before[1]) and not before[2]:
        return drawing, baseline, rendering, original_layout, [], None

    def validate_candidate(model, pdf_preview):
        r(model, "ForceRebuild3", False)
        if not save_document(model):
            raise RuntimeError("Could not save layout candidate")
        session.close(model)
        model = reopen(True)
        audit = _audit_drawing(model, config, created, settings)
        if not export_to_pdf(model, pdf_preview, sw_app=sw):
            raise RuntimeError("Could not export layout candidate preview")
        pdf = _rendering_audit(pdf_preview, audit)
        layout = audit_slot_layout(view_of(model), created, openings, features, paper_mm, pdf)
        unchanged = _same_native_dimensions(baseline, audit)
        new_contacts = new_pdf_text_contacts(original_layout, layout)
        result = {"before": original_count, "after": len(layout["findings"]),
                  "accepted": unchanged and not new_contacts and layout_improves(before, layout_quality(audit, layout, pdf)),
                  "classification_before": original_layout["classification_counts"],
                  "classification_after": layout["classification_counts"],
                  "native_unchanged": unchanged,
                  "new_pdf_text_contacts": [{"dimensions": sorted(names), "classification": kind}
                                            for names, kind in sorted(new_contacts, key=lambda item: (sorted(item[0]), item[1]))]}
        return model, audit, pdf, layout, result, new_contacts

    with TemporaryDirectory(prefix="slot_pair_", dir=drawing_path.parent) as temp:
        checkpoint = Path(temp) / "baseline.slddrw"
        preview = Path(temp) / "candidate.pdf"
        session.close(drawing)
        shutil.copy2(drawing_path, checkpoint)
        drawing = reopen(False)
        view = view_of(drawing)
        r(drawing, "ActivateView", r(view, "Name"))
        r(drawing, "ForceRebuild3", False)
        joint_moves = apply_joint_layout(view, created, openings, features, paper_mm, original_layout, rendering,
                                         focus_pairs=focus_pairs)
        moves = joint_moves
        if not moves and focus_pairs is None and not rendering["collisions"]:
            moves = refine_slot_pairs(view, created, openings, features, paper_mm)
        if not moves:
            session.close(drawing)
            return reopen(True), baseline, rendering, original_layout, [], {"before": original_count, "accepted": False}
        drawing, candidate, candidate_pdf, candidate_layout, result, new_contacts = validate_candidate(drawing, preview)
        if joint_moves:
            result["joint_candidate"] = joint_moves
        retry = unaffected_joint_moves(joint_moves, new_contacts) if result["native_unchanged"] and new_contacts else []
        if retry:
            initial_trial = result
            session.close(drawing)
            shutil.copy2(checkpoint, drawing_path)
            drawing = reopen(False)
            view = view_of(drawing)
            r(drawing, "ActivateView", r(view, "Name"))
            reapply_joint_moves(view, retry)
            preview = Path(temp) / "reduced.pdf"
            drawing, candidate, candidate_pdf, candidate_layout, result, _ = validate_candidate(drawing, preview)
            result.update(initial_trial=initial_trial, joint_candidate=retry)
            moves = retry
        if result["accepted"]:
            os.replace(preview, pdf_path)
            return drawing, candidate, candidate_pdf, candidate_layout, moves, result
        session.close(drawing)
        shutil.copy2(checkpoint, drawing_path)
        return reopen(True), baseline, rendering, original_layout, [], result


def generate_existing_flat_package(spec, source, drawing_path, pdf_path, report_path):
    from scripts.sw_drawing import add_view, resolve_title_block_fields
    from scripts.sw_export import export_to_pdf
    from scripts.sw_read_guard import SolidWorksReadGuard
    from scripts.sw_rename_copy import _sha256
    from scripts.sw_session import SolidWorksSession

    output = drawing_path.parent
    output.mkdir(parents=True, exist_ok=True)
    dependency = output / f"{drawing_path.stem}_source.SLDPRT"
    sheet_metal = spec["documentType"] == "sheet_metal"
    slot_centers = spec.get("slotCenterDimensions", False)
    settings = (spec.get("dimensionPrecision") or {}) if slot_centers or "dimensionPrecision" in spec else None
    with SolidWorksReadGuard(), SolidWorksSession(version=None, visible=True, max_documents=9) as session:
        if any(p.is_symlink() or p.exists() for p in (dependency, drawing_path, pdf_path, report_path)):
            raise ValueError("Existing-flat package requires new output paths")
        source_hash = _sha256(source)
        shutil.copy2(source, dependency)
        model = session.open(str(dependency), read_only=True, silent=True)
        try:
            state = _saved_geometry(model, require_sheet_metal=sheet_metal)
        except ValueError as exc:
            return {"status": "blocked", "error_code": "SHEET_METAL_SAVED_GEOMETRY_NOT_FLAT" if sheet_metal
                    else "DRAWING_SLOT_CENTER_REQUIRES_PLANAR_PART", "message": str(exc)}
        sw = session.sw
        drawing = session.new_drawing(template_path=find_template(sw, "drawing"))
        activate_document(sw, drawing)
        orientation = ("*Right", "*Top", "*Front")[state["thickness_axis"]]
        view = add_view(drawing, str(dependency), orientation, .15, .15)
        if view is None or r(view, "ReferencedConfiguration") != state["configuration"]:
            raise RuntimeError("Could not create a view referencing the saved configuration")
        view.UseSheetScale = 0
        if r(view, "GetOutline")[2] - r(view, "GetOutline")[0] < r(view, "GetOutline")[3] - r(view, "GetOutline")[1]:
            view.Angle = math.pi / 2
        if ((spec.get("sheetMetal") or {}).get("rotationDegrees") or 0) == 180:
            view.Angle = r(view, "Angle") + math.pi
        _optional(view, "ShowSheetMetalBendNotes", False)
        outline, openings, bends, bounds, unsupported = read_existing_flat_view(view)
        dimensions, groups, shape_issues = select_dimensions(outline, openings, bends, bounds, slot_centers=slot_centers)
        formats = _gb_formats(sw, r(drawing, "GetCurrentSheet"))
        paper, scale, layout = _choose_paper(bounds, dimensions, openings, spec.get("paperSize"), spec.get("scale"),
                                             outline=outline, available_formats=formats)
        sheet, template = _set_sheet(sw, drawing, paper, scale, formats[paper])
        from scripts.sw_drawing_layers import apply_drawing_standard
        layer_standard = apply_drawing_standard(drawing, spec)
        if settings is not None:
            _set_dimension_defaults(drawing, settings)
        view.UseSheetScale = 1
        if not math.isclose(r(view, "ScaleDecimal"), scale, abs_tol=1e-8):
            view.UseSheetScale = 0
            view.ScaleDecimal = scale
        _place_view(view, tuple(v / 1000 for v in layout["center_mm"]))
        sheet.CustomPropertyView = r(view, "Name")
        title_values, title_evidence = resolve_title_block_fields(model, spec.get("titleBlock") or {})
        title_fields = _native_title(drawing, title_values)
        r(drawing, "ForceRebuild3", False)
        if not save_document(drawing, drawing_path):
            raise RuntimeError("Cannot save initial existing-flat drawing")
        marks = add_flat_center_marks(view, expected_hole_count=sum(f.kind == "hole" for f in openings)) if any(f.kind == "hole" for f in openings) else None
        arms, slot_marks = _slot_center_arms(drawing, view, openings, outline) if slot_centers else ({}, {})
        features = _feature_annotation_groups(drawing, openings, slot_marks, arms) if slot_centers else {}
        created, failed = _native_dimensions(drawing, view, layout, arms, slot_marks,
                                              settings=settings, tracked_openings=openings if slot_centers else None)
        slot_layout_moves = []
        if features:
            for group in features.values():
                group["specification_dimensions"] = [row["id"] for row in created if row.get("owner_id") == group["id"]]
                group["location_dimensions"] = [row["id"] for row in created
                    if any(ref["slot_id"] == group["id"] for ref in row.get("slot_references", []))]
            slot_layout_moves = optimize_slot_layout(view, created, openings, features, PAPER_MM[paper])
        r(drawing, "ForceRebuild3", False)
        if not save_document(drawing):
            raise RuntimeError("Cannot save existing-flat dimensions")
        sw.CloseDoc(r(drawing, "GetTitle"))
        drawing = session.open(str(drawing_path), read_only=True, silent=True)
        activate_document(sw, drawing)
        audit = _audit_drawing(drawing, state["configuration"], created, settings)
        if Path(audit["reference"]).resolve() != dependency.resolve():
            raise RuntimeError("The saved drawing did not refer to its independent part copy")
        if not export_to_pdf(drawing, pdf_path, sw_app=sw):
            raise RuntimeError("Existing-flat drawing PDF export failed")
        rendering = _rendering_audit(pdf_path, audit)
        label_changes = []
        opening_boxes = _flag_slot_label_intrusions(rendering, created, openings, bounds, layout, scale) if slot_centers else ()
        if not features and (rendering["collisions"] or rendering.get("opening_label_intrusions")):
            sw.CloseDoc(r(drawing, "GetTitle"))
            drawing = session.open(str(drawing_path), read_only=False, silent=True)
            activate_document(sw, drawing)
            label_changes = separate_pdf_label_collisions(drawing, created, audit, rendering, opening_boxes)
            if label_changes:
                if not save_document(drawing):
                    raise RuntimeError("Could not save label reflow")
                sw.CloseDoc(r(drawing, "GetTitle"))
                drawing = session.open(str(drawing_path), read_only=True, silent=True)
                activate_document(sw, drawing)
                audit = _audit_drawing(drawing, state["configuration"], created, settings)
                if not export_to_pdf(drawing, pdf_path, sw_app=sw):
                    raise RuntimeError("Existing-flat drawing PDF re-export failed")
                rendering = _rendering_audit(pdf_path, audit)
                if slot_centers:
                    _flag_slot_label_intrusions(rendering, created, openings, bounds, layout, scale)
        slot_layout_audit = refinement = None
        if features:
            drawing, audit, rendering, slot_layout_audit, moves, refinement = _refine_reopened_slots(
                session, drawing, drawing_path, pdf_path, state["configuration"], created,
                settings, openings, features, PAPER_MM[paper], audit, rendering,
            )
            slot_layout_moves.extend(moves)
            _flag_slot_label_intrusions(rendering, created, openings, bounds, layout, scale)
        after = _saved_geometry(model, require_sheet_metal=sheet_metal)
        if after != state:
            raise RuntimeError(f"Existing-flat source state changed: before={state}, after={after}")
    if _sha256(dependency) != source_hash or _sha256(source) != source_hash:
        raise RuntimeError("Existing-flat source or dependency hash changed")
    coverage = _coverage(openings, created, groups)
    result = {"status": "review_required", "manual_review_required": True,
              "layer_standard": layer_standard,
              "mode": "existing_flat" if sheet_metal else "planar_part", "model": state, "paper": paper, "scale": scale, "template": str(template),
              "source_sha256": source_hash, "geometry_bounds_mm": bounds, "groups": groups,
              "outline": [[e.start.xy, e.end.xy] for e in outline if e.start and e.end],
              "openings": [{"id": f.id, "kind": f.kind, "center_mm": f.center, "size_mm": f.size} for f in openings],
              "created": created, "failed": failed, "unsupported": unsupported + shape_issues, "title_fields": title_fields,
              "title_property_evidence": title_evidence,
              "native_audit": audit, "layout_issues": layout["conflicts"], "coverage": coverage,
              "necessity_review": review_dimension_plan(created, openings),
              "pdf_rendering": rendering, "label_reflow": label_changes,
              "feature_annotation_groups": features, "slot_layout_moves": slot_layout_moves, "slot_layout_audit": slot_layout_audit,
              "center_marks": marks, "slot_center_marks": slot_marks, "reopened_slot_refinement": refinement, "outputs": {"slddrw": str(drawing_path), "pdf": str(pdf_path),
                                                   "source_copy": str(dependency), "report": str(report_path)}}
    report_path.write_text(json.dumps(result, ensure_ascii=False, indent=2), encoding="utf-8")
    return result
