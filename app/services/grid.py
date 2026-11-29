from dataclasses import dataclass

from PIL import Image, ImageDraw

GRID_PITCH = 302
GRID_OVERLAP = 40
_REFERENCE_WIDTH = 1600
_PEAK_FRACTION = 0.08
_PITCH_TOLERANCE = 0.22
_LINE_DROP = 24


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
    radius = max(8, round(width * 14 / _REFERENCE_WIDTH))
    vertical = _series(_merge(_peaks(columns, height), radius), pitch)
    horizontal = _series(_merge(_peaks(rows, width), radius), pitch)
    if vertical is None or horizontal is None:
        return GridFit(False, None, None, pitch, overlap, (), "Não achei a borda da grade.")
    measured = _median(_gaps(vertical) + _gaps(horizontal))
    crops = tuple(_cells(vertical, horizontal, overlap, width, height))
    if not crops or measured < 1:
        return GridFit(False, None, None, pitch, overlap, (), "A borda ficou na beira da foto e nenhum recorte coube.")
    return GridFit(True, vertical[0], horizontal[0], measured, overlap, crops, None)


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
    gap = max(6, round(width * 14 / _REFERENCE_WIDTH))
    piece = max(12, round(width * 0.025))
    columns = [0] * width
    rows = [0] * height
    for y in range(gap, height - gap):
        rows[y] = _kept_run(luminance, y * width, 1, width, gap * width, piece)
    for x in range(gap, width - gap):
        columns[x] = _kept_run(luminance, x, width, height, gap, piece)
    return columns, rows


def _kept_run(luminance: list[int], origin: int, step: int, length: int, side: int, piece: int) -> int:
    total = 0
    run: int | None = None
    for offset in range(length + 1):
        dark = False
        if offset < length:
            dark = _is_line(luminance, origin + offset * step, side)
        if dark:
            if run is None:
                run = offset
            continue
        if run is not None and offset - run >= piece:
            total += offset - run
        run = None
    return total


def _is_line(luminance: list[int], index: int, step: int) -> bool:
    center = luminance[index]
    return center + _LINE_DROP < luminance[index - step] and center + _LINE_DROP < luminance[index + step]


def _peaks(counts: list[int], length: int) -> list[int]:
    if not counts or length < 1:
        return []
    threshold = max(8, int(length * _PEAK_FRACTION))
    max_width = max(10, round(len(counts) * 28 / _REFERENCE_WIDTH))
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
        if start is not None and (index - start <= max_width or best >= threshold * 2):
            if not found or best_at - found[-1] > max_width:
                found.append(best_at)
        start = None
    return found


def _series(peaks: list[int], hint: int) -> list[int] | None:
    if hint < 1 or len(peaks) < 2:
        return None
    best: list[int] = []
    for pitch in _pitch_candidates(peaks, hint):
        for start in peaks:
            chain = [start]
            for other in peaks:
                if other <= chain[-1]:
                    continue
                delta = other - chain[-1]
                if abs(delta - pitch) <= pitch * _PITCH_TOLERANCE:
                    chain.append(other)
            if len(chain) > len(best):
                best = chain
    if len(best) < 2:
        return None
    return best


def _merge(peaks: list[int], radius: int) -> list[int]:
    if not peaks:
        return []
    groups = [[peaks[0]]]
    for peak in peaks[1:]:
        if peak - groups[-1][-1] <= radius:
            groups[-1].append(peak)
            continue
        groups.append([peak])
    return [sum(group) // len(group) for group in groups]


def _pitch_candidates(peaks: list[int], hint: int) -> list[int]:
    gaps = [right - left for left, right in zip(peaks, peaks[1:]) if hint * 0.7 <= right - left <= hint * 1.35]
    candidates = [hint]
    if gaps:
        candidates.append(_median(gaps))
    return candidates


def _gaps(lines: list[int]) -> list[int]:
    return [right - left for left, right in zip(lines, lines[1:]) if right > left]


def _median(values: list[int]) -> int:
    ordered = sorted(values)
    return ordered[len(ordered) // 2]


def _cells(
    vertical: list[int],
    horizontal: list[int],
    overlap: int,
    width: int,
    height: int,
) -> list[tuple[int, int, int, int]]:
    columns = _spans(vertical, overlap, width)
    rows = _spans(horizontal, overlap, height)
    return [(x, y, column, row) for y, row in rows for x, column in columns]


def _spans(lines: list[int], overlap: int, limit: int) -> list[tuple[int, int]]:
    spans: list[tuple[int, int]] = []
    for index in range(len(lines) - 1):
        start = lines[index]
        cell = lines[index + 1] - start
        if cell < 1 or start + cell > limit:
            continue
        size = min(cell + overlap, limit - start)
        spans.append((start, size))
    return spans
