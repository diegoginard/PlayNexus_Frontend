"""
Pro Toolkit para Rom Manager de PlayNexus:
  1. Detección de capacidades opcionales (Pillow, ffmpeg/ffprobe, QtPdf).
  2. Optimizador de Imágenes (conversor PNG/WebP/JPEG y normalización proporcional de resolución).
  3. Normalizador de Videos Preview a MP4 H.264/AAC ligero con ffmpeg (-movflags +faststart).
  4. Auditor 1G1R / Duplicados (agrupación por título canónico + disco + cloneof y prioridad regional).
"""
from __future__ import annotations

from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Callable
import importlib
import json
import os
import re
import shutil
import subprocess
import time

from playnexus.db import APP_DIR
from playnexus.i18n import tr
from playnexus.services.library import sync_filtered_list_games
from playnexus.services.media import VIDEO_EXTS, clear_media_cache
from playnexus.services.rom_manager import _unlink_with_retry
from playnexus.services.scraper.systems import clean_rom_search_title, normalize_match_key

FFMPEG_PATH_SETTING_KEY = "toolkit_ffmpeg_path"
DEFAULT_FFMPEG_REL_PATH = "tools/ffmpeg/ffmpeg.exe"
CHDMAN_PATH_SETTING_KEY = "toolkit_chdman_path"
DEFAULT_CHDMAN_REL_PATH = "tools/chdman/chdman.exe"
DOLPHINTOOL_PATH_SETTING_KEY = "toolkit_dolphintool_path"
DEFAULT_DOLPHINTOOL_REL_PATH = "tools/dolphin/DolphinTool.exe"

CHD_SOURCE_EXTS: tuple[str, ...] = (".cue", ".gdi", ".iso", ".toc")
RVZ_SOURCE_EXTS: tuple[str, ...] = (".iso", ".gcm", ".wbfs", ".gcz", ".ciso")

DEFAULT_1G1R_REGION_ORDER: tuple[str, ...] = (
    "USA",
    "World",
    "Europe",
    "Spain",
    "Japan",
    "Korea",
    "Asia",
    "Brazil",
    "France",
    "Germany",
    "Italy",
    "Unknown",
)

IMAGE_OPTIMIZE_EXTS: tuple[str, ...] = (".png", ".webp", ".bmp", ".tga", ".jpg", ".jpeg")
VIDEO_NORMALIZE_EXTS: tuple[str, ...] = tuple(
    dict.fromkeys(
        list(VIDEO_EXTS)
        + [".mov", ".wmv", ".flv", ".f4v", ".ts", ".vob", ".3gp", ".mpg", ".mpeg", ".m4v", ".ogv", ".ogm", ".divx", ".asf", ".rmvb"]
    )
)

_REGION_PATTERNS: tuple[tuple[str, re.Pattern[str]], ...] = (
    ("USA", re.compile(r"\b(?:USA|US|U)\b", re.IGNORECASE)),
    ("World", re.compile(r"\b(?:World|W)\b", re.IGNORECASE)),
    ("Europe", re.compile(r"\b(?:Europe|EUR|EU|PAL|E)\b", re.IGNORECASE)),
    ("Spain", re.compile(r"\b(?:Spain|ESP|ES|S)\b", re.IGNORECASE)),
    ("Japan", re.compile(r"\b(?:Japan|JPN|JP|J)\b", re.IGNORECASE)),
    ("Korea", re.compile(r"\b(?:Korea|KOR|KR|K)\b", re.IGNORECASE)),
    ("Asia", re.compile(r"\b(?:Asia|AS)\b", re.IGNORECASE)),
    ("Brazil", re.compile(r"\b(?:Brazil|BRA|BR)\b", re.IGNORECASE)),
    ("France", re.compile(r"\b(?:France|FRA|FR|F)\b", re.IGNORECASE)),
    ("Germany", re.compile(r"\b(?:Germany|GER|DE|G)\b", re.IGNORECASE)),
    ("Italy", re.compile(r"\b(?:Italy|ITA|IT|I)\b", re.IGNORECASE)),
)

_PAREN_OR_BRACKET_RE = re.compile(r"\(([^)]+)\)|\[([^\]]+)\]")
_DISC_TAG_RE = re.compile(
    r"[\(\[]\s*(?:dis[ck]|cd|gd|dvd|tape|side|part)\s*[-_#]?\s*([a-z0-9]+)\s*[\)\]]"
    r"|\b(?:dis[ck]|cd|side)\s*[-_#]?\s*([a-z0-9]+)\b",
    re.IGNORECASE,
)
_REVISION_RE = re.compile(
    r"\(\s*(?:rev|revision)\s*([0-9]+(?:\.[0-9]+)*|[a-z])\s*\)"
    r"|\(\s*v([0-9]+(?:\.[0-9]+)*)\s*\)",
    re.IGNORECASE,
)
_PRE_RELEASE_RE = re.compile(
    r"\b(?:beta|proto|prototype|demo|sample|kiosk|preview|trial|unl|unlicensed|pirate|hack|aftermarket|homebrew|promo)\b",
    re.IGNORECASE,
)
_BAD_DUMP_RE = re.compile(r"\[(b\d*|h\d*|o\d*|f\d*|p\d*|t[+-][^\]]*)\]", re.IGNORECASE)
_LANG_TAG_RE = re.compile(r"\(([^)]+)\)", re.IGNORECASE)


# ------------------------------------------------------------------
# 1. DETECCIÓN DE CAPACIDADES Y HERRAMIENTAS EXTERNAS
# ------------------------------------------------------------------
def is_pillow_available() -> bool:
    try:
        importlib.import_module("PIL.Image")
        return True
    except ImportError:
        return False


def is_qtpdf_available() -> bool:
    try:
        from PySide6.QtPdf import QPdfDocument  # noqa: F401
        return True
    except ImportError:
        return False


def _probe_sibling_ffprobe(ffmpeg_exe: str) -> str:
    if not ffmpeg_exe:
        return ""
    try:
        p = Path(ffmpeg_exe)
        ext = p.suffix
        cand = p.with_name(f"ffprobe{ext}")
        if cand.is_file():
            return str(cand)
        cand2 = p.with_name("ffprobe.exe" if os.name == "nt" else "ffprobe")
        if cand2.is_file():
            return str(cand2)
    except Exception:
        pass
    return shutil.which("ffprobe") or ""


def resolve_ffmpeg_paths(db=None) -> tuple[str, str]:
    """
    Resuelve las rutas de `ffmpeg` y `ffprobe` (setting manual -> carpetas portables -> PATH).
    Retorna `(ffmpeg_path, ffprobe_path)` o `("", "")`.
    """
    base = Path(APP_DIR)
    candidates: list[Path] = []
    if db is not None and hasattr(db, "get_setting"):
        saved = str(db.get_setting(FFMPEG_PATH_SETTING_KEY, DEFAULT_FFMPEG_REL_PATH) or "").strip()
        if saved:
            sp = Path(saved)
            sp_roots = [sp] if sp.is_absolute() else [base / sp, sp]
            for sp_cand in sp_roots:
                if sp_cand.is_dir():
                    candidates.extend([
                        sp_cand / "ffmpeg.exe",
                        sp_cand / "ffmpeg",
                        sp_cand / "bin" / "ffmpeg.exe",
                        sp_cand / "bin" / "ffmpeg",
                    ])
                else:
                    candidates.append(sp_cand)

    candidates.extend([
        base / "tools" / "ffmpeg" / "bin" / "ffmpeg.exe",
        base / "tools" / "ffmpeg" / "ffmpeg.exe",
        base / "tools" / "ffmpeg.exe",
        base / "ffmpeg" / "bin" / "ffmpeg.exe",
        base / "ffmpeg" / "ffmpeg.exe",
        base / "ffmpeg.exe",
    ])

    ffmpeg_exe = ""
    for cand in candidates:
        try:
            if cand.is_file():
                ffmpeg_exe = str(cand.resolve())
                break
        except OSError:
            continue

    if not ffmpeg_exe:
        which_ff = shutil.which("ffmpeg")
        if which_ff:
            ffmpeg_exe = str(Path(which_ff).resolve()) if Path(which_ff).exists() else which_ff

    ffprobe_exe = _probe_sibling_ffprobe(ffmpeg_exe) if ffmpeg_exe else (shutil.which("ffprobe") or "")
    return ffmpeg_exe, ffprobe_exe


def save_ffmpeg_path(db, path: str | Path) -> str:
    """Guarda en configuración la ruta portable de ffmpeg (archivo o carpeta)."""
    clean = str(path or "").strip()
    if clean:
        p = Path(clean)
        if p.is_dir():
            for sub in (p / "ffmpeg.exe", p / "bin" / "ffmpeg.exe", p / "ffmpeg", p / "bin" / "ffmpeg"):
                if sub.is_file():
                    clean = str(sub.resolve())
                    break
        elif p.is_file():
            clean = str(p.resolve())
    if db is not None and hasattr(db, "set_setting"):
        db.set_setting(FFMPEG_PATH_SETTING_KEY, clean)
    return clean


def resolve_chdman_path(db=None) -> str:
    """Resuelve la ruta de `chdman` (setting -> tools/chdman -> carpetas de emuladores MAME -> PATH)."""
    base = Path(APP_DIR)
    exe_names = ("chdman.exe", "chdman") if os.name == "nt" else ("chdman", "chdman.exe")
    candidates: list[Path] = []

    if db is not None and hasattr(db, "get_setting"):
        saved = str(db.get_setting(CHDMAN_PATH_SETTING_KEY, DEFAULT_CHDMAN_REL_PATH) or "").strip()
        if saved:
            sp = Path(saved)
            for root in ([sp] if sp.is_absolute() else [base / sp, sp]):
                if root.is_dir():
                    for en in exe_names:
                        candidates.append(root / en)
                else:
                    candidates.append(root)

    for rel in ("tools/chdman", "tools", "chdman"):
        for en in exe_names:
            candidates.append(base / rel / en)
    for en in exe_names:
        candidates.append(base / en)

    if db is not None and hasattr(db, "get_emulators"):
        try:
            for emu in db.get_emulators():
                ep = str(emu.get("executable") or "").strip()
                if ep:
                    edir = Path(ep).parent
                    if edir.is_dir():
                        for en in exe_names:
                            candidates.append(edir / en)
        except Exception:
            pass

    for cand in candidates:
        try:
            if cand.is_file():
                return str(cand.resolve())
        except OSError:
            continue

    w = shutil.which("chdman")
    return str(Path(w).resolve()) if (w and Path(w).exists()) else (w or "")


def save_chdman_path(db, path: str | Path) -> str:
    clean = str(path or "").strip()
    if clean:
        p = Path(clean)
        if p.is_dir():
            for sub in (p / "chdman.exe", p / "chdman"):
                if sub.is_file():
                    clean = str(sub.resolve())
                    break
        elif p.is_file():
            clean = str(p.resolve())
    if db is not None and hasattr(db, "set_setting"):
        db.set_setting(CHDMAN_PATH_SETTING_KEY, clean)
    return clean


def resolve_dolphintool_path(db=None) -> str:
    """Resuelve la ruta de `DolphinTool` (setting -> tools/dolphin -> emulador Dolphin -> PATH)."""
    base = Path(APP_DIR)
    exe_names = ("DolphinTool.exe", "dolphintool.exe", "dolphin-tool") if os.name == "nt" else ("dolphin-tool", "DolphinTool", "DolphinTool.exe")
    candidates: list[Path] = []

    if db is not None and hasattr(db, "get_setting"):
        saved = str(db.get_setting(DOLPHINTOOL_PATH_SETTING_KEY, DEFAULT_DOLPHINTOOL_REL_PATH) or "").strip()
        if saved:
            sp = Path(saved)
            for root in ([sp] if sp.is_absolute() else [base / sp, sp]):
                if root.is_dir():
                    for en in exe_names:
                        candidates.append(root / en)
                else:
                    candidates.append(root)

    for rel in ("tools/dolphin", "tools/dolphintool", "tools"):
        for en in exe_names:
            candidates.append(base / rel / en)

    if db is not None and hasattr(db, "get_emulators"):
        try:
            for emu in db.get_emulators():
                ep = str(emu.get("executable") or "").strip()
                if ep:
                    edir = Path(ep).parent
                    if edir.is_dir():
                        for en in exe_names:
                            candidates.append(edir / en)
        except Exception:
            pass

    for cand in candidates:
        try:
            if cand.is_file():
                return str(cand.resolve())
        except OSError:
            continue

    for wname in ("DolphinTool", "dolphin-tool"):
        w = shutil.which(wname)
        if w:
            return str(Path(w).resolve()) if Path(w).exists() else w
    return ""


def save_dolphintool_path(db, path: str | Path) -> str:
    clean = str(path or "").strip()
    if clean:
        p = Path(clean)
        if p.is_dir():
            for sub in (p / "DolphinTool.exe", p / "dolphin-tool"):
                if sub.is_file():
                    clean = str(sub.resolve())
                    break
        elif p.is_file():
            clean = str(p.resolve())
    if db is not None and hasattr(db, "set_setting"):
        db.set_setting(DOLPHINTOOL_PATH_SETTING_KEY, clean)
    return clean


def detect_toolkit_capabilities(db=None) -> dict[str, Any]:
    """Informa qué dependencias opcionales están listas y guía al usuario si falta alguna."""
    pil_ok = False
    pil_ver = ""
    try:
        pil_mod = importlib.import_module("PIL")
        importlib.import_module("PIL.Image")
        pil_ok = True
        pil_ver = str(getattr(pil_mod, "__version__", "") or "")
    except ImportError:
        pil_ok = False

    ffmpeg_path, ffprobe_path = resolve_ffmpeg_paths(db)
    chdman_path = resolve_chdman_path(db)
    dolphintool_path = resolve_dolphintool_path(db)
    qtpdf_ok = is_qtpdf_available()

    notices: list[str] = []
    if not pil_ok:
        notices.append(
            tr(
                "svc.toolkit.notice_no_pillow",
                "Pillow is not installed in this environment: Auto-Trim will run using the native Qt engine (RGBA8888), with no loss of compatibility.",
            )
        )
    if not ffmpeg_path:
        notices.append(
            tr(
                "svc.toolkit.notice_no_ffmpeg",
                "ffmpeg was not found on the system or in PlayNexus/tools/ffmpeg: the video normalization tab will remain informational until you locate ffmpeg.exe or add it to PATH.",
            )
        )
    if not qtpdf_ok:
        notices.append(
            tr(
                "svc.toolkit.notice_no_qtpdf",
                "PySide6.QtPdf is not available: the built-in viewer will fall back to opening files with the OS default PDF reader.",
            )
        )

    return {
        "pillow_available": pil_ok,
        "pillow_version": pil_ver,
        "ffmpeg_available": bool(ffmpeg_path),
        "ffmpeg_path": ffmpeg_path,
        "ffprobe_available": bool(ffprobe_path),
        "ffprobe_path": ffprobe_path,
        "chdman_available": bool(chdman_path),
        "chdman_path": chdman_path,
        "dolphintool_available": bool(dolphintool_path),
        "dolphintool_path": dolphintool_path,
        "qtpdf_available": qtpdf_ok,
        "notices": notices,
    }


def _subprocess_creation_flags() -> int:
    if os.name == "nt":
        return getattr(subprocess, "CREATE_NO_WINDOW", 0x08000000)
    return 0


# ------------------------------------------------------------------
# 2. OPTIMIZADOR Y CONVERSOR DE IMÁGENES (Pillow / Qt nativo)
# ------------------------------------------------------------------
@dataclass
class OptimizeImageResult:
    file_path: str
    status: str  # "optimized", "skipped_unchanged", "skipped_filter", "skipped_format", "error"
    output_path: str = ""
    orig_size: tuple[int, int] = (0, 0)
    new_size: tuple[int, int] = (0, 0)
    orig_ext: str = ""
    new_ext: str = ""
    bytes_before: int = 0
    bytes_after: int = 0
    backup_path: str = ""
    message: str = ""


def _ensure_backup_file(src: Path) -> str:
    bak = Path(f"{src}.bak")
    if not bak.exists():
        shutil.copy2(src, bak)
    return str(bak)


def _compute_proportional_size(w: int, h: int, max_width: int, max_height: int) -> tuple[int, int]:
    """Calcula las nuevas dimensiones sin superar max_width/max_height y manteniendo relación de aspecto."""
    if w <= 0 or h <= 0:
        return (w, h)
    scale_w = (max_width / w) if (max_width > 0 and w > max_width) else 1.0
    scale_h = (max_height / h) if (max_height > 0 and h > max_height) else 1.0
    scale = min(scale_w, scale_h)
    if scale >= 1.0:
        return (w, h)
    return (max(1, int(round(w * scale))), max(1, int(round(h * scale))))


def _resolve_target_ext_and_fmt(src_ext: str, target_format: str) -> tuple[str, str]:
    """Resuelve la extensión destino y el nombre de formato para Pillow/Qt."""
    if target_format in ("webp_lossless", "webp_lossy"):
        return ".webp", "WEBP"
    if target_format == "jpeg":
        return ".jpg", "JPEG"
    fmt_map = {
        ".png": "PNG",
        ".webp": "WEBP",
        ".jpg": "JPEG",
        ".jpeg": "JPEG",
        ".bmp": "BMP",
        ".tga": "PNG",
    }
    if src_ext == ".tga" and not is_pillow_available():
        return ".png", "PNG"
    return src_ext, fmt_map.get(src_ext, "PNG")


def _probe_image_dimensions(path: Path) -> tuple[int, int]:
    """Obtiene (width, height) rápidamente leyendo la cabecera de la imagen."""
    if is_pillow_available():
        Image = importlib.import_module("PIL.Image")
        with Image.open(path) as im:
            return int(im.size[0]), int(im.size[1])
    from PySide6.QtGui import QImage, QImageReader

    reader = QImageReader(str(path))
    sz = reader.size()
    if sz.isValid() and sz.width() > 0 and sz.height() > 0:
        return int(sz.width()), int(sz.height())
    qimg = QImage(str(path))
    if qimg.isNull():
        raise ValueError(tr("svc.toolkit.err_read_image", "Could not read image: {path}", path=path))
    return int(qimg.width()), int(qimg.height())


def _is_already_target_format(src_ext: str, target_ext: str) -> bool:
    if src_ext == target_ext:
        return True
    return {src_ext, target_ext} == {".jpg", ".jpeg"}


def optimize_image_file(
    image_path: str | Path,
    target_format: str = "keep",  # "keep" | "webp_lossless" | "webp_lossy" | "jpeg"
    quality: int = 90,
    source_filter: str = "all",   # "all" | "png_only" | "diff_format" | "oversized_only"
    enable_resize: bool = False,
    max_width: int = 600,
    max_height: int = 300,
    delete_original: bool = True,
    create_backup: bool = True,
    dry_run: bool = False,
) -> OptimizeImageResult:
    """
    Convierte el formato (PNG/WebP/JPEG) y/o normaliza la resolución máxima de una imagen
    manteniendo su relación de aspecto.
    """
    p = Path(image_path)
    ext = p.suffix.lower()
    if ext not in IMAGE_OPTIMIZE_EXTS:
        return OptimizeImageResult(
            str(p),
            "skipped_format",
            orig_ext=ext,
            message=tr("svc.toolkit.opt_unsupported_fmt", "Unsupported format ({ext})", ext=ext),
        )
    if not p.is_file():
        return OptimizeImageResult(
            str(p),
            "error",
            orig_ext=ext,
            message=tr("svc.toolkit.opt_missing_file", "File does not exist"),
        )

    bytes_before = int(p.stat().st_size)
    if source_filter == "png_only" and ext != ".png":
        return OptimizeImageResult(
            str(p),
            "skipped_filter",
            orig_ext=ext,
            bytes_before=bytes_before,
            message=tr("svc.toolkit.opt_skipped_filter", "Skipped by filter (only PNG)"),
        )

    try:
        w, h = _probe_image_dimensions(p)
    except Exception as exc:
        return OptimizeImageResult(
            str(p),
            "error",
            orig_ext=ext,
            bytes_before=bytes_before,
            message=str(exc),
        )

    new_w, new_h = _compute_proportional_size(w, h, int(max_width), int(max_height)) if enable_resize else (w, h)
    needs_resize = (new_w, new_h) != (w, h)

    target_ext, target_fmt = _resolve_target_ext_and_fmt(ext, target_format)
    same_format = _is_already_target_format(ext, target_ext)
    needs_convert = (target_format != "keep") and (not same_format)

    if source_filter == "oversized_only" and not needs_resize:
        return OptimizeImageResult(
            str(p),
            "skipped_filter",
            orig_size=(w, h),
            new_size=(w, h),
            orig_ext=ext,
            new_ext=ext,
            bytes_before=bytes_before,
            bytes_after=bytes_before,
            message=tr("svc.toolkit.opt_skipped_within_size", "Within max size limit (skipped by filter)"),
        )

    if source_filter == "diff_format" and target_format != "keep" and same_format and not needs_resize:
        return OptimizeImageResult(
            str(p),
            "skipped_filter",
            orig_size=(w, h),
            new_size=(w, h),
            orig_ext=ext,
            new_ext=ext,
            bytes_before=bytes_before,
            bytes_after=bytes_before,
            message=tr("svc.toolkit.opt_skipped_same_fmt", "Already in target format (skipped by filter)"),
        )

    if not needs_resize and not needs_convert:
        return OptimizeImageResult(
            str(p),
            "skipped_unchanged",
            output_path=str(p),
            orig_size=(w, h),
            new_size=(w, h),
            orig_ext=ext,
            new_ext=ext,
            bytes_before=bytes_before,
            bytes_after=bytes_before,
            message=tr("svc.toolkit.opt_unchanged", "Already meets target size and format"),
        )

    action_parts: list[str] = []
    if needs_resize:
        action_parts.append(f"{w}x{h} -> {new_w}x{new_h}")
    if needs_convert:
        action_parts.append(f"{ext.lstrip('.').upper()} -> {target_ext.lstrip('.').upper()}")
    detail_tag = " · ".join(action_parts)

    dest_path = p.with_suffix(target_ext) if target_ext != ext else p
    if dry_run:
        return OptimizeImageResult(
            str(p),
            "optimized",
            output_path=str(dest_path),
            orig_size=(w, h),
            new_size=(new_w, new_h),
            orig_ext=ext,
            new_ext=target_ext,
            bytes_before=bytes_before,
            bytes_after=bytes_before,
            message=tr("svc.toolkit.opt_dry_run", "Preview: {detail}", detail=detail_tag),
        )

    bak_path = ""
    if create_backup:
        bak_path = _ensure_backup_file(p)
        if dest_path != p and dest_path.exists():
            _ensure_backup_file(dest_path)

    q_val = max(1, min(100, int(quality)))
    tmp_path = dest_path.with_name(f"{dest_path.stem}.__opt_tmp__{target_ext}")
    try:
        if is_pillow_available():
            Image = importlib.import_module("PIL.Image")
            with Image.open(p) as im:
                im.load()
                out_im = im
                if needs_resize:
                    resampling = getattr(Image, "Resampling", Image).LANCZOS
                    out_im = out_im.resize((new_w, new_h), resampling)
                save_kwargs: dict[str, Any] = {}
                if target_fmt == "WEBP":
                    if target_format == "webp_lossless":
                        save_kwargs = {"lossless": True, "quality": 100}
                    else:
                        save_kwargs = {"lossless": False, "quality": q_val}
                elif target_fmt == "JPEG":
                    if out_im.mode in ("RGBA", "LA") or (out_im.mode == "P" and "transparency" in out_im.info):
                        rgba = out_im.convert("RGBA")
                        bg = Image.new("RGB", rgba.size, (0, 0, 0))
                        bg.paste(rgba, mask=rgba.getchannel("A"))
                        out_im = bg
                    elif out_im.mode != "RGB":
                        out_im = out_im.convert("RGB")
                    save_kwargs = {"quality": q_val, "optimize": True}
                elif target_fmt == "PNG":
                    save_kwargs = {"optimize": True}
                out_im.save(tmp_path, format=target_fmt, **save_kwargs)
        else:
            from PySide6.QtCore import Qt
            from PySide6.QtGui import QColor, QImage, QPainter

            qimg = QImage(str(p))
            if qimg.isNull():
                raise ValueError(tr("svc.toolkit.opt_qimage_reload_err", "QImage could not reload the file"))
            if needs_resize:
                qimg = qimg.scaled(new_w, new_h, Qt.AspectRatioMode.IgnoreAspectRatio, Qt.TransformationMode.SmoothTransformation)
            if target_fmt == "JPEG":
                if qimg.hasAlphaChannel():
                    flat = QImage(qimg.size(), QImage.Format.Format_RGB888)
                    flat.fill(QColor(0, 0, 0))
                    painter = QPainter(flat)
                    painter.drawImage(0, 0, qimg)
                    painter.end()
                    qimg = flat
                elif qimg.format() != QImage.Format.Format_RGB888:
                    qimg = qimg.convertToFormat(QImage.Format.Format_RGB888)
            if target_fmt == "WEBP":
                qt_quality = 100 if target_format == "webp_lossless" else min(99, q_val)
            elif target_fmt == "JPEG":
                qt_quality = q_val
            else:
                qt_quality = -1
            if not qimg.save(str(tmp_path), target_fmt, qt_quality):
                raise IOError(tr("svc.toolkit.opt_save_err", "Error saving optimized image ({fmt})", fmt=target_fmt))

        os.replace(tmp_path, dest_path)
        if dest_path != p and delete_original:
            try:
                _unlink_with_retry(p)
            except OSError:
                pass
        bytes_after = int(dest_path.stat().st_size)
        return OptimizeImageResult(
            str(p),
            "optimized",
            output_path=str(dest_path),
            orig_size=(w, h),
            new_size=(new_w, new_h),
            orig_ext=ext,
            new_ext=target_ext,
            bytes_before=bytes_before,
            bytes_after=bytes_after,
            backup_path=bak_path,
            message=tr("svc.toolkit.opt_done", "Optimized: {detail}", detail=detail_tag),
        )
    except Exception as exc:
        if tmp_path.exists():
            _unlink_with_retry(tmp_path)
        return OptimizeImageResult(
            str(p),
            "error",
            orig_size=(w, h),
            orig_ext=ext,
            bytes_before=bytes_before,
            backup_path=bak_path,
            message=str(exc),
        )


def optimize_images_folder(
    folder: str | Path,
    target_format: str = "keep",
    quality: int = 90,
    source_filter: str = "all",
    enable_resize: bool = False,
    max_width: int = 600,
    max_height: int = 300,
    delete_original: bool = True,
    create_backup: bool = True,
    recursive: bool = False,
    dry_run: bool = False,
    progress_callback: Callable[[int, int, str, OptimizeImageResult], None] | None = None,
    cancel_check: Callable[[], bool] | None = None,
) -> dict[str, Any]:
    """Convierte formato y/o normaliza resolución de todas las imágenes válidas de una carpeta."""
    root = Path(folder)
    if not root.is_dir():
        return {"total": 0, "processed": 0, "optimized": 0, "skipped": 0, "errors": 1, "saved_bytes": 0, "results": [], "cancelled": False}

    files: list[Path] = []
    if recursive:
        for dp, _, fns in os.walk(root):
            for fn in fns:
                p = Path(dp) / fn
                if p.suffix.lower() in IMAGE_OPTIMIZE_EXTS and not p.name.endswith(".bak") and ".__opt_tmp__" not in p.name:
                    files.append(p)
    else:
        for p in sorted(root.iterdir(), key=lambda x: x.name.lower()):
            if p.is_file() and p.suffix.lower() in IMAGE_OPTIMIZE_EXTS and ".__opt_tmp__" not in p.name:
                files.append(p)

    results: list[OptimizeImageResult] = []
    optimized = 0
    skipped = 0
    errors = 0
    saved_bytes = 0
    cancelled = False
    total = len(files)

    for idx, fpath in enumerate(files, start=1):
        if cancel_check and cancel_check():
            cancelled = True
            break
        res = optimize_image_file(
            fpath,
            target_format=target_format,
            quality=quality,
            source_filter=source_filter,
            enable_resize=enable_resize,
            max_width=max_width,
            max_height=max_height,
            delete_original=delete_original,
            create_backup=create_backup,
            dry_run=dry_run,
        )
        results.append(res)
        if res.status == "optimized":
            optimized += 1
            if not dry_run:
                saved_bytes += res.bytes_before - res.bytes_after
        elif res.status == "error":
            errors += 1
        else:
            skipped += 1
        if progress_callback:
            progress_callback(idx, total, fpath.name, res)

    if optimized > 0 and not dry_run:
        clear_media_cache()

    return {
        "total": total,
        "processed": len(results),
        "optimized": optimized,
        "skipped": skipped,
        "errors": errors,
        "saved_bytes": saved_bytes,
        "results": results,
        "cancelled": cancelled,
    }


# ------------------------------------------------------------------
# 3. NORMALIZADOR DE VIDEOS PREVIEW (ffmpeg)
# ------------------------------------------------------------------
@dataclass
class VideoCandidate:
    file_path: str
    filename: str
    ext: str
    size_bytes: int
    reasons: list[str] = field(default_factory=list)
    width: int = 0
    height: int = 0
    vcodec: str = ""
    pix_fmt: str = ""


def probe_video_info(video_path: str | Path, ffprobe_path: str = "") -> dict[str, Any]:
    """Obtiene resolución, códec y tamaño usando ffprobe (si está disponible)."""
    p = Path(video_path)
    info: dict[str, Any] = {
        "size_bytes": int(p.stat().st_size) if p.is_file() else 0,
        "ext": p.suffix.lower(),
        "width": 0,
        "height": 0,
        "vcodec": "",
        "acodec": "",
        "pix_fmt": "",
        "duration": 0.0,
    }
    if not ffprobe_path or not p.is_file():
        return info
    try:
        proc = subprocess.run(
            [
                ffprobe_path,
                "-v",
                "error",
                "-print_format",
                "json",
                "-show_format",
                "-show_streams",
                str(p),
            ],
            capture_output=True,
            text=True,
            timeout=10,
            creationflags=_subprocess_creation_flags(),
        )
        if proc.returncode != 0 or not proc.stdout:
            return info
        data = json.loads(proc.stdout)
        fmt = data.get("format") or {}
        try:
            info["duration"] = float(fmt.get("duration") or 0.0)
        except (TypeError, ValueError):
            pass
        for st in data.get("streams") or []:
            ctype = st.get("codec_type")
            if ctype == "video" and not info["vcodec"]:
                info["vcodec"] = str(st.get("codec_name") or "").lower()
                info["pix_fmt"] = str(st.get("pix_fmt") or "").lower()
                info["width"] = int(st.get("width") or 0)
                info["height"] = int(st.get("height") or 0)
            elif ctype == "audio" and not info["acodec"]:
                info["acodec"] = str(st.get("codec_name") or "").lower()
    except Exception:
        pass
    return info


def scan_video_candidates(
    folder: str | Path,
    max_size_mb: float = 15.0,
    max_height: int = 720,
    ffprobe_path: str = "",
    deep_probe_mp4: bool = False,
    recursive: bool = False,
    progress_callback: Callable[[int, int, str], None] | None = None,
    cancel_check: Callable[[], bool] | None = None,
    stats_out: dict[str, Any] | None = None,
) -> list[VideoCandidate]:
    """Detecta videos fuera de estándar (no .mp4, > max_size_mb, o códec/resolución excesiva)."""
    root = Path(folder)
    if not root.is_dir():
        if stats_out is not None:
            stats_out.update({"scanned_files": 0, "probed_files": 0, "skipped_non_video": 0, "cancelled": False})
        return []

    threshold_mb = max(0.5, float(max_size_mb))
    threshold_bytes = int(threshold_mb * 1024 * 1024)
    limit_lbl = f"{threshold_mb:g}"

    video_files: list[Path] = []
    skipped_non_video = 0
    if recursive:
        for dp, _dirnames, fns in os.walk(root):
            for fn in fns:
                p = Path(dp) / fn
                name_l = p.name.lower()
                if name_l.endswith(".bak") or ".__ff_tmp__" in name_l:
                    continue
                if p.suffix.lower() in VIDEO_NORMALIZE_EXTS:
                    video_files.append(p)
                else:
                    skipped_non_video += 1
        video_files.sort(key=lambda x: str(x.relative_to(root)).lower())
    else:
        for p in sorted(root.iterdir(), key=lambda x: x.name.lower()):
            if not p.is_file():
                continue
            name_l = p.name.lower()
            if name_l.endswith(".bak") or ".__ff_tmp__" in name_l:
                continue
            if p.suffix.lower() in VIDEO_NORMALIZE_EXTS:
                video_files.append(p)
            else:
                skipped_non_video += 1

    candidates: list[VideoCandidate] = []
    total = len(video_files)
    probed_files = 0
    cancelled = False

    for idx, p in enumerate(video_files, start=1):
        if cancel_check and cancel_check():
            cancelled = True
            break

        try:
            rel_name = str(p.relative_to(root)).replace("\\", "/") if recursive else p.name
        except ValueError:
            rel_name = p.name

        if progress_callback:
            progress_callback(idx, total, rel_name)

        ext = p.suffix.lower()
        size_b = int(p.stat().st_size)
        reasons: list[str] = []
        if ext != ".mp4":
            reasons.append(tr("svc.toolkit.vid_reason_format", "Format {ext} (target .mp4)", ext=ext))
        if size_b > threshold_bytes:
            mb = size_b / (1024.0 * 1024.0)
            reasons.append(tr("svc.toolkit.vid_reason_size", "Size {mb} MB > {limit} MB", mb=f"{mb:.1f}", limit=limit_lbl))

        w = h = 0
        vcodec = pix_fmt = ""
        if ffprobe_path and (reasons or deep_probe_mp4):
            probed_files += 1
            vinfo = probe_video_info(p, ffprobe_path=ffprobe_path)
            w = vinfo["width"]
            h = vinfo["height"]
            vcodec = vinfo["vcodec"]
            pix_fmt = vinfo["pix_fmt"]
            if h > max_height:
                reasons.append(tr("svc.toolkit.vid_reason_height", "Height {h}p > {max_h}p", h=h, max_h=max_height))
            if vcodec and vcodec != "h264":
                reasons.append(tr("svc.toolkit.vid_reason_codec", "Codec {codec} != h264", codec=vcodec))
            if pix_fmt and pix_fmt not in ("yuv420p", "yuvj420p"):
                reasons.append(tr("svc.toolkit.vid_reason_pixfmt", "Pixel format {pix_fmt} != yuv420p", pix_fmt=pix_fmt))

        if reasons:
            candidates.append(
                VideoCandidate(
                    file_path=str(p),
                    filename=rel_name,
                    ext=ext,
                    size_bytes=size_b,
                    reasons=reasons,
                    width=w,
                    height=h,
                    vcodec=vcodec,
                    pix_fmt=pix_fmt,
                )
            )

    if stats_out is not None:
        stats_out.update(
            {
                "scanned_files": total if not cancelled else idx - 1,
                "total_candidates": len(candidates),
                "probed_files": probed_files,
                "skipped_non_video": skipped_non_video,
                "cancelled": cancelled,
            }
        )
    return candidates


def build_ffmpeg_normalize_command(
    ffmpeg_path: str,
    src_path: str | Path,
    dst_path: str | Path,
    target_height: int = 480,
    crf: int = 24,
    preset: str = "veryfast",
    audio_bitrate: str = "96k",
    strip_audio: bool = False,
) -> list[str]:
    """Construye argumentos seguros para normalizar a MP4 H.264/yuv420p + AAC + faststart."""
    th = max(240, min(1080, int(target_height)))
    # Mantiene aspecto y dimensiones pares sin reescalar hacia arriba videos más chicos
    vf = f"scale=-2:'min({th},trunc(ih/2)*2)':flags=lanczos"
    cmd = [
        str(ffmpeg_path),
        "-y",
        "-hide_banner",
        "-loglevel",
        "error",
        "-i",
        str(src_path),
        "-vf",
        vf,
        "-c:v",
        "libx264",
        "-pix_fmt",
        "yuv420p",
        "-preset",
        str(preset or "veryfast"),
        "-crf",
        str(max(16, min(32, int(crf)))),
        "-movflags",
        "+faststart",
    ]
    if strip_audio:
        cmd.append("-an")
    else:
        cmd.extend(["-c:a", "aac", "-b:a", str(audio_bitrate or "96k"), "-ac", "2"])
    cmd.extend(["-f", "mp4", str(dst_path)])
    return cmd


def normalize_video_file(
    src_path: str | Path,
    ffmpeg_path: str,
    target_height: int = 480,
    crf: int = 24,
    preset: str = "veryfast",
    audio_bitrate: str = "96k",
    strip_audio: bool = False,
    create_backup: bool = True,
    cancel_check: Callable[[], bool] | None = None,
) -> dict[str, Any]:
    """Transcodifica un video de forma cancelable y reemplaza atómicamente con respaldo `.bak` opcional."""
    src = Path(src_path)
    if not ffmpeg_path or not Path(ffmpeg_path).is_file():
        return {"status": "error", "src": str(src), "message": tr("svc.toolkit.vid_no_ffmpeg", "ffmpeg is not available.")}
    if not src.is_file():
        return {"status": "error", "src": str(src), "message": tr("svc.toolkit.vid_missing_file", "Video file does not exist.")}

    bytes_before = int(src.stat().st_size)
    final_mp4 = src.with_suffix(".mp4")
    tmp_mp4 = final_mp4.with_name(f"{final_mp4.stem}.__ff_tmp__.mp4")
    if tmp_mp4.exists():
        _unlink_with_retry(tmp_mp4)

    cmd = build_ffmpeg_normalize_command(
        ffmpeg_path=ffmpeg_path,
        src_path=src,
        dst_path=tmp_mp4,
        target_height=target_height,
        crf=crf,
        preset=preset,
        audio_bitrate=audio_bitrate,
        strip_audio=strip_audio,
    )

    try:
        proc = subprocess.Popen(
            cmd,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            creationflags=_subprocess_creation_flags(),
        )
        while proc.poll() is None:
            if cancel_check and cancel_check():
                try:
                    proc.terminate()
                    proc.wait(timeout=3)
                except Exception:
                    proc.kill()
                if tmp_mp4.exists():
                    _unlink_with_retry(tmp_mp4)
                return {"status": "cancelled", "src": str(src), "message": tr("svc.toolkit.vid_cancelled", "Cancelled by user.")}
            time.sleep(0.15)

        stderr_bytes = proc.stderr.read() if proc.stderr else b""
        if proc.returncode != 0 or not tmp_mp4.is_file() or tmp_mp4.stat().st_size == 0:
            err_msg = stderr_bytes.decode("utf-8", errors="replace").strip() or tr(
                "svc.toolkit.vid_ffmpeg_exit_code",
                "ffmpeg exited with code {code}",
                code=proc.returncode,
            )
            if tmp_mp4.exists():
                _unlink_with_retry(tmp_mp4)
            return {"status": "error", "src": str(src), "message": err_msg}

        backup_path = ""
        if create_backup:
            backup_path = _ensure_backup_file(src)
            if final_mp4 != src and final_mp4.exists():
                _ensure_backup_file(final_mp4)

        os.replace(tmp_mp4, final_mp4)
        # Si la extensión cambió (.avi -> .mp4), quitar el original solo tras haber garantizado el .bak si se pidió
        if final_mp4 != src and src.exists():
            _unlink_with_retry(src)

        clear_media_cache()
        bytes_after = int(final_mp4.stat().st_size)
        return {
            "status": "normalized",
            "src": str(src),
            "dst": str(final_mp4),
            "backup_path": backup_path,
            "bytes_before": bytes_before,
            "bytes_after": bytes_after,
            "message": tr(
                "svc.toolkit.vid_converted",
                "Converted to {name} ({mb} MB)",
                name=final_mp4.name,
                mb=f"{bytes_after / (1024 * 1024):.1f}",
            ),
        }
    except Exception as exc:
        if tmp_mp4.exists():
            _unlink_with_retry(tmp_mp4)
        return {"status": "error", "src": str(src), "message": str(exc)}


# ------------------------------------------------------------------
# 4. AUDITOR 1G1R / DUPLICADOS
# ------------------------------------------------------------------
def extract_disc_tag(text: str) -> str:
    """Extrae identificador normalizado de disco/cara para no mezclar Disc 1 y Disc 2 en 1G1R."""
    m = _DISC_TAG_RE.search(text or "")
    if not m:
        return ""
    token = (m.group(1) or m.group(2) or "").strip().lower()
    return f"disc:{token}" if token else ""


def extract_game_region(game: dict[str, Any]) -> str:
    """Detecta la región principal desde el nombre de archivo o título del juego."""
    rom_name = Path(str(game.get("rom_path") or "")).stem or str(game.get("rom_name") or "")
    title = str(game.get("title") or "")
    for source in (rom_name, title):
        if not source:
            continue
        tags = [g1 or g2 for g1, g2 in _PAREN_OR_BRACKET_RE.findall(source)]
        combined = " ".join(tags) if tags else source
        for reg_name, pat in _REGION_PATTERNS:
            if pat.search(combined):
                return reg_name
    return "Unknown"


def _extract_revision_score(text: str) -> tuple[int, int, int]:
    """Devuelve tupla comparable para elegir la revisión más reciente (Rev B > Rev A > base)."""
    best = (0, 0, 0)
    for m in _REVISION_RE.finditer(text or ""):
        rev_raw = m.group(1) or ""
        ver_raw = m.group(2) or ""
        if rev_raw:
            if rev_raw.isalpha():
                cand = (1, ord(rev_raw.upper()) - ord("A") + 1, 0)
            else:
                parts = [int(x) for x in rev_raw.split(".") if x.isdigit()]
                cand = (parts[0] if parts else 0, parts[1] if len(parts) > 1 else 0, parts[2] if len(parts) > 2 else 0)
            if cand > best:
                best = cand
        elif ver_raw:
            parts = [int(x) for x in ver_raw.split(".") if x.isdigit()]
            cand = (parts[0] if parts else 0, parts[1] if len(parts) > 1 else 0, parts[2] if len(parts) > 2 else 0)
            if cand > best:
                best = cand
    return best


def build_1g1r_canonical_key(game: dict[str, Any], group_by_cloneof: bool = True) -> str:
    """
    Construye una clave canónica para agrupar duplicados regionales/clones sin mezclar multidisco.
    """
    raw_stem = Path(str(game.get("rom_path") or "")).stem or str(game.get("rom_name") or "")
    raw_title = str(game.get("title") or "")
    disc_tag = extract_disc_tag(raw_stem) or extract_disc_tag(raw_title)

    cloneof = str(game.get("cloneof") or "").strip().lower()
    if group_by_cloneof and cloneof:
        return f"mame_family:{cloneof}|{disc_tag}"

    base_text = clean_rom_search_title(raw_title or raw_stem)
    norm_title = normalize_match_key(base_text)
    if not norm_title and raw_stem:
        norm_title = normalize_match_key(clean_rom_search_title(raw_stem))
    return f"title:{norm_title or raw_stem.lower()}|{disc_tag}"


def score_game_for_1g1r(
    game: dict[str, Any],
    region_order: list[str] | tuple[str, ...] = DEFAULT_1G1R_REGION_ORDER,
) -> tuple:
    """Calcula puntuación determinista para elegir el mejor ganador de cada grupo 1G1R."""
    raw_stem = Path(str(game.get("rom_path") or "")).stem or str(game.get("rom_name") or "")
    raw_title = str(game.get("title") or "")
    combined = f"{raw_stem} {raw_title}"

    is_parent = 0 if str(game.get("cloneof") or "").strip() else 1
    is_final_release = 0 if _PRE_RELEASE_RE.search(combined) else 1
    is_verified_good = 1 if "[!]" in combined else 0
    is_clean_dump = 0 if _BAD_DUMP_RE.search(combined) else 1

    region = extract_game_region(game)
    order_norm = [r.lower() for r in region_order]
    try:
        reg_idx = order_norm.index(region.lower())
        region_score = len(order_norm) - reg_idx
    except ValueError:
        region_score = 0

    lang_bonus = 0
    for lm in _LANG_TAG_RE.findall(combined):
        toks = {t.strip().lower() for t in lm.split(",")}
        if "es" in toks or "spa" in toks:
            lang_bonus = max(lang_bonus, 2)
        elif "en" in toks or "eng" in toks:
            lang_bonus = max(lang_bonus, 1)

    rev_score = _extract_revision_score(combined)
    fav = 1 if int(game.get("is_favorite") or 0) else 0
    plays = int(game.get("play_count") or 0)
    rom_path = str(game.get("rom_path") or "")
    exists_on_disk = 1 if (rom_path and Path(rom_path).exists()) else 0
    shorter_name = -len(raw_stem)
    neg_id = -int(game.get("id") or 0)

    return (
        is_parent,
        is_final_release,
        is_verified_good,
        is_clean_dump,
        region_score,
        lang_bonus,
        rev_score,
        fav,
        plays,
        exists_on_disk,
        shorter_name,
        neg_id,
    )


@dataclass
class DuplicateGroup:
    canonical_key: str
    group_label: str
    winner: dict[str, Any]
    duplicates: list[dict[str, Any]] = field(default_factory=list)
    winner_region: str = "Unknown"


def analyze_1g1r_duplicates(
    games: list[dict[str, Any]],
    region_order: list[str] | tuple[str, ...] = DEFAULT_1G1R_REGION_ORDER,
    group_by_cloneof: bool = True,
) -> dict[str, Any]:
    """
    Analiza los juegos de una lista y agrupa clones/duplicados multi-región manteniendo
    intactos los discos separados (`Disc 1`, `Disc 2`) y eligiendo el ganador óptimo.
    """
    clean_games = [dict(g) for g in games]

    # Si group_by_cloneof=True, mapear también las entradas padre cuya rom_name/stem coincide con cloneof
    parent_keys: set[str] = set()
    if group_by_cloneof:
        for g in clean_games:
            cf = str(g.get("cloneof") or "").strip().lower()
            if cf:
                parent_keys.add(cf)

    buckets: dict[str, list[dict[str, Any]]] = {}
    for g in clean_games:
        stem = (Path(str(g.get("rom_path") or "")).stem or str(g.get("rom_name") or "")).strip().lower()
        rom_name = str(g.get("rom_name") or "").strip().lower()
        disc_tag = extract_disc_tag(stem) or extract_disc_tag(str(g.get("title") or ""))

        if group_by_cloneof and not g.get("cloneof") and (stem in parent_keys or rom_name in parent_keys):
            fam = stem if stem in parent_keys else rom_name
            key = f"mame_family:{fam}|{disc_tag}"
        else:
            key = build_1g1r_canonical_key(g, group_by_cloneof=group_by_cloneof)

        buckets.setdefault(key, []).append(g)

    groups: list[DuplicateGroup] = []
    for key, members in buckets.items():
        if len(members) < 2:
            continue
        ranked = sorted(members, key=lambda item: score_game_for_1g1r(item, region_order=region_order), reverse=True)
        winner = ranked[0]
        dups = ranked[1:]
        label = clean_rom_search_title(str(winner.get("title") or Path(str(winner.get("rom_path") or "")).stem)) or key
        groups.append(
            DuplicateGroup(
                canonical_key=key,
                group_label=label,
                winner=winner,
                duplicates=dups,
                winner_region=extract_game_region(winner),
            )
        )

    groups.sort(key=lambda gr: gr.group_label.lower())
    total_duplicates = sum(len(gr.duplicates) for gr in groups)
    return {
        "total_games": len(clean_games),
        "duplicate_groups": groups,
        "total_groups": len(groups),
        "total_duplicates": total_duplicates,
        "unique_1g1r_count": len(clean_games) - total_duplicates,
    }


def _merge_csv_tag(raw_tags: str, tag_name: str, add: bool) -> str:
    tokens = [t.strip() for t in str(raw_tags or "").split(",") if t.strip()]
    lower_target = tag_name.strip().lower()
    filtered = [t for t in tokens if t.lower() != lower_target]
    if add:
        filtered.append(tag_name.strip())
    return ", ".join(filtered)


def tag_1g1r_duplicates(
    db,
    groups: list[DuplicateGroup],
    tag_name: str = "duplicate",
) -> dict[str, int]:
    """
    Etiqueta de forma no destructiva los juegos duplicados con `tag_name` (`duplicate`) y limpia
    dicha etiqueta de los ganadores de cada grupo.
    """
    tagged = 0
    untagged_winners = 0
    batch_ctx = db.batch() if hasattr(db, "batch") else None

    def _apply():
        nonlocal tagged, untagged_winners
        for gr in groups:
            w = gr.winner
            w_old = str(w.get("tags") or "")
            w_new = _merge_csv_tag(w_old, tag_name, add=False)
            if w_new != w_old:
                db.update_game(w["id"], tags=w_new)
                w["tags"] = w_new
                untagged_winners += 1
            for dup in gr.duplicates:
                d_old = str(dup.get("tags") or "")
                d_new = _merge_csv_tag(d_old, tag_name, add=True)
                if d_new != d_old:
                    db.update_game(dup["id"], tags=d_new)
                    dup["tags"] = d_new
                    tagged += 1

    if batch_ctx is not None:
        with batch_ctx:
            _apply()
    else:
        _apply()

    return {"tagged": tagged, "untagged_winners": untagged_winners}


def create_filtered_1g1r_list(
    db,
    source_list_id: int,
    new_list_name: str = "",
    tag_name: str = "duplicate",
) -> int:
    """
    Crea una lista filtrada 1G1R vinculada a `source_list_id` excluyendo juegos con etiqueta `duplicate`.
    """
    src = db.get_list(int(source_list_id))
    if not src:
        raise ValueError(tr("svc.toolkit.err_source_list_not_found", "Source list not found."))

    base_name = (new_list_name or f"{src['name']} (1G1R)").strip()
    existing_names = {str(l.get("name") or "").strip().lower() for l in db.get_lists(with_counts=False)}
    candidate_name = base_name
    counter = 2
    while candidate_name.lower() in existing_names:
        candidate_name = f"{base_name} #{counter}"
        counter += 1

    rules = [{"field": "tags", "operator": "not_contains", "value": tag_name}]
    new_lid = db.add_list(
        name=candidate_name,
        platform=src.get("platform", ""),
        allowed_extensions=src.get("allowed_extensions", ""),
        default_emulator_id=src.get("default_emulator_id"),
        layout=src.get("layout", "Arcade"),
        list_type="filtered",
        roms_path="",
        xml_path="",
        boxart_path=src.get("boxart_path", ""),
        wheel_path=src.get("wheel_path", ""),
        video_path=src.get("video_path", ""),
        cartart_path=src.get("cartart_path", ""),
        flyer_path=src.get("flyer_path", ""),
        cabinet_path=src.get("cabinet_path", ""),
        snap_path=src.get("snap_path", ""),
        title_path=src.get("title_path", ""),
        marquee_path=src.get("marquee_path", ""),
        cpanel_path=src.get("cpanel_path", ""),
        fanart_path=src.get("fanart_path", ""),
        bezel_hud_path=src.get("bezel_hud_path", ""),
        bezel_hud_enabled=src.get("bezel_hud_enabled", 1),
        loading_path=src.get("loading_path", ""),
        manual_path=src.get("manual_path", ""),
        source_list_id=int(source_list_id),
        filter_rules=json.dumps(rules, ensure_ascii=False),
        filter_match_mode="all",
        sort_mode=src.get("sort_mode", "title") or "title",
    )
    sync_filtered_list_games(db, new_lid)
    return new_lid


def remove_duplicates_from_list(db, duplicate_games: list[dict[str, Any]]) -> int:
    """Quita los juegos seleccionados de la lista en PlayNexus SIN borrar ningún archivo del disco."""
    removed = 0
    batch_ctx = db.batch() if hasattr(db, "batch") else None

    def _run():
        nonlocal removed
        for g in duplicate_games:
            gid = int(g["id"])
            db.delete_game(gid)
            removed += 1

    if batch_ctx is not None:
        with batch_ctx:
            _run()
    else:
        _run()
    return removed


def move_duplicate_roms_to_folder(
    db,
    duplicate_games: list[dict[str, Any]],
    dest_folder: str | Path | None = None,
    remove_from_list: bool = True,
) -> dict[str, Any]:
    """
    Mueve físicamente los archivos ROM duplicados a `_duplicates/` (o a `dest_folder`)
    sin borrar archivos permanentemente, y opcionalmente los quita de la lista.
    """
    moved = 0
    skipped = 0
    errors: list[str] = []
    removed_ids: list[int] = []

    custom_dest = Path(dest_folder) if dest_folder else None
    if custom_dest:
        custom_dest.mkdir(parents=True, exist_ok=True)

    for g in duplicate_games:
        rom_str = str(g.get("rom_path") or "").strip()
        if not rom_str:
            skipped += 1
            continue
        src = Path(rom_str)
        if not src.exists():
            skipped += 1
            if remove_from_list and g.get("id") is not None:
                removed_ids.append(int(g["id"]))
            continue

        target_dir = custom_dest if custom_dest else (src.parent / "_duplicates")
        try:
            target_dir.mkdir(parents=True, exist_ok=True)
            dst = target_dir / src.name
            if dst.exists() and dst.resolve() != src.resolve():
                idx = 1
                while True:
                    cand = target_dir / f"{src.stem}__dup{idx}{src.suffix}"
                    if not cand.exists():
                        dst = cand
                        break
                    idx += 1
            if src.resolve() == dst.resolve():
                skipped += 1
                continue
            shutil.move(str(src), str(dst))
            moved += 1
            if remove_from_list and g.get("id") is not None:
                removed_ids.append(int(g["id"]))
        except Exception as exc:
            errors.append(f"{src.name}: {exc}")

    if removed_ids and hasattr(db, "delete_game"):
        batch_ctx = db.batch() if hasattr(db, "batch") else None
        if batch_ctx is not None:
            with batch_ctx:
                for gid in removed_ids:
                    db.delete_game(gid)
        else:
            for gid in removed_ids:
                db.delete_game(gid)

    return {
        "moved": moved,
        "skipped": skipped,
        "removed_from_list": len(removed_ids),
        "errors": errors,
    }


# ------------------------------------------------------------------
# 5. COMPRESOR MASIVO DE IMÁGENES DE DISCO A CHD Y RVZ
# ------------------------------------------------------------------
_CUE_FILE_RE = re.compile(r'^\s*FILE\s+(?:"([^"]+)"|(\S+))', re.IGNORECASE)


@dataclass
class DiscCompressionCandidate:
    source_path: str
    filename: str
    ext: str
    total_bytes: int
    companion_files: list[str] = field(default_factory=list)
    target_path: str = ""
    already_exists: bool = False
    linked_game_ids: list[int] = field(default_factory=list)


def parse_disc_companion_tracks(descriptor_path: str | Path) -> list[Path]:
    """Extrae las pistas (.bin/.raw/.wav/.iso) referenciadas dentro de un archivo `.cue` o `.gdi`."""
    p = Path(descriptor_path)
    ext = p.suffix.lower()
    parent = p.parent
    tracks: list[Path] = []
    seen: set[str] = set()
    if not p.is_file() or ext not in (".cue", ".gdi"):
        return tracks

    try:
        text = p.read_text(encoding="utf-8", errors="ignore")
    except OSError:
        return tracks

    if ext == ".cue":
        for line in text.splitlines():
            m = _CUE_FILE_RE.match(line)
            if not m:
                continue
            raw_name = (m.group(1) or m.group(2) or "").strip()
            if not raw_name:
                continue
            cand = (parent / raw_name) if not Path(raw_name).is_absolute() else Path(raw_name)
            if not cand.is_file():
                cand = parent / Path(raw_name).name
            if cand.is_file():
                nk = os.path.normcase(os.path.abspath(str(cand)))
                if nk not in seen:
                    seen.add(nk)
                    tracks.append(cand)
    elif ext == ".gdi":
        lines = [ln.strip() for ln in text.splitlines() if ln.strip()]
        for ln in lines[1:]:
            # Formato GDI: track_num lba type sector_size filename offset
            q_match = re.search(r'"([^"]+)"', ln)
            if q_match:
                raw_name = q_match.group(1).strip()
            else:
                parts = ln.split()
                raw_name = parts[4].strip() if len(parts) >= 5 else ""
            if not raw_name:
                continue
            cand = parent / Path(raw_name).name
            if cand.is_file():
                nk = os.path.normcase(os.path.abspath(str(cand)))
                if nk not in seen:
                    seen.add(nk)
                    tracks.append(cand)
    return tracks


def scan_disc_compression_candidates(
    folders: list[str | Path] | str | Path,
    profile: str = "chd_auto",  # "chd_auto" | "chd_cd" | "chd_dvd" | "rvz"
    recursive: bool = True,
    skip_existing_output: bool = True,
    db=None,
) -> list[DiscCompressionCandidate]:
    """
    Escanea una o más carpetas buscando imágenes de disco candidatas para comprimir a `.chd` o `.rvz`,
    calculando el peso real total (incluyendo pistas `.bin`/`.raw` de `.cue` y `.gdi`) y detectando
    vínculos existentes en las listas de PlayNexus.
    """
    if isinstance(folders, (str, Path)):
        folder_list = [Path(folders)]
    else:
        folder_list = [Path(f) for f in folders if str(f).strip()]

    is_rvz = profile.lower() == "rvz"
    valid_exts = RVZ_SOURCE_EXTS if is_rvz else CHD_SOURCE_EXTS
    out_ext = ".rvz" if is_rvz else ".chd"

    # Mapa rápido de rom_path -> [game_id, ...] en toda la biblioteca PlayNexus
    rom_map: dict[str, list[int]] = {}
    if db is not None and hasattr(db, "get_lists") and hasattr(db, "get_games"):
        try:
            for lst in db.get_lists(with_counts=False):
                if lst.get("list_type") in ("menu", "filtered"):
                    continue
                for g in db.get_games(int(lst["id"]), enriched=False):
                    rp = str(g.get("rom_path") or "").strip()
                    if rp:
                        nk = os.path.normcase(os.path.abspath(rp))
                        rom_map.setdefault(nk, []).append(int(g["id"]))
        except Exception:
            pass

    discovered: list[Path] = []
    seen_files: set[str] = set()
    for root in folder_list:
        if not root.is_dir():
            continue
        if recursive:
            for dp, dirnames, fns in os.walk(root):
                dirnames[:] = [d for d in dirnames if d.lower() not in ("_orig_discs", "_duplicates")]
                for fn in fns:
                    p = Path(dp) / fn
                    if p.suffix.lower() in valid_exts:
                        nk = os.path.normcase(os.path.abspath(str(p)))
                        if nk not in seen_files:
                            seen_files.add(nk)
                            discovered.append(p)
        else:
            for p in sorted(root.iterdir(), key=lambda x: x.name.lower()):
                if p.is_file() and p.suffix.lower() in valid_exts:
                    nk = os.path.normcase(os.path.abspath(str(p)))
                    if nk not in seen_files:
                        seen_files.add(nk)
                        discovered.append(p)

    # Primero recolectar todas las pistas referenciadas por .cue/.gdi para no duplicar un .iso hijo
    referenced_by_cue_gdi: set[str] = set()
    companions_cache: dict[str, list[Path]] = {}
    if not is_rvz:
        for p in discovered:
            if p.suffix.lower() in (".cue", ".gdi"):
                nk = os.path.normcase(os.path.abspath(str(p)))
                comps = parse_disc_companion_tracks(p)
                companions_cache[nk] = comps
                for cp in comps:
                    referenced_by_cue_gdi.add(os.path.normcase(os.path.abspath(str(cp))))

    candidates: list[DiscCompressionCandidate] = []
    for p in sorted(discovered, key=lambda x: str(x).lower()):
        nk = os.path.normcase(os.path.abspath(str(p)))
        if nk in referenced_by_cue_gdi:
            continue
        target = p.with_suffix(out_ext)
        exists = target.is_file()
        if skip_existing_output and exists:
            continue

        comps = companions_cache.get(nk, [])
        try:
            total_b = int(p.stat().st_size) + sum(int(c.stat().st_size) for c in comps if c.is_file())
        except OSError:
            total_b = 0

        linked_ids = list(rom_map.get(nk, []))
        for cp in comps:
            cnk = os.path.normcase(os.path.abspath(str(cp)))
            for gid in rom_map.get(cnk, []):
                if gid not in linked_ids:
                    linked_ids.append(gid)

        candidates.append(
            DiscCompressionCandidate(
                source_path=str(p),
                filename=p.name,
                ext=p.suffix.lower(),
                total_bytes=total_b,
                companion_files=[str(c) for c in comps],
                target_path=str(target),
                already_exists=exists,
                linked_game_ids=linked_ids,
            )
        )
    return candidates


def build_disc_compression_command(
    source_path: str | Path,
    dest_path: str | Path,
    profile: str,
    chdman_path: str = "",
    dolphintool_path: str = "",
    source_total_bytes: int = 0,
) -> list[str]:
    """Construye la línea de comandos exacta para `chdman` o `DolphinTool`."""
    src = Path(source_path)
    dst = Path(dest_path)
    prof = profile.lower().strip()
    if prof == "rvz":
        if not dolphintool_path:
            raise FileNotFoundError(tr("svc.toolkit.err_no_dolphintool", "DolphinTool executable not configured."))
        return [
            dolphintool_path,
            "convert",
            "-i",
            str(src),
            "-o",
            str(dst),
            "-f",
            "rvz",
            "-b",
            "131072",
            "-c",
            "zstd",
            "-l",
            "5",
        ]

    if not chdman_path:
        raise FileNotFoundError(tr("svc.toolkit.err_no_chdman", "chdman executable not configured."))
    ext = src.suffix.lower()
    if prof == "chd_dvd":
        subcmd = "createdvd"
    elif prof == "chd_cd":
        subcmd = "createcd"
    else:
        # Auto: .cue / .gdi / .toc siempre son CD/GD; .iso >= 850 MB se trata como DVD
        dvd_threshold = 850 * 1024 * 1024
        sz = source_total_bytes if source_total_bytes > 0 else (int(src.stat().st_size) if src.is_file() else 0)
        subcmd = "createdvd" if (ext == ".iso" and sz >= dvd_threshold) else "createcd"
    return [chdman_path, subcmd, "-i", str(src), "-o", str(dst), "-f"]


def update_compressed_rom_in_db(db, old_paths: list[str], new_rom_path: str) -> int:
    """
    Actualiza `rom_path` en todas las listas de PlayNexus que apunten al archivo original
    y agrega la nueva extensión (`.chd` / `.rvz`) a `allowed_extensions` de la lista si faltaba.
    """
    if db is None:
        return 0
    wanted = {os.path.normcase(os.path.abspath(p)) for p in old_paths if p}
    if not wanted:
        return 0
    norm_new = str(new_rom_path).replace("\\", "/")
    new_ext = Path(new_rom_path).suffix.lower()
    updated_count = 0
    touched_list_ids: set[int] = set()

    for lst in db.get_lists(with_counts=False):
        lid = int(lst["id"])
        for g in db.get_games(lid, enriched=False):
            rp = str(g.get("rom_path") or "").strip()
            if not rp:
                continue
            if os.path.normcase(os.path.abspath(rp)) in wanted:
                db.update_game(int(g["id"]), rom_path=norm_new)
                updated_count += 1
                touched_list_ids.add(lid)
                if g.get("origin_list_id"):
                    touched_list_ids.add(int(g["origin_list_id"]))

    if new_ext:
        for lid in touched_list_ids:
            lrow = db.get_list(lid)
            if not lrow or lrow.get("list_type") != "games":
                continue
            cur_exts = [e.strip().lower() for e in str(lrow.get("allowed_extensions") or "").split(";") if e.strip()]
            if cur_exts and new_ext not in cur_exts:
                new_allow = str(lrow.get("allowed_extensions") or "").rstrip(";") + f";{new_ext}"
                db.update_list(lid, allowed_extensions=new_allow)
            if lrow.get("list_type") == "games":
                try:
                    for fl in db.get_lists(with_counts=False):
                        if fl.get("list_type") == "filtered" and fl.get("source_list_id") == lid:
                            sync_filtered_list_games(db, int(fl["id"]))
                except Exception:
                    pass

    return updated_count


def compress_disc_image(
    candidate: DiscCompressionCandidate,
    profile: str = "chd_auto",
    chdman_path: str = "",
    dolphintool_path: str = "",
    after_action: str = "move_backup",  # "keep" | "move_backup" | "delete"
    update_db: bool = True,
    db=None,
    cancel_check: Callable[[], bool] | None = None,
) -> dict[str, Any]:
    """
    Ejecuta la compresión de una imagen de disco a `.chd` o `.rvz` de forma atómica
    (`.__disc_tmp__` -> destino final), gestiona originales y actualiza rutas en PlayNexus.
    """
    src = Path(candidate.source_path)
    if not src.is_file():
        return {
            "source_path": candidate.source_path,
            "status": "error",
            "message": tr("svc.toolkit.opt_missing_file", "File does not exist"),
            "bytes_before": candidate.total_bytes,
            "bytes_after": 0,
            "db_updated": 0,
        }

    out_ext = ".rvz" if profile.lower() == "rvz" else ".chd"
    dest = Path(candidate.target_path) if candidate.target_path else src.with_suffix(out_ext)
    tmp_dest = dest.with_name(f"{dest.stem}.__disc_tmp__{out_ext}")
    if tmp_dest.exists():
        try:
            _unlink_with_retry(tmp_dest)
        except OSError:
            pass

    try:
        cmd = build_disc_compression_command(
            source_path=src,
            dest_path=tmp_dest,
            profile=profile,
            chdman_path=chdman_path,
            dolphintool_path=dolphintool_path,
            source_total_bytes=candidate.total_bytes,
        )
    except Exception as exc:
        return {
            "source_path": str(src),
            "status": "error",
            "message": str(exc),
            "bytes_before": candidate.total_bytes,
            "bytes_after": 0,
            "db_updated": 0,
        }

    proc: subprocess.Popen | None = None
    try:
        proc = subprocess.Popen(
            cmd,
            stdout=subprocess.PIPE,
            stderr=subprocess.STDOUT,
            text=True,
            encoding="utf-8",
            errors="replace",
            creationflags=_subprocess_creation_flags(),
        )
        output_tail: list[str] = []
        while proc.poll() is None:
            if cancel_check and cancel_check():
                proc.terminate()
                try:
                    proc.wait(timeout=3)
                except subprocess.TimeoutExpired:
                    proc.kill()
                if tmp_dest.exists():
                    _unlink_with_retry(tmp_dest)
                return {
                    "source_path": str(src),
                    "status": "cancelled",
                    "message": tr("svc.toolkit.disc_cancelled", "Cancelled by user"),
                    "bytes_before": candidate.total_bytes,
                    "bytes_after": 0,
                    "db_updated": 0,
                }
            time.sleep(0.12)

        rem_out, _ = proc.communicate()
        if rem_out:
            output_tail = [ln.strip() for ln in rem_out.splitlines() if ln.strip()][-4:]

        if proc.returncode != 0 or not tmp_dest.is_file() or tmp_dest.stat().st_size <= 512:
            if tmp_dest.exists():
                _unlink_with_retry(tmp_dest)
            err_detail = " | ".join(output_tail) if output_tail else f"exit code {proc.returncode}"
            return {
                "source_path": str(src),
                "status": "error",
                "message": err_detail,
                "bytes_before": candidate.total_bytes,
                "bytes_after": 0,
                "db_updated": 0,
            }

        os.replace(tmp_dest, dest)
        bytes_after = int(dest.stat().st_size)

        all_orig_files = [src] + [Path(cp) for cp in candidate.companion_files if Path(cp).is_file()]
        db_updated = 0
        if update_db and db is not None:
            db_updated = update_compressed_rom_in_db(db, [str(p) for p in all_orig_files], str(dest))

        if after_action == "move_backup":
            bak_dir = src.parent / "_orig_discs"
            bak_dir.mkdir(parents=True, exist_ok=True)
            for orig_f in all_orig_files:
                if orig_f.is_file():
                    shutil.move(str(orig_f), str(bak_dir / orig_f.name))
        elif after_action == "delete":
            for orig_f in all_orig_files:
                if orig_f.is_file():
                    _unlink_with_retry(orig_f)

        return {
            "source_path": str(src),
            "output_path": str(dest),
            "status": "compressed",
            "bytes_before": candidate.total_bytes,
            "bytes_after": bytes_after,
            "db_updated": db_updated,
            "message": dest.name,
        }
    except Exception as exc:
        if tmp_dest.exists():
            try:
                _unlink_with_retry(tmp_dest)
            except OSError:
                pass
        return {
            "source_path": str(src),
            "status": "error",
            "message": str(exc),
            "bytes_before": candidate.total_bytes,
            "bytes_after": 0,
            "db_updated": 0,
        }
