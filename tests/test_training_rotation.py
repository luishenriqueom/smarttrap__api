import numpy as np

from app.services.training import _orientations


def test_four_rotations_keep_the_box_on_the_pest():
    side = 160
    square = np.zeros((side, side, 3), dtype=np.uint8)
    square[20:40, 50:80] = (0, 255, 0)
    boxes = [{"label": "Mosca Varejeira", "x": 50, "y": 20, "width": 30, "height": 20}]

    copies = _orientations(square, boxes)

    assert len(copies) == 4
    assert copies[0][1] == boxes
    assert copies[1][1] == [{"label": "Mosca Varejeira", "x": 120, "y": 50, "width": 20, "height": 30}]
    assert copies[2][1] == [{"label": "Mosca Varejeira", "x": 80, "y": 120, "width": 30, "height": 20}]
    assert copies[3][1] == [{"label": "Mosca Varejeira", "x": 20, "y": 80, "width": 20, "height": 30}]
    for image, turned in copies:
        box = turned[0]
        region = image[box["y"] : box["y"] + box["height"], box["x"] : box["x"] + box["width"], 1]
        assert int(region.min()) == 255
        assert int(image[:, :, 1].sum()) == int(region.sum())
    assert np.array_equal(np.ascontiguousarray(np.rot90(copies[3][0], k=3)), copies[0][0])


def test_empty_square_stays_unlabeled_in_every_rotation():
    square = np.zeros((160, 160, 3), dtype=np.uint8)
    square[0, 0] = (1, 2, 3)

    copies = _orientations(square, [])

    assert [boxes for _image, boxes in copies] == [[], [], [], []]
    assert copies[1][0][0, 159].tolist() == [1, 2, 3]
