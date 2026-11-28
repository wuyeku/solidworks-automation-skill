"""Pure sheet-metal flat-pattern geometry analysis for drawing planning."""
from __future__ import annotations

import math
from collections import Counter, defaultdict
from pathlib import Path
from typing import Any, Iterable, Mapping


def _endpoint_pair(entity: Any) -> list[tuple[float, float]]:
    if entity.dxftype() == "LINE":
        return [
            (float(entity.dxf.start.x), float(entity.dxf.start.y)),
            (float(entity.dxf.end.x), float(entity.dxf.end.y)),
        ]
    if entity.dxftype() == "ARC":
        return [
            (float(entity.start_point.x), float(entity.start_point.y)),
            (float(entity.end_point.x), float(entity.end_point.y)),
        ]
    return []


def _sample_arc(entity: Any) -> Iterable[tuple[float, float]]:
    start = math.radians(float(entity.dxf.start_angle))
    end = math.radians(float(entity.dxf.end_angle))
    if end < start:
        end += 2.0 * math.pi
    count = 64
    for index in range(count + 1):
        angle = start + (end - start) * index / count
        yield (
            float(entity.dxf.center.x + entity.dxf.radius * math.cos(angle)),
            float(entity.dxf.center.y + entity.dxf.radius * math.sin(angle)),
        )
    for quadrant in range(9):
        angle = quadrant * math.pi / 2
        if start <= angle <= end:
            yield (float(entity.dxf.center.x + entity.dxf.radius * math.cos(angle)),
                   float(entity.dxf.center.y + entity.dxf.radius * math.sin(angle)))


def _component_rows(entities: list[Any], *, include_entities=False) -> list[dict[str, Any]]:
    parent = list(range(len(entities)))

    def find(index: int) -> int:
        while parent[index] != index:
            parent[index] = parent[parent[index]]
            index = parent[index]
        return index

    def union(first: int, second: int) -> None:
        first_root = find(first)
        second_root = find(second)
        if first_root != second_root:
            parent[second_root] = first_root

    endpoint_index: dict[tuple[float, float], list[int]] = defaultdict(list)
    for index, entity in enumerate(entities):
        for x_value, y_value in _endpoint_pair(entity):
            endpoint_index[(round(x_value, 4), round(y_value, 4))].append(index)
    for indexes in endpoint_index.values():
        for index in indexes[1:]:
            union(indexes[0], index)

    groups: dict[int, list[Any]] = defaultdict(list)
    for index, entity in enumerate(entities):
        groups[find(index)].append(entity)

    rows: list[dict[str, Any]] = []
    for component in groups.values():
        endpoint_counts = Counter(
            (round(x, 4), round(y, 4))
            for entity in component for x, y in _endpoint_pair(entity)
        )
        x_values: list[float] = []
        y_values: list[float] = []
        radii: list[float] = []
        type_counts: Counter[str] = Counter()
        for entity in component:
            entity_type = entity.dxftype()
            type_counts[entity_type] += 1
            if entity_type == "LINE":
                x_values.extend([float(entity.dxf.start.x), float(entity.dxf.end.x)])
                y_values.extend([float(entity.dxf.start.y), float(entity.dxf.end.y)])
            elif entity_type == "ARC":
                radii.append(float(entity.dxf.radius))
                points = list(_sample_arc(entity))
                x_values.extend(point[0] for point in points)
                y_values.extend(point[1] for point in points)
            elif entity_type == "CIRCLE":
                radii.append(float(entity.dxf.radius))
                x_values.extend(
                    [
                        float(entity.dxf.center.x) - float(entity.dxf.radius),
                        float(entity.dxf.center.x) + float(entity.dxf.radius),
                    ]
                )
                y_values.extend(
                    [
                        float(entity.dxf.center.y) - float(entity.dxf.radius),
                        float(entity.dxf.center.y) + float(entity.dxf.radius),
                    ]
                )
        left = min(x_values)
        right = max(x_values)
        bottom = min(y_values)
        top = max(y_values)
        width = round(right - left, 6)
        height = round(top - bottom, 6)
        center_x = round((left + right) / 2.0, 6)
        center_y = round((bottom + top) / 2.0, 6)
        rows.append(
            {
                "entity_count": len(component),
                "entity_types": dict(type_counts),
                "dxf_bbox_mm": {
                    "left": round(left, 6),
                    "bottom": round(bottom, 6),
                    "right": round(right, 6),
                    "top": round(top, 6),
                },
                "dxf_center_mm": [center_x, center_y],
                "drawing_center_xy_mm": [center_y, -center_x],
                "width_mm": width,
                "height_mm": height,
                "radii_mm": sorted(set(round(radius, 6) for radius in radii)),
                "closed": (len(component) == 1 and component[0].dxftype() == "CIRCLE")
                or bool(endpoint_counts and all(count == 2 for count in endpoint_counts.values())),
            }
        )
        if include_entities:
            rows[-1]["entities"] = component
    return rows


def _classify(rows: list[dict[str, Any]]) -> dict[str, list[dict[str, Any]]]:
    result = {
        "outer_boundary": [],
        "bend_lines": [],
        "round_holes": [],
        "cutouts": [],
    }
    contours = [row for row in rows if row["closed"] and row["entity_types"] != {"CIRCLE": 1}]
    outer = max(contours, key=lambda row: row["width_mm"] * row["height_mm"], default=None)
    if outer is None:
        raise ValueError("DXF has no closed outer contour")
    envelope = outer["dxf_bbox_mm"]
    for row in rows:
        box = row["dxf_bbox_mm"]
        inside = (
            box["left"] >= envelope["left"] - 0.001
            and box["right"] <= envelope["right"] + 0.001
            and box["bottom"] >= envelope["bottom"] - 0.001
            and box["top"] <= envelope["top"] + 0.001
        )
        if not inside:
            raise ValueError("DXF contains geometry outside the flat boundary")
        if row is outer:
            row["kind"] = "outer_boundary"
            result["outer_boundary"].append(row)
        elif row["entity_types"] == {"LINE": 1} and row["width_mm"] < 0.001:
            row.update(kind="bend_line", orientation="vertical_dxf")
            result["bend_lines"].append(row)
        elif row["entity_types"] == {"LINE": 1} and row["height_mm"] < 0.001:
            row.update(kind="bend_line", orientation="horizontal_dxf")
            result["bend_lines"].append(row)
        elif row["entity_types"] == {"LINE": 1}:
            row.update(kind="bend_line", orientation="oblique_dxf")
            result["bend_lines"].append(row)
        elif row["entity_types"].get("CIRCLE") == 1:
            diameter = round(float(row["radii_mm"][0]) * 2.0, 6)
            row.update(
                kind="round_hole",
                diameter_mm=diameter,
                specification=f"Ø{diameter:g}",
            )
            result["round_holes"].append(row)
        else:
            if not row["closed"]:
                raise ValueError("DXF contains an unclassified open contour")
            orientation = (
                "horizontal_dxf"
                if row["width_mm"] > row["height_mm"]
                else "vertical_dxf"
                if row["height_mm"] > row["width_mm"]
                else "square"
            )
            row.update(kind="slot_or_cutout", orientation=orientation)
            if row["radii_mm"]:
                row["specification"] = (
                    f"{row['width_mm']:g}×{row['height_mm']:g}"
                    f"; R{'/'.join(f'{radius:g}' for radius in row['radii_mm'])}"
                )
            else:
                row["specification"] = (
                    f"{row['width_mm']:g}×{row['height_mm']:g}"
                )
            result["cutouts"].append(row)
    return result


def analyze_flat_pattern_dxf(path: str | Path) -> dict[str, Any]:
    """Return traceable cutout and bend-line geometry from one flat-pattern DXF."""
    import ezdxf

    source = Path(path).expanduser().resolve(strict=True)
    document = ezdxf.readfile(source)
    entities = [
        entity
        for entity in document.modelspace()
        if entity.dxftype() in {"LINE", "ARC", "CIRCLE"}
    ]
    rows = _component_rows(entities)
    groups = _classify(rows)
    if len(groups["outer_boundary"]) != 1:
        raise ValueError("DXF must contain exactly one outer boundary")
    outer_box = groups["outer_boundary"][0]["dxf_bbox_mm"]
    rotated = groups["outer_boundary"][0]["height_mm"] > groups["outer_boundary"][0]["width_mm"]
    origin_x = float(outer_box["right"] if rotated else outer_box["left"])
    origin_y = float(outer_box["bottom"])
    extent_x = float(outer_box["top"] - origin_y if rotated else outer_box["right"] - origin_x)
    extent_y = float(origin_x - outer_box["left"] if rotated else outer_box["top"] - origin_y)
    for row in rows:
        dxf_x, dxf_y = (float(value) for value in row["dxf_center_mm"])
        x, y = (dxf_y - origin_y, origin_x - dxf_x) if rotated else (dxf_x - origin_x, dxf_y - origin_y)
        row["drawing_center_xy_mm"] = [round(x, 6), round(y, 6)]

    table_rows: list[dict[str, Any]] = []
    for index, row in enumerate(
        sorted(
            groups["round_holes"],
            key=lambda item: (
                float(item["diameter_mm"]),
                item["drawing_center_xy_mm"][1],
                item["drawing_center_xy_mm"][0],
            ),
        ),
        start=1,
    ):
        table_rows.append(
            {
                "id": f"H{index:03d}",
                "family": "hole",
                "specification": row["specification"],
                "x_mm": row["drawing_center_xy_mm"][0],
                "y_mm": row["drawing_center_xy_mm"][1],
                "direction": "",
                "geometry": row,
            }
        )
    for index, row in enumerate(
        sorted(
            groups["cutouts"],
            key=lambda item: (
                item["specification"],
                item["drawing_center_xy_mm"][1],
                item["drawing_center_xy_mm"][0],
            ),
        ),
        start=1,
    ):
        table_rows.append(
            {
                "id": f"S{index:03d}",
                "family": "slot_or_cutout",
                "specification": row["specification"],
                "x_mm": row["drawing_center_xy_mm"][0],
                "y_mm": row["drawing_center_xy_mm"][1],
                "direction": row["orientation"],
                "geometry": row,
            }
        )
    bend_rows = []
    for index, row in enumerate(
        sorted(
            groups["bend_lines"],
            key=lambda item: item["drawing_center_xy_mm"],
        ),
        start=1,
    ):
        length = round(math.hypot(row["width_mm"], row["height_mm"]), 6)
        bend_rows.append(
            {
                "id": f"B{index:02d}",
                "specification": (
                    f"L{length:g}"
                ),
                "x_mm": row["drawing_center_xy_mm"][0],
                "y_mm": row["drawing_center_xy_mm"][1],
                "direction": row["orientation"],
                "length_mm": length,
                "geometry": row,
            }
        )

    diameter_groups: dict[str, list[dict[str, Any]]] = defaultdict(list)
    for row in groups["round_holes"]:
        diameter_groups[row["specification"]].append(row)
    cutout_groups: dict[str, list[dict[str, Any]]] = defaultdict(list)
    for row in groups["cutouts"]:
        cutout_groups[row["specification"]].append(row)

    return {
        "status": "pass",
        "source_path": str(source),
        "dxf_version": document.dxfversion,
        "entity_count": len(entities),
        "raw_entity_types": dict(Counter(entity.dxftype() for entity in entities)),
        "component_count": len(rows),
        "outer_boundary": groups["outer_boundary"][0],
        "bend_line_count": len(groups["bend_lines"]),
        "bend_lines": groups["bend_lines"],
        "round_hole_count": len(groups["round_holes"]),
        "non_round_cutout_count": len(groups["cutouts"]),
        "internal_cutout_count": (
            len(groups["round_holes"]) + len(groups["cutouts"])
        ),
        "diameter_groups": {
            name: sorted(
                items,
                key=lambda item: (
                    item["drawing_center_xy_mm"][1],
                    item["drawing_center_xy_mm"][0],
                ),
            )
            for name, items in sorted(
                diameter_groups.items(),
                key=lambda pair: float(pair[0].removeprefix("Ø")),
            )
        },
        "cutout_groups": {
            name: sorted(
                items,
                key=lambda item: (
                    item["drawing_center_xy_mm"][1],
                    item["drawing_center_xy_mm"][0],
                ),
            )
            for name, items in sorted(cutout_groups.items())
        },
        "coordinate_system": {
            "origin_dxf_mm": [origin_x, origin_y],
            "origin_meaning": "DXF envelope corner, right if rotated and left otherwise",
            "x_formula": f"X = Y_dxf - ({origin_y:g})" if rotated else f"X = X_dxf - ({origin_x:g})",
            "y_formula": f"Y = ({origin_x:g}) - X_dxf" if rotated else f"Y = Y_dxf - ({origin_y:g})",
            "x_direction": "positive normalised DXF X; verify mapping to the drawing view",
            "y_direction": "positive normalised DXF Y; verify mapping to the drawing view",
            "base_edges": {
                "x_zero": f"DXF bottom edge y={origin_y:g}" if rotated else f"DXF left edge x={origin_x:g}",
                "y_zero": f"DXF right edge x={origin_x:g}" if rotated else f"DXF bottom edge y={origin_y:g}",
            },
            "extents_mm": [extent_x, extent_y],
        },
        "table_rows": table_rows,
        "feature_patterns": group_feature_patterns(table_rows),
        "bend_rows": bend_rows,
    }


def group_feature_patterns(rows: list[Mapping[str, Any]], *, tolerance_mm: float = 0.01):
    """Compact complete regular rows or grids, preserving every source feature ID."""
    if not math.isfinite(tolerance_mm) or tolerance_mm <= 0:
        raise ValueError("Feature grouping tolerance must be finite and positive")
    by_shape = defaultdict(list)
    for row in rows:
        geometry = row["geometry"]
        shape = (
            row["family"],
            row["direction"],
            tuple(round(geometry[key] / tolerance_mm) for key in ("width_mm", "height_mm")),
            tuple(round(radius / tolerance_mm) for radius in geometry["radii_mm"]),
        )
        by_shape[shape].append(row)

    def stations(values):
        groups = []
        for value in sorted(set(values)):
            if not groups or value - groups[-1][0] > tolerance_mm:
                groups.append([value])
            else:
                groups[-1].append(value)
        mapping = {value: group[0] for group in groups for value in group}
        return [group[0] for group in groups], mapping

    def form(group):
        x, x_stations = stations(row["x_mm"] for row in group)
        y, y_stations = stations(row["y_mm"] for row in group)
        points = {(x_stations[row["x_mm"]], y_stations[row["y_mm"]]) for row in group}
        axes = (x, y)
        pitches = []
        for axis in axes:
            offsets = [second - first for first, second in zip(axis, axis[1:])]
            pitch = (axis[-1] - axis[0]) / (len(axis) - 1) if offsets else 0.0
            if any(abs(offset - pitch) > tolerance_mm for offset in offsets):
                return None
            pitches.append(round(pitch, 5))
        if len(group) != len(points) or len(points) != len(axes[0]) * len(axes[1]):
            return None
        return {
            "ids": [row["id"] for row in group],
            "specification": group[0]["specification"],
            "direction": group[0]["direction"],
            "origin_mm": [axis[0] for axis in axes],
            "counts": [len(axis) for axis in axes],
            "pitch_mm": pitches,
        }

    patterns = []
    for group in by_shape.values():
        regular = form(group) if len(group) >= 3 else None
        if regular:
            patterns.append(regular)
            continue
        rows_by_y = defaultdict(list)
        _, y_stations = stations(row["y_mm"] for row in group)
        for row in group:
            rows_by_y[y_stations[row["y_mm"]]].append(row)
        for row_group in rows_by_y.values():
            regular = form(row_group) if len(row_group) >= 3 else None
            patterns.extend([regular] if regular else [form([row]) for row in row_group])
    return patterns


def split_table_columns(
    rows: list[Mapping[str, Any]],
    *,
    max_columns: int = 4,
    max_rows: int = 18,
) -> list[list[Mapping[str, Any]]]:
    """Split manufacturing rows into bounded display blocks."""
    if max_columns < 1 or max_rows < 1:
        raise ValueError("max_columns and max_rows must be positive")
    capacity = max_columns * max_rows
    if len(rows) > capacity:
        raise ValueError(
            f"{len(rows)} rows exceed table capacity {capacity}"
        )
    blocks = []
    for offset in range(0, len(rows), max_rows):
        blocks.append(list(rows[offset : offset + max_rows]))
    return blocks
