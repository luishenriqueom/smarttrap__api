import json
from datetime import datetime, timedelta, timezone
from pathlib import Path

from fastapi import HTTPException
from PIL import Image

from app.db.models import Device
from app.services.devices import as_utc
from app.services.grid import GRID_OVERLAP, GRID_PITCH, GridFit, draw_grid, fit_grid
from app.services.storage import captures_root

ACTIVE_PHASES = {"live", "still", "review", "approved", "cancel"}
SESSION_TIMEOUT = timedelta(minutes=3)
STILL_MIN_WIDTH = 1280
STILL_MIN_HEIGHT = 1024


def arm(device: Device) -> None:
    _clear_files(device.code)
    device.calibration_requested = True
    device.calibration_phase = "armed"
    device.calibration_seen_at = None


def note_config(device: Device, now: datetime) -> bool:
    expire(device, now)
    enter = device.calibration_requested or device.calibration_phase in ACTIVE_PHASES
    if device.calibration_requested and device.calibration_phase in {"idle", "armed"}:
        device.calibration_requested = False
        device.calibration_phase = "live"
        device.calibration_seen_at = now
    elif device.calibration_requested:
        device.calibration_requested = False
    return enter


def expire(device: Device, now: datetime) -> None:
    if device.calibration_phase not in ACTIVE_PHASES:
        return
    seen = device.calibration_seen_at
    if seen is not None and now - as_utc(seen) <= SESSION_TIMEOUT:
        return
    if seen is None and device.calibration_phase == "live":
        return
    device.calibration_phase = "idle"
    device.calibration_requested = False
    _clear_files(device.code)


def touch(device: Device, now: datetime) -> None:
    device.calibration_seen_at = now


def remember_frame(device: Device, content: bytes, now: datetime) -> None:
    expire(device, now)
    if device.calibration_phase == "armed":
        device.calibration_phase = "live"
        device.calibration_requested = False
    if device.calibration_phase not in ACTIVE_PHASES:
        return
    _folder(device.code).joinpath("frame.jpg").write_bytes(content)
    touch(device, now)


def remember_still(device: Device, image: Image.Image, now: datetime) -> GridFit:
    if device.calibration_phase != "still":
        raise HTTPException(status_code=409, detail="A calibração não está esperando a foto cheia")
    fit = fit_grid(image)
    folder = _folder(device.code)
    image.convert("RGB").save(folder / "still.jpg", format="JPEG", quality=90)
    marked = draw_grid(image, fit)
    marked.save(folder / "preview.jpg", format="JPEG", quality=85)
    payload = {
        "found": fit.found,
        "origin_x": fit.origin_x,
        "origin_y": fit.origin_y,
        "pitch": fit.pitch,
        "overlap": fit.overlap,
        "message": fit.message,
        "squares": fit.squares,
        "crops": [list(crop) for crop in fit.crops],
    }
    (folder / "preview.json").write_text(json.dumps(payload), encoding="utf-8")
    device.calibration_phase = "review"
    touch(device, now)
    return fit


def request_still(device: Device) -> None:
    expire(device, datetime.now(timezone.utc))
    if device.calibration_phase not in {"live", "review"}:
        raise HTTPException(status_code=409, detail="A armadilha ainda não está enviando imagem")
    device.calibration_phase = "still"


def approve(device: Device, now: datetime) -> GridFit:
    expire(device, now)
    if device.calibration_phase != "review":
        raise HTTPException(status_code=409, detail="Não há enquadramento para aprovar")
    fit = load_fit(device.code)
    if fit is None or not fit.found or fit.origin_x is None or fit.origin_y is None:
        raise HTTPException(status_code=409, detail="Não há enquadramento para aprovar")
    device.grid_origin_x = fit.origin_x
    device.grid_origin_y = fit.origin_y
    device.grid_pitch = fit.pitch
    device.grid_overlap = fit.overlap
    device.calibration_phase = "approved"
    return fit


def cancel(device: Device) -> None:
    if device.calibration_phase in {"idle", "armed"}:
        device.calibration_requested = False
        device.calibration_phase = "idle"
        _clear_files(device.code)
        return
    device.calibration_requested = False
    device.calibration_phase = "cancel"


def command(device: Device) -> dict[str, int | str]:
    phase = device.calibration_phase
    if phase == "still":
        return {"action": "still"}
    if phase == "approved" and device.grid_origin_x is not None and device.grid_origin_y is not None:
        return {
            "action": "save",
            "origin_x": device.grid_origin_x,
            "origin_y": device.grid_origin_y,
            "pitch": device.grid_pitch if device.grid_pitch is not None else GRID_PITCH,
            "overlap": device.grid_overlap if device.grid_overlap is not None else GRID_OVERLAP,
        }
    if phase in {"cancel", "idle"}:
        return {"action": "sleep"}
    return {"action": "stream"}


def load_fit(code: str) -> GridFit | None:
    path = _folder(code) / "preview.json"
    if not path.is_file():
        return None
    payload = json.loads(path.read_text(encoding="utf-8"))
    crops = tuple(
        (int(item[0]), int(item[1]), int(item[2]), int(item[3]))
        for item in payload.get("crops", [])
    )
    return GridFit(
        found=bool(payload.get("found")),
        origin_x=payload.get("origin_x"),
        origin_y=payload.get("origin_y"),
        pitch=int(payload.get("pitch") or GRID_PITCH),
        overlap=int(payload.get("overlap") or GRID_OVERLAP),
        crops=crops,
        message=payload.get("message"),
        squares=int(payload["squares"]) if payload.get("squares") is not None else len(crops),
    )


def frame_path(code: str) -> Path:
    return _folder(code) / "frame.jpg"


def preview_path(code: str) -> Path:
    return _folder(code) / "preview.jpg"


def _folder(code: str) -> Path:
    path = captures_root() / "_calibration" / code
    path.mkdir(parents=True, exist_ok=True)
    return path


def _clear_files(code: str) -> None:
    folder = captures_root() / "_calibration" / code
    if not folder.is_dir():
        return
    for child in folder.iterdir():
        if child.is_file():
            child.unlink()
