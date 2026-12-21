"""
Parser y resolvedor de Themes de HyperSpin (carpetas descomprimidas y archivos .zip)
para el layout universal HyperSpin de PlayNexus.
"""
from __future__ import annotations

import os
import zipfile
import xml.etree.ElementTree as ET
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any


HS_BASE_W = 1024.0
HS_BASE_H = 768.0
PN_BASE_W = 1920.0
PN_BASE_H = 1080.0
SCALE_X = PN_BASE_W / HS_BASE_W
SCALE_Y = PN_BASE_H / HS_BASE_H


def _f(val: Any, default: float = 0.0) -> float:
    try:
        return float(str(val).strip())
    except (TypeError, ValueError):
        return default


def _b(val: Any, default: bool = False) -> bool:
    if val is None:
        return default
    return str(val).strip().lower() in ("true", "1", "yes")


@dataclass
class HyperSpinLayerSpec:
    """Configuración de una capa (<video> o <artwork1..4>) en Theme.xml."""

    tag: str
    x: float = 0.0  # Centro en 1920x1080
    y: float = 0.0  # Centro en 1920x1080
    w: float | None = None  # Ancho escalado a 1920x1080 (None = tamaño nativo de imagen)
    h: float | None = None  # Alto escalado a 1920x1080
    r: float = 0.0
    below: bool = False
    overlay_below: bool = False
    overlay_offset_x: float = 0.0
    overlay_offset_y: float = 0.0
    time: float = 1.0
    delay: float = 0.0
    anim_type: str = "fade"
    start: str = "none"
    rest: str = "none"
    image_path: str = ""
    image_bytes: bytes | None = None


@dataclass
class HyperSpinThemeSpec:
    """Representación completa de un Theme de HyperSpin resuelto."""

    source_path: str
    is_zip: bool = False
    background_path: str = ""
    background_bytes: bytes | None = None
    video_overlay_path: str = ""
    video_overlay_bytes: bytes | None = None
    theme_video_path: str = ""
    video: HyperSpinLayerSpec | None = None
    artworks: dict[str, HyperSpinLayerSpec] = field(default_factory=dict)


def _parse_layer(elem: ET.Element, tag: str) -> HyperSpinLayerSpec:
    a = elem.attrib
    w_raw = a.get("w")
    h_raw = a.get("h")
    return HyperSpinLayerSpec(
        tag=tag,
        x=_f(a.get("x"), HS_BASE_W / 2.0) * SCALE_X,
        y=_f(a.get("y"), HS_BASE_H / 2.0) * SCALE_Y,
        w=(_f(w_raw) * SCALE_Y) if w_raw is not None and str(w_raw).strip() != "" else None,
        h=(_f(h_raw) * SCALE_Y) if h_raw is not None and str(h_raw).strip() != "" else None,
        r=_f(a.get("r"), 0.0),
        below=_b(a.get("below"), False),
        overlay_below=_b(a.get("overlaybelow"), False),
        overlay_offset_x=_f(a.get("overlayoffsetx"), 0.0) * SCALE_X,
        overlay_offset_y=_f(a.get("overlayoffsety"), 0.0) * SCALE_Y,
        time=max(0.05, _f(a.get("time"), 0.8)),
        delay=max(0.0, _f(a.get("delay"), 0.0)),
        anim_type=str(a.get("type") or "fade").strip().lower(),
        start=str(a.get("start") or "none").strip().lower(),
        rest=str(a.get("rest") or "none").strip().lower(),
    )


def parse_hyperspin_xml(xml_data: bytes | str, source_path: str = "") -> HyperSpinThemeSpec:
    """Parsea el contenido de Theme.xml y escala sus coordenadas a 1920x1080."""
    text = xml_data.decode("utf-8", errors="replace") if isinstance(xml_data, (bytes, bytearray)) else str(xml_data)
    root = ET.fromstring(text.strip())
    spec = HyperSpinThemeSpec(source_path=source_path)

    for child in root:
        t = child.tag.strip().lower()
        if t == "video":
            spec.video = _parse_layer(child, "video")
        elif t in ("artwork1", "artwork2", "artwork3", "artwork4"):
            spec.artworks[t] = _parse_layer(child, t)
    return spec


_THEME_CACHE: dict[str, HyperSpinThemeSpec | None] = {}


def clear_hyperspin_theme_cache() -> None:
    _THEME_CACHE.clear()


def _find_file_ci(folder: Path, stems: tuple[str, ...], exts: tuple[str, ...]) -> str:
    try:
        entries = {e.name.lower(): str(e) for e in folder.iterdir() if e.is_file()}
    except OSError:
        return ""
    for st in stems:
        for ext in exts:
            hit = entries.get(f"{st.lower()}{ext.lower()}")
            if hit:
                return hit
    return ""


def _load_theme_from_folder(folder: Path) -> HyperSpinThemeSpec | None:
    xml_file = _find_file_ci(folder, ("Theme",), (".xml",))
    if not xml_file:
        return None
    try:
        spec = parse_hyperspin_xml(Path(xml_file).read_bytes(), source_path=str(folder))
    except Exception:
        return None

    spec.is_zip = False
    spec.background_path = _find_file_ci(folder, ("Background",), (".png", ".jpg", ".jpeg", ".webp"))
    spec.video_overlay_path = _find_file_ci(folder, ("Video",), (".png", ".jpg", ".jpeg", ".webp"))

    # Video propio del theme (cualquier .mp4/.flv/.mkv/.avi dentro de la carpeta)
    try:
        for e in folder.iterdir():
            if e.is_file() and e.suffix.lower() in (".mp4", ".mkv", ".avi", ".mov", ".webm", ".flv"):
                spec.theme_video_path = str(e)
                break
    except OSError:
        pass

    for key in ("artwork1", "artwork2", "artwork3", "artwork4"):
        if key in spec.artworks:
            spec.artworks[key].image_path = _find_file_ci(folder, (key,), (".png", ".jpg", ".jpeg", ".webp"))

    return spec


def _load_theme_from_zip(zip_path: Path) -> HyperSpinThemeSpec | None:
    try:
        with zipfile.ZipFile(zip_path, "r") as zf:
            names = {Path(n).name.lower(): n for n in zf.namelist() if not n.endswith("/")}
            xml_name = names.get("theme.xml")
            if not xml_name:
                return None
            spec = parse_hyperspin_xml(zf.read(xml_name), source_path=str(zip_path))
            spec.is_zip = True

            for ext in (".png", ".jpg", ".jpeg", ".webp"):
                if f"background{ext}" in names:
                    spec.background_bytes = zf.read(names[f"background{ext}"])
                    break
            for ext in (".png", ".jpg", ".jpeg", ".webp"):
                if f"video{ext}" in names:
                    spec.video_overlay_bytes = zf.read(names[f"video{ext}"])
                    break
            for key in ("artwork1", "artwork2", "artwork3", "artwork4"):
                if key in spec.artworks:
                    for ext in (".png", ".jpg", ".jpeg", ".webp"):
                        if f"{key}{ext}" in names:
                            spec.artworks[key].image_bytes = zf.read(names[f"{key}{ext}"])
                            break
            return spec
    except Exception:
        return None


def resolve_hyperspin_theme(
    themes_root: str,
    list_name: str = "",
    rom_name: str = "",
) -> HyperSpinThemeSpec | None:
    """
    Resuelve el theme de HyperSpin para un juego/lista:
      1. <themes_root>/<rom_name>/Theme.xml o <rom_name>.zip
      2. <themes_root>/Default/Theme.xml o Default.zip
      3. <themes_root>/<list_name>/Theme.xml o <list_name>.zip
      4. <themes_root>/Theme.xml (si apunta directo a la carpeta del theme)
    """
    root_str = str(themes_root or "").strip()
    if not root_str or not os.path.isdir(root_str):
        return None

    cache_key = f"{os.path.normcase(root_str)}|{list_name.lower()}|{rom_name.lower()}"
    if cache_key in _THEME_CACHE:
        return _THEME_CACHE[cache_key]

    root = Path(root_str)
    candidates: list[str] = []
    if rom_name:
        candidates.append(rom_name)
    candidates.append("Default")
    if list_name and list_name not in candidates:
        candidates.append(list_name)

    resolved: HyperSpinThemeSpec | None = None
    for cand in candidates:
        sub = root / cand
        if sub.is_dir():
            resolved = _load_theme_from_folder(sub)
            if resolved:
                break
        zpath = root / f"{cand}.zip"
        if zpath.is_file():
            resolved = _load_theme_from_zip(zpath)
            if resolved:
                break

    if resolved is None:
        resolved = _load_theme_from_folder(root)

    _THEME_CACHE[cache_key] = resolved
    return resolved
