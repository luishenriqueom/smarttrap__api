import json
import logging
import threading
from dataclasses import dataclass

import numpy as np
from PIL import Image

from app.db.models import TrainedModel
from app.services.grid import TrapSquare, fit_grid, warp_square
from app.services.training import models_root
from app.services.windows import window_origins

logger = logging.getLogger(__name__)

MAX_BOXES = 48
DEFAULT_THRESHOLD = 0.6
MERGE_DISTANCE = 8

_sessions: dict[str, "_Session"] = {}
_sessions_guard = threading.Lock()


@dataclass(frozen=True)
class Detection:
    species: str
    x: int
    y: int
    width: int
    height: int
    confidence: float


@dataclass(frozen=True)
class InferenceResult:
    boxes: list[Detection]
    confidence: float | None


class _Session:
    def __init__(self, path: str) -> None:
        from ai_edge_litert.interpreter import Interpreter

        self.interpreter = Interpreter(model_path=path)
        self.interpreter.allocate_tensors()
        self.input = self.interpreter.get_input_details()[0]
        self.output = self.interpreter.get_output_details()[0]
        self.lock = threading.Lock()

    def predict(self, rgb: np.ndarray) -> np.ndarray:
        tensor = _quantize(rgb, self.input)
        with self.lock:
            self.interpreter.set_tensor(self.input["index"], tensor)
            self.interpreter.invoke()
            values = np.array(self.interpreter.get_tensor(self.output["index"]), copy=True)
        return _dequantize(values, self.output)


def classify_image(
    image: Image.Image,
    model: TrainedModel,
    threshold: float | None = None,
    predict=None,
) -> InferenceResult:
    labels = [str(name) for name in (model.class_labels or []) if str(name).strip()]
    if not labels:
        raise RuntimeError("O modelo não tem classes")
    limit = threshold if threshold is not None else _threshold(model)
    runner = predict or _session(model).predict
    window = int(model.window or model.input_size or 0)
    rgb = np.asarray(image.convert("RGB"))
    height, width = rgb.shape[:2]
    fit = fit_grid(image)
    boxes: list[Detection] = []
    if fit.found:
        for cell in fit.cells:
            square = warp_square(rgb, cell, side=window or int(model.input_size or 160))
            side = int(square.shape[0])
            local = _boxes_in_window(runner(square), labels, limit, side, 0, 0)
            for box in local:
                placed = _map_box(box, cell, side, width, height)
                if placed is not None:
                    boxes.append(placed)
    else:
        side = window
        if side < 2 or width < side or height < side:
            return InferenceResult([], None)
        stride = int(model.stride or side)
        for origin_y in window_origins(height, side, stride):
            for origin_x in window_origins(width, side, stride):
                crop = rgb[origin_y : origin_y + side, origin_x : origin_x + side]
                if crop.shape[0] != side or crop.shape[1] != side:
                    continue
                boxes.extend(_boxes_in_window(runner(crop), labels, limit, side, origin_x, origin_y))
        boxes = [box for box in (_clip(item, width, height) for item in boxes) if box is not None]
    merged = sorted(_merge(boxes), key=lambda box: box.confidence, reverse=True)[:MAX_BOXES]
    lowest = min((box.confidence for box in merged), default=None)
    return InferenceResult(merged, lowest)


def species_planes(output: np.ndarray, class_count: int) -> list[np.ndarray]:
    tensor = _drop_batch(np.asarray(output, dtype=np.float32))
    if tensor.ndim != 3 or class_count < 1:
        return []
    if _channel_match(int(tensor.shape[2]), class_count):
        grid = tensor
    elif _channel_match(int(tensor.shape[0]), class_count):
        grid = np.transpose(tensor, (1, 2, 0))
    else:
        grid = tensor
    channels = int(grid.shape[2])
    offset = 1 if channels == class_count + 1 else 0
    species = class_count if channels >= class_count else channels
    return [grid[:, :, offset + index] for index in range(species)]


def grouped_boxes(planes: list[np.ndarray], labels: list[str], threshold: float, window: int) -> list[Detection]:
    boxes: list[Detection] = []
    for index, plane in enumerate(planes):
        if index >= len(labels):
            break
        grid_h, grid_w = plane.shape
        cell_w = window // grid_w if grid_w else 1
        cell_h = window // grid_h if grid_h else 1
        cell_w = cell_w if cell_w > 0 else 1
        cell_h = cell_h if cell_h > 0 else 1
        for col, row, cols, rows, score in _clusters(plane, threshold):
            boxes.append(
                Detection(
                    species=labels[index],
                    x=col * cell_w,
                    y=row * cell_h,
                    width=max(1, cols * cell_w),
                    height=max(1, rows * cell_h),
                    confidence=float(score),
                )
            )
    return boxes


def _boxes_in_window(output: np.ndarray, labels: list[str], threshold: float, window: int, origin_x: int, origin_y: int) -> list[Detection]:
    local = grouped_boxes(species_planes(output, len(labels)), labels, threshold, window)
    return [
        Detection(box.species, origin_x + box.x, origin_y + box.y, box.width, box.height, box.confidence)
        for box in local
    ]


def _clusters(plane: np.ndarray, threshold: float) -> list[tuple[int, int, int, int, float]]:
    grid_h, grid_w = plane.shape
    seen = np.zeros((grid_h, grid_w), dtype=bool)
    found = []
    for row in range(grid_h):
        for col in range(grid_w):
            if seen[row, col] or float(plane[row, col]) < threshold:
                continue
            stack = [(row, col)]
            seen[row, col] = True
            col0 = col1 = col
            row0 = row1 = row
            best = float(plane[row, col])
            while stack:
                crow, ccol = stack.pop()
                for d_row in (-1, 0, 1):
                    for d_col in (-1, 0, 1):
                        if d_row == 0 and d_col == 0:
                            continue
                        nrow = crow + d_row
                        ncol = ccol + d_col
                        if nrow < 0 or ncol < 0 or nrow >= grid_h or ncol >= grid_w or seen[nrow, ncol]:
                            continue
                        score = float(plane[nrow, ncol])
                        if score < threshold:
                            continue
                        seen[nrow, ncol] = True
                        stack.append((nrow, ncol))
                        col0 = min(col0, ncol)
                        col1 = max(col1, ncol)
                        row0 = min(row0, nrow)
                        row1 = max(row1, nrow)
                        best = max(best, score)
            found.append((col0, row0, col1 - col0 + 1, row1 - row0 + 1, best))
    return found


def _map_box(box: Detection, cell: TrapSquare, side: int, width: int, height: int) -> Detection | None:
    denom = max(side - 1, 1)

    def bilinear(u: float, v: float) -> tuple[float, float]:
        top_left, top_right, bottom_right, bottom_left = cell.corners
        x = (1 - u) * (1 - v) * top_left[0] + u * (1 - v) * top_right[0] + u * v * bottom_right[0] + (1 - u) * v * bottom_left[0]
        y = (1 - u) * (1 - v) * top_left[1] + u * (1 - v) * top_right[1] + u * v * bottom_right[1] + (1 - u) * v * bottom_left[1]
        return x, y

    corners = [
        bilinear(box.x / denom, box.y / denom),
        bilinear((box.x + box.width) / denom, box.y / denom),
        bilinear((box.x + box.width) / denom, (box.y + box.height) / denom),
        bilinear(box.x / denom, (box.y + box.height) / denom),
    ]
    xs = [point[0] for point in corners]
    ys = [point[1] for point in corners]
    left = int(np.floor(min(xs)))
    top = int(np.floor(min(ys)))
    right = int(np.ceil(max(xs)))
    bottom = int(np.ceil(max(ys)))
    return _clip(Detection(box.species, left, top, right - left, bottom - top, box.confidence), width, height)


def _clip(box: Detection, width: int, height: int) -> Detection | None:
    x = max(0, box.x)
    y = max(0, box.y)
    if x >= width or y >= height:
        return None
    box_width = min(box.width, width - x)
    box_height = min(box.height, height - y)
    if box_width < 1 or box_height < 1:
        return None
    return Detection(box.species, x, y, box_width, box_height, box.confidence)


def _merge(boxes: list[Detection]) -> list[Detection]:
    drop = [False] * len(boxes)
    for i, left in enumerate(boxes):
        if drop[i]:
            continue
        for j in range(i + 1, len(boxes)):
            right = boxes[j]
            if drop[j] or left.species != right.species:
                continue
            dx = abs((left.x + left.width // 2) - (right.x + right.width // 2))
            dy = abs((left.y + left.height // 2) - (right.y + right.height // 2))
            if dx > MERGE_DISTANCE or dy > MERGE_DISTANCE:
                continue
            loser = j if left.confidence >= right.confidence else i
            drop[loser] = True
            if loser == i:
                break
    return [box for box, gone in zip(boxes, drop) if not gone]


def _drop_batch(output: np.ndarray) -> np.ndarray:
    if output.ndim == 4 and output.shape[0] == 1:
        return output[0]
    return output


def _channel_match(channels: int, class_count: int) -> bool:
    return class_count > 0 and channels in (class_count, class_count + 1)


def _threshold(model: TrainedModel) -> float:
    meta = models_root() / f"{model.id}.json"
    if not meta.is_file():
        return DEFAULT_THRESHOLD
    try:
        payload = json.loads(meta.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        return DEFAULT_THRESHOLD
    try:
        return float(payload.get("threshold", DEFAULT_THRESHOLD))
    except (TypeError, ValueError):
        return DEFAULT_THRESHOLD


def _session(model: TrainedModel) -> _Session:
    path = (models_root() / (model.file_path or "")).resolve()
    root = models_root()
    if not path.is_file() or not path.is_relative_to(root):
        raise RuntimeError("Arquivo do modelo não encontrado")
    key = str(path)
    with _sessions_guard:
        cached = _sessions.get(key)
        if cached is None:
            try:
                cached = _Session(key)
            except ImportError as exc:
                raise RuntimeError("O runtime TFLite não está instalado") from exc
            _sessions[key] = cached
        return cached


def _quantize(rgb: np.ndarray, detail: dict) -> np.ndarray:
    scale, zero = _quant_params(detail)
    dtype = np.dtype(detail["dtype"])
    channels = int(detail["shape"][-1])
    values = rgb.astype(np.float32)
    if channels == 1:
        values = (values[:, :, 0] * 30 + values[:, :, 1] * 59 + values[:, :, 2] * 11) / 100
    if dtype == np.float32:
        tensor = values / 255.0 if values.ndim == 2 else values / 255.0
    else:
        used = 1.0 if scale == 0 else scale
        tensor = np.trunc(values / 255.0 / used + 0.5).astype(np.int32) + int(zero)
        tensor = np.clip(tensor, -128, 127)
        if dtype == np.uint8:
            tensor = tensor + 128
        tensor = tensor.astype(dtype)
    expected = tuple(int(item) for item in detail["shape"])
    if tensor.ndim == 2:
        tensor = tensor[:, :, None]
    if len(expected) == 4:
        tensor = tensor.reshape(expected)
    return tensor


def _dequantize(values: np.ndarray, detail: dict) -> np.ndarray:
    dtype = np.dtype(detail["dtype"])
    if dtype == np.float32:
        return values.astype(np.float32)
    scale, zero = _quant_params(detail)
    return (values.astype(np.float32) - int(zero)) * (1.0 if scale == 0 else scale)


def _quant_params(detail: dict) -> tuple[float, int]:
    params = detail.get("quantization_parameters") or {}
    scales = params.get("scales")
    zeros = params.get("zero_points")
    if scales is not None and len(scales) > 0:
        return float(scales[0]), int(zeros[0] if zeros is not None and len(zeros) else 0)
    scale, zero = detail.get("quantization", (0.0, 0))
    return float(scale or 0.0), int(zero or 0)
