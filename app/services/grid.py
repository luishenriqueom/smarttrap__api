from dataclasses import dataclass

from PIL import Image, ImageDraw

GRID_PITCH = 302
GRID_OVERLAP = 40
_BLUE_MARGIN_RED = 12
_BLUE_MARGIN_GREEN = 8
_BLUE_FLOOR = 35
_PEAK_FRACTION = 0.35
_MIN_PEAK = 25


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
    columns, rows = _blue_counts(rgb)
    origin_x = _first_peak(columns)
    origin_y = _first_peak(rows)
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


def _blue_counts(image: Image.Image) -> tuple[list[int], list[int]]:
    width, height = image.size
    raw = image.tobytes()
    columns = [0] * width
    rows = [0] * height
    for y in range(0, height, 2):
        start = y * width * 3
        for x in range(0, width, 2):
            index = start + x * 3
            red = raw[index]
            green = raw[index + 1]
            blue = raw[index + 2]
            if blue > _BLUE_FLOOR and blue > red + _BLUE_MARGIN_RED and blue > green + _BLUE_MARGIN_GREEN:
                columns[x] += 1
                rows[y] += 1
    return columns, rows


def _first_peak(counts: list[int]) -> int | None:
    if not counts:
        return None
    highest = max(counts)
    threshold = max(_MIN_PEAK, int(highest * _PEAK_FRACTION))
    if highest < threshold:
        return None
    start = None
    for index, count in enumerate(counts):
        if count >= threshold:
            if start is None:
                start = index
            continue
        if start is not None:
            return (start + index - 1) // 2
    if start is None:
        return None
    return (start + len(counts) - 1) // 2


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
