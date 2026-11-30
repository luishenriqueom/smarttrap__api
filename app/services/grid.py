from dataclasses import dataclass

import cv2
import numpy as np
from PIL import Image

GRID_PITCH = 302
GRID_OVERLAP = 40
_MARGIN = 5
_MIN_SIDE = 40


@dataclass(frozen=True)
class TrapSquare:
    row: int
    col: int
    corners: tuple[tuple[float, float], tuple[float, float], tuple[float, float], tuple[float, float]]


@dataclass(frozen=True)
class GridFit:
    found: bool
    origin_x: int | None
    origin_y: int | None
    pitch: int
    overlap: int
    crops: tuple[tuple[int, int, int, int], ...]
    message: str | None
    squares: int = 0
    cells: tuple[TrapSquare, ...] = ()


def fit_grid(image: Image.Image, pitch: int = GRID_PITCH, overlap: int = GRID_OVERLAP) -> GridFit:
    rgb = np.asarray(image.convert("RGB"))
    horizontal, vertical = _grid_lines(rgb)
    cells = _cells(horizontal, vertical, rgb.shape[0], rgb.shape[1])
    if len(horizontal) < 2 or len(vertical) < 2:
        return GridFit(False, None, None, pitch, overlap, (), "Não achei a borda da grade.")
    if not cells:
        return GridFit(False, None, None, pitch, overlap, (), "A borda ficou na beira da foto e nenhum recorte coube.")
    origin = _origin(cells)
    measured = _pitch(horizontal, vertical, rgb.shape[1], rgb.shape[0], pitch)
    crops = tuple(_crop(cell, rgb.shape[1], rgb.shape[0]) for cell in cells)
    return GridFit(True, origin[0], origin[1], measured, overlap, crops, None, len(cells), tuple(cells))


def draw_grid(image: Image.Image, fit: GridFit) -> Image.Image:
    canvas = cv2.cvtColor(np.asarray(image.convert("RGB")), cv2.COLOR_RGB2BGR)
    for cell in fit.cells:
        corners = np.round(np.asarray(cell.corners, dtype=np.float32)).astype(np.int32)
        cv2.polylines(canvas, [corners], True, (40, 220, 40), 6, cv2.LINE_AA)
        center = corners.mean(axis=0)
        cv2.putText(
            canvas,
            f"{cell.row},{cell.col}",
            (int(center[0] - 36), int(center[1] + 14)),
            cv2.FONT_HERSHEY_SIMPLEX,
            1.1,
            (255, 0, 255),
            2,
            cv2.LINE_AA,
        )
    if fit.origin_x is not None and fit.origin_y is not None:
        cv2.circle(canvas, (fit.origin_x, fit.origin_y), 10, (40, 40, 220), 3, cv2.LINE_AA)
    return Image.fromarray(cv2.cvtColor(canvas, cv2.COLOR_BGR2RGB))


def _grid_lines(rgb: np.ndarray) -> tuple[list[dict], list[dict]]:
    gray = cv2.cvtColor(rgb, cv2.COLOR_RGB2GRAY)
    blurred = cv2.GaussianBlur(gray, (5, 5), 0)
    height, width = blurred.shape
    sigma = max(20.0, width * 0.025)
    lighting = cv2.GaussianBlur(blurred, (0, 0), sigma)
    flat = cv2.divide(blurred, lighting, scale=255)
    size = max(9, int(round(width * 15 / 1600)))
    if size % 2 == 0:
        size += 1
    kernel = cv2.getStructuringElement(cv2.MORPH_RECT, (size, size))
    blackhat = cv2.morphologyEx(flat, cv2.MORPH_BLACKHAT, kernel)
    _, mask = cv2.threshold(blackhat, 0, 255, cv2.THRESH_BINARY + cv2.THRESH_OTSU)
    horizontal_length = max(31, int(round(width * 0.032)))
    vertical_length = max(31, int(round(height * 0.042)))
    horizontal = cv2.morphologyEx(mask, cv2.MORPH_OPEN, cv2.getStructuringElement(cv2.MORPH_RECT, (horizontal_length, 3)))
    vertical = cv2.morphologyEx(mask, cv2.MORPH_OPEN, cv2.getStructuringElement(cv2.MORPH_RECT, (3, vertical_length)))
    lines = cv2.bitwise_or(horizontal, vertical)
    return _group_lines(_segments(lines), height, width)


def _segments(mask: np.ndarray) -> list[dict]:
    height, width = mask.shape
    raw = cv2.HoughLinesP(
        mask,
        rho=1,
        theta=np.pi / 180,
        threshold=50,
        minLineLength=max(40, int(round(width * 0.05))),
        maxLineGap=max(15, int(round(width * 0.016))),
    )
    segments = []
    if raw is None:
        return segments
    for x1, y1, x2, y2 in np.asarray(raw).reshape(-1, 4):
        angle = float(np.degrees(np.arctan2(int(y2) - int(y1), int(x2) - int(x1))))
        if angle >= 90:
            angle -= 180
        if angle < -90:
            angle += 180
        if abs(angle) <= 25:
            kind = "h"
        elif abs(abs(angle) - 90) <= 25:
            kind = "v"
        else:
            continue
        segments.append(
            {
                "x1": int(x1),
                "y1": int(y1),
                "x2": int(x2),
                "y2": int(y2),
                "angle": angle,
                "length": float(np.hypot(int(x2) - int(x1), int(y2) - int(y1))),
                "kind": kind,
            }
        )
    return segments


def _group_lines(segments: list[dict], height: int, width: int) -> tuple[list[dict], list[dict]]:
    distance = max(10.0, width * 0.01)
    horizontal = [
        _fit_group(group)
        for group in _cluster([segment for segment in segments if segment["kind"] == "h"], distance)
        if sum(segment["length"] for segment in group) >= width * 0.18
    ]
    vertical = [
        _fit_group(group)
        for group in _cluster([segment for segment in segments if segment["kind"] == "v"], distance)
        if sum(segment["length"] for segment in group) >= height * 0.15
    ]
    mid_x = width / 2
    mid_y = height / 2
    horizontal = [line for line in horizontal if _y_at(line, mid_x) is not None]
    vertical = [line for line in vertical if _x_at(line, mid_y) is not None]
    horizontal.sort(key=lambda line: _y_at(line, mid_x))
    vertical.sort(key=lambda line: _x_at(line, mid_y))
    gap = max(30, int(round(width * 0.025)))
    return _deduplicate(horizontal, lambda line: _y_at(line, mid_x), gap), _deduplicate(vertical, lambda line: _x_at(line, mid_y), gap)


def _cluster(segments: list[dict], distance_tolerance: float) -> list[list[dict]]:
    groups: list[list[dict]] = []
    for segment in segments:
        midpoint_x = (segment["x1"] + segment["x2"]) / 2
        midpoint_y = (segment["y1"] + segment["y2"]) / 2
        placed = False
        for group in groups:
            representative = max(group, key=lambda item: item["length"])
            if _angle_difference(segment["angle"], representative["angle"]) > 7:
                continue
            forward = _point_line_distance(midpoint_x, midpoint_y, representative)
            reverse = _point_line_distance(
                (representative["x1"] + representative["x2"]) / 2,
                (representative["y1"] + representative["y2"]) / 2,
                segment,
            )
            if forward < distance_tolerance and reverse < distance_tolerance:
                group.append(segment)
                placed = True
                break
        if not placed:
            groups.append([segment])
    return groups


def _fit_group(group: list[dict]) -> dict:
    points = []
    support = 0.0
    for segment in group:
        points += [[segment["x1"], segment["y1"]], [segment["x2"], segment["y2"]]]
        support += segment["length"]
    vx, vy, x0, y0 = cv2.fitLine(np.asarray(points, np.float32), cv2.DIST_L2, 0, 0.01, 0.01).flatten()
    return {"vx": float(vx), "vy": float(vy), "x0": float(x0), "y0": float(y0), "support": support}


def _cells(horizontal: list[dict], vertical: list[dict], height: int, width: int) -> list[TrapSquare]:
    cells: list[TrapSquare] = []
    for row in range(len(horizontal) - 1):
        for col in range(len(vertical) - 1):
            corners = (
                _intersect(horizontal[row], vertical[col]),
                _intersect(horizontal[row], vertical[col + 1]),
                _intersect(horizontal[row + 1], vertical[col + 1]),
                _intersect(horizontal[row + 1], vertical[col]),
            )
            if any(corner is None for corner in corners):
                continue
            points = np.stack(corners)
            inside = (
                float(points[:, 0].min()) >= -_MARGIN
                and float(points[:, 1].min()) >= -_MARGIN
                and float(points[:, 0].max()) <= width + _MARGIN
                and float(points[:, 1].max()) <= height + _MARGIN
            )
            if not inside:
                continue
            side_w = max(float(np.linalg.norm(points[1] - points[0])), float(np.linalg.norm(points[2] - points[3])))
            side_h = max(float(np.linalg.norm(points[3] - points[0])), float(np.linalg.norm(points[2] - points[1])))
            if side_w < _MIN_SIDE or side_h < _MIN_SIDE:
                continue
            stored = (
                (float(points[0][0]), float(points[0][1])),
                (float(points[1][0]), float(points[1][1])),
                (float(points[2][0]), float(points[2][1])),
                (float(points[3][0]), float(points[3][1])),
            )
            cells.append(TrapSquare(row, col, stored))
    return cells


def _origin(cells: list[TrapSquare]) -> tuple[int, int]:
    first = min(cells, key=lambda cell: (cell.row, cell.col))
    return int(round(first.corners[0][0])), int(round(first.corners[0][1]))


def _pitch(horizontal: list[dict], vertical: list[dict], width: int, height: int, fallback: int) -> int:
    gaps = []
    for lines, at in (
        (vertical, lambda line: _x_at(line, height / 2)),
        (horizontal, lambda line: _y_at(line, width / 2)),
    ):
        positions = [at(line) for line in lines]
        gaps.extend(right - left for left, right in zip(positions, positions[1:]) if right > left)
    if not gaps:
        return fallback
    ordered = sorted(gaps)
    return int(round(ordered[len(ordered) // 2]))


def _crop(cell: TrapSquare, width: int, height: int) -> tuple[int, int, int, int]:
    xs = [corner[0] for corner in cell.corners]
    ys = [corner[1] for corner in cell.corners]
    x0 = max(0, int(np.floor(min(xs))))
    y0 = max(0, int(np.floor(min(ys))))
    x1 = min(width, int(np.ceil(max(xs))))
    y1 = min(height, int(np.ceil(max(ys))))
    return x0, y0, max(1, x1 - x0), max(1, y1 - y0)


def _angle_difference(first: float, second: float) -> float:
    difference = abs(first - second) % 180
    return min(difference, 180 - difference)


def _point_line_distance(px: float, py: float, segment: dict) -> float:
    x1, y1, x2, y2 = segment["x1"], segment["y1"], segment["x2"], segment["y2"]
    denominator = float(np.hypot(x2 - x1, y2 - y1))
    if denominator < 1e-6:
        return float(np.hypot(px - x1, py - y1))
    return abs((y2 - y1) * px - (x2 - x1) * py + x2 * y1 - y2 * x1) / denominator


def _y_at(line: dict, x: float) -> float | None:
    if abs(line["vx"]) < 1e-6:
        return None
    t = (x - line["x0"]) / line["vx"]
    return line["y0"] + t * line["vy"]


def _x_at(line: dict, y: float) -> float | None:
    if abs(line["vy"]) < 1e-6:
        return None
    t = (y - line["y0"]) / line["vy"]
    return line["x0"] + t * line["vx"]


def _deduplicate(lines: list[dict], coordinate, gap: int) -> list[dict]:
    kept: list[dict] = []
    for line in lines:
        if not kept or abs(coordinate(line) - coordinate(kept[-1])) > gap:
            kept.append(line)
        elif line["support"] > kept[-1]["support"]:
            kept[-1] = line
    return kept


def _intersect(first: dict, second: dict) -> np.ndarray | None:
    matrix = np.array([[first["vx"], -second["vx"]], [first["vy"], -second["vy"]]], dtype=np.float64)
    if abs(float(np.linalg.det(matrix))) < 1e-6:
        return None
    target = np.array([second["x0"] - first["x0"], second["y0"] - first["y0"]], dtype=np.float64)
    t, _ = np.linalg.solve(matrix, target)
    return np.array([first["x0"] + t * first["vx"], first["y0"] + t * first["vy"]], dtype=np.float32)
