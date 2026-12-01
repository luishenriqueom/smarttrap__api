import io
from pathlib import Path

import numpy as np
from PIL import Image

from app.services.grid import SQUARE, TrapSquare, fit_grid, project_box, warp_square

IMAGES = Path(__file__).resolve().parents[2] / "extract_square_trap" / "images"


def test_pen_grid_photos_yield_nine_squares():
    photos = [IMAGES / name for name in ("to_test_model.jpg", "to_test_model_2.jpg", "to_test_model_3.jpg")]
    assert all(path.is_file() for path in photos)
    for path in photos:
        fit = fit_grid(Image.open(path))
        assert fit.found, path.name
        assert fit.squares == 9, path.name
        assert {(cell.row, cell.col) for cell in fit.cells} == {(row, col) for row in range(3) for col in range(3)}


def test_axis_aligned_box_keeps_its_place_inside_the_square():
    cell = TrapSquare(0, 0, ((0, 0), (159, 0), (159, 159), (0, 159)))
    assert project_box(40, 50, 20, 10, cell) == (40, 50, 20, 10)
    assert project_box(200, 200, 10, 10, cell) is None


def test_marked_pest_is_sent_inside_its_extracted_square():
    image = Image.open(IMAGES / "to_test_model.jpg")
    fit = fit_grid(image)
    center = next(cell for cell in fit.cells if (cell.row, cell.col) == (1, 1))
    corner = next(cell for cell in fit.cells if (cell.row, cell.col) == (0, 0))
    x = int(sum(point[0] for point in center.corners) / 4) - 15
    y = int(sum(point[1] for point in center.corners) / 4) - 15
    assert project_box(x, y, 30, 30, center) is not None
    assert project_box(x, y, 30, 30, corner) is None
    warped = warp_square(np.asarray(image.convert("RGB")), center)
    assert warped.shape == (SQUARE, SQUARE, 3)
    encoded = Image.open(io.BytesIO(_jpeg(warped)))
    assert encoded.size == (SQUARE, SQUARE)


def _jpeg(rgb: np.ndarray) -> bytes:
    buffer = io.BytesIO()
    Image.fromarray(rgb).save(buffer, format="JPEG", quality=90)
    return buffer.getvalue()
