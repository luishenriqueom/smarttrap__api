from pathlib import Path

from PIL import Image

from app.services.grid import fit_grid

IMAGES = Path(__file__).resolve().parents[2] / "extract_square_trap" / "images"


def test_pen_grid_photos_yield_nine_squares():
    photos = sorted(IMAGES.glob("to_test_model*.jpg"))
    assert len(photos) == 3
    for path in photos:
        fit = fit_grid(Image.open(path))
        assert fit.found, path.name
        assert fit.squares == 9, path.name
        assert {(cell.row, cell.col) for cell in fit.cells} == {(row, col) for row in range(3) for col in range(3)}
