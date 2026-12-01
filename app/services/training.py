import hashlib
import io
import json
import zipfile
from pathlib import Path

import httpx
import numpy as np
from PIL import Image
from sqlalchemy import func, select
from sqlalchemy.orm import Session

from app.core.config import settings
from app.db.models import Capture, CaptureAnnotation, Device, Species, TrainedModel, User
from app.db.session import SessionLocal
from app.services.devices import is_superadmin
from app.services.grid import SQUARE, fit_grid, project_box, warp_square
from app.services.storage import resolve_capture

INGEST_URL = "https://ingestion.edgeimpulse.com/api/training/files"
STUDIO = "https://studio.edgeimpulse.com/v1/api"
NEGATIVE_CAP_RATIO = 1


def models_root() -> Path:
    root = settings.models_dir
    if not root.is_absolute():
        root = Path.cwd() / root
    root.mkdir(parents=True, exist_ok=True)
    return root.resolve()


def run_training(model_id) -> None:
    session = SessionLocal()
    try:
        _train(session, model_id)
    except Exception as exc:
        session.rollback()
        row = session.get(TrainedModel, model_id)
        if row is not None:
            row.status = "failed"
            row.error = str(exc)[:2000]
            session.commit()
    finally:
        session.close()


def _train(session: Session, model_id) -> None:
    row = session.get(TrainedModel, model_id)
    if row is None:
        return
    if not settings.ei_api_key or not settings.ei_project_id or not settings.ei_learn_id:
        row.status = "failed"
        row.error = "Edge Impulse não está configurado"
        session.commit()
        return
    species = list(session.scalars(select(Species).order_by(Species.position, Species.name)).all())
    if not species:
        row.status = "failed"
        row.error = "Cadastre ao menos uma espécie antes de treinar"
        session.commit()
        return
    labels = [item.name for item in species]
    row.class_labels = labels
    tiles, marked_photos, marked_with_grid = _tiles(
        session,
        {item.id: item.name for item in species},
        row.images_from,
        row.images_to,
    )
    positives = [tile for tile in tiles if tile["boxes"]]
    if not positives:
        row.status = "failed"
        if marked_photos and marked_with_grid == 0:
            row.error = "Não achei a grade nas fotos marcadas"
        elif marked_photos:
            row.error = "Nenhuma praga ficou dentro de um quadrado da grade"
        else:
            row.error = "Nenhuma praga marcada para treinar"
        session.commit()
        return
    negatives = [tile for tile in tiles if not tile["boxes"]]
    chosen = positives + negatives[: max(1, len(positives) * NEGATIVE_CAP_RATIO)]
    headers = {"x-api-key": settings.ei_api_key}
    with httpx.Client(timeout=120) as client:
        _studio(
            client,
            "POST",
            "",
            headers,
            json={"labelingMethod": "object_detection"},
        )
        for index, tile in enumerate(chosen):
            extra = {"x-bounding-boxes": json.dumps(tile["boxes"])} if tile["boxes"] else {"x-no-label": "1"}
            response = client.post(
                INGEST_URL,
                headers={**headers, **extra},
                files={"data": (f"tile_{index:05d}.jpg", tile["jpeg"], "image/jpeg")},
            )
            if response.status_code >= 300:
                raise RuntimeError(f"Falha ao enviar recorte: {response.status_code} {response.text[:240]}")
        dsp_id = _image_dsp_id(client, headers)
        features = _studio(
            client,
            "POST",
            "/jobs/generate-features",
            headers,
            json={"dspId": dsp_id, "calculateFeatureImportance": False, "skipFeatureExplorer": True},
        )
        features_body = features.json()
        if not features_body.get("success", True):
            raise RuntimeError(features_body.get("error") or "A geração de features não iniciou")
        _wait_job(client, headers, features_body.get("id"))
        train = _studio(
            client,
            "POST",
            f"/jobs/train/keras/{settings.ei_learn_id}",
            headers,
            json={"trainingCycles": 30, "learningRate": 0.001},
        )
        train_body = train.json()
        if not train_body.get("success", True):
            raise RuntimeError(train_body.get("error") or "O treino não iniciou")
        job_id = train_body.get("id")
        _wait_job(client, headers, job_id)
        build = _studio(
            client,
            "POST",
            "/jobs/build-ondevice-model",
            headers,
            params={"type": "zip"},
            json={"engine": "tflite", "modelType": "int8"},
        )
        build_body = build.json()
        if not build_body.get("success", True):
            raise RuntimeError(build_body.get("error") or "A exportação não iniciou")
        _wait_job(client, headers, build_body.get("id"))
        download = client.get(
            f"{STUDIO}/{settings.ei_project_id}/deployment/download",
            params={"type": "zip", "engine": "tflite", "modelType": "int8"},
            headers=headers,
        )
        download.raise_for_status()
        model_bytes = _tflite_from_zip(download.content)
    digest = hashlib.sha256(model_bytes).hexdigest()
    relative = f"{row.id}.tflite"
    target = models_root() / relative
    target.write_bytes(model_bytes)
    meta = models_root() / f"{row.id}.json"
    meta.write_text(
        json.dumps(
            {"sha256": digest, "window": SQUARE, "stride": row.stride, "classes": labels, "threshold": 0.6},
            ensure_ascii=False,
        ),
        encoding="utf-8",
    )
    row.file_path = relative
    row.sha256 = digest
    row.class_labels = labels
    row.input_size = SQUARE
    row.window = SQUARE
    row.status = "ready"
    row.error = None
    row.metrics = {"tiles": len(chosen), "positives": len(positives), "squares": len(tiles) // 4}
    session.commit()


def _image_dsp_id(client: httpx.Client, headers: dict) -> int:
    response = _studio(client, "GET", "/impulse", headers)
    blocks = ((response.json().get("impulse") or {}).get("dspBlocks")) or []
    for block in blocks:
        if str(block.get("type") or "").lower() == "image":
            return int(block["id"])
    named = [block for block in blocks if "image" in str(block.get("name") or block.get("title") or "").lower()]
    if len(named) == 1:
        return int(named[0]["id"])
    if len(blocks) == 1:
        return int(blocks[0]["id"])
    raise RuntimeError("O impulso não tem um bloco Image para gerar as features")


def _studio(client: httpx.Client, method: str, path: str, headers: dict, **kwargs) -> httpx.Response:
    response = client.request(
        method,
        f"{STUDIO}/{settings.ei_project_id}{path}",
        headers={**headers, "Content-Type": "application/json"},
        **kwargs,
    )
    if response.status_code == 403:
        raise RuntimeError(
            "A chave do Edge Impulse não tem permissão para treinar. "
            "No projeto, abra Dashboard, Keys, Add new API key, escolha o papel Admin (full access) "
            "e substitua a EI_API_KEY. A chave atual envia fotos, mas não inicia o treino."
        )
    response.raise_for_status()
    return response


def _wait_job(client: httpx.Client, headers: dict, job_id) -> None:
    if job_id is None:
        raise RuntimeError("O Edge Impulse não devolveu o identificador do job")
    for _ in range(240):
        response = client.get(f"{STUDIO}/{settings.ei_project_id}/jobs/{job_id}/status", headers=headers)
        response.raise_for_status()
        body = response.json()
        job = body.get("job") or {}
        if job.get("finished"):
            if not job.get("finishedSuccessful", False):
                detail = job.get("error") or job.get("additionalInfo") or ""
                raise RuntimeError(f"O job do Edge Impulse falhou. {detail}".strip())
            return
        import time

        time.sleep(5)
    raise RuntimeError("O job do Edge Impulse excedeu o tempo de espera")


def _tflite_from_zip(content: bytes) -> bytes:
    with zipfile.ZipFile(io.BytesIO(content)) as archive:
        names = [name for name in archive.namelist() if name.endswith(".tflite")]
        if not names:
            raise RuntimeError("O pacote do Edge Impulse não trouxe um .tflite")
        return archive.read(names[0])


def _tiles(session: Session, names: dict, images_from=None, images_to=None) -> tuple[list[dict], int, int]:
    filters = [Capture.deleted_at.is_(None), Capture.width.is_not(None), Capture.height.is_not(None)]
    if images_from is not None:
        filters.append(Capture.captured_at >= images_from)
    if images_to is not None:
        filters.append(Capture.captured_at <= images_to)
    rows = session.execute(select(Capture).where(*filters)).scalars()
    tiles = []
    marked_photos = 0
    marked_with_grid = 0
    for capture in rows:
        boxes = list(
            session.scalars(
                select(CaptureAnnotation).where(
                    CaptureAnnotation.capture_id == capture.id,
                    CaptureAnnotation.source == "human",
                )
            ).all()
        )
        if capture.label == "without_pest":
            boxes = []
        if not boxes and capture.label != "without_pest":
            continue
        path = resolve_capture(capture.file_path)
        if not path.is_file():
            continue
        if boxes:
            marked_photos += 1
        image = Image.open(path).convert("RGB")
        fit = fit_grid(image)
        if not fit.found:
            continue
        if boxes:
            marked_with_grid += 1
        rgb = np.asarray(image)
        for cell in fit.cells:
            translated = []
            for box in boxes:
                clipped = project_box(box.x, box.y, box.width, box.height, cell)
                if clipped is None:
                    continue
                label = names.get(box.species_id, "")
                if not label:
                    continue
                translated.append(
                    {
                        "label": label,
                        "x": clipped[0],
                        "y": clipped[1],
                        "width": clipped[2],
                        "height": clipped[3],
                    }
                )
            for oriented, oriented_boxes in _orientations(warp_square(rgb, cell), translated):
                buffer = io.BytesIO()
                Image.fromarray(oriented).save(buffer, format="JPEG", quality=90)
                tiles.append({"jpeg": buffer.getvalue(), "boxes": oriented_boxes})
    return tiles, marked_photos, marked_with_grid


def _orientations(square: np.ndarray, boxes: list[dict]) -> list[tuple[np.ndarray, list[dict]]]:
    side = int(square.shape[0])
    image = square
    current = boxes
    copies = []
    for _turn in range(4):
        copies.append((image, current))
        image = np.ascontiguousarray(np.rot90(image, k=3))
        current = [_turn_box(box, side) for box in current]
    return copies


def _turn_box(box: dict, side: int) -> dict:
    x = int(box["x"])
    y = int(box["y"])
    width = int(box["width"])
    height = int(box["height"])
    return {
        "label": box["label"],
        "x": side - y - height,
        "y": x,
        "width": height,
        "height": width,
    }


def visible_training_count(session: Session, user: User) -> int:
    filters = [Capture.deleted_at.is_(None), CaptureAnnotation.source == "human"]
    if not is_superadmin(user):
        filters.append(Device.owner_id == user.id)
    return session.scalar(
        select(func.count()).select_from(CaptureAnnotation).join(Capture).join(Device).where(*filters)
    ) or 0
