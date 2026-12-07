"""Dónde viven las muestras/descargas de entrenamiento.

Prod: bucket GCS TRAINING_BUCKET (default timbermap-training), URLs firmadas.
Pruebas locales: si TRAINING_STORE_DIR está definido, se usa esa carpeta y la
API sirve los archivos en /annotation/_store/<ruta> (solo en ese modo)."""
from __future__ import annotations

import os
from datetime import timedelta

TRAINING_BUCKET = os.getenv("TRAINING_BUCKET", "timbermap-training")
LOCAL_DIR = os.getenv("TRAINING_STORE_DIR")          # solo pruebas locales
API_PUBLIC_URL = os.getenv("API_PUBLIC_URL", "")


def is_local() -> bool:
    return bool(LOCAL_DIR)


def signed_url(path: str, hours: int = 2, download_name: str | None = None) -> str | None:
    if is_local():
        return f"{API_PUBLIC_URL}/annotation/_store/{path}"
    try:
        from google.cloud import storage
        kw = {}
        if download_name:
            kw["response_disposition"] = f'attachment; filename="{download_name}"'
        return storage.Client().bucket(TRAINING_BUCKET).blob(path).generate_signed_url(
            version="v4", expiration=timedelta(hours=hours), method="GET", **kw)
    except Exception:
        return None


def exists(path: str) -> bool:
    if is_local():
        return os.path.exists(os.path.join(LOCAL_DIR, path))
    try:
        from google.cloud import storage
        return storage.Client().bucket(TRAINING_BUCKET).blob(path).exists()
    except Exception:
        return False
