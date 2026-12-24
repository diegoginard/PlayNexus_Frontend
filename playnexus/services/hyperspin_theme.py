"""
Parser y resolvedor de Themes de HyperSpin (carpetas descomprimidas y archivos .zip)
para el layout universal HyperSpin de PlayNexus.
"""
from __future__ import annotations

from collections import OrderedDict
import math
import os
import struct
import zipfile
import zlib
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

HS_START_DIRECTIONS: tuple[str, ...] = ("none", "left", "right", "top", "bottom")
HS_ANIM_TYPES: tuple[str, ...] = (
    "none",
    "ease",
    "fade",
    "grow",
    "bounce",
    "elastic bounce",
    "zoom out",
    "flip",
    "pixelate",
    "sweep",
)
HS_REST_TYPES: tuple[str, ...] = (
    "none",
    "hover",
    "hover horizontal",
    "pulse",
    "pulse fast",
    "squeeze",
    "shake",
)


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
    overlay_w: float | None = None
    overlay_h: float | None = None
    forceaspect: str = "none"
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
    base_w: float = HS_BASE_W
    base_h: float = HS_BASE_H
    size_scale: float = SCALE_Y
    background_path: str = ""
    background_bytes: bytes | None = None
    extra_background_paths: list[str] = field(default_factory=list)
    extra_background_bytes: list[bytes] = field(default_factory=list)
    reload_backgrounds_sec: float = 0.0
    background_video_path: str = ""
    particle_preset: str = "none"
    video_overlay_path: str = ""
    video_overlay_bytes: bytes | None = None
    theme_video_path: str = ""
    video: HyperSpinLayerSpec | None = None
    artworks: dict[str, HyperSpinLayerSpec] = field(default_factory=dict)


def _normalize_hs_particle_preset(raw: str | None) -> str:
    val = str(raw or "").strip().lower()
    if not val or val in ("none", "false", "0", "off"):
        return "none"
    if val in ("arcade_sparks", "neon_dust", "snow_drift", "starfield_parallax"):
        return val
    if any(k in val for k in ("spark", "fire", "ember", "flame")):
        return "arcade_sparks"
    if any(k in val for k in ("snow", "ice", "rain", "flake")):
        return "snow_drift"
    if any(k in val for k in ("star", "space", "warp", "galaxy")):
        return "starfield_parallax"
    return "neon_dust"


def _parse_layer(elem: ET.Element, tag: str, base_w: float, base_h: float, sx: float, sy: float) -> HyperSpinLayerSpec:
    a = elem.attrib
    w_raw = a.get("w")
    h_raw = a.get("h")
    ow_raw = a.get("overlayw")
    oh_raw = a.get("overlayh")
    return HyperSpinLayerSpec(
        tag=tag,
        x=_f(a.get("x"), base_w / 2.0) * sx,
        y=_f(a.get("y"), base_h / 2.0) * sy,
        w=(_f(w_raw) * sy) if w_raw is not None and str(w_raw).strip() != "" else None,
        h=(_f(h_raw) * sy) if h_raw is not None and str(h_raw).strip() != "" else None,
        r=_f(a.get("r"), 0.0),
        below=_b(a.get("below"), False),
        overlay_below=_b(a.get("overlaybelow"), False),
        overlay_offset_x=_f(a.get("overlayoffsetx"), 0.0) * sy,
        overlay_offset_y=_f(a.get("overlayoffsety"), 0.0) * sy,
        overlay_w=(_f(ow_raw) * sy) if ow_raw is not None and str(ow_raw).strip() != "" else None,
        overlay_h=(_f(oh_raw) * sy) if oh_raw is not None and str(oh_raw).strip() != "" else None,
        forceaspect=str(a.get("forceaspect") or "none").strip().lower(),
        time=max(0.05, _f(a.get("time"), 0.8)),
        delay=max(0.0, _f(a.get("delay"), 0.0)),
        anim_type=str(a.get("type") or "none").strip().lower(),
        start=str(a.get("start") or "none").strip().lower(),
        rest=str(a.get("rest") or "none").strip().lower(),
    )


def parse_hyperspin_xml(xml_data: bytes | str, source_path: str = "") -> HyperSpinThemeSpec:
    """Parsea el contenido de Theme.xml y escala sus coordenadas a 1920x1080."""
    text = xml_data.decode("utf-8", errors="replace") if isinstance(xml_data, (bytes, bytearray)) else str(xml_data)
    root = ET.fromstring(text.strip())
    bw = max(1.0, _f(root.attrib.get("base_w"), HS_BASE_W))
    bh = max(1.0, _f(root.attrib.get("base_h"), HS_BASE_H))
    sx = PN_BASE_W / bw
    sy = PN_BASE_H / bh
    spec = HyperSpinThemeSpec(
        source_path=source_path,
        base_w=bw,
        base_h=bh,
        size_scale=sy,
        particle_preset=_normalize_hs_particle_preset(root.attrib.get("particles")),
    )

    for child in root:
        t = child.tag.strip().lower()
        if t == "video":
            spec.video = _parse_layer(child, "video", bw, bh, sx, sy)
        elif t.startswith("artwork") and t[7:].isdigit():
            spec.artworks[t] = _parse_layer(child, t, bw, bh, sx, sy)
        elif t == "reloadbackgrounds":
            if _b(child.attrib.get("enabled", "true"), True) or child.text:
                sec = _f(child.attrib.get("time") or child.attrib.get("speed") or child.text, 3.5)
                spec.reload_backgrounds_sec = max(0.25, sec)
        elif t in ("particles", "particle"):
            if _b(child.attrib.get("enabled", "true"), True):
                ptype = child.attrib.get("type") or child.attrib.get("preset") or child.text or "arcade_sparks"
                spec.particle_preset = _normalize_hs_particle_preset(ptype)
    return spec


_THEME_CACHE: OrderedDict[str, tuple[Any, str, str, HyperSpinThemeSpec | None]] = OrderedDict()
_THEME_CACHE_MAX = 256


def clear_hyperspin_theme_cache() -> None:
    _THEME_CACHE.clear()


def _compute_folder_stamp(folder_str: str) -> tuple[tuple[str, int, int], ...] | None:
    try:
        items: list[tuple[str, int, int]] = []
        with os.scandir(folder_str) as it:
            for entry in it:
                if entry.is_file():
                    st = entry.stat()
                    items.append((entry.name.lower(), st.st_mtime_ns, st.st_size))
        items.sort()
        return tuple(items)
    except OSError:
        return None


def _compute_zip_stamp(zip_str: str) -> tuple[int, int] | None:
    try:
        st = os.stat(zip_str)
        return (st.st_mtime_ns, st.st_size)
    except OSError:
        return None


def _compute_root_stamp(root_str: str) -> tuple[int, int] | None:
    try:
        st = os.stat(root_str)
        return (st.st_mtime_ns, len(os.listdir(root_str)))
    except OSError:
        return None


def _ease_out_bounce(p: float) -> float:
    n1, d1 = 7.5625, 2.75
    bp = p
    if bp < 1.0 / d1:
        return n1 * bp * bp
    if bp < 2.0 / d1:
        bp -= 1.5 / d1
        return n1 * bp * bp + 0.75
    if bp < 2.5 / d1:
        bp -= 2.25 / d1
        return n1 * bp * bp + 0.9375
    bp -= 2.625 / d1
    return n1 * bp * bp + 0.984375


def compute_hyperspin_layer_transform(
    layer: HyperSpinLayerSpec,
    elapsed_s: float,
) -> tuple[float, float, float, float, float, float]:
    """
    Calcula en tiempo real la transformación de animación HyperSpin de una capa.
    Retorna (dx, dy, scale_x, scale_y, opacity, rot_delta) en el espacio 1920x1080.
    Compartida al 100% entre Layouts/HyperSpin/theme_layout.py y Layout Studio.
    """
    atype = (layer.anim_type or "none").strip().lower()
    sdir = (layer.start or "none").strip().lower()
    rtype = (layer.rest or "none").strip().lower()
    delay = max(0.0, float(layer.delay or 0.0))
    dur = max(0.05, float(layer.time or 0.8))

    is_instant = (atype == "none" and sdir == "none")
    t = elapsed_s - delay
    if t < 0.0:
        if is_instant and delay <= 0.0:
            t = 0.0
        else:
            return 0.0, 0.0, 1.0, 1.0, 0.0, 0.0

    p = 1.0 if is_instant else min(1.0, t / dur)
    ease = 1.0 - (1.0 - p) ** 3

    dx, dy = 0.0, 0.0
    sx, sy = 1.0, 1.0
    opacity = 1.0
    rot_delta = 0.0

    if atype in ("fade", "pixelate"):
        opacity = ease
    elif atype == "ease":
        if sdir == "none" and p < 1.0:
            opacity = min(1.0, 0.25 + 0.75 * ease)
    elif atype == "grow":
        s = 0.15 + 0.85 * ease
        sx = s
        sy = s
        opacity = min(1.0, ease * 1.25)
    elif atype == "zoom out":
        s = 1.0 + 1.15 * (1.0 - ease)
        sx = s
        sy = s
        opacity = ease
    elif atype == "flip":
        sx = max(0.04, ease)
        opacity = min(1.0, p * 2.5)
    elif atype == "bounce":
        if p < 1.0:
            ease = _ease_out_bounce(p)
        if sdir == "none" and p < 1.0:
            s = 0.25 + 0.75 * ease
            sx = s
            sy = s
    elif "elastic" in atype:
        if 0.0 < p < 1.0:
            ease = 1.0 - math.pow(2.0, -8.5 * p) * math.cos(p * math.pi * 3.5)
        elif p <= 0.0:
            ease = 0.0
        else:
            ease = 1.0
        if sdir == "none" and p < 1.0:
            s = max(0.1, ease)
            sx = s
            sy = s
    elif "sweep" in atype:
        opacity = min(1.0, p * 2.2)
        if p < 1.0:
            tilt_sign = -1.0 if ("right" in atype or sdir == "right") else 1.0
            rot_delta = (1.0 - ease) * 8.0 * tilt_sign
            if sdir == "none":
                dx = (-960.0 if "left" in atype else 960.0) * (1.0 - ease)

    if p < 1.0 and sdir != "none":
        inv = 1.0 - ease
        if sdir == "left":
            dx = -960.0 * inv
        elif sdir == "right":
            dx = 960.0 * inv
        elif sdir == "top":
            dy = -640.0 * inv
        elif sdir == "bottom":
            dy = 640.0 * inv

    if p >= 1.0 and rtype and rtype != "none":
        entry_end = delay + (0.0 if is_instant else dur)
        rt = max(0.0, elapsed_s - entry_end)
        if "hover horizontal" in rtype:
            dx += math.sin(rt * 2.0) * 14.0
        elif "hover" in rtype:
            dy += math.sin(rt * 2.2) * 12.0
        if "pulse fast" in rtype:
            pf = 1.0 + 0.055 * math.sin(rt * 6.5)
            sx *= pf
            sy *= pf
        elif "pulse" in rtype:
            pf = 1.0 + 0.04 * math.sin(rt * 3.0)
            sx *= pf
            sy *= pf
        if "squeeze" in rtype:
            sq = 0.05 * math.sin(rt * 3.6)
            sx *= 1.0 + sq
            sy *= 1.0 - sq
        if "shake" in rtype:
            dx += math.sin(rt * 34.0) * 3.5
            dy += math.cos(rt * 29.0) * 2.5

    return dx, dy, sx, sy, opacity, rot_delta


def _fmt_xml_num(val: float | None, default: float = 0.0) -> str:
    v = default if val is None else float(val)
    if abs(v - round(v)) < 0.05:
        return str(int(round(v)))
    s = f"{v:.2f}".rstrip("0").rstrip(".")
    return s if s and s != "-0" else "0"


def serialize_hyperspin_xml(spec: HyperSpinThemeSpec) -> str:
    """Serializa un HyperSpinThemeSpec a XML limpio en formato canónico 1920x1080."""
    root_extra = f' particles="{spec.particle_preset}"' if (spec.particle_preset and spec.particle_preset != "none") else ""
    lines: list[str] = ['<?xml version="1.0" encoding="UTF-8"?>', f'<Theme base_w="1920" base_h="1080"{root_extra}>']
    if spec.reload_backgrounds_sec > 0.0:
        lines.append(f'    <reloadbackgrounds time="{_fmt_xml_num(spec.reload_backgrounds_sec, 3.5)}"/>')

    if spec.video is not None:
        v = spec.video
        attrs: list[tuple[str, str]] = []
        if v.w is not None:
            attrs.append(("w", _fmt_xml_num(v.w, 800.0)))
        if v.h is not None:
            attrs.append(("h", _fmt_xml_num(v.h, 600.0)))
        attrs.append(("x", _fmt_xml_num(v.x, 960.0)))
        attrs.append(("y", _fmt_xml_num(v.y, 540.0)))
        attrs.append(("r", _fmt_xml_num(v.r, 0.0)))
        attrs.append(("below", "true" if v.below else "false"))
        if v.forceaspect and v.forceaspect != "none":
            attrs.append(("forceaspect", v.forceaspect))
        if v.overlay_w is not None:
            attrs.append(("overlayw", _fmt_xml_num(v.overlay_w)))
        if v.overlay_h is not None:
            attrs.append(("overlayh", _fmt_xml_num(v.overlay_h)))
        attrs.append(("overlayoffsetx", _fmt_xml_num(v.overlay_offset_x, 0.0)))
        attrs.append(("overlayoffsety", _fmt_xml_num(v.overlay_offset_y, 0.0)))
        attrs.append(("overlaybelow", "true" if v.overlay_below else "false"))
        attrs.append(("time", _fmt_xml_num(v.time, 0.8)))
        attrs.append(("delay", _fmt_xml_num(v.delay, 0.0)))
        attrs.append(("type", v.anim_type or "none"))
        attrs.append(("start", v.start or "none"))
        attrs.append(("rest", v.rest or "none"))
        attr_str = " ".join(f'{k}="{val}"' for k, val in attrs)
        lines.append(f"    <video {attr_str}/>")

    art_keys = sorted(
        spec.artworks.keys(),
        key=lambda k: int(k[7:]) if k.startswith("artwork") and k[7:].isdigit() else 999,
    )
    for key in art_keys:
        a = spec.artworks[key]
        attrs = [
            ("x", _fmt_xml_num(a.x, 960.0)),
            ("y", _fmt_xml_num(a.y, 540.0)),
        ]
        if a.w is not None:
            attrs.append(("w", _fmt_xml_num(a.w)))
        if a.h is not None:
            attrs.append(("h", _fmt_xml_num(a.h)))
        attrs.extend([
            ("r", _fmt_xml_num(a.r, 0.0)),
            ("time", _fmt_xml_num(a.time, 0.8)),
            ("delay", _fmt_xml_num(a.delay, 0.0)),
            ("type", a.anim_type or "none"),
            ("start", a.start or "none"),
            ("rest", a.rest or "none"),
        ])
        attr_str = " ".join(f'{k}="{val}"' for k, val in attrs)
        lines.append(f"    <{key} {attr_str}/>")

    lines.append("</Theme>")
    return "\n".join(lines) + "\n"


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
    spec.background_path = _find_file_ci(folder, ("Background",), (".png", ".jpg", ".jpeg", ".webp", ".swf"))
    for idx_bg in range(2, 10):
        extra_bg = _find_file_ci(folder, (f"Background{idx_bg}", f"background_{idx_bg}"), (".png", ".jpg", ".jpeg", ".webp", ".swf"))
        if extra_bg:
            spec.extra_background_paths.append(extra_bg)
    if spec.extra_background_paths and spec.reload_backgrounds_sec <= 0.0:
        spec.reload_backgrounds_sec = 3.5

    spec.background_video_path = _find_file_ci(
        folder, ("Background", "Bkg", "Bg_Video"), (".mp4", ".webm", ".mkv", ".avi", ".mov")
    )
    spec.video_overlay_path = _find_file_ci(folder, ("Video",), (".png", ".jpg", ".jpeg", ".webp", ".swf"))

    # Video snap propio del theme (excluyendo Background.mp4 si existe)
    bg_vid_norm = os.path.normcase(os.path.abspath(spec.background_video_path)) if spec.background_video_path else ""
    try:
        for e in folder.iterdir():
            if e.is_file() and e.suffix.lower() in (".mp4", ".mkv", ".avi", ".mov", ".webm", ".flv"):
                if bg_vid_norm and os.path.normcase(os.path.abspath(str(e))) == bg_vid_norm:
                    continue
                spec.theme_video_path = str(e)
                break
    except OSError:
        pass

    for key in spec.artworks:
        spec.artworks[key].image_path = _find_file_ci(folder, (key,), (".png", ".jpg", ".jpeg", ".webp", ".swf"))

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

            for ext in (".png", ".jpg", ".jpeg", ".webp", ".swf"):
                if f"background{ext}" in names:
                    spec.background_bytes = zf.read(names[f"background{ext}"])
                    break
            for idx_bg in range(2, 10):
                for ext in (".png", ".jpg", ".jpeg", ".webp", ".swf"):
                    k_bg = f"background{idx_bg}{ext}"
                    if k_bg in names:
                        spec.extra_background_bytes.append(zf.read(names[k_bg]))
                        break
            if spec.extra_background_bytes and spec.reload_backgrounds_sec <= 0.0:
                spec.reload_backgrounds_sec = 3.5
            for ext in (".png", ".jpg", ".jpeg", ".webp", ".swf"):
                if f"video{ext}" in names:
                    spec.video_overlay_bytes = zf.read(names[f"video{ext}"])
                    break
            for key in spec.artworks:
                for ext in (".png", ".jpg", ".jpeg", ".webp", ".swf"):
                    if f"{key}{ext}" in names:
                        spec.artworks[key].image_bytes = zf.read(names[f"{key}{ext}"])
                        break
            return spec
    except Exception:
        return None


class _SwfBitReader:
    """Lector de bits para cabeceras RECT, MATRIX y CXFORM de archivos SWF."""

    __slots__ = ("data", "byte_pos", "bit_pos")

    def __init__(self, data: bytes, offset: int = 0):
        self.data = data
        self.byte_pos = offset
        self.bit_pos = 0

    def align(self) -> None:
        if self.bit_pos != 0:
            self.bit_pos = 0
            self.byte_pos += 1

    def read_ub(self, n: int) -> int:
        if n <= 0:
            return 0
        val = 0
        d = self.data
        ln = len(d)
        for _ in range(n):
            if self.byte_pos >= ln:
                return val << 1
            bit = (d[self.byte_pos] >> (7 - self.bit_pos)) & 1
            val = (val << 1) | bit
            self.bit_pos += 1
            if self.bit_pos == 8:
                self.bit_pos = 0
                self.byte_pos += 1
        return val

    def read_sb(self, n: int) -> int:
        if n <= 0:
            return 0
        v = self.read_ub(n)
        if v & (1 << (n - 1)):
            v -= 1 << n
        return v

    def read_fb(self, n: int) -> float:
        return self.read_sb(n) / 65536.0

    def read_u8(self) -> int:
        self.align()
        if self.byte_pos >= len(self.data):
            return 0
        v = self.data[self.byte_pos]
        self.byte_pos += 1
        return v

    def read_u16(self) -> int:
        self.align()
        if self.byte_pos + 2 > len(self.data):
            return 0
        v = struct.unpack_from("<H", self.data, self.byte_pos)[0]
        self.byte_pos += 2
        return v

    def read_rect_px(self) -> tuple[float, float, float, float]:
        self.align()
        nb = self.read_ub(5)
        x0 = self.read_sb(nb) / 20.0
        x1 = self.read_sb(nb) / 20.0
        y0 = self.read_sb(nb) / 20.0
        y1 = self.read_sb(nb) / 20.0
        self.align()
        return (x0, y0, max(1.0, x1 - x0), max(1.0, y1 - y0))

    def read_matrix(self) -> tuple[float, float, float, float, float, float]:
        self.align()
        sx, sy = 1.0, 1.0
        if self.read_ub(1):
            nb = self.read_ub(5)
            sx = self.read_fb(nb)
            sy = self.read_fb(nb)
        r0, r1 = 0.0, 0.0
        if self.read_ub(1):
            nb = self.read_ub(5)
            r0 = self.read_fb(nb)
            r1 = self.read_fb(nb)
        nb_t = self.read_ub(5)
        tx = self.read_sb(nb_t) / 20.0
        ty = self.read_sb(nb_t) / 20.0
        self.align()
        return (sx, r0, r1, sy, tx, ty)

    def read_cxform_alpha(self, with_alpha: bool) -> float:
        self.align()
        has_add = self.read_ub(1)
        has_mult = self.read_ub(1)
        nb = self.read_ub(4)
        am = 256
        aa = 0
        if has_mult:
            _rm = self.read_sb(nb)
            _gm = self.read_sb(nb)
            _bm = self.read_sb(nb)
            if with_alpha:
                am = self.read_sb(nb)
        if has_add:
            _ra = self.read_sb(nb)
            _ga = self.read_sb(nb)
            _ba = self.read_sb(nb)
            if with_alpha:
                aa = self.read_sb(nb)
        self.align()
        return max(0.0, min(1.0, (am / 256.0) + (aa / 255.0)))

    def skip_c_string(self) -> None:
        self.align()
        while self.byte_pos < len(self.data):
            b = self.data[self.byte_pos]
            self.byte_pos += 1
            if b == 0:
                break


@dataclass
class _SwfShapeDef:
    bounds_px: tuple[float, float, float, float]
    bitmap_id: int = 0
    bitmap_matrix: tuple[float, float, float, float, float, float] = (1.0, 0.0, 0.0, 1.0, 0.0, 0.0)
    solid_rgba: tuple[int, int, int, int] | None = None


@dataclass
class _SwfPlacedEntry:
    char_id: int = 0
    matrix: tuple[float, float, float, float, float, float] = (1.0, 0.0, 0.0, 1.0, 0.0, 0.0)
    alpha: float = 1.0


def _decode_swf_lossless_tag(tag: int, payload: bytes):
    from PySide6.QtGui import QImage

    if len(payload) < 7:
        return 0, None
    cid, fmt, w, h = struct.unpack_from("<HBHH", payload, 0)
    if w <= 0 or h <= 0:
        return cid, None
    if fmt == 5:
        pixels = zlib.decompress(payload[7:])
        expected = w * h * 4
        if len(pixels) >= expected:
            buf = bytearray(expected)
            buf[0::4] = pixels[3:expected:4]  # B
            buf[1::4] = pixels[2:expected:4]  # G
            buf[2::4] = pixels[1:expected:4]  # R
            buf[3::4] = pixels[0:expected:4] if tag == 36 else (b"\xff" * (w * h))
            qfmt = QImage.Format.Format_ARGB32_Premultiplied if tag == 36 else QImage.Format.Format_ARGB32
            return cid, QImage(bytes(buf), w, h, w * 4, qfmt).copy()
    elif fmt == 3 and len(payload) >= 8:
        color_table_size = payload[7] + 1
        raw_decomp = zlib.decompress(payload[8:])
        bpp_pal = 4 if tag == 36 else 3
        pal_bytes = color_table_size * bpp_pal
        row_stride = (w + 3) & ~3
        if len(raw_decomp) >= pal_bytes + row_stride * h:
            pal = raw_decomp[:pal_bytes]
            idx_data = raw_decomp[pal_bytes:]
            buf = bytearray(w * h * 4)
            out_i = 0
            for y in range(h):
                row = idx_data[y * row_stride : y * row_stride + w]
                for cidx in row:
                    if cidx < color_table_size:
                        po = cidx * bpp_pal
                        r, g, b = pal[po], pal[po + 1], pal[po + 2]
                        a = pal[po + 3] if tag == 36 else 255
                    else:
                        r, g, b, a = 0, 0, 0, 0
                    buf[out_i] = b
                    buf[out_i + 1] = g
                    buf[out_i + 2] = r
                    buf[out_i + 3] = a
                    out_i += 4
            qfmt = QImage.Format.Format_ARGB32_Premultiplied if tag == 36 else QImage.Format.Format_ARGB32
            return cid, QImage(bytes(buf), w, h, w * 4, qfmt).copy()
    return cid, None


def _decode_swf_jpeg_tag(tag: int, payload: bytes, jpeg_tables: bytes):
    from PySide6.QtGui import QImage

    if len(payload) < 4:
        return 0, None
    cid = struct.unpack_from("<H", payload, 0)[0]
    alpha_raw = b""
    if tag in (35, 90) and len(payload) >= 6:
        off_add = 8 if tag == 90 else 6
        alpha_off = struct.unpack_from("<I", payload, 2)[0]
        jpg_data = payload[off_add : off_add + alpha_off]
        try:
            alpha_raw = zlib.decompress(payload[off_add + alpha_off :])
        except Exception:
            alpha_raw = b""
    else:
        jpg_data = payload[2:]
        if tag == 6 and jpeg_tables:
            jt = jpeg_tables[:-2] if jpeg_tables.endswith(b"\xff\xd9") else jpeg_tables
            jd = jpg_data[2:] if jpg_data.startswith(b"\xff\xd8") else jpg_data
            jpg_data = jt + jd

    if jpg_data.startswith(b"\xff\xd9\xff\xd8"):
        jpg_data = jpg_data[2:]
    img = QImage()
    if not img.loadFromData(jpg_data) or img.isNull():
        return cid, None
    if alpha_raw:
        rgba = img.convertToFormat(QImage.Format.Format_RGBA8888)
        w, h = rgba.width(), rgba.height()
        if len(alpha_raw) >= w * h:
            bpl = rgba.bytesPerLine()
            buf = bytearray(bytes(rgba.constBits())[: bpl * h])
            for y in range(h):
                ro = y * bpl
                ao = y * w
                buf[ro + 3 : ro + w * 4 : 4] = alpha_raw[ao : ao + w]
            return cid, QImage(bytes(buf), w, h, bpl, QImage.Format.Format_RGBA8888).convertToFormat(
                QImage.Format.Format_ARGB32_Premultiplied
            )
    return cid, img


def _parse_swf_shape_tag(tag: int, payload: bytes) -> tuple[int, _SwfShapeDef | None]:
    if len(payload) < 6:
        return 0, None
    try:
        br = _SwfBitReader(payload, 0)
        sid = br.read_u16()
        bounds = br.read_rect_px()
        if tag == 83:
            _edge_bounds = br.read_rect_px()
            _flags = br.read_u8()
        fcount = br.read_u8()
        if fcount == 0xFF and tag in (22, 32, 83):
            fcount = br.read_u16()
        best_bmp = 0
        best_mat = (1.0, 0.0, 0.0, 1.0, 0.0, 0.0)
        solid_col: tuple[int, int, int, int] | None = None
        has_rgba = tag in (32, 83)
        for _ in range(min(64, fcount)):
            ftype = br.read_u8()
            if ftype == 0x00:
                r, g, b = br.read_u8(), br.read_u8(), br.read_u8()
                a = br.read_u8() if has_rgba else 255
                if solid_col is None and a > 0:
                    solid_col = (r, g, b, a)
            elif ftype in (0x10, 0x12, 0x13):
                _gmat = br.read_matrix()
                br.align()
                _spread_interp = br.read_ub(4)
                ngrads = br.read_ub(4)
                br.align()
                for _g in range(ngrads):
                    _ratio = br.read_u8()
                    r, g, b = br.read_u8(), br.read_u8(), br.read_u8()
                    a = br.read_u8() if has_rgba else 255
                    if solid_col is None and a > 0:
                        solid_col = (r, g, b, a)
                if ftype == 0x13:
                    _focal = br.read_u16()
            elif ftype in (0x40, 0x41, 0x42, 0x43):
                bid = br.read_u16()
                bmat = br.read_matrix()
                if bid != 0xFFFF and best_bmp == 0:
                    # SWF bitmap matrix maps bitmap pixels -> twips (x20), normalizar escala a píxeles
                    best_bmp = bid
                    best_mat = (bmat[0] / 20.0, bmat[1] / 20.0, bmat[2] / 20.0, bmat[3] / 20.0, bmat[4], bmat[5])
        return sid, _SwfShapeDef(bounds_px=bounds, bitmap_id=best_bmp, bitmap_matrix=best_mat, solid_rgba=solid_col)
    except Exception:
        return 0, None


def _parse_swf_timeline_tags(raw_tags: bytes) -> tuple[list[dict[int, _SwfPlacedEntry]], dict[int, list[dict[int, _SwfPlacedEntry]]]]:
    """Extrae la lista de frames (DisplayList por ShowFrame) y sprites anidados (DefineSprite)."""
    dlist: dict[int, _SwfPlacedEntry] = {}
    frames: list[dict[int, _SwfPlacedEntry]] = []
    sprites: dict[int, list[dict[int, _SwfPlacedEntry]]] = {}

    idx = 0
    ln_total = len(raw_tags)
    while idx + 2 <= ln_total:
        tc = struct.unpack_from("<H", raw_tags, idx)[0]
        idx += 2
        tag = tc >> 6
        ln = tc & 0x3F
        if ln == 0x3F:
            if idx + 4 > ln_total:
                break
            ln = struct.unpack_from("<I", raw_tags, idx)[0]
            idx += 4
        payload = raw_tags[idx : idx + ln]
        idx += ln

        if tag == 0:
            break
        elif tag == 1:  # ShowFrame
            frames.append({d: _SwfPlacedEntry(e.char_id, e.matrix, e.alpha) for d, e in dlist.items()})
        elif tag == 39 and len(payload) >= 4:  # DefineSprite
            sp_id, _sp_fcnt = struct.unpack_from("<HH", payload, 0)
            sp_frames, _ = _parse_swf_timeline_tags(payload[4:])
            if sp_frames:
                sprites[sp_id] = sp_frames
        elif tag == 4 and len(payload) >= 5:  # PlaceObject (SWF 1-2)
            br = _SwfBitReader(payload, 0)
            cid = br.read_u16()
            depth = br.read_u16()
            mat = br.read_matrix()
            alpha = br.read_cxform_alpha(False) if br.byte_pos < len(payload) else 1.0
            dlist[depth] = _SwfPlacedEntry(cid, mat, alpha)
        elif tag in (26, 70) and len(payload) >= 3:  # PlaceObject2 / PlaceObject3
            br = _SwfBitReader(payload, 0)
            f1 = br.read_u8()
            _f2 = br.read_u8() if tag == 70 else 0
            depth = br.read_u16()
            if (tag == 70) and ((_f2 & 0x08) or ((_f2 & 0x10) and (f1 & 0x02))):
                br.skip_c_string()
            has_clip_actions = bool(f1 & 0x80)
            has_clip_depth = bool(f1 & 0x40)
            has_name = bool(f1 & 0x20)
            has_ratio = bool(f1 & 0x10)
            has_cxform = bool(f1 & 0x08)
            has_matrix = bool(f1 & 0x04)
            has_char = bool(f1 & 0x02)
            has_move = bool(f1 & 0x01)

            cur = dlist.get(depth)
            cid = cur.char_id if (cur and has_move) else 0
            mat = cur.matrix if cur else (1.0, 0.0, 0.0, 1.0, 0.0, 0.0)
            alpha = cur.alpha if cur else 1.0

            if has_char:
                cid = br.read_u16()
            if has_matrix:
                mat = br.read_matrix()
            if has_cxform:
                alpha = br.read_cxform_alpha(True)
            if has_ratio:
                _ = br.read_u16()
            if has_name:
                br.skip_c_string()
            if has_clip_depth:
                _ = br.read_u16()
            _ = has_clip_actions
            if cid > 0:
                dlist[depth] = _SwfPlacedEntry(cid, mat, alpha)
        elif tag == 5 and len(payload) >= 4:  # RemoveObject
            _, depth = struct.unpack_from("<HH", payload, 0)
            dlist.pop(depth, None)
        elif tag == 28 and len(payload) >= 2:  # RemoveObject2
            depth = struct.unpack_from("<H", payload, 0)[0]
            dlist.pop(depth, None)

    if not frames and dlist:
        frames.append(dict(dlist))
    return frames, sprites


class SwfAnimationClip:
    """
    Motor SWF ligero en Python puro para HyperSpin:
    soporta tanto bitmaps estáticos (0% CPU por cuadro) como líneas de tiempo animadas
    cuadro a cuadro (PlaceObject2/3, RemoveObject2, ShowFrame y MovieClips DefineSprite).
    """

    def __init__(
        self,
        stage_w: int,
        stage_h: int,
        fps: float,
        bitmaps: dict[int, Any],
        shapes: dict[int, _SwfShapeDef],
        frames: list[dict[int, _SwfPlacedEntry]],
        sprites: dict[int, list[dict[int, _SwfPlacedEntry]]],
    ):
        self.stage_w = max(1, int(stage_w))
        self.stage_h = max(1, int(stage_h))
        self.fps = max(1.0, min(120.0, float(fps or 24.0)))
        self.bitmaps = bitmaps
        self.shapes = shapes
        self.frames = frames
        self.sprites = sprites

        has_multi_sprite = any(len(sf) > 1 for sf in sprites.values())
        self.is_animated: bool = (len(frames) > 1 or has_multi_sprite) and bool(bitmaps or shapes)

        self._static_img = None
        self._cached_tick: int = -1
        self._cached_img = None
        self._cached_rev: int = 1

    @property
    def frame_count(self) -> int:
        return max(len(self.frames), max((len(sf) for sf in self.sprites.values()), default=0))

    def first_image(self):
        if self._static_img is not None:
            return self._static_img
        if not self.is_animated and len(self.bitmaps) == 1 and len(self.frames) <= 1:
            self._static_img = next(iter(self.bitmaps.values()))
            return self._static_img
        img, _ = self.render_frame(0.0)
        if not self.is_animated:
            self._static_img = img
        return img

    def _paint_display_list(self, painter, dlist: dict[int, _SwfPlacedEntry], tick: int, depth_guard: int = 0) -> None:
        if depth_guard > 6:
            return
        from PySide6.QtCore import QRectF
        from PySide6.QtGui import QColor, QTransform

        for depth in sorted(dlist.keys()):
            entry = dlist[depth]
            if entry.alpha <= 0.005:
                continue
            painter.save()
            painter.setOpacity(painter.opacity() * entry.alpha)
            m = entry.matrix
            painter.setTransform(QTransform(m[0], m[1], m[2], m[3], m[4], m[5]), True)

            cid = entry.char_id
            if cid in self.sprites:
                sp_frames = self.sprites[cid]
                if sp_frames:
                    sub_dl = sp_frames[tick % len(sp_frames)]
                    self._paint_display_list(painter, sub_dl, tick, depth_guard + 1)
            elif cid in self.shapes:
                sh = self.shapes[cid]
                bx, by, bw, bh = sh.bounds_px
                bmp = self.bitmaps.get(sh.bitmap_id) if sh.bitmap_id else None
                if bmp is not None and not bmp.isNull():
                    painter.drawImage(QRectF(bx, by, bw, bh), bmp, QRectF(bmp.rect()))
                elif sh.solid_rgba is not None:
                    r, g, b, a = sh.solid_rgba
                    painter.fillRect(QRectF(bx, by, bw, bh), QColor(r, g, b, a))
            elif cid in self.bitmaps:
                bmp = self.bitmaps[cid]
                if bmp is not None and not bmp.isNull():
                    painter.drawImage(0, 0, bmp)
            painter.restore()

    def render_frame(self, elapsed_s: float) -> tuple[Any, int]:
        """Retorna `(QImage, dynamic_rev)` del cuadro correspondiente a `elapsed_s`."""
        from PySide6.QtCore import Qt
        from PySide6.QtGui import QImage, QPainter

        if not self.is_animated:
            if self._static_img is None:
                if len(self.bitmaps) == 1 and len(self.frames) <= 1:
                    self._static_img = next(iter(self.bitmaps.values()))
                elif self.frames:
                    canvas = QImage(self.stage_w, self.stage_h, QImage.Format.Format_ARGB32_Premultiplied)
                    canvas.fill(Qt.GlobalColor.transparent)
                    p = QPainter(canvas)
                    p.setRenderHint(QPainter.RenderHint.Antialiasing, True)
                    p.setRenderHint(QPainter.RenderHint.SmoothPixmapTransform, True)
                    self._paint_display_list(p, self.frames[0], 0)
                    p.end()
                    self._static_img = canvas
                elif self.bitmaps:
                    self._static_img = next(iter(self.bitmaps.values()))
            return self._static_img, 0

        tick = int(max(0.0, float(elapsed_s)) * self.fps)
        if tick == self._cached_tick and self._cached_img is not None:
            return self._cached_img, self._cached_rev

        f_idx = tick % max(1, len(self.frames))
        dlist = self.frames[f_idx] if self.frames else {}
        canvas = QImage(self.stage_w, self.stage_h, QImage.Format.Format_ARGB32_Premultiplied)
        canvas.fill(Qt.GlobalColor.transparent)
        p = QPainter(canvas)
        p.setRenderHint(QPainter.RenderHint.Antialiasing, True)
        p.setRenderHint(QPainter.RenderHint.SmoothPixmapTransform, True)
        self._paint_display_list(p, dlist, tick)
        p.end()

        self._cached_tick = tick
        self._cached_img = canvas
        self._cached_rev += 1
        return canvas, self._cached_rev


_SWF_CLIP_CACHE: OrderedDict[int, SwfAnimationClip | None] = OrderedDict()
_SWF_CLIP_CACHE_MAX = 64


def _cache_swf_clip(cache_id: int, clip: SwfAnimationClip | None) -> SwfAnimationClip | None:
    _SWF_CLIP_CACHE[cache_id] = clip
    _SWF_CLIP_CACHE.move_to_end(cache_id)
    while len(_SWF_CLIP_CACHE) > _SWF_CLIP_CACHE_MAX:
        _SWF_CLIP_CACHE.popitem(last=False)
    return clip


def decode_swf_clip(raw: bytes) -> SwfAnimationClip | None:
    """Decodifica un archivo SWF completo (estático o animado cuadro a cuadro) en un SwfAnimationClip."""
    if not raw or len(raw) < 12 or raw[:3] not in (b"CWS", b"FWS"):
        return None
    cache_id = hash((len(raw), raw[:64], raw[-64:]))
    if cache_id in _SWF_CLIP_CACHE:
        _SWF_CLIP_CACHE.move_to_end(cache_id)
        return _SWF_CLIP_CACHE[cache_id]

    try:
        body = zlib.decompress(raw[8:]) if raw[:3] == b"CWS" else raw[8:]
        if not body or len(body) < 8:
            return None

        br = _SwfBitReader(body, 0)
        _sx, _sy, sw, sh = br.read_rect_px()
        if br.byte_pos + 4 > len(body):
            return None
        fps_fixed, _frame_cnt = struct.unpack_from("<HH", body, br.byte_pos)
        fps = (fps_fixed / 256.0) if fps_fixed > 0 else 24.0
        tags_offset = br.byte_pos + 4
        tags_raw = body[tags_offset:]

        bitmaps: dict[int, Any] = {}
        shapes: dict[int, _SwfShapeDef] = {}
        jpeg_tables = b""

        idx = 0
        ln_total = len(tags_raw)
        while idx + 2 <= ln_total:
            tc = struct.unpack_from("<H", tags_raw, idx)[0]
            idx += 2
            tag = tc >> 6
            ln = tc & 0x3F
            if ln == 0x3F:
                if idx + 4 > ln_total:
                    break
                ln = struct.unpack_from("<I", tags_raw, idx)[0]
                idx += 4
            payload = tags_raw[idx : idx + ln]
            idx += ln

            if tag == 0:
                break
            elif tag == 8:
                jpeg_tables = payload
            elif tag in (20, 36):
                cid, qimg = _decode_swf_lossless_tag(tag, payload)
                if qimg is not None and not qimg.isNull():
                    bitmaps[cid] = qimg
            elif tag in (6, 21, 35, 90):
                cid, qimg = _decode_swf_jpeg_tag(tag, payload, jpeg_tables)
                if qimg is not None and not qimg.isNull():
                    bitmaps[cid] = qimg
            elif tag in (2, 22, 32, 83):
                sid, sdef = _parse_swf_shape_tag(tag, payload)
                if sdef is not None:
                    shapes[sid] = sdef

        frames, sprites = _parse_swf_timeline_tags(tags_raw)
        if not bitmaps and not shapes:
            return _cache_swf_clip(cache_id, None)

        clip = SwfAnimationClip(
            stage_w=max(1, int(round(sw))),
            stage_h=max(1, int(round(sh))),
            fps=fps,
            bitmaps=bitmaps,
            shapes=shapes,
            frames=frames,
            sprites=sprites,
        )
        return _cache_swf_clip(cache_id, clip)
    except Exception:
        return _cache_swf_clip(cache_id, None)


def decode_swf_image(raw: bytes):
    """
    Extrae el primer cuadro rasterizado de un archivo SWF (estático o animado)
    y retorna un QImage (o None si no contiene gráficos decodificables).
    """
    clip = decode_swf_clip(raw)
    return clip.first_image() if clip is not None else None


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
        cached_stamp, src_kind, src_target, cached_spec = _THEME_CACHE[cache_key]
        if src_kind == "folder":
            cur_stamp = _compute_folder_stamp(src_target)
        elif src_kind == "zip":
            cur_stamp = _compute_zip_stamp(src_target)
        else:
            cur_stamp = _compute_root_stamp(src_target)
        if cur_stamp is not None and cur_stamp == cached_stamp:
            _THEME_CACHE.move_to_end(cache_key)
            return cached_spec

    root = Path(root_str)
    candidates: list[str] = []
    if rom_name:
        candidates.append(rom_name)
    candidates.append("Default")
    if list_name and list_name not in candidates:
        candidates.append(list_name)

    resolved: HyperSpinThemeSpec | None = None
    src_kind = "root"
    src_target = root_str
    for cand in candidates:
        sub = root / cand
        if sub.is_dir():
            resolved = _load_theme_from_folder(sub)
            if resolved:
                src_kind = "folder"
                src_target = str(sub)
                break
        zpath = root / f"{cand}.zip"
        if zpath.is_file():
            resolved = _load_theme_from_zip(zpath)
            if resolved:
                src_kind = "zip"
                src_target = str(zpath)
                break

    if resolved is None:
        resolved = _load_theme_from_folder(root)
        if resolved is not None:
            src_kind = "folder"
            src_target = str(root)

    if src_kind == "folder":
        stamp: Any = _compute_folder_stamp(src_target)
    elif src_kind == "zip":
        stamp = _compute_zip_stamp(src_target)
    else:
        stamp = _compute_root_stamp(src_target)

    _THEME_CACHE[cache_key] = (stamp, src_kind, src_target, resolved)
    _THEME_CACHE.move_to_end(cache_key)
    while len(_THEME_CACHE) > _THEME_CACHE_MAX:
        _THEME_CACHE.popitem(last=False)
    return resolved


def load_hyperspin_theme_folder(folder: str | Path) -> HyperSpinThemeSpec | None:
    """Carga directamente una carpeta de Theme HyperSpin (sin pasar por caché de lista)."""
    p = Path(folder)
    if not p.is_dir():
        return None
    return _load_theme_from_folder(p)


def create_default_hyperspin_theme(folder: str | Path) -> HyperSpinThemeSpec:
    """
    Crea un Theme.xml base 1920x1080 dentro de `folder` detectando automáticamente
    los archivos Artwork1..N existentes en la carpeta, lo guarda en disco y lo retorna.
    """
    target = Path(folder)
    target.mkdir(parents=True, exist_ok=True)

    spec = HyperSpinThemeSpec(
        source_path=str(target),
        is_zip=False,
        base_w=PN_BASE_W,
        base_h=PN_BASE_H,
        size_scale=1.0,
        video=HyperSpinLayerSpec(
            tag="video",
            x=960.0,
            y=540.0,
            w=780.0,
            h=585.0,
            r=0.0,
            below=False,
            overlay_below=False,
            time=0.8,
            delay=0.0,
            anim_type="fade",
            start="none",
            rest="none",
        ),
    )

    for idx in range(1, 17):
        key = f"artwork{idx}"
        hit = _find_file_ci(target, (key,), (".png", ".jpg", ".jpeg", ".webp", ".swf"))
        if hit:
            spec.artworks[key] = HyperSpinLayerSpec(
                tag=key,
                x=960.0,
                y=540.0,
                w=None,
                h=None,
                r=0.0,
                time=0.8,
                delay=round(0.1 * idx, 2),
                anim_type="ease",
                start="none",
                rest="none",
                image_path=hit,
            )

    xml_path = target / "Theme.xml"
    xml_path.write_text(serialize_hyperspin_xml(spec), encoding="utf-8")
    clear_hyperspin_theme_cache()
    loaded = _load_theme_from_folder(target)
    return loaded if loaded is not None else spec
