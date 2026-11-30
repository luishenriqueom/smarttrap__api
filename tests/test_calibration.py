from io import BytesIO

from PIL import Image, ImageDraw

from tests.helpers import GATEWAY, JPEG, login, login_demo


def _device(client, headers, code):
    devices = client.get("/api/v1/devices", headers=headers).json()
    return next(item for item in devices["items"] if item["code"] == code)


def _grid_jpeg(blue: bool) -> bytes:
    image = Image.new("RGB", (1600, 1200), (236, 234, 226))
    if blue:
        draw = ImageDraw.Draw(image)
        draw.rectangle((0, 0, 70, 1199), fill=(130, 128, 120))
        draw.line([(180, 0), (180, 1199)], fill=(70, 100, 78), width=3)
        draw.line([(482, 0), (482, 1199)], fill=(40, 70, 90), width=3)
        draw.line([(784, 0), (784, 1199)], fill=(24, 42, 128), width=3)
        draw.line([(0, 140), (1599, 140)], fill=(80, 110, 75), width=3)
        draw.line([(0, 442), (1599, 442)], fill=(50, 80, 70), width=3)
        draw.line([(0, 744), (1599, 744)], fill=(24, 42, 128), width=3)
        draw.rectangle((40, 500, 700, 1100), fill=(48, 48, 52))
    buffer = BytesIO()
    image.save(buffer, format="JPEG", quality=90)
    return buffer.getvalue()


def test_calibration_streams_finds_the_grid_and_saves_it_for_the_trap(client):
    admin = login(client, "admin@smarttrap.local", "admin123")
    opened = client.get("/api/v1/ingest/config", params={"device_code": "trap-grade"}, headers=GATEWAY)
    assert opened.status_code == 200, opened.text
    assert "calibrate" not in opened.json()

    device = _device(client, admin, "trap-grade")
    denied = client.post(f"/api/v1/devices/{device['id']}/calibration", headers=login_demo(client))
    assert denied.status_code == 403

    armed = client.post(f"/api/v1/devices/{device['id']}/calibration", headers=admin)
    assert armed.status_code == 200, armed.text
    assert armed.json()["calibration_requested"] is True
    assert armed.json()["calibration_phase"] == "armed"
    assert armed.json()["grid_origin_x"] is None

    pending = client.get("/api/v1/ingest/calibration", headers=GATEWAY)
    assert pending.status_code == 200, pending.text
    assert pending.json() == {"items": [{"device_code": "trap-grade"}]}
    assert client.get("/api/v1/ingest/calibration").status_code == 401

    config = client.get("/api/v1/ingest/config", params={"device_code": "trap-grade"}, headers=GATEWAY)
    assert config.status_code == 200, config.text
    assert config.json()["calibrate"] is True
    assert client.get("/api/v1/ingest/calibration", headers=GATEWAY).json() == {"items": []}
    assert _device(client, admin, "trap-grade")["calibration_phase"] == "live"

    frame = client.post(
        "/api/v1/ingest/calibration/frame",
        data={"device_code": "trap-grade"},
        files={"image": ("frame.jpg", JPEG, "image/jpeg")},
        headers=GATEWAY,
    )
    assert frame.status_code == 200, frame.text
    assert frame.json() == {"action": "stream"}

    asked = client.post(f"/api/v1/devices/{device['id']}/calibration/still", headers=admin)
    assert asked.status_code == 200, asked.text
    assert asked.json()["phase"] == "still"

    waiting = client.post(
        "/api/v1/ingest/calibration/frame",
        data={"device_code": "trap-grade"},
        files={"image": ("frame.jpg", JPEG, "image/jpeg")},
        headers=GATEWAY,
    )
    assert waiting.status_code == 200, waiting.text
    assert waiting.json() == {"action": "still"}

    small = client.post(
        "/api/v1/ingest/calibration/still",
        data={"device_code": "trap-grade"},
        files={"image": ("still.jpg", JPEG, "image/jpeg")},
        headers=GATEWAY,
    )
    assert small.status_code == 422

    still = client.post(
        "/api/v1/ingest/calibration/still",
        data={"device_code": "trap-grade"},
        files={"image": ("still.jpg", _grid_jpeg(True), "image/jpeg")},
        headers=GATEWAY,
    )
    assert still.status_code == 200, still.text
    assert still.json() == {"action": "stream"}

    status = client.get(f"/api/v1/devices/{device['id']}/calibration", headers=admin)
    assert status.status_code == 200, status.text
    body = status.json()
    assert body["found"] is True
    assert abs(body["origin_x"] - 180) <= 8
    assert abs(body["origin_y"] - 140) <= 8
    assert body["pitch"] == 302
    assert body["overlap"] == 40
    assert body["squares"] == 4
    assert body["has_preview"] is True
    preview = client.get(f"/api/v1/devices/{device['id']}/calibration/preview", headers=admin)
    assert preview.status_code == 200
    assert preview.content[:3] == b"\xff\xd8\xff"

    saved = client.post(f"/api/v1/devices/{device['id']}/calibration/approve", headers=admin)
    assert saved.status_code == 200, saved.text
    assert saved.json()["grid_origin_x"] == body["origin_x"]
    assert saved.json()["grid_origin_y"] == body["origin_y"]
    assert saved.json()["grid_pitch"] == 302
    assert saved.json()["grid_overlap"] == 40
    assert saved.json()["calibration_phase"] == "approved"

    deliver = client.post(
        "/api/v1/ingest/calibration/frame",
        data={"device_code": "trap-grade"},
        files={"image": ("frame.jpg", JPEG, "image/jpeg")},
        headers=GATEWAY,
    )
    assert deliver.status_code == 200, deliver.text
    assert deliver.json()["action"] == "save"
    assert deliver.json()["origin_x"] == body["origin_x"]
    assert deliver.json()["pitch"] == 302
    assert deliver.json()["overlap"] == 40


def test_missing_border_is_not_saved_and_cancel_stops_the_stream(client):
    admin = login(client, "admin@smarttrap.local", "admin123")
    client.get("/api/v1/ingest/config", params={"device_code": "trap-borda"}, headers=GATEWAY)
    device = _device(client, admin, "trap-borda")
    assert client.post(f"/api/v1/devices/{device['id']}/calibration", headers=admin).status_code == 200
    assert client.get("/api/v1/ingest/config", params={"device_code": "trap-borda"}, headers=GATEWAY).json()["calibrate"] is True
    assert client.post(f"/api/v1/devices/{device['id']}/calibration/still", headers=admin).status_code == 200

    blank = client.post(
        "/api/v1/ingest/calibration/still",
        data={"device_code": "trap-borda"},
        files={"image": ("still.jpg", _grid_jpeg(False), "image/jpeg")},
        headers=GATEWAY,
    )
    assert blank.status_code == 200, blank.text
    status = client.get(f"/api/v1/devices/{device['id']}/calibration", headers=admin)
    assert status.json()["found"] is False
    assert status.json()["squares"] == 0
    assert status.json()["message"] == "Não achei a borda da grade."
    refused = client.post(f"/api/v1/devices/{device['id']}/calibration/approve", headers=admin)
    assert refused.status_code == 409
    assert _device(client, admin, "trap-borda")["grid_origin_x"] is None

    stopped = client.post(f"/api/v1/devices/{device['id']}/calibration/cancel", headers=admin)
    assert stopped.status_code == 200, stopped.text
    assert stopped.json()["calibration_phase"] == "cancel"
    farewell = client.post(
        "/api/v1/ingest/calibration/frame",
        data={"device_code": "trap-borda"},
        files={"image": ("frame.jpg", JPEG, "image/jpeg")},
        headers=GATEWAY,
    )
    assert farewell.status_code == 200, farewell.text
    assert farewell.json() == {"action": "sleep"}
