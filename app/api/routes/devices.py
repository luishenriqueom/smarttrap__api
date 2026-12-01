from datetime import datetime, timezone
from io import BytesIO
from uuid import UUID

from fastapi import APIRouter, Depends, File, HTTPException, Query, UploadFile
from fastapi.responses import FileResponse
from PIL import Image, UnidentifiedImageError
from sqlalchemy import func, select
from sqlalchemy.orm import Session

from app.core.deps import get_current_user, require_writer
from app.db.models import Device, TrainedModel, User
from app.db.session import get_db
from app.schemas import CalibrationStatusOut, DeviceCreate, DeviceOut, DevicePage, DeviceUpdate, MetricOut
from app.services.calibration import approve, arm, cancel, expire, frame_path, import_photo, load_fit, preview_path, request_still
from app.services.storage import MAX_IMAGE_BYTES
from app.services.devices import (
    capture_counts,
    get_visible_device,
    is_online,
    is_superadmin,
    latest_metrics,
    normalize_code,
    require_owner,
    visible_devices_query,
)
from app.services.framesize import (
    DEFAULT_FRAME_SIZE,
    DEFAULT_IMAGE_LINK,
    DEFAULT_JPEG_QUALITY,
    DEFAULT_NIGHT_END_MINUTE,
    DEFAULT_NIGHT_START_MINUTE,
    DEFAULT_OPERATING_MODE,
    DEFAULT_SLEEP_SECONDS,
    require_frame_size,
    require_image_link,
    require_jpeg_quality,
    require_night_minute,
    require_operating_mode,
    require_sleep_seconds,
)

router = APIRouter(prefix="/devices", tags=["devices"])


def to_device_out(device: Device, last_metric, capture_count: int) -> DeviceOut:
    return DeviceOut(
        id=device.id,
        code=device.code,
        name=device.name,
        location=device.location,
        latitude=device.latitude,
        longitude=device.longitude,
        owner_id=device.owner_id,
        owner_name=device.owner.name,
        last_seen_at=device.last_seen_at,
        is_online=is_online(device.last_seen_at),
        created_at=device.created_at,
        last_metric=MetricOut.model_validate(last_metric) if last_metric is not None else None,
        capture_count=capture_count,
        frame_size=device.frame_size,
        jpeg_quality=device.jpeg_quality,
        sleep_seconds=device.sleep_seconds,
        night_start_minute=device.night_start_minute,
        night_end_minute=device.night_end_minute,
        night_pause=device.night_pause,
        model_id=device.model_id,
        last_clock_at=device.last_clock_at,
        last_clock_received_at=device.last_clock_received_at,
        clock_sync_requested=device.clock_sync_requested,
        calibration_requested=device.calibration_requested,
        calibration_phase=device.calibration_phase,
        operating_mode=device.operating_mode,
        image_link=device.image_link,
        reported_mode=device.reported_mode,
        reported_firmware=device.reported_firmware,
    )


def present(db: Session, devices: list[Device]) -> list[DeviceOut]:
    ids = [device.id for device in devices]
    metrics = latest_metrics(db, ids)
    counts = capture_counts(db, ids)
    return [to_device_out(device, metrics.get(device.id), counts.get(device.id, 0)) for device in devices]


@router.get("", response_model=DevicePage)
def list_devices(
    db: Session = Depends(get_db),
    user: User = Depends(get_current_user),
    owner_id: UUID | None = None,
    limit: int = Query(default=50, ge=1, le=100),
    offset: int = Query(default=0, ge=0),
) -> DevicePage:
    count_stmt = select(func.count()).select_from(Device)
    if is_superadmin(user):
        if owner_id is not None:
            count_stmt = count_stmt.where(Device.owner_id == owner_id)
    else:
        count_stmt = count_stmt.where(Device.owner_id == user.id)
    total = db.scalar(count_stmt) or 0
    stmt = visible_devices_query(user, owner_id)
    devices = list(db.scalars(stmt.limit(limit).offset(offset)).unique().all())
    return DevicePage(items=present(db, devices), total=total, limit=limit, offset=offset)


@router.post("", response_model=DeviceOut, status_code=201)
def create_device(
    body: DeviceCreate,
    db: Session = Depends(get_db),
    user: User = Depends(require_writer),
) -> DeviceOut:
    code = normalize_code(body.code)
    if db.scalar(select(Device.id).where(Device.code == code)) is not None:
        raise HTTPException(status_code=409, detail="Já existe uma armadilha com esse código")
    if body.owner_id is not None and not is_superadmin(user):
        raise HTTPException(status_code=403, detail="Apenas o SuperAdmin altera o dono")
    owner_id = body.owner_id if body.owner_id is not None and is_superadmin(user) else user.id
    require_owner(db, owner_id)
    frame_size = require_frame_size(body.frame_size) if body.frame_size is not None else DEFAULT_FRAME_SIZE
    jpeg_quality = require_jpeg_quality(body.jpeg_quality) if body.jpeg_quality is not None else DEFAULT_JPEG_QUALITY
    sleep_seconds = require_sleep_seconds(body.sleep_seconds) if body.sleep_seconds is not None else DEFAULT_SLEEP_SECONDS
    night_start = require_night_minute(body.night_start_minute) if body.night_start_minute is not None else DEFAULT_NIGHT_START_MINUTE
    night_end = require_night_minute(body.night_end_minute) if body.night_end_minute is not None else DEFAULT_NIGHT_END_MINUTE
    night_pause = True if body.night_pause is None else body.night_pause
    if night_pause and night_start == night_end:
        raise HTTPException(status_code=422, detail="Os horários de dormir e acordar precisam ser diferentes")
    operating_mode = require_operating_mode(body.operating_mode) if body.operating_mode is not None else DEFAULT_OPERATING_MODE
    image_link = require_image_link(body.image_link) if body.image_link is not None else DEFAULT_IMAGE_LINK
    latitude, longitude = _coordinates(body.latitude, body.longitude)
    device = Device(
        code=code,
        name=body.name.strip(),
        location=_clean_location(body.location),
        latitude=latitude,
        longitude=longitude,
        owner_id=owner_id,
        frame_size=frame_size,
        jpeg_quality=jpeg_quality,
        sleep_seconds=sleep_seconds,
        night_start_minute=night_start,
        night_end_minute=night_end,
        night_pause=night_pause,
        operating_mode=operating_mode,
        image_link=image_link,
    )
    db.add(device)
    db.commit()
    db.expire_all()
    loaded = get_visible_device(db, user, device.id)
    return present(db, [loaded])[0]


@router.get("/{device_id}", response_model=DeviceOut)
def get_device(
    device_id: UUID,
    db: Session = Depends(get_db),
    user: User = Depends(get_current_user),
) -> DeviceOut:
    device = get_visible_device(db, user, device_id)
    return present(db, [device])[0]


@router.patch("/{device_id}", response_model=DeviceOut)
def update_device(
    device_id: UUID,
    body: DeviceUpdate,
    db: Session = Depends(get_db),
    user: User = Depends(require_writer),
) -> DeviceOut:
    device = get_visible_device(db, user, device_id)
    changes = body.model_fields_set
    if "owner_id" in changes:
        if not is_superadmin(user):
            raise HTTPException(status_code=403, detail="Apenas o SuperAdmin altera o dono")
        if body.owner_id is None:
            raise HTTPException(status_code=422, detail="Informe o dono da armadilha")
        require_owner(db, body.owner_id)
        device.owner_id = body.owner_id
    if "name" in changes and body.name is not None:
        device.name = body.name.strip()
    if "location" in changes:
        device.location = _clean_location(body.location)
    if "latitude" in changes or "longitude" in changes:
        latitude = body.latitude if "latitude" in changes else device.latitude
        longitude = body.longitude if "longitude" in changes else device.longitude
        device.latitude, device.longitude = _coordinates(latitude, longitude)
    if "frame_size" in changes:
        if body.frame_size is None:
            raise HTTPException(status_code=422, detail="Informe a resolução")
        device.frame_size = require_frame_size(body.frame_size)
    if "jpeg_quality" in changes:
        if body.jpeg_quality is None:
            raise HTTPException(status_code=422, detail="Informe a qualidade JPEG")
        device.jpeg_quality = require_jpeg_quality(body.jpeg_quality)
    if "sleep_seconds" in changes:
        if body.sleep_seconds is None:
            raise HTTPException(status_code=422, detail="Informe o intervalo de sono")
        device.sleep_seconds = require_sleep_seconds(body.sleep_seconds)
    if "night_start_minute" in changes:
        if body.night_start_minute is None:
            raise HTTPException(status_code=422, detail="Informe o horário de dormir")
        device.night_start_minute = require_night_minute(body.night_start_minute)
    if "night_end_minute" in changes:
        if body.night_end_minute is None:
            raise HTTPException(status_code=422, detail="Informe o horário de acordar")
        device.night_end_minute = require_night_minute(body.night_end_minute)
    if "night_pause" in changes:
        if body.night_pause is None:
            raise HTTPException(status_code=422, detail="Informe se a pausa da noite fica ligada")
        device.night_pause = body.night_pause
    if {"night_start_minute", "night_end_minute", "night_pause"} & changes and device.night_pause and device.night_start_minute == device.night_end_minute:
        raise HTTPException(status_code=422, detail="Os horários de dormir e acordar precisam ser diferentes")
    if "operating_mode" in changes:
        if body.operating_mode is None:
            raise HTTPException(status_code=422, detail="Informe o modo")
        device.operating_mode = require_operating_mode(body.operating_mode)
    if "image_link" in changes:
        if body.image_link is None:
            raise HTTPException(status_code=422, detail="Informe o envio da foto")
        device.image_link = require_image_link(body.image_link)
    if "model_id" in changes:
        if body.model_id is None:
            device.model_id = None
        else:
            trained = db.get(TrainedModel, body.model_id)
            if trained is None or trained.status != "ready":
                raise HTTPException(status_code=422, detail="Escolha um modelo pronto")
            device.model_id = trained.id
    db.commit()
    db.expire_all()
    loaded = get_visible_device(db, user, device.id)
    return present(db, [loaded])[0]


@router.post("/{device_id}/clock-sync", response_model=DeviceOut)
def request_clock_sync(
    device_id: UUID,
    db: Session = Depends(get_db),
    user: User = Depends(require_writer),
) -> DeviceOut:
    device = get_visible_device(db, user, device_id)
    device.clock_sync_requested = True
    db.commit()
    db.expire_all()
    loaded = get_visible_device(db, user, device.id)
    return present(db, [loaded])[0]


def _calibration_status(device: Device) -> CalibrationStatusOut:
    now = datetime.now(timezone.utc)
    expire(device, now)
    frame = frame_path(device.code)
    preview = preview_path(device.code)
    show_fit = device.calibration_phase == "review" or (device.calibration_phase == "idle" and preview.is_file())
    fit = load_fit(device.code) if show_fit else None
    return CalibrationStatusOut(
        phase=device.calibration_phase,
        requested=device.calibration_requested,
        found=None if fit is None else fit.found,
        message=None if fit is None else fit.message,
        squares=None if fit is None else fit.squares,
        frame_at=device.calibration_seen_at,
        has_frame=frame.is_file(),
        has_preview=preview.is_file(),
    )


@router.post("/{device_id}/calibration", response_model=DeviceOut)
def request_calibration(
    device_id: UUID,
    db: Session = Depends(get_db),
    user: User = Depends(require_writer),
) -> DeviceOut:
    device = get_visible_device(db, user, device_id)
    arm(device)
    db.commit()
    db.expire_all()
    loaded = get_visible_device(db, user, device.id)
    return present(db, [loaded])[0]


@router.get("/{device_id}/calibration", response_model=CalibrationStatusOut)
def calibration_status(
    device_id: UUID,
    db: Session = Depends(get_db),
    user: User = Depends(get_current_user),
) -> CalibrationStatusOut:
    device = get_visible_device(db, user, device_id)
    status = _calibration_status(device)
    db.commit()
    return status


@router.post("/{device_id}/calibration/still", response_model=CalibrationStatusOut)
def calibration_still_request(
    device_id: UUID,
    db: Session = Depends(get_db),
    user: User = Depends(require_writer),
) -> CalibrationStatusOut:
    device = get_visible_device(db, user, device_id)
    request_still(device)
    db.commit()
    return _calibration_status(device)


@router.post("/{device_id}/calibration/import", response_model=CalibrationStatusOut)
async def calibration_import(
    device_id: UUID,
    image: UploadFile = File(),
    db: Session = Depends(get_db),
    user: User = Depends(require_writer),
) -> CalibrationStatusOut:
    device = get_visible_device(db, user, device_id)
    content = await image.read(MAX_IMAGE_BYTES + 1)
    await image.close()
    if len(content) > MAX_IMAGE_BYTES:
        raise HTTPException(status_code=413, detail="A imagem excede 5 MB")
    try:
        picture = Image.open(BytesIO(content))
        picture.load()
    except (UnidentifiedImageError, OSError) as exc:
        raise HTTPException(status_code=422, detail="O arquivo precisa ser uma imagem") from exc
    width, height = picture.size
    if width < 320 or height < 320:
        raise HTTPException(status_code=422, detail="A foto é pequena demais para achar a grade")
    import_photo(device, picture, datetime.now(timezone.utc))
    db.commit()
    return _calibration_status(device)


@router.post("/{device_id}/calibration/approve", response_model=DeviceOut)
def calibration_approve(
    device_id: UUID,
    db: Session = Depends(get_db),
    user: User = Depends(require_writer),
) -> DeviceOut:
    device = get_visible_device(db, user, device_id)
    approve(device, datetime.now(timezone.utc))
    db.commit()
    db.expire_all()
    loaded = get_visible_device(db, user, device.id)
    return present(db, [loaded])[0]


@router.post("/{device_id}/calibration/cancel", response_model=DeviceOut)
def calibration_cancel(
    device_id: UUID,
    db: Session = Depends(get_db),
    user: User = Depends(require_writer),
) -> DeviceOut:
    device = get_visible_device(db, user, device_id)
    cancel(device)
    db.commit()
    db.expire_all()
    loaded = get_visible_device(db, user, device.id)
    return present(db, [loaded])[0]


@router.get("/{device_id}/calibration/frame")
def calibration_frame(
    device_id: UUID,
    db: Session = Depends(get_db),
    user: User = Depends(get_current_user),
) -> FileResponse:
    device = get_visible_device(db, user, device_id)
    path = frame_path(device.code)
    if not path.is_file():
        raise HTTPException(status_code=404, detail="Nenhum quadro da calibração")
    return FileResponse(path, media_type="image/jpeg")


@router.get("/{device_id}/calibration/preview")
def calibration_preview(
    device_id: UUID,
    db: Session = Depends(get_db),
    user: User = Depends(get_current_user),
) -> FileResponse:
    device = get_visible_device(db, user, device_id)
    path = preview_path(device.code)
    if not path.is_file():
        raise HTTPException(status_code=404, detail="Nenhum teste de enquadramento")
    return FileResponse(path, media_type="image/jpeg")


def _clean_location(value: str | None) -> str | None:
    if value is None:
        return None
    cleaned = value.strip()
    return cleaned or None


def _coordinates(latitude: float | None, longitude: float | None) -> tuple[float | None, float | None]:
    if (latitude is None) != (longitude is None):
        raise HTTPException(status_code=422, detail="Informe latitude e longitude juntas")
    if latitude is not None and not -90 <= latitude <= 90:
        raise HTTPException(status_code=422, detail="A latitude deve ficar entre -90 e 90")
    if longitude is not None and not -180 <= longitude <= 180:
        raise HTTPException(status_code=422, detail="A longitude deve ficar entre -180 e 180")
    return latitude, longitude
