"""PlayNexus Art Studio — Motor de composición, perspectiva, estilos de capa, tipografía y generación en lote.

Permite definir templates reutilizables (.pnart en JSON) con:
- Zonas dinámicas deformables (vectores poligonales de N esquinas con homografía 3D y redondeo por esquina, y discos con perforación central).
- Capas estáticas de imagen / stickers ilimitadas (sombras, reflejos plásticos, marcos, logos).
- Capas de texto artístico y metadatos dinámicos ({title}, {year}, {manufacturer}, etc.) con contorno, degradado y perspectiva 3D.
- Estilos de capa no destructivos (Sombra paralela, Trazo exterior, Resplandor exterior) y ajustes de color/desenfoque.
- Varita mágica (auto-detección de huecos transparentes o de color uniforme con ajuste trapezoidal de 4 esquinas).
- Auto-Trim de márgenes transparentes y exportación individual o masiva conectada a carpetas o Listas de PlayNexus.
"""

from __future__ import annotations

from collections import deque
import json
import math
import os
import threading
import uuid
from dataclasses import asdict, dataclass, field
from pathlib import Path
from typing import Any, Callable, Mapping, Optional, Sequence

from PySide6.QtCore import QPointF, QRect, QRectF, Qt
from PySide6.QtGui import (
    QColor,
    QFont,
    QFontDatabase,
    QFontMetricsF,
    QImage,
    QLinearGradient,
    QPainter,
    QPainterPath,
    QPen,
    QPolygonF,
    QTransform,
)

from playnexus.i18n import tr
from playnexus.services.library import format_game_template


VALID_SHAPES = ("vector", "disc", "sticker", "text")
VALID_FIT_MODES = ("cover", "contain", "stretch")
VALID_BLEND_MODES = (
    "normal",
    "multiply",
    "screen",
    "overlay",
    "soft_light",
    "hard_light",
    "plus",
    "darken",
    "lighten",
)

CANVAS_PRESETS: tuple[tuple[str, int, int], ...] = (
    ("cd_disc", 1000, 1000),
    ("box3d_v", 900, 1260),
    ("box3d_h", 1260, 900),
    ("cartridge", 800, 900),
    ("wheel_logo", 800, 350),
    ("bezel_fhd", 1920, 1080),
    ("flyer_poster", 1080, 1520),
)

_CUSTOM_FONT_CACHE: dict[str, str] = {}


def load_custom_font_family(font_file: str) -> str:
    """Registra un archivo .ttf/.otf en QFontDatabase (con caché) y retorna su familia principal."""
    if not font_file or not os.path.isfile(font_file):
        return ""
    norm = os.path.normcase(os.path.abspath(font_file))
    if norm in _CUSTOM_FONT_CACHE:
        return _CUSTOM_FONT_CACHE[norm]
    fid = QFontDatabase.addApplicationFont(font_file)
    if fid >= 0:
        fams = QFontDatabase.applicationFontFamilies(fid)
        if fams:
            _CUSTOM_FONT_CACHE[norm] = fams[0]
            return fams[0]
    return ""


def shape_display_name(shape: str) -> str:
    """Nombre legible traducido para mostrar en la interfaz."""
    if shape == "disc":
        return tr("art_studio.shape.disc", "Disc")
    if shape == "sticker":
        return tr("art_studio.shape.sticker", "Image / Overlay")
    if shape == "text":
        return tr("art_studio.shape.text", "Text")
    return tr("art_studio.shape.vector", "Vector")


def composition_mode_for_blend(blend_mode: str) -> QPainter.CompositionMode:
    """Mapea el nombre de modo de fusión a QPainter.CompositionMode."""
    b = (blend_mode or "normal").strip().lower()
    mapping = {
        "multiply": QPainter.CompositionMode.CompositionMode_Multiply,
        "screen": QPainter.CompositionMode.CompositionMode_Screen,
        "overlay": QPainter.CompositionMode.CompositionMode_Overlay,
        "soft_light": QPainter.CompositionMode.CompositionMode_SoftLight,
        "hard_light": QPainter.CompositionMode.CompositionMode_HardLight,
        "plus": QPainter.CompositionMode.CompositionMode_Plus,
        "darken": QPainter.CompositionMode.CompositionMode_Darken,
        "lighten": QPainter.CompositionMode.CompositionMode_Lighten,
    }
    return mapping.get(b, QPainter.CompositionMode.CompositionMode_SourceOver)


_composition_mode = composition_mode_for_blend


@dataclass
class SlotSubImage:
    """Imagen individual apilada dentro de un mismo vector o disco (comparte recorte y perspectiva 3D)."""

    id: str = field(default_factory=lambda: uuid.uuid4().hex[:8])
    name: str = ""
    image_path: str = ""
    visible: bool = True
    opacity: float = 1.0
    blend_mode: str = "normal"
    fit_mode: str = "cover"
    inner_zoom: float = 1.0
    inner_offset_x: float = 0.0
    inner_offset_y: float = 0.0
    inner_rotation: float = 0.0
    flip_h: bool = False
    flip_v: bool = False

    # Efectos individuales de resplandor (interno y externo) por imagen
    inner_glow_enabled: bool = False
    inner_glow_color: str = "#000000"
    inner_glow_opacity: float = 0.85
    inner_glow_blur: float = 24.0
    inner_glow_choke: float = 0.35
    inner_glow_blend_mode: str = "normal"

    glow_enabled: bool = False
    glow_color: str = "#38BDF8"
    glow_opacity: float = 0.85
    glow_blur: float = 24.0
    glow_choke: float = 0.35

    def clone(self) -> "SlotSubImage":
        return SlotSubImage.from_dict(self.to_dict())

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)

    @classmethod
    def from_dict(cls, data: Mapping[str, Any]) -> "SlotSubImage":
        valid_fields = {f.name for f in cls.__dataclass_fields__.values()}
        filtered = {k: v for k, v in dict(data).items() if k in valid_fields}
        return cls(**filtered)


@dataclass
class ArtSlot:
    """Capa o zona dentro de un template de Art Studio (vector, disc, sticker o text)."""

    id: str = field(default_factory=lambda: uuid.uuid4().hex[:8])
    name: str = "Vector 1"
    shape: str = "vector"
    # vector / sticker / text: [[x0,y0], [x1,y1], ...] (con 4 esquinas aplica homografía 3D)
    # disc: [[cx, cy]]
    points: list[list[float]] = field(
        default_factory=lambda: [[100.0, 100.0], [500.0, 100.0], [500.0, 600.0], [100.0, 600.0]]
    )
    outer_radius: float = 250.0
    inner_radius: float = 45.0
    corner_radius: float = 0.0
    corner_radii: list[float] = field(default_factory=lambda: [0.0, 0.0, 0.0, 0.0])
    uniform_corners: bool = True

    # Reencuadre y orientación interna
    fit_mode: str = "cover"
    inner_zoom: float = 1.0
    inner_offset_x: float = 0.0
    inner_offset_y: float = 0.0
    inner_rotation: float = 0.0
    flip_h: bool = False
    flip_v: bool = False

    # Estado de capa y composición
    z_index: int = 0
    visible: bool = True
    opacity: float = 1.0
    blend_mode: str = "normal"
    use_template_alpha_mask: bool = False
    locked: bool = False

    # Rutas de medios y binding por defecto para generación en lote con Listas
    sample_image_path: str = ""
    sticker_image_path: str = ""
    media_binding: str = ""  # '', 'boxart', 'snap', 'titles', 'flyer', 'wheel', 'cartart', 'marquee', 'cabinet'
    sub_images: list[SlotSubImage] = field(default_factory=list)

    # Propiedades exclusivas de capa de Texto (shape == "text")
    text_content: str = "{title}"
    font_family: str = "Segoe UI"
    font_file: str = ""
    font_size: int = 64
    font_bold: bool = True
    font_italic: bool = False
    text_align: str = "center"  # 'left', 'center', 'right'
    text_color: str = "#FFFFFF"
    text_gradient_enabled: bool = False
    text_color2: str = "#38BDF8"
    text_outline_width: float = 4.0
    text_outline_color: str = "#0F172A"

    # Ajustes de color y desenfoque no destructivos
    adj_brightness: float = 0.0   # -100..+100
    adj_contrast: float = 0.0     # -100..+100
    adj_saturation: float = 0.0   # -100..+100
    adj_blur: float = 0.0         # 0..40 px

    # Estilos de capa (Sombra paralela, Trazo exterior, Resplandor exterior)
    shadow_enabled: bool = False
    shadow_color: str = "#000000"
    shadow_opacity: float = 0.70
    shadow_offset_x: float = 8.0
    shadow_offset_y: float = 10.0
    shadow_blur: float = 16.0

    stroke_enabled: bool = False
    stroke_color: str = "#FFFFFF"
    stroke_width: float = 4.0
    stroke_opacity: float = 1.0

    glow_enabled: bool = False
    glow_color: str = "#38BDF8"
    glow_opacity: float = 0.85
    glow_blur: float = 24.0
    glow_choke: float = 0.35

    inner_glow_enabled: bool = False
    inner_glow_color: str = "#000000"
    inner_glow_opacity: float = 0.85
    inner_glow_blur: float = 24.0
    inner_glow_choke: float = 0.35
    inner_glow_blend_mode: str = "normal"

    @property
    def is_media_zone(self) -> bool:
        """Indica si la capa es una zona dinámica alimentable con imágenes por juego."""
        return self.shape in ("vector", "disc")

    def has_any_style_or_adjustment(self) -> bool:
        return bool(
            self.shadow_enabled
            or self.stroke_enabled
            or self.glow_enabled
            or self.inner_glow_enabled
            or abs(self.adj_brightness) > 0.1
            or abs(self.adj_contrast) > 0.1
            or abs(self.adj_saturation) > 0.1
            or self.adj_blur > 0.1
        )

    def bounding_rect(self) -> QRectF:
        """Retorna el rectángulo envolvente de la capa en coordenadas de lienzo."""
        if self.shape == "disc" and self.points:
            cx, cy = float(self.points[0][0]), float(self.points[0][1])
            r = max(4.0, float(self.outer_radius))
            return QRectF(cx - r, cy - r, r * 2.0, r * 2.0)
        if not self.points:
            return QRectF(0.0, 0.0, 100.0, 100.0)
        xs = [float(p[0]) for p in self.points]
        ys = [float(p[1]) for p in self.points]
        min_x, max_x = min(xs), max(xs)
        min_y, max_y = min(ys), max(ys)
        return QRectF(min_x, min_y, max(4.0, max_x - min_x), max(4.0, max_y - min_y))

    def ensure_corner_radii(self) -> list[float]:
        """Sincroniza la longitud de corner_radii con la cantidad de esquinas."""
        n = len(self.points)
        default_r = max(0.0, float(self.corner_radius))
        if not isinstance(self.corner_radii, list):
            self.corner_radii = [default_r] * n
        else:
            self.corner_radii = [max(0.0, float(r)) for r in self.corner_radii]
            if len(self.corner_radii) < n:
                fill_r = self.corner_radii[0] if (self.uniform_corners and self.corner_radii) else default_r
                self.corner_radii.extend([fill_r] * (n - len(self.corner_radii)))
            elif len(self.corner_radii) > n:
                self.corner_radii = self.corner_radii[:n]
        if self.uniform_corners and self.corner_radii:
            common = max(0.0, float(self.corner_radii[0]))
            self.corner_radius = common
            self.corner_radii = [common] * n
        return self.corner_radii

    def set_vertex_count(self, count: int) -> None:
        """Ajusta la cantidad de esquinas del vector preservando la forma existente."""
        if self.shape != "vector":
            return
        target = max(3, int(count))
        self.ensure_corner_radii()
        while len(self.points) < 3:
            self.points.append([100.0 + len(self.points) * 120.0, 100.0])
            self.corner_radii.append(max(0.0, float(self.corner_radius)))

        while len(self.points) < target:
            n = len(self.points)
            best_idx = 0
            best_len = -1.0
            for i in range(n):
                p0 = self.points[i]
                p1 = self.points[(i + 1) % n]
                d = math.hypot(p1[0] - p0[0], p1[1] - p0[1])
                if d > best_len:
                    best_len = d
                    best_idx = i
            p0 = self.points[best_idx]
            p1 = self.points[(best_idx + 1) % n]
            mid = [round((p0[0] + p1[0]) * 0.5, 1), round((p0[1] + p1[1]) * 0.5, 1)]
            new_r = (
                max(0.0, float(self.corner_radius))
                if self.uniform_corners
                else round((self.corner_radii[best_idx] + self.corner_radii[(best_idx + 1) % n]) * 0.5, 1)
            )
            self.points.insert(best_idx + 1, mid)
            self.corner_radii.insert(best_idx + 1, new_r)

        if len(self.points) > target:
            self.points = self.points[:target]
            self.corner_radii = self.corner_radii[:target]
        self.ensure_corner_radii()

    def clone_with_new_id(self, offset_px: float = 20.0) -> "ArtSlot":
        """Crea un duplicado independiente de la capa desplazado ligeramente."""
        data = self.to_dict()
        data["id"] = uuid.uuid4().hex[:8]
        data["name"] = f"{self.name} (2)"
        if data.get("points"):
            data["points"] = [[round(float(p[0]) + offset_px, 1), round(float(p[1]) + offset_px, 1)] for p in data["points"]]
        return ArtSlot.from_dict(data)

    def to_dict(self) -> dict:
        self.ensure_corner_radii()
        return asdict(self)

    @classmethod
    def from_dict(cls, data: dict) -> "ArtSlot":
        raw = dict(data)
        raw_shape = str(raw.get("shape", "vector"))
        if raw_shape == "quad":
            raw["shape"] = "vector"
            if "corner_radii" not in raw:
                pts = raw.get("points") or []
                raw["corner_radii"] = [0.0] * len(pts)
                raw["corner_radius"] = 0.0
        elif raw_shape == "rounded_rect":
            pts = raw.get("points") or [[100.0, 100.0], [500.0, 500.0]]
            if len(pts) >= 2:
                x0, y0 = float(pts[0][0]), float(pts[0][1])
                x1, y1 = float(pts[1][0]), float(pts[1][1])
                lx0, lx1 = min(x0, x1), max(x0, x1)
                ly0, ly1 = min(y0, y1), max(y0, y1)
                pts4 = [[lx0, ly0], [lx1, ly0], [lx1, ly1], [lx0, ly1]]
            else:
                pts4 = [[100.0, 100.0], [500.0, 100.0], [500.0, 500.0], [100.0, 500.0]]
            cr = max(0.0, float(raw.get("corner_radius", 24.0)))
            raw["shape"] = "vector"
            raw["points"] = pts4
            raw["corner_radius"] = cr
            raw["corner_radii"] = [cr, cr, cr, cr]
            raw["uniform_corners"] = True

        raw_subs = raw.pop("sub_images", None)
        valid_fields = {f.name for f in cls.__dataclass_fields__.values()}
        filtered = {k: v for k, v in raw.items() if k in valid_fields}
        slot = cls(**filtered)
        if isinstance(raw_subs, list):
            slot.sub_images = [
                SlotSubImage.from_dict(item)
                for item in raw_subs
                if isinstance(item, Mapping)
            ]
        slot.ensure_corner_radii()
        return slot


@dataclass
class ArtTemplate:
    """Proyecto / Template reutilizable de Art Studio (.pnart)."""

    name: str = "Nuevo Template"
    canvas_width: int = 1000
    canvas_height: int = 1000
    background_color: str = ""  # '' = transparente, '#RRGGBB' = color sólido
    auto_trim: bool = False
    template_image_path: str = ""
    template_z_index: int = 10
    template_opacity: float = 1.0
    template_blend_mode: str = "normal"
    template_visible: bool = True
    slots: list[ArtSlot] = field(default_factory=list)

    def to_dict(self) -> dict:
        return {
            "name": self.name,
            "canvas_width": int(self.canvas_width),
            "canvas_height": int(self.canvas_height),
            "background_color": self.background_color,
            "auto_trim": bool(self.auto_trim),
            "template_image_path": self.template_image_path,
            "template_z_index": int(self.template_z_index),
            "template_opacity": float(self.template_opacity),
            "template_blend_mode": self.template_blend_mode,
            "template_visible": bool(self.template_visible),
            "slots": [s.to_dict() for s in self.slots],
        }

    @classmethod
    def from_dict(cls, data: dict) -> "ArtTemplate":
        slots_raw = data.get("slots", [])
        slots = [ArtSlot.from_dict(s) for s in slots_raw if isinstance(s, dict)]
        return cls(
            name=str(data.get("name", "Nuevo Template")),
            canvas_width=max(1, int(data.get("canvas_width", 1000))),
            canvas_height=max(1, int(data.get("canvas_height", 1000))),
            background_color=str(data.get("background_color", "")),
            auto_trim=bool(data.get("auto_trim", False)),
            template_image_path=str(data.get("template_image_path", "")),
            template_z_index=int(data.get("template_z_index", 10)),
            template_opacity=float(data.get("template_opacity", 1.0)),
            template_blend_mode=str(data.get("template_blend_mode", "normal")),
            template_visible=bool(data.get("template_visible", True)),
            slots=slots,
        )

    def save_json(self, path: str | Path) -> Path:
        out_path = Path(path)
        out_path.parent.mkdir(parents=True, exist_ok=True)
        out_path.write_text(json.dumps(self.to_dict(), indent=2, ensure_ascii=False), encoding="utf-8")
        return out_path

    @classmethod
    def load_json(cls, path: str | Path) -> "ArtTemplate":
        p = Path(path)
        data = json.loads(p.read_text(encoding="utf-8"))
        tpl = cls.from_dict(data)
        base_dir = p.parent
        # Resolver rutas relativas o movidas dentro de la carpeta del .pnart
        if tpl.template_image_path and not os.path.isfile(tpl.template_image_path):
            cand = base_dir / Path(tpl.template_image_path).name
            if cand.is_file():
                tpl.template_image_path = str(cand)
        for s in tpl.slots:
            if s.sticker_image_path and not os.path.isfile(s.sticker_image_path):
                cand_s = base_dir / Path(s.sticker_image_path).name
                if cand_s.is_file():
                    s.sticker_image_path = str(cand_s)
            if s.sample_image_path and not os.path.isfile(s.sample_image_path):
                cand_m = base_dir / Path(s.sample_image_path).name
                if cand_m.is_file():
                    s.sample_image_path = str(cand_m)
            for sub in s.sub_images:
                if sub.image_path and not os.path.isfile(sub.image_path):
                    cand_sub = base_dir / Path(sub.image_path).name
                    if cand_sub.is_file():
                        sub.image_path = str(cand_sub)
        return tpl


def _solve_8x8(matrix: list[list[float]], rhs: list[float]) -> tuple[float, ...]:
    """Resuelve un sistema lineal 8x8 por eliminación gaussiana con pivoteo parcial."""
    n = len(rhs)
    aug = [row[:] + [rhs[i]] for i, row in enumerate(matrix)]
    for col in range(n):
        pivot = max(range(col, n), key=lambda r: abs(aug[r][col]))
        aug[col], aug[pivot] = aug[pivot], aug[col]
        div = aug[col][col]
        if abs(div) < 1e-12:
            raise ValueError("Matriz singular al calcular homografía")
        for j in range(col, n + 1):
            aug[col][j] /= div
        for r in range(n):
            if r != col and aug[r][col] != 0.0:
                factor = aug[r][col]
                for j in range(col, n + 1):
                    aug[r][j] -= factor * aug[col][j]
    return tuple(aug[i][n] for i in range(n))


def compute_perspective_coeffs(
    src_pts: Sequence[Sequence[float]],
    dst_pts: Sequence[Sequence[float]],
) -> tuple[float, ...]:
    """Calcula los 8 coeficientes de homografía inversa dst -> src."""
    matrix: list[list[float]] = []
    rhs: list[float] = []
    for (sx, sy), (dx, dy) in zip(src_pts, dst_pts):
        matrix.append([dx, dy, 1.0, 0.0, 0.0, 0.0, -sx * dx, -sx * dy])
        matrix.append([0.0, 0.0, 0.0, dx, dy, 1.0, -sy * dx, -sy * dy])
        rhs.append(float(sx))
        rhs.append(float(sy))
    return _solve_8x8(matrix, rhs)


# ----------------------------------------------------------------------
# Procesamiento de Imagen C++/Qt Thread-Safe (Blur, Ajustes, Trim, Varita)
# ----------------------------------------------------------------------
def blur_qimage(src: QImage, radius: float) -> QImage:
    """Desenfoque gaussiano multi-escala real (3 pasadas separables) 100% thread-safe sobre QImage."""
    r = float(radius)
    if src.isNull() or r <= 0.35:
        return src
    w, h = src.width(), src.height()
    if w <= 1 or h <= 1:
        return src

    base = src.convertToFormat(QImage.Format.Format_ARGB32_Premultiplied)
    # Reducir proporcionalmente al radio (sin tope artificial bajo) para que r px sea el radio real visible
    ds = max(1.0, min(64.0, r / 3.0))
    dw = max(4, int(round(w / ds)))
    dh = max(4, int(round(h / ds)))
    eff_ds_x = float(w) / float(dw)
    eff_ds_y = float(h) / float(dh)
    step_x = max(1.0, min(3.0, (r / max(1.0, eff_ds_x)) * 0.48))
    step_y = max(1.0, min(3.0, (r / max(1.0, eff_ds_y)) * 0.48))

    work = base.scaled(dw, dh, Qt.AspectRatioMode.IgnoreAspectRatio, Qt.TransformationMode.SmoothTransformation)

    # 3 pasadas binomiales separables (H + V) => aproximación Gaussiana suave y fiel al radio
    for _ in range(3):
        tmp = QImage(dw, dh, QImage.Format.Format_ARGB32_Premultiplied)
        tmp.fill(Qt.GlobalColor.transparent)
        ph = QPainter(tmp)
        ph.setRenderHint(QPainter.RenderHint.SmoothPixmapTransform, True)
        for ox, weight in ((-step_x, 0.25), (0.0, 0.50), (step_x, 0.25)):
            ph.setOpacity(weight)
            ph.drawImage(QPointF(ox, 0.0), work)
        ph.end()

        nxt = QImage(dw, dh, QImage.Format.Format_ARGB32_Premultiplied)
        nxt.fill(Qt.GlobalColor.transparent)
        pv = QPainter(nxt)
        pv.setRenderHint(QPainter.RenderHint.SmoothPixmapTransform, True)
        for oy, weight in ((-step_y, 0.25), (0.0, 0.50), (step_y, 0.25)):
            pv.setOpacity(weight)
            pv.drawImage(QPointF(0.0, oy), tmp)
        pv.end()
        work = nxt

    return work.scaled(w, h, Qt.AspectRatioMode.IgnoreAspectRatio, Qt.TransformationMode.SmoothTransformation)


def _shape_glow_alpha(blurred: QImage, color: QColor, choke: float = 0.0, edge_gain: float = 2.0) -> QImage:
    """Remapea el alfa difuminado con curva de choke/intensidad estilo Photoshop y tiñe con color puro."""
    if blurred.isNull():
        return blurred
    w, h = blurred.width(), blurred.height()
    ch = max(0.0, min(0.95, float(choke)))
    gain = float(edge_gain) * (1.0 + ch * 4.5)
    lut = bytes(max(0, min(255, int(round(i * gain)))) for i in range(256))

    alpha_img = blurred.convertToFormat(QImage.Format.Format_Alpha8)
    bpl = alpha_img.bytesPerLine()
    mapped = bytes(alpha_img.constBits())[: bpl * h].translate(lut)
    alpha_shaped = QImage(mapped, w, h, bpl, QImage.Format.Format_Alpha8).copy()

    col = QColor(color)
    if not col.isValid():
        col = QColor("#38BDF8")
    col.setAlpha(255)

    out = QImage(w, h, QImage.Format.Format_ARGB32_Premultiplied)
    out.fill(col)
    p = QPainter(out)
    p.setCompositionMode(QPainter.CompositionMode.CompositionMode_DestinationIn)
    p.drawImage(0, 0, alpha_shaped)
    p.end()
    return out


def tint_alpha_silhouette(layer: QImage, color: QColor) -> QImage:
    """Genera una silueta coloreada respetando exactamente el canal alfa de `layer`."""
    sil = layer.convertToFormat(QImage.Format.Format_ARGB32_Premultiplied)
    p = QPainter(sil)
    p.setCompositionMode(QPainter.CompositionMode.CompositionMode_SourceIn)
    p.fillRect(sil.rect(), color)
    p.end()
    return sil


def apply_image_adjustments(
    src: QImage,
    brightness: float = 0.0,
    contrast: float = 0.0,
    saturation: float = 0.0,
    blur_radius: float = 0.0,
) -> QImage:
    """Aplica brillo, contraste, saturación y desenfoque en ~1-2 ms usando LUT C + QPainter."""
    if src.isNull():
        return src
    has_bc = abs(brightness) > 0.2 or abs(contrast) > 0.2
    has_sat = abs(saturation) > 0.2
    has_blur = blur_radius > 0.35
    if not (has_bc or has_sat or has_blur):
        return src

    out = src.convertToFormat(QImage.Format.Format_RGBA8888)
    w, h = out.width(), out.height()

    if has_bc:
        b_off = (float(brightness) / 100.0) * 180.0
        c_norm = max(-98.0, min(98.0, float(contrast)))
        c_fac = (100.0 + c_norm) / max(2.0, 100.0 - c_norm) if c_norm >= 0 else (100.0 + c_norm) / 100.0
        lut = bytes(
            max(0, min(255, int(round((i - 128.0) * c_fac + 128.0 + b_off))))
            for i in range(256)
        )
        bpl = out.bytesPerLine()
        total_bytes = bpl * h
        translated = bytes(out.constBits())[:total_bytes].translate(lut)
        rgb_img = QImage(translated, w, h, bpl, QImage.Format.Format_RGBA8888).copy()
        # Restaurar alfa exacto original vía DestinationIn
        pa = QPainter(rgb_img)
        pa.setCompositionMode(QPainter.CompositionMode.CompositionMode_DestinationIn)
        pa.drawImage(0, 0, out)
        pa.end()
        out = rgb_img

    if has_sat:
        gray = out.convertToFormat(QImage.Format.Format_Grayscale8).convertToFormat(QImage.Format.Format_RGBA8888)
        if saturation < 0:
            # Mezclar con luminancia pura preservando alfa
            work = out.convertToFormat(QImage.Format.Format_ARGB32_Premultiplied)
            ps = QPainter(work)
            ps.setCompositionMode(QPainter.CompositionMode.CompositionMode_SourceAtop)
            ps.setOpacity(min(1.0, abs(float(saturation)) / 100.0))
            ps.drawImage(0, 0, gray)
            ps.end()
            out = work
        else:
            # Realce de saturación vibrance: out + factor * (out - gray)
            boost = min(1.5, float(saturation) / 85.0)
            work = out.convertToFormat(QImage.Format.Format_ARGB32_Premultiplied)
            # 1) croma positivo (out - gray) con CompositionMode_Plus tras restar
            # Usando Overlay suave + diferencia cromática
            diff_pos = out.convertToFormat(QImage.Format.Format_ARGB32_Premultiplied)
            # Extraer exceso de color sobre gris mediante LUT diferencial rápido o mezcla Overlay + Screen controlada
            ps = QPainter(work)
            ps.setCompositionMode(QPainter.CompositionMode.CompositionMode_Overlay)
            ps.setOpacity(min(0.65, boost * 0.45))
            ps.drawImage(0, 0, diff_pos)
            # Restaurar luminancia para que Overlay no altere contraste sino solo croma
            ps.setCompositionMode(QPainter.CompositionMode.CompositionMode_DestinationIn)
            ps.setOpacity(1.0)
            ps.drawImage(0, 0, out)
            ps.end()
            out = work

    if has_blur:
        out = blur_qimage(out, blur_radius)

    return out


def auto_trim_qimage(img: QImage, alpha_threshold: int = 4, padding: int = 0) -> QImage:
    """Recorta en <1 ms los bordes transparentes exteriores de un QImage."""
    if img.isNull():
        return img
    w, h = img.width(), img.height()
    if w <= 1 or h <= 1:
        return img

    alpha_img = img.convertToFormat(QImage.Format.Format_Alpha8)
    bpl = alpha_img.bytesPerLine()
    lut = bytes(0 if i <= alpha_threshold else 1 for i in range(256))
    buf = bytes(alpha_img.constBits())[: bpl * h].translate(lut)
    zero_row = b"\x00" * w

    top = -1
    for y in range(h):
        off = y * bpl
        if buf[off : off + w] != zero_row:
            top = y
            break
    if top < 0:
        return img

    bottom = top
    for y in range(h - 1, top - 1, -1):
        off = y * bpl
        if buf[off : off + w] != zero_row:
            bottom = y
            break

    acc = 0
    for y in range(top, bottom + 1):
        off = y * bpl
        acc |= int.from_bytes(buf[off : off + w], "big")

    if acc == 0:
        return img

    msb_bit = acc.bit_length() - 1
    lsb_bit = (acc & -acc).bit_length() - 1
    left = w - 1 - (msb_bit // 8)
    right = w - 1 - (lsb_bit // 8)

    pad = max(0, int(padding))
    x0 = max(0, left - pad)
    y0 = max(0, top - pad)
    x1 = min(w - 1, right + pad)
    y1 = min(h - 1, bottom + pad)
    return img.copy(QRect(x0, y0, x1 - x0 + 1, y1 - y0 + 1))


def detect_template_window_quad(
    template_img: QImage,
    click_x: float,
    click_y: float,
    canvas_w: int,
    canvas_h: int,
    tolerance: int = 30,
    bleed_px: float = 1.5,
) -> Optional[list[list[float]]]:
    """
    Varita Mágica: detecta una ventana/hueco transparente (o región de color uniforme)
    alrededor de `(click_x, click_y)` y ajusta los 4 vértices `[TL, TR, BR, BL]` del cuadrilátero
    (incluyendo ventanas inclinadas o en perspectiva 3D).
    """
    if template_img.isNull() or canvas_w <= 0 or canvas_h <= 0:
        return None
    if not (0 <= click_x < canvas_w and 0 <= click_y < canvas_h):
        return None

    # Escalar a grilla de análisis rápida (~360 px lado mayor) para flood-fill instantáneo
    max_dim = 360.0
    scale = min(1.0, max_dim / max(canvas_w, canvas_h))
    gw = max(16, int(round(canvas_w * scale)))
    gh = max(16, int(round(canvas_h * scale)))

    grid_img = template_img.scaled(
        gw, gh, Qt.AspectRatioMode.IgnoreAspectRatio, Qt.TransformationMode.SmoothTransformation
    ).convertToFormat(QImage.Format.Format_RGBA8888)

    sx = max(0, min(gw - 1, int(round(click_x * gw / canvas_w))))
    sy = max(0, min(gh - 1, int(round(click_y * gh / canvas_h))))

    bpl = grid_img.bytesPerLine()
    raw = bytes(grid_img.constBits())[: bpl * gh]

    seed_off = sy * bpl + sx * 4
    r0, g0, b0, a0 = raw[seed_off], raw[seed_off + 1], raw[seed_off + 2], raw[seed_off + 3]
    is_alpha_hole = a0 <= 32
    alpha_limit = min(240, 32 + tolerance * 2)
    tol = max(5, int(tolerance))

    visited = bytearray(gw * gh)
    start_idx = sy * gw + sx
    visited[start_idx] = 1
    q: deque[int] = deque([start_idx])

    region_count = 0
    boundary: list[tuple[int, int]] = []

    while q:
        idx = q.popleft()
        region_count += 1
        y, x = divmod(idx, gw)
        is_edge = (x == 0 or x == gw - 1 or y == 0 or y == gh - 1)

        for nx, ny in ((x - 1, y), (x + 1, y), (x, y - 1), (x, y + 1)):
            if 0 <= nx < gw and 0 <= ny < gh:
                nidx = ny * gw + nx
                if visited[nidx]:
                    continue
                off = ny * bpl + nx * 4
                if is_alpha_hole:
                    matches = raw[off + 3] <= alpha_limit
                else:
                    matches = (
                        abs(raw[off] - r0) <= tol
                        and abs(raw[off + 1] - g0) <= tol
                        and abs(raw[off + 2] - b0) <= tol
                        and abs(raw[off + 3] - a0) <= tol
                    )
                if matches:
                    visited[nidx] = 1
                    q.append(nidx)
                else:
                    is_edge = True
        if is_edge:
            boundary.append((x, y))

    if region_count < 12 or len(boundary) < 4:
        return None

    # Calcular centroide y rango de la frontera para encontrar las 4 esquinas extremas [TL, TR, BR, BL]
    min_bx = min(p[0] for p in boundary)
    max_bx = max(p[0] for p in boundary)
    min_by = min(p[1] for p in boundary)
    max_by = max(p[1] for p in boundary)
    span_x = max(1.0, float(max_bx - min_bx))
    span_y = max(1.0, float(max_by - min_by))
    cx_b = (min_bx + max_bx) * 0.5
    cy_b = (min_by + max_by) * 0.5

    # Proyecciones normalizadas hacia las 4 diagonales (detecta rectángulos y trapecios 3D)
    tl_pt = min(boundary, key=lambda p: ((p[0] - cx_b) / span_x) + ((p[1] - cy_b) / span_y))
    tr_pt = max(boundary, key=lambda p: ((p[0] - cx_b) / span_x) - ((p[1] - cy_b) / span_y))
    br_pt = max(boundary, key=lambda p: ((p[0] - cx_b) / span_x) + ((p[1] - cy_b) / span_y))
    bl_pt = min(boundary, key=lambda p: ((p[0] - cx_b) / span_x) - ((p[1] - cy_b) / span_y))

    inv_x = canvas_w / float(gw)
    inv_y = canvas_h / float(gh)
    cx_canvas = cx_b * inv_x
    cy_canvas = cy_b * inv_y

    quad: list[list[float]] = []
    for gx, gy in (tl_pt, tr_pt, br_pt, bl_pt):
        px = (gx + 0.5) * inv_x
        py = (gy + 0.5) * inv_y
        # Ligero sangrado exterior (bleed) para evitar líneas vacías bajo el bisel del template
        vx, vy = px - cx_canvas, py - cy_canvas
        vlen = math.hypot(vx, vy)
        if vlen > 1.0 and bleed_px != 0.0:
            px += (vx / vlen) * bleed_px
            py += (vy / vlen) * bleed_px
        quad.append([round(max(0.0, min(float(canvas_w), px)), 1), round(max(0.0, min(float(canvas_h), py)), 1)])

    return quad


# ----------------------------------------------------------------------
# Geometría Vectorial Redondeada y Renderizado de Zonas / Textos / Efectos
# ----------------------------------------------------------------------
def _draw_fitted_qimage(
    painter: QPainter,
    src_img: QImage,
    target: QRectF,
    slot: ArtSlot | SlotSubImage,
    scale_offsets: float = 1.0,
    pad_px: float = 0.0,
) -> None:
    if target.width() <= 0 or target.height() <= 0 or src_img.isNull():
        return
    zoom = max(0.05, float(slot.inner_zoom))
    pad = max(0.0, float(pad_px))
    logical_w = max(1.0, float(src_img.width()) - pad * 2.0)
    logical_h = max(1.0, float(src_img.height()) - pad * 2.0)
    if slot.fit_mode == "stretch":
        w, h = target.width() * zoom, target.height() * zoom
    else:
        scale_w = target.width() / logical_w
        scale_h = target.height() / logical_h
        base = max(scale_w, scale_h) if slot.fit_mode == "cover" else min(scale_w, scale_h)
        w, h = logical_w * base * zoom, logical_h * base * zoom

    draw_w = w * (float(src_img.width()) / logical_w)
    draw_h = h * (float(src_img.height()) / logical_h)

    cx = target.center().x() + float(slot.inner_offset_x) * scale_offsets
    cy = target.center().y() + float(slot.inner_offset_y) * scale_offsets

    painter.save()
    painter.translate(cx, cy)
    if abs(slot.inner_rotation) > 0.05:
        painter.rotate(float(slot.inner_rotation))
    sx = -1.0 if slot.flip_h else 1.0
    sy = -1.0 if slot.flip_v else 1.0
    if sx != 1.0 or sy != 1.0:
        painter.scale(sx, sy)
    draw_rect = QRectF(-draw_w / 2.0, -draw_h / 2.0, draw_w, draw_h)
    painter.drawImage(draw_rect, src_img, QRectF(src_img.rect()))
    painter.restore()


def build_rounded_polygon_path(
    points: Sequence[Sequence[float]],
    radii: Optional[Sequence[float]] = None,
    scale: float = 1.0,
) -> QPainterPath:
    """Construye un QPainterPath poligonal con redondeo circular independiente por esquina."""
    path = QPainterPath()
    n = len(points)
    if n < 3:
        return path

    pts = [(float(p[0]) * scale, float(p[1]) * scale) for p in points]
    r_list = [max(0.0, float(radii[i]) * scale) if (radii and i < len(radii)) else 0.0 for i in range(n)]

    if all(r <= 0.05 for r in r_list):
        poly = QPolygonF([QPointF(x, y) for x, y in pts])
        path.addPolygon(poly)
        path.closeSubpath()
        return path

    u_vecs: list[tuple[float, float]] = []
    v_vecs: list[tuple[float, float]] = []
    prev_lens: list[float] = []
    next_lens: list[float] = []
    thetas: list[float] = []
    cutbacks: list[float] = []

    for i in range(n):
        px, py = pts[i]
        prev_x, prev_y = pts[(i - 1) % n]
        next_x, next_y = pts[(i + 1) % n]

        ux, uy = prev_x - px, prev_y - py
        vx, vy = next_x - px, next_y - py
        l_prev = math.hypot(ux, uy)
        l_next = math.hypot(vx, vy)
        prev_lens.append(l_prev)
        next_lens.append(l_next)

        if l_prev < 1e-4 or l_next < 1e-4 or r_list[i] <= 0.05:
            u_vecs.append((0.0, 0.0))
            v_vecs.append((0.0, 0.0))
            thetas.append(0.0)
            cutbacks.append(0.0)
            continue

        ux /= l_prev
        uy /= l_prev
        vx /= l_next
        vy /= l_next
        u_vecs.append((ux, uy))
        v_vecs.append((vx, vy))

        dot = max(-1.0, min(1.0, ux * vx + uy * vy))
        alpha = math.acos(dot)
        theta = math.pi - alpha
        thetas.append(theta)
        if alpha < 1e-3 or theta < 1e-3:
            cutbacks.append(0.0)
        else:
            tan_half = max(0.15, math.tan(alpha * 0.5))
            cutbacks.append(r_list[i] / tan_half)

    clamped_d: list[float] = []
    for i in range(n):
        d = cutbacks[i]
        if d <= 0.0:
            clamped_d.append(0.0)
            continue
        d_prev = cutbacks[(i - 1) % n]
        d_next = cutbacks[(i + 1) % n]
        f_prev = prev_lens[i] / max(1e-6, d_prev + d) if (d_prev + d) > prev_lens[i] else 1.0
        f_next = next_lens[i] / max(1e-6, d + d_next) if (d + d_next) > next_lens[i] else 1.0
        clamped_d.append(d * min(1.0, f_prev, f_next))

    for i in range(n):
        px, py = pts[i]
        d = clamped_d[i]
        theta = thetas[i]
        if d <= 0.05 or theta <= 1e-3:
            pt = QPointF(px, py)
            if i == 0:
                path.moveTo(pt)
            else:
                path.lineTo(pt)
        else:
            ux, uy = u_vecs[i]
            vx, vy = v_vecs[i]
            ax, ay = px + ux * d, py + uy * d
            bx, by = px + vx * d, py + vy * d
            if i == 0:
                path.moveTo(QPointF(ax, ay))
            else:
                path.lineTo(QPointF(ax, ay))

            tan_h = math.tan(theta * 0.5)
            k = (4.0 / 3.0) * (math.tan(theta * 0.25) / tan_h) if abs(tan_h) > 1e-6 else (2.0 / 3.0)
            k = max(0.0, min(0.95, k))
            c1 = QPointF(ax + k * (px - ax), ay + k * (py - ay))
            c2 = QPointF(bx + k * (px - bx), by + k * (py - by))
            path.cubicTo(c1, c2, QPointF(bx, by))

    path.closeSubpath()
    return path


def render_text_qimage(
    slot: ArtSlot,
    width: int,
    height: int,
    supersample: int = 2,
    game_context: Optional[Mapping[str, Any]] = None,
) -> QImage:
    """Renderiza una capa de texto artístico con degradado opcional y contorno exterior nítido."""
    ss = max(1, int(supersample))
    w = max(8, int(round(width * ss)))
    h = max(8, int(round(height * ss)))
    img = QImage(w, h, QImage.Format.Format_ARGB32_Premultiplied)
    img.fill(Qt.GlobalColor.transparent)

    raw_text = slot.text_content or ""
    if game_context is not None and "{" in raw_text:
        text = format_game_template(raw_text, dict(game_context), index=1, total=1, default_title="")
    else:
        text = raw_text
    if not text.strip():
        return img

    fam = load_custom_font_family(slot.font_file) or slot.font_family or "Segoe UI"
    font = QFont(fam)
    font.setPixelSize(max(6, int(round(slot.font_size * ss * max(0.1, slot.inner_zoom)))))
    font.setBold(bool(slot.font_bold))
    font.setItalic(bool(slot.font_italic))

    fm = QFontMetricsF(font)
    lines = text.splitlines() or [text]
    line_h = fm.height() * 1.08
    total_h = line_h * len(lines)

    pad_x = max(8.0, float(slot.text_outline_width) * ss * 1.5)
    avail_w = max(8.0, w - pad_x * 2.0)

    text_path = QPainterPath()
    start_y = (h - total_h) * 0.5 + fm.ascent() + float(slot.inner_offset_y) * ss
    off_x = float(slot.inner_offset_x) * ss

    for idx, line in enumerate(lines):
        if not line:
            continue
        lw = fm.horizontalAdvance(line)
        if slot.text_align == "left":
            lx = pad_x + off_x
        elif slot.text_align == "right":
            lx = w - pad_x - lw + off_x
        else:
            lx = (w - lw) * 0.5 + off_x
        ly = start_y + idx * line_h

        # Si una línea supera el ancho disponible en modo contain/cover, auto-ajustar horizontalmente
        line_path = QPainterPath()
        line_path.addText(QPointF(0.0, 0.0), font, line)
        if lw > avail_w and slot.fit_mode != "cover":
            shrink = avail_w / max(1.0, lw)
            tx = QTransform()
            cx_l = lx + lw * 0.5
            tx.translate(cx_l - (lw * shrink) * 0.5, ly)
            tx.scale(shrink, shrink)
            text_path.addPath(tx.map(line_path))
        else:
            tx = QTransform()
            tx.translate(lx, ly)
            text_path.addPath(tx.map(line_path))

    p = QPainter(img)
    p.setRenderHint(QPainter.RenderHint.Antialiasing, True)

    if abs(slot.inner_rotation) > 0.05 or slot.flip_h or slot.flip_v:
        p.translate(w * 0.5, h * 0.5)
        if abs(slot.inner_rotation) > 0.05:
            p.rotate(float(slot.inner_rotation))
        if slot.flip_h or slot.flip_v:
            p.scale(-1.0 if slot.flip_h else 1.0, -1.0 if slot.flip_v else 1.0)
        p.translate(-w * 0.5, -h * 0.5)

    # 1. Contorno exterior dibujado detrás del relleno para no adelgazar las letras
    out_w = float(slot.text_outline_width) * ss
    if out_w > 0.15:
        pen = QPen(QColor(slot.text_outline_color or "#0F172A"), out_w * 2.0)
        pen.setJoinStyle(Qt.PenJoinStyle.RoundJoin)
        pen.setCapStyle(Qt.PenCapStyle.RoundCap)
        p.setPen(pen)
        p.setBrush(Qt.BrushStyle.NoBrush)
        p.drawPath(text_path)

    # 2. Relleno sólido o degradado lineal vertical
    p.setPen(Qt.PenStyle.NoPen)
    c1 = QColor(slot.text_color or "#FFFFFF")
    if slot.text_gradient_enabled:
        br = text_path.boundingRect()
        grad = QLinearGradient(QPointF(br.center().x(), br.top()), QPointF(br.center().x(), br.bottom()))
        grad.setColorAt(0.0, c1)
        grad.setColorAt(1.0, QColor(slot.text_color2 or "#38BDF8"))
        p.setBrush(grad)
    else:
        p.setBrush(c1)
    p.drawPath(text_path)
    p.end()

    if ss > 1:
        return img.scaled(
            max(1, int(round(width))),
            max(1, int(round(height))),
            Qt.AspectRatioMode.IgnoreAspectRatio,
            Qt.TransformationMode.SmoothTransformation,
        )
    return img


def apply_inner_glow(
    layer: QImage,
    color_hex: str = "#000000",
    blur_radius: float = 24.0,
    opacity: float = 0.85,
    blend_mode: str = "normal",
    choke: float = 0.35,
) -> QImage:
    """Aplica resplandor o sombreado interno estilo Photoshop recortado estrictamente al alfa de `layer`."""
    op = max(0.0, min(1.0, float(opacity)))
    br = float(blur_radius)
    if layer.isNull() or op <= 0.01 or br <= 0.2:
        return layer

    base = layer.convertToFormat(QImage.Format.Format_ARGB32_Premultiplied)
    w, h = base.width(), base.height()
    if w <= 1 or h <= 1:
        return layer

    col = QColor(color_hex or "#000000")
    if not col.isValid():
        col = QColor("#000000")
    col.setAlpha(255)

    # Acolchar bordes exteriores con color sólido para que los lados rectos también resplandezcan hacia adentro
    pad = max(6, int(math.ceil(br * 1.4)))
    inv = QImage(w + pad * 2, h + pad * 2, QImage.Format.Format_ARGB32_Premultiplied)
    inv.fill(col)

    ip = QPainter(inv)
    ip.setCompositionMode(QPainter.CompositionMode.CompositionMode_DestinationOut)
    ip.drawImage(pad, pad, base)
    ip.end()

    inv_blur = blur_qimage(inv, max(0.8, br))
    cropped = inv_blur.copy(pad, pad, w, h)
    # edge_gain=2.0 compensa el 50% del escalón en el borde => color 100% vívido en el contorno como Photoshop
    inner_ring = _shape_glow_alpha(cropped, col, choke=choke, edge_gain=2.0)

    out = base.copy()
    op_p = QPainter(out)
    op_p.setCompositionMode(composition_mode_for_blend(blend_mode))
    op_p.setOpacity(op)
    op_p.drawImage(0, 0, inner_ring)
    # Restaurar alfa exacto original de la capa para que no exista halo exterior
    op_p.setCompositionMode(QPainter.CompositionMode.CompositionMode_DestinationIn)
    op_p.setOpacity(1.0)
    op_p.drawImage(0, 0, base)
    op_p.end()
    return out


def apply_sub_image_glow(src_img: QImage, sub: SlotSubImage, radius_scale: float = 1.0) -> tuple[QImage, float]:
    """Aplica resplandor interno y/o externo individual sobre una sub-imagen a escala real del lienzo."""
    if src_img.isNull():
        return src_img, 0.0
    rs = max(0.1, float(radius_scale))
    work = src_img.convertToFormat(QImage.Format.Format_ARGB32_Premultiplied)
    if sub.inner_glow_enabled and sub.inner_glow_opacity > 0.01 and sub.inner_glow_blur > 0.2:
        work = apply_inner_glow(
            work,
            color_hex=sub.inner_glow_color,
            blur_radius=float(sub.inner_glow_blur) * rs,
            opacity=sub.inner_glow_opacity,
            blend_mode=sub.inner_glow_blend_mode,
            choke=sub.inner_glow_choke,
        )
    if sub.glow_enabled and sub.glow_opacity > 0.01 and sub.glow_blur > 0.2:
        rad = max(1.0, float(sub.glow_blur) * rs)
        pad = float(max(6, int(math.ceil(rad * 1.6))))
        pw = int(round(work.width() + pad * 2.0))
        ph = int(round(work.height() + pad * 2.0))
        padded = QImage(pw, ph, QImage.Format.Format_ARGB32_Premultiplied)
        padded.fill(Qt.GlobalColor.transparent)
        pp = QPainter(padded)
        pp.drawImage(QPointF(pad, pad), work)
        pp.end()

        gl_col = QColor(sub.glow_color or "#38BDF8")
        gl_raw = blur_qimage(tint_alpha_silhouette(padded, gl_col), rad)
        gl_sil = _shape_glow_alpha(gl_raw, gl_col, choke=sub.glow_choke, edge_gain=2.1)

        out = QImage(pw, ph, QImage.Format.Format_ARGB32_Premultiplied)
        out.fill(Qt.GlobalColor.transparent)
        op_p = QPainter(out)
        op_p.setRenderHint(QPainter.RenderHint.SmoothPixmapTransform, True)
        op_p.setOpacity(max(0.0, min(1.0, float(sub.glow_opacity))))
        op_p.drawImage(0, 0, gl_sil)
        op_p.setOpacity(1.0)
        op_p.drawImage(QPointF(pad, pad), work)
        op_p.end()
        return out, pad
    return work, 0.0


def apply_slot_layer_styles(layer: QImage, slot: ArtSlot) -> QImage:
    """Compone Sombra Paralela, Resplandor Exterior, Trazo Exterior y Resplandor Interno en una capa RGBA."""
    if layer.isNull() or not (
        slot.shadow_enabled or slot.stroke_enabled or slot.glow_enabled or slot.inner_glow_enabled
    ):
        return layer

    w, h = layer.width(), layer.height()
    out = QImage(w, h, QImage.Format.Format_ARGB32_Premultiplied)
    out.fill(Qt.GlobalColor.transparent)
    p = QPainter(out)
    p.setRenderHint(QPainter.RenderHint.Antialiasing, True)
    p.setRenderHint(QPainter.RenderHint.SmoothPixmapTransform, True)

    # 1. Sombra Paralela (Drop Shadow)
    if slot.shadow_enabled and slot.shadow_opacity > 0.01:
        sh_sil = tint_alpha_silhouette(layer, QColor(slot.shadow_color or "#000000"))
        if slot.shadow_blur > 0.35:
            sh_sil = blur_qimage(sh_sil, slot.shadow_blur)
        p.save()
        p.setOpacity(max(0.0, min(1.0, float(slot.shadow_opacity))))
        p.drawImage(QPointF(float(slot.shadow_offset_x), float(slot.shadow_offset_y)), sh_sil)
        p.restore()

    # 2. Resplandor Exterior (Outer Glow)
    if slot.glow_enabled and slot.glow_opacity > 0.01:
        gl_col = QColor(slot.glow_color or "#38BDF8")
        gl_raw = blur_qimage(tint_alpha_silhouette(layer, gl_col), max(1.0, float(slot.glow_blur)))
        gl_sil = _shape_glow_alpha(gl_raw, gl_col, choke=slot.glow_choke, edge_gain=2.1)
        p.save()
        p.setOpacity(max(0.0, min(1.0, float(slot.glow_opacity))))
        p.drawImage(0, 0, gl_sil)
        p.restore()

    # 3. Trazo / Contorno Exterior (Outside Stroke por dilatación radial de silueta)
    if slot.stroke_enabled and slot.stroke_width > 0.2 and slot.stroke_opacity > 0.01:
        st_sil = tint_alpha_silhouette(layer, QColor(slot.stroke_color or "#FFFFFF"))
        sw = float(slot.stroke_width)
        stroke_buf = QImage(w, h, QImage.Format.Format_ARGB32_Premultiplied)
        stroke_buf.fill(Qt.GlobalColor.transparent)
        sp = QPainter(stroke_buf)
        sp.setRenderHint(QPainter.RenderHint.SmoothPixmapTransform, True)
        # Múltiples anillos concéntricos para trazos anchos 100% sólidos
        rings = max(1, int(math.ceil(sw / 2.5)))
        for r_idx in range(1, rings + 1):
            rad = sw * (r_idx / rings)
            steps = max(12, min(28, int(round(rad * 3.2))))
            for i in range(steps):
                ang = (2.0 * math.pi * i) / steps
                sp.drawImage(QPointF(math.cos(ang) * rad, math.sin(ang) * rad), st_sil)
        sp.end()
        p.save()
        p.setOpacity(max(0.0, min(1.0, float(slot.stroke_opacity))))
        p.drawImage(0, 0, stroke_buf)
        p.restore()

    # 4. Contenido principal encima (con Resplandor Interno estilo Photoshop si está activo)
    main_layer = layer
    if slot.inner_glow_enabled and slot.inner_glow_opacity > 0.01:
        main_layer = apply_inner_glow(
            layer,
            color_hex=slot.inner_glow_color,
            blur_radius=slot.inner_glow_blur,
            opacity=slot.inner_glow_opacity,
            blend_mode=slot.inner_glow_blend_mode,
            choke=slot.inner_glow_choke,
        )
    p.drawImage(0, 0, main_layer)
    p.end()
    return out


def _compute_fitted_size(img_w: int, img_h: int, target: QRectF, slot: ArtSlot | SlotSubImage) -> tuple[float, float]:
    zoom = max(0.05, float(slot.inner_zoom))
    if slot.fit_mode == "stretch":
        return target.width() * zoom, target.height() * zoom
    sw, sh = max(1.0, float(img_w)), max(1.0, float(img_h))
    scale_w = target.width() / sw
    scale_h = target.height() / sh
    base = max(scale_w, scale_h) if slot.fit_mode == "cover" else min(scale_w, scale_h)
    return sw * base * zoom, sh * base * zoom


def _draw_stacked_entries(
    painter: QPainter,
    entries: Sequence[tuple[ArtSlot | SlotSubImage, QImage]],
    target: QRectF,
    scale_offsets: float = 1.0,
) -> None:
    """Dibuja una o varias imágenes apiladas dentro del mismo espacio geométrico/perspectiva del vector o disco."""
    for framing, img in entries:
        if img.isNull():
            continue
        if isinstance(framing, SlotSubImage):
            if not framing.visible or framing.opacity <= 0.005:
                continue
            has_glow = (
                (framing.inner_glow_enabled and framing.inner_glow_opacity > 0.01 and framing.inner_glow_blur > 0.2)
                or (framing.glow_enabled and framing.glow_opacity > 0.01 and framing.glow_blur > 0.2)
            )
            if has_glow:
                # Reescalar a la resolución destino del vector ANTES de aplicar el resplandor
                # para que el radio en px coincida exactamente con los píxeles visibles del lienzo.
                fw, fh = _compute_fitted_size(img.width(), img.height(), target, framing)
                work = img.scaled(
                    max(4, int(round(fw))),
                    max(4, int(round(fh))),
                    Qt.AspectRatioMode.IgnoreAspectRatio,
                    Qt.TransformationMode.SmoothTransformation,
                )
                glow_img, pad_px = apply_sub_image_glow(work, framing, radius_scale=scale_offsets)
            else:
                glow_img, pad_px = img, 0.0
            painter.save()
            painter.setOpacity(max(0.0, min(1.0, float(framing.opacity))))
            painter.setCompositionMode(composition_mode_for_blend(framing.blend_mode))
            _draw_fitted_qimage(painter, glow_img, target, framing, scale_offsets=scale_offsets, pad_px=pad_px)
            painter.restore()
        else:
            _draw_fitted_qimage(painter, img, target, framing, scale_offsets=scale_offsets)


def render_slot_layer(
    slot: ArtSlot,
    src_img: Optional[QImage],
    canvas_w: int,
    canvas_h: int,
    supersample: int = 2,
    template_img: Optional[QImage] = None,
    game_context: Optional[Mapping[str, Any]] = None,
    sub_entries: Optional[Sequence[tuple[SlotSubImage, QImage]]] = None,
) -> QImage:
    """Renderiza una capa (vector, disc, sticker o text) con sus ajustes, pila interna y estilos en un QImage."""
    ss = max(1, int(supersample))
    ss_w = max(1, int(canvas_w) * ss)
    ss_h = max(1, int(canvas_h) * ss)

    # Preparar lista de entradas (framing, QImage) para vector / disc / sticker / text
    draw_entries: list[tuple[ArtSlot | SlotSubImage, QImage]] = []
    work_img: Optional[QImage] = src_img

    if slot.shape == "text":
        if len(slot.points) >= 4:
            pts = [QPointF(float(pt[0]), float(pt[1])) for pt in slot.points[:4]]
            qw = max(16.0, (math.hypot(pts[1].x() - pts[0].x(), pts[1].y() - pts[0].y()) + math.hypot(pts[2].x() - pts[3].x(), pts[2].y() - pts[3].y())) * 0.5)
            qh = max(16.0, (math.hypot(pts[3].x() - pts[0].x(), pts[3].y() - pts[0].y()) + math.hypot(pts[2].x() - pts[1].x(), pts[2].y() - pts[1].y())) * 0.5)
        else:
            br = slot.bounding_rect()
            qw, qh = max(16.0, br.width()), max(16.0, br.height())
        work_img = render_text_qimage(slot, int(round(qw)), int(round(qh)), supersample=ss, game_context=game_context)
    elif sub_entries is not None:
        for sub_cfg, raw_im in sub_entries:
            if not sub_cfg.visible or raw_im is None or raw_im.isNull():
                continue
            adj_im = apply_image_adjustments(
                raw_im,
                brightness=slot.adj_brightness,
                contrast=slot.adj_contrast,
                saturation=slot.adj_saturation,
                blur_radius=slot.adj_blur,
            )
            if not adj_im.isNull():
                draw_entries.append((sub_cfg, adj_im))
    elif work_img is not None and not work_img.isNull():
        work_img = apply_image_adjustments(
            work_img,
            brightness=slot.adj_brightness,
            contrast=slot.adj_contrast,
            saturation=slot.adj_saturation,
            blur_radius=slot.adj_blur,
        )
        if not work_img.isNull():
            draw_entries.append((slot, work_img))

    if slot.shape == "text":
        if work_img is None or work_img.isNull():
            empty = QImage(max(1, int(canvas_w)), max(1, int(canvas_h)), QImage.Format.Format_RGBA8888)
            empty.fill(Qt.GlobalColor.transparent)
            return empty
    elif not draw_entries:
        empty = QImage(max(1, int(canvas_w)), max(1, int(canvas_h)), QImage.Format.Format_RGBA8888)
        empty.fill(Qt.GlobalColor.transparent)
        return empty

    layer_ss = QImage(ss_w, ss_h, QImage.Format.Format_ARGB32_Premultiplied)
    layer_ss.fill(Qt.GlobalColor.transparent)
    p = QPainter(layer_ss)
    p.setRenderHint(QPainter.RenderHint.Antialiasing, True)
    p.setRenderHint(QPainter.RenderHint.SmoothPixmapTransform, True)

    if slot.shape == "disc":
        cx = (float(slot.points[0][0]) if slot.points else canvas_w / 2.0) * ss
        cy = (float(slot.points[0][1]) if slot.points else canvas_h / 2.0) * ss
        r_out = max(4.0, float(slot.outer_radius) * ss)
        r_in = max(0.0, min(r_out - 1.0, float(slot.inner_radius) * ss))
        path = QPainterPath()
        path.addEllipse(QPointF(cx, cy), r_out, r_out)
        if r_in > 0.5:
            hole = QPainterPath()
            hole.addEllipse(QPointF(cx, cy), r_in, r_in)
            path = path.subtracted(hole)
        p.setClipPath(path)
        _draw_stacked_entries(p, draw_entries, QRectF(cx - r_out, cy - r_out, r_out * 2.0, r_out * 2.0), scale_offsets=float(ss))

    elif len(slot.points) >= 3:
        radii = slot.ensure_corner_radii()
        if slot.shape in ("vector", "sticker"):
            clip_path = build_rounded_polygon_path(slot.points, radii, scale=float(ss))
            if slot.shape == "vector" or any(r > 0.5 for r in radii):
                p.setClipPath(clip_path)
        else:
            clip_path = build_rounded_polygon_path(slot.points, [0.0] * len(slot.points), scale=float(ss))

        warped_drawn = False
        if len(slot.points) == 4:
            pts_ss = [QPointF(float(pt[0]) * ss, float(pt[1]) * ss) for pt in slot.points[:4]]
            dst_poly = QPolygonF(pts_ss)
            top_w = math.hypot(pts_ss[1].x() - pts_ss[0].x(), pts_ss[1].y() - pts_ss[0].y())
            bot_w = math.hypot(pts_ss[2].x() - pts_ss[3].x(), pts_ss[2].y() - pts_ss[3].y())
            left_h = math.hypot(pts_ss[3].x() - pts_ss[0].x(), pts_ss[3].y() - pts_ss[0].y())
            right_h = math.hypot(pts_ss[2].x() - pts_ss[1].x(), pts_ss[2].y() - pts_ss[1].y())
            quad_w = max(8.0, (top_w + bot_w) * 0.5)
            quad_h = max(8.0, (left_h + right_h) * 0.5)
            src_rect = QRectF(0.0, 0.0, quad_w, quad_h)
            src_poly = QPolygonF([
                src_rect.topLeft(),
                src_rect.topRight(),
                src_rect.bottomRight(),
                src_rect.bottomLeft(),
            ])
            tx = QTransform()
            if QTransform.quadToQuad(src_poly, dst_poly, tx):
                p.save()
                p.setTransform(tx, combine=True)
                if slot.shape == "text" and work_img is not None:
                    p.drawImage(src_rect, work_img, QRectF(work_img.rect()))
                else:
                    _draw_stacked_entries(p, draw_entries, src_rect, scale_offsets=float(ss))
                p.restore()
                warped_drawn = True

        if not warped_drawn:
            if slot.shape == "text" and work_img is not None:
                p.drawImage(clip_path.boundingRect(), work_img, QRectF(work_img.rect()))
            else:
                _draw_stacked_entries(p, draw_entries, clip_path.boundingRect(), scale_offsets=float(ss))

    p.end()

    layer = (
        layer_ss.scaled(canvas_w, canvas_h, Qt.AspectRatioMode.IgnoreAspectRatio, Qt.TransformationMode.SmoothTransformation)
        if ss > 1
        else layer_ss
    )

    if slot.use_template_alpha_mask and template_img is not None and not template_img.isNull():
        mp = QPainter(layer)
        mp.setCompositionMode(QPainter.CompositionMode.CompositionMode_DestinationIn)
        mp.drawImage(QRectF(0, 0, canvas_w, canvas_h), template_img, QRectF(template_img.rect()))
        mp.end()

    layer = apply_slot_layer_styles(layer, slot)
    return layer.convertToFormat(QImage.Format.Format_RGBA8888)


def render_template(
    template: ArtTemplate,
    slot_images: Mapping[str, str | Path | QImage | Sequence[SlotSubImage]],
    supersample: int = 2,
    game_context: Optional[Mapping[str, Any]] = None,
    apply_auto_trim: Optional[bool] = None,
) -> QImage:
    """Compone todas las capas visibles, textos, stickers, pilas de sub-imágenes y template en un QImage RGBA8888 final."""
    w, h = max(1, int(template.canvas_width)), max(1, int(template.canvas_height))
    canvas = QImage(w, h, QImage.Format.Format_RGBA8888)
    bg_col = (template.background_color or "").strip()
    if bg_col and QColor(bg_col).isValid():
        canvas.fill(QColor(bg_col))
    else:
        canvas.fill(Qt.GlobalColor.transparent)

    template_img: Optional[QImage] = None
    if template.template_image_path and os.path.isfile(template.template_image_path):
        im = QImage(template.template_image_path)
        if not im.isNull():
            template_img = im.convertToFormat(QImage.Format.Format_RGBA8888)
            if template_img.size().width() != w or template_img.size().height() != h:
                template_img = template_img.scaled(
                    w, h, Qt.AspectRatioMode.IgnoreAspectRatio, Qt.TransformationMode.SmoothTransformation
                )

    render_queue: list[tuple[int, int, str, object]] = []
    for idx, slot in enumerate(template.slots):
        if not slot.visible:
            continue
        render_queue.append((int(slot.z_index), idx, "slot", slot))
    if template_img is not None and template.template_visible:
        render_queue.append((int(template.template_z_index), len(template.slots) + 1, "template", template_img))

    render_queue.sort(key=lambda item: (item[0], item[1]))

    cp = QPainter(canvas)
    cp.setRenderHint(QPainter.RenderHint.Antialiasing, True)
    cp.setRenderHint(QPainter.RenderHint.SmoothPixmapTransform, True)

    for _, _, kind, obj in render_queue:
        if kind == "template":
            cp.save()
            cp.setOpacity(max(0.0, min(1.0, float(template.template_opacity))))
            cp.setCompositionMode(composition_mode_for_blend(template.template_blend_mode))
            cp.drawImage(QRectF(0, 0, w, h), obj, QRectF(obj.rect()))  # type: ignore[arg-type]
            cp.restore()
        else:
            slot: ArtSlot = obj  # type: ignore[assignment]
            src_im: Optional[QImage] = None
            sub_entries: Optional[list[tuple[SlotSubImage, QImage]]] = None

            if slot.shape == "text":
                src_im = None
            elif slot.shape == "sticker":
                st_ref = slot_images.get(slot.id) or slot.sticker_image_path or slot.sample_image_path
                if isinstance(st_ref, QImage):
                    src_im = st_ref
                elif st_ref and os.path.isfile(str(st_ref)):
                    src_im = QImage(str(st_ref))
                if src_im is None or src_im.isNull():
                    continue
            else:
                override_val = slot_images.get(slot.id)
                active_subs: Optional[Sequence[SlotSubImage]] = None
                if isinstance(override_val, (list, tuple)):
                    active_subs = override_val
                elif override_val is None and slot.sub_images:
                    active_subs = slot.sub_images

                if active_subs is not None:
                    sub_entries = []
                    for sub in active_subs:
                        if not sub.visible or not sub.image_path or not os.path.isfile(sub.image_path):
                            continue
                        im_sub = QImage(sub.image_path)
                        if not im_sub.isNull():
                            sub_entries.append((sub, im_sub))
                    if not sub_entries:
                        continue
                else:
                    src_ref = override_val or slot.sample_image_path
                    if isinstance(src_ref, QImage):
                        src_im = src_ref
                    elif src_ref and os.path.isfile(str(src_ref)):
                        src_im = QImage(str(src_ref))
                    if src_im is None or src_im.isNull():
                        continue

            layer = render_slot_layer(
                slot,
                src_im,
                w,
                h,
                supersample=supersample,
                template_img=template_img,
                game_context=game_context,
                sub_entries=sub_entries,
            )
            cp.save()
            cp.setOpacity(max(0.0, min(1.0, float(slot.opacity))))
            cp.setCompositionMode(composition_mode_for_blend(slot.blend_mode))
            cp.drawImage(0, 0, layer)
            cp.restore()

    cp.end()
    do_trim = template.auto_trim if apply_auto_trim is None else bool(apply_auto_trim)
    if do_trim and not bg_col:
        canvas = auto_trim_qimage(canvas)
    return canvas


def batch_render_template(
    template: ArtTemplate,
    items: Sequence[Any],
    slot_id: str = "",
    output_dir: str | Path = "",
    output_ext: str = ".png",
    supersample: int = 2,
    progress_cb: Optional[Callable[[int, int, str], None]] = None,
    cancel_event: Optional[threading.Event] = None,
    sub_image_id: str = "",
) -> tuple[int, int, list[str]]:
    """
    Genera artes en lote soportando:
    1. `(output_stem, source_image_path)` usando `slot_id` (y si la zona tiene `sub_images` apiladas,
       reemplaza únicamente la sub-imagen activa `sub_image_id` conservando las demás capas del vector).
    2. `dict` con `{"stem": str, "slot_images": dict[slot_id, path], "game": dict}`.
    """
    out_root = Path(output_dir)
    out_root.mkdir(parents=True, exist_ok=True)
    ext = output_ext if output_ext.startswith(".") else f".{output_ext}"
    ext = ext.lower()
    fmt = "JPEG" if ext in (".jpg", ".jpeg") else ("WEBP" if ext == ".webp" else "PNG")
    quality = 92 if fmt in ("JPEG", "WEBP") else -1

    target_slot = next((s for s in template.slots if s.id == slot_id), None) if slot_id else None

    total = len(items)
    ok_count = 0
    err_count = 0
    generated: list[str] = []

    for idx, entry in enumerate(items, start=1):
        if cancel_event and cancel_event.is_set():
            break
        if isinstance(entry, dict):
            stem = str(entry.get("stem") or f"art_{idx}")
            slot_map: dict[str, Any] = dict(entry.get("slot_images") or {})
            game_ctx = entry.get("game")
        else:
            stem_raw, src_path = entry
            stem = str(stem_raw)
            slot_map = {}
            if slot_id:
                if target_slot is not None and target_slot.sub_images:
                    cloned_subs = [sub.clone() for sub in target_slot.sub_images]
                    replaced = False
                    if sub_image_id:
                        for sub in cloned_subs:
                            if sub.id == sub_image_id:
                                sub.image_path = str(src_path)
                                sub.visible = True
                                replaced = True
                                break
                    if not replaced and cloned_subs:
                        cloned_subs[-1].image_path = str(src_path)
                        cloned_subs[-1].visible = True
                    slot_map[slot_id] = cloned_subs
                else:
                    slot_map[slot_id] = str(src_path)
            game_ctx = {"title": stem, "rom_name": stem}

        if progress_cb:
            progress_cb(idx, total, stem)
        try:
            result = render_template(template, slot_map, supersample=supersample, game_context=game_ctx)
            out_file = out_root / f"{stem}{ext}"
            if result.save(str(out_file), fmt, quality):
                generated.append(str(out_file))
                ok_count += 1
            else:
                err_count += 1
        except Exception:
            err_count += 1

    return ok_count, err_count, generated
