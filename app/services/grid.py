from dataclasses import dataclass

from PIL import Image, ImageDraw

GRID_PITCH = 302
GRID_OVERLAP = 40
_REFERENCE_WIDTH = 1600
_PEAK_FRACTION = 0.04
_PITCH_TOLERANCE = 0.15
_MIN_PARTNERS = 2
_LINE_DROP = 28


@dataclass(frozen=True)
class GridFit:
    found: bool
    origin_x: int | None
    origin_y: int | None
    pitch: int
    overlap: int
    crops: tuple[tuple[int, int, int, int], ...]
    message: str | None


def fit_grid(image: Image.Image, pitch: int = GRID_PITCH, overlap: int = GRID_OVERLAP) -> GridFit:
    rgb = image.convert("RGB")
    width, height = rgb.size
    columns, rows = _line_counts(rgb)
    origin_x = _grid_origin(_peaks(columns, height), pitch)
    origin_y = _grid_origin(_peaks(rows, width), pitch)
    if origin_x is None or origin_y is None:
        return GridFit(False, None, None, pitch, overlap, (), "Não achei a borda da grade.")
    crops = tuple(_windows(origin_x, origin_y, width, height, pitch, overlap))
    if not crops:
        return GridFit(False, None, None, pitch, overlap, (), "A borda ficou na beira da foto e nenhum recorte coube.")
    return GridFit(True, origin_x, origin_y, pitch, overlap, crops, None)


def draw_grid(image: Image.Image, fit: GridFit) -> Image.Image:
    marked = image.convert("RGB")
    if not fit.found:
        return marked
    draw = ImageDraw.Draw(marked)
    for x, y, width, height in fit.crops:
        draw.rectangle((x, y, x + width - 1, y + height - 1), outline=(32, 160, 64), width=3)
    if fit.origin_x is not None and fit.origin_y is not None:
        draw.ellipse(
            (fit.origin_x - 8, fit.origin_y - 8, fit.origin_x + 8, fit.origin_y + 8),
            outline=(220, 40, 40),
            width=3,
        )
    return marked


def _line_counts(image: Image.Image) -> tuple[list[int], list[int]]:
    width, height = image.size
    raw = image.tobytes()
    luminance = [raw[index] + raw[index + 1] + raw[index + 2] for index in range(0, len(raw), 3)]
    columns = [0] * width
    rows = [0] * height
    gap = max(4, round(width * 8 / _REFERENCE_WIDTH))
    for y in range(0, height, 2):
        start = y * width
        for x in range(gap, width - gap):
            if _is_line(luminance, start + x, gap):
                columns[x] += 1
    for x in range(0, width, 2):
        for y in range(gap, height - gap):
            if _is_line(luminance, y * width + x, gap * width):
                rows[y] += 1
    return _smooth(columns), _smooth(rows)


def _is_line(luminance: list[int], index: int, step: int) -> bool:
    center = luminance[index]
    return center + _LINE_DROP < luminance[index - step] and center + _LINE_DROP < luminance[index + step]


def _smooth(counts: list[int]) -> list[int]:
    if not counts:
        return []
    smoothed = [0] * len(counts)
    for index in range(len(counts)):
        left = max(0, index - 1)
        right = min(len(counts), index + 2)
        smoothed[index] = sum(counts[left:right]) // (right - left)
    return smoothed


def _peaks(counts: list[int], length: int) -> list[int]:
    if not counts or length < 1:
        return []
    threshold = max(6, int(length * _PEAK_FRACTION))
    max_width = max(8, round(len(counts) * 14 / _REFERENCE_WIDTH))
    found: list[int] = []
    start: int | None = None
    best_at = 0
    best = 0
    for index, count in enumerate([*counts, 0]):
        if count >= threshold:
            if start is None:
                start = index
                best = count
                best_at = index
            elif count > best:
                best = count
                best_at = index
            continue
        if start is not None and index - start <= max_width:
            if not found or best_at - found[-1] > max_width:
                found.append(best_at)
        start = None
    return found


def _grid_origin(peaks: list[int], pitch: int) -> int | None:
    if pitch < 1 or not peaks:
        return None
    best_at: int | None = None
    best_hits = 0
    for origin in peaks:
        hits = 0
        for other in peaks:
            if other <= origin:
                continue
            delta = other - origin
            steps = max(1, round(delta / pitch))
            if abs(delta / steps - pitch) <= pitch * _PITCH_TOLERANCE:
                hits += 1
        if hits > best_hits or (hits == best_hits and hits >= _MIN_PARTNERS and (best_at is None or origin < best_at)):
            best_at = origin
            best_hits = hits
    if best_hits < _MIN_PARTNERS:
        return None
    return best_at


def _windows(origin_x: int, origin_y: int, width: int, height: int, pitch: int, overlap: int) -> list[tuple[int, int, int, int]]:
    stride = pitch - overlap
    if stride < 1 or pitch < 1:
        return []
    xs = _origins(origin_x, width, pitch, stride)
    ys = _origins(origin_y, height, pitch, stride)
    return [(x, y, pitch, pitch) for y in ys for x in xs]


def _origins(origin: int, limit: int, pitch: int, stride: int) -> list[int]:
    places = []
    cursor = origin
    while cursor + pitch <= limit:
        places.append(cursor)
        cursor += stride
    return places
