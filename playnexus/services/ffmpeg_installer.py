"""Instalador portable bajo demanda de FFmpeg para PlayNexus.

Evita incluir el binario (~79 MiB) dentro del paquete principal.
Busca primero en tools/ffmpeg/ffmpeg.exe, luego en el PATH del sistema,
y permite descargarlo desde la release fijada en GitHub con verificación SHA-256.
"""

from __future__ import annotations

import hashlib
import os
import shutil
import sys
import threading
import urllib.request
from pathlib import Path
from typing import Callable, Optional


FFMPEG_VERSION = "6.1.1"
FFMPEG_URL = "https://github.com/eugeneware/ffmpeg-static/releases/download/b6.1.1/ffmpeg-win32-x64"
FFMPEG_SIZE_LABEL = "~79 MiB"


def _app_root() -> Path:
    if getattr(sys, "frozen", False):
        return Path(sys.executable).resolve().parent
    return Path(__file__).resolve().parents[2]


def get_local_ffmpeg_path() -> Path:
    """Ruta portable esperada dentro de PlayNexus."""
    exe_name = "ffmpeg.exe" if os.name == "nt" else "ffmpeg"
    return _app_root() / "tools" / "ffmpeg" / exe_name


def find_ffmpeg() -> Optional[Path]:
    """Devuelve la ruta a ffmpeg si está instalado localmente o en el PATH."""
    local = get_local_ffmpeg_path()
    if local.is_file() and local.stat().st_size > 0:
        return local
    which = shutil.which("ffmpeg")
    if which:
        return Path(which)
    return None


def download_ffmpeg(
    dest_path: Optional[Path] = None,
    progress_cb: Optional[Callable[[int, int], None]] = None,
    cancel_event: Optional[threading.Event] = None,
    expected_sha256: Optional[str] = None,
    url: str = FFMPEG_URL,
) -> Path:
    """Descarga FFmpeg en dest_path con soporte de progreso, cancelación y SHA-256."""
    target = Path(dest_path) if dest_path else get_local_ffmpeg_path()
    target.parent.mkdir(parents=True, exist_ok=True)
    tmp_path = target.with_suffix(target.suffix + ".tmp")

    req = urllib.request.Request(url, headers={"User-Agent": "PlayNexus-Frontend"})
    hasher = hashlib.sha256()
    downloaded = 0

    try:
        with urllib.request.urlopen(req, timeout=30) as resp:
            total = int(resp.headers.get("Content-Length") or 0)
            with open(tmp_path, "wb") as out_f:
                while True:
                    if cancel_event and cancel_event.is_set():
                        raise InterruptedError("Descarga cancelada por el usuario")
                    chunk = resp.read(65536)
                    if not chunk:
                        break
                    out_f.write(chunk)
                    hasher.update(chunk)
                    downloaded += len(chunk)
                    if progress_cb:
                        progress_cb(downloaded, total)

        if expected_sha256:
            digest = hasher.hexdigest().lower()
            if digest != expected_sha256.lower().strip():
                raise ValueError(f"SHA-256 inválido: esperado {expected_sha256}, obtenido {digest}")

        os.replace(tmp_path, target)
        if os.name != "nt":
            os.chmod(target, 0o755)
        return target
    except Exception:
        if tmp_path.exists():
            try:
                tmp_path.unlink()
            except OSError:
                pass
        raise
