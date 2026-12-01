import io
from types import SimpleNamespace

import numpy as np
import pytest
from PIL import Image

from app.db.models import TrainedModel
from app.db.session import SessionLocal
from app.services.grid import TrapSquare
from app.services.inference import Detection, InferenceResult, _map_box, classify_image, grouped_boxes, species_planes
from tests.helpers import GATEWAY, JPEG, login


def test_species_planes_drop_the_background_channel():
    output = np.zeros((1, 2, 2, 2), dtype=np.float32)
    output[0, 0, 1, 1] = 0.9
    planes = species_planes(output, 1)
    assert len(planes) == 1
    assert planes[0][0, 1] == 0.9
    assert planes[0][0, 0] == 0


def test_species_planes_accept_channels_first():
    output = np.zeros((2, 3, 4), dtype=np.float32)
    output[1, 1, 0] = 0.8
    planes = species_planes(output, 1)
    assert planes[0].shape == (3, 4)
    assert planes[0][1, 0] == 0.8


def test_adjacent_cells_become_one_box():
    plane = np.zeros((4, 4), dtype=np.float32)
    plane[1, 2] = 0.91
    plane[1, 3] = 0.7
    boxes = grouped_boxes([plane], ["mosca"], 0.6, 160)
    assert len(boxes) == 1
    assert boxes[0].species == "mosca"
    assert (boxes[0].x, boxes[0].y, boxes[0].width, boxes[0].height) == (80, 40, 80, 40)
    assert boxes[0].confidence == pytest.approx(0.91)


def test_box_maps_back_onto_the_square():
    cell = TrapSquare(0, 0, ((100.0, 200.0), (259.0, 200.0), (259.0, 359.0), (100.0, 359.0)))
    placed = _map_box(Detection("mosca", 0, 0, 80, 80, 0.8), cell, 160, 800, 600)
    assert placed is not None
    assert placed.x == 100
    assert placed.y == 200
    assert 70 <= placed.width <= 90
    assert 70 <= placed.height <= 90


def test_classify_image_scans_when_the_grid_is_missing():
    scores = np.zeros((1, 4, 4, 2), dtype=np.float32)
    scores[0, 0, 0, 1] = 0.88

    def predict(_rgb):
        return scores

    image = Image.new("RGB", (160, 160), (30, 30, 30))
    model = SimpleNamespace(id="m", class_labels=["mosca"], window=160, stride=160, input_size=160, file_path=None)
    result = classify_image(image, model, threshold=0.6, predict=predict)
    assert len(result.boxes) == 1
    assert result.boxes[0].species == "mosca"
    assert result.boxes[0].confidence == pytest.approx(0.88)
    assert result.confidence == pytest.approx(0.88)


def _jpeg() -> bytes:
    buffer = io.BytesIO()
    Image.new("RGB", (32, 24), (12, 24, 36)).save(buffer, format="JPEG")
    return buffer.getvalue()


def _trap(client, mode: str, with_model: bool) -> tuple[dict, str]:
    admin = login(client, "admin@smarttrap.local", "admin123")
    species = client.post("/api/v1/species", json={"name": "mosca"}, headers=admin)
    assert species.status_code == 201, species.text
    created = client.post(
        "/api/v1/devices",
        json={"code": f"trap-{mode}", "name": "Inferência", "operating_mode": mode},
        headers=admin,
    )
    assert created.status_code == 201, created.text
    if with_model:
        session = SessionLocal()
        ready = TrainedModel(status="ready", class_labels=["mosca"], sha256="abc", file_path="pending.tflite")
        session.add(ready)
        session.commit()
        model_id = str(ready.id)
        session.close()
        linked = client.patch(f"/api/v1/devices/{created.json()['id']}", json={"model_id": model_id}, headers=admin)
        assert linked.status_code == 200, linked.text
    return admin, created.json()["id"]


def test_platform_inference_stores_boxes_and_a_metric(client, monkeypatch):
    admin, device_id = _trap(client, "infer", True)

    def fake(_image, _model):
        return InferenceResult(boxes=[Detection("mosca", 4, 5, 8, 9, 0.81)], confidence=0.81)

    monkeypatch.setattr("app.api.routes.ingest.classify_image", fake)
    uploaded = client.post(
        "/api/v1/ingest/images",
        data={
            "device_code": "trap-infer",
            "captured_at": "2026-12-01T12:00:00Z",
            "operating_mode": "infer",
            "detections": '{"boxes":[{"species":"mosca","x":1,"y":1,"width":2,"height":2,"confidence":0.2}]}',
        },
        files={"image": ("cap.jpg", _jpeg(), "image/jpeg")},
        headers=GATEWAY,
    )
    assert uploaded.status_code == 201, uploaded.text
    listed = client.get(f"/api/v1/captures/{uploaded.json()['id']}/annotations", headers=admin)
    assert listed.status_code == 200, listed.text
    assert len(listed.json()) == 1
    assert listed.json()[0]["source"] == "platform"
    assert listed.json()[0]["x"] == 4
    assert listed.json()[0]["confidence"] == 0.81
    detail = client.get(f"/api/v1/captures/{uploaded.json()['id']}", headers=admin)
    assert detail.json()["label"] == "with_pest"
    assert detail.json()["mark_count"] == 0
    metrics = client.get("/api/v1/metrics", params={"device_id": device_id}, headers=admin)
    assert metrics.status_code == 200, metrics.text
    assert metrics.json()["items"][0]["pest_count"] == 1
    assert metrics.json()["items"][0]["confidence"] == 0.81
    device = client.get(f"/api/v1/devices/{device_id}", headers=admin)
    assert device.json()["last_metric"]["pest_count"] == 1


def test_collect_mode_does_not_run_the_model(client, monkeypatch):
    admin, device_id = _trap(client, "collect", True)
    called = {"count": 0}

    def fake(_image, _model):
        called["count"] += 1
        return InferenceResult(boxes=[Detection("mosca", 4, 5, 8, 9, 0.81)], confidence=0.81)

    monkeypatch.setattr("app.api.routes.ingest.classify_image", fake)
    uploaded = client.post(
        "/api/v1/ingest/images",
        data={"device_code": "trap-collect", "captured_at": "2026-12-01T12:00:00Z"},
        files={"image": ("cap.jpg", JPEG, "image/jpeg")},
        headers=GATEWAY,
    )
    assert uploaded.status_code == 201, uploaded.text
    assert called["count"] == 0
    listed = client.get(f"/api/v1/captures/{uploaded.json()['id']}/annotations", headers=admin)
    assert listed.json() == []
    metrics = client.get("/api/v1/metrics", params={"device_id": device_id}, headers=admin)
    assert metrics.json()["total"] == 0


def test_a_failed_inference_still_keeps_the_photo(client, monkeypatch):
    admin, _device_id = _trap(client, "infer", True)

    def fake(_image, _model):
        raise RuntimeError("modelo ilegível")

    monkeypatch.setattr("app.api.routes.ingest.classify_image", fake)
    uploaded = client.post(
        "/api/v1/ingest/images",
        data={
            "device_code": "trap-infer",
            "captured_at": "2026-12-01T13:00:00Z",
            "detections": '{"boxes":[{"species":"mosca","x":3,"y":4,"width":5,"height":6,"confidence":0.4}]}',
        },
        files={"image": ("cap.jpg", _jpeg(), "image/jpeg")},
        headers=GATEWAY,
    )
    assert uploaded.status_code == 201, uploaded.text
    listed = client.get(f"/api/v1/captures/{uploaded.json()['id']}/annotations", headers=admin)
    assert listed.json()[0]["source"] == "device"


def test_infer_without_a_model_keeps_the_photo(client, monkeypatch):
    admin, _device_id = _trap(client, "infer", False)

    def fake(_image, _model):
        raise AssertionError("não devia classificar")

    monkeypatch.setattr("app.api.routes.ingest.classify_image", fake)
    uploaded = client.post(
        "/api/v1/ingest/images",
        data={"device_code": "trap-infer", "captured_at": "2026-12-01T14:00:00Z"},
        files={"image": ("cap.jpg", JPEG, "image/jpeg")},
        headers=GATEWAY,
    )
    assert uploaded.status_code == 201, uploaded.text
    listed = client.get(f"/api/v1/captures/{uploaded.json()['id']}/annotations", headers=admin)
    assert listed.json() == []
