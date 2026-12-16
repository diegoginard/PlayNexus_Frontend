"""PlayNexus Art Studio — Motor de composición, perspectiva y generación en lote.

Permite definir templates reutilizables (.pnart en JSON) con zonas deformables
(vectores poligonales de N esquinas con redondeo global o por esquina, y discos
con agujero central), modos de fusión y exportación individual o masiva en PySide6.
"""

from __future__ import annotations

import json
import math
import os
import threading
import uuid
from dataclasses import asdict, dataclass, field
from pathlib import Path
from typing import Callable, Optional, Sequence

# pyrefly: ignore[missing-import]
from PySide6.QtCore import QPointF, QRectF, Qt
from PySide6.QtGui import (
    QColor,
    QImage,
    QPainter,
    QPainterPath,
    QPolygonF,
    QTransform,
)


VALID_SHAPES = ("vector", "disc")
VALID_FIT_MODES = ("cover", "contain", "stretch")
VALID_BLEND_MODES = ("normal", "multiply", "screen")


def shape_display_name(shape: str) -> str:
    """Nombre legible para mostrar en la interfaz."""
    if shape == "disc":
        return "Disco"
    return "Vector"


@dataclass
class ArtSlot:
    """Zona de imagen dentro de un template de Art Studio."""

    id: str = field(default_factory=lambda: uuid.uuid4().hex[:8])
    name: str = "Vector 1"
    shape: str = "vector"
    # vector: [[x0,y0], [x1,y1], ...] (3 o más esquinas; con 4 aplica homografía 3D)
    # disc: [[cx, cy]]
    points: list[list[float]] = field(
        default_factory=lambda: [[100.0, 100.0], [500.0, 100.0], [500.0, 600.0], [100.0, 600.0]]
    )
    outer_radius: float = 250.0
    inner_radius: float = 45.0
    corner_radius: float = 0.0
    corner_radii: list[float] = field(default_factory=lambda: [0.0, 0.0, 0.0, 0.0])
    uniform_corners: bool = True
    fit_mode: str = "cover"
    inner_zoom: float = 1.0
    inner_offset_x: float = 0.0
    inner_offset_y: float = 0.0
    z_index: int = 0
    opacity: float = 1.0
    blend_mode: str = "normal"
    use_template_alpha_mask: bool = False
    locked: bool = False
    sample_image_path: str = ""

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
        if self.shape == "disc":
            return
        target = max(3, int(count))
        self.ensure_corner_radii()
        while len(self.points) < 3:
            self.points.append([100.0 + len(self.points) * 120.0, 100.0])
            self.corner_radii.append(max(0.0, float(self.corner_radius)))

        # Al aumentar esquinas: subdividir la arista más larga para no destruir la alineación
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

        # Al reducir esquinas: quitar las últimas esquinas hasta alcanzar target
        if len(self.points) > target:
            self.points = self.points[:target]
            self.corner_radii = self.corner_radii[:target]
        self.ensure_corner_radii()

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

        valid_fields = {f.name for f in cls.__dataclass_fields__.values()}
        filtered = {k: v for k, v in raw.items() if k in valid_fields}
        slot = cls(**filtered)
        slot.ensure_corner_radii()
        return slot


@dataclass
class ArtTemplate:
    """Proyecto / Template reutilizable de Art Studio (.pnart)."""

    name: str = "Nuevo Template"
    canvas_width: int = 1000
    canvas_height: int = 1000
    template_image_path: str = ""
    template_z_index: int = 10
    template_opacity: float = 1.0
    template_blend_mode: str = "normal"
    slots: list[ArtSlot] = field(default_factory=list)

    def to_dict(self) -> dict:
        return {
            "name": self.name,
            "canvas_width": int(self.canvas_width),
            "canvas_height": int(self.canvas_height),
            "template_image_path": self.template_image_path,
            "template_z_index": int(self.template_z_index),
            "template_opacity": float(self.template_opacity),
            "template_blend_mode": self.template_blend_mode,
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
            template_image_path=str(data.get("template_image_path", "")),
            template_z_index=int(data.get("template_z_index", 10)),
            template_opacity=float(data.get("template_opacity", 1.0)),
            template_blend_mode=str(data.get("template_blend_mode", "normal")),
            slots=slots,
        )

    def save_json(self, path: str | Path) -> Path:
        out_path = Path(path)
        out_path.parent.mkdir(parents=True, exist_ok=True)
        out_path.write_text(json.dumps(self.to_dict(), indent=2, ensure_ascii=False), encoding="utf-8")
        return out_path

    @classmethod
    def load_json(cls, path: str | Path) -> "ArtTemplate":
        data = json.loads(Path(path).read_text(encoding="utf-8"))
        return cls.from_dict(data)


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
    """Calcula los 8 coeficientes de homografía para PIL.Image.Transform.PERSPECTIVE.

    PIL mapea coordenadas destino (x, y) -> origen (X, Y), por lo que resolvemos
    el sistema lineal inverso dst -> src.
    """
    matrix: list[list[float]] = []
    rhs: list[float] = []
    for (sx, sy), (dx, dy) in zip(src_pts, dst_pts):
        matrix.append([dx, dy, 1.0, 0.0, 0.0, 0.0, -sx * dx, -sx * dy])
        matrix.append([0.0, 0.0, 0.0, dx, dy, 1.0, -sy * dx, -sy * dy])
        rhs.append(float(sx))
        rhs.append(float(sy))
    return _solve_8x8(matrix, rhs)


def _composition_mode(blend_mode: str) -> QPainter.CompositionMode:
    if blend_mode == "multiply":
        return QPainter.CompositionMode.CompositionMode_Multiply
    if blend_mode == "screen":
        return QPainter.CompositionMode.CompositionMode_Screen
    return QPainter.CompositionMode.CompositionMode_SourceOver


def _draw_fitted_qimage(
    painter: QPainter,
    src_img: QImage,
    target: QRectF,
    slot: ArtSlot,
) -> None:
    if target.width() <= 0 or target.height() <= 0 or src_img.isNull():
        return
    zoom = max(0.1, float(slot.inner_zoom))
    if slot.fit_mode == "stretch":
        w, h = target.width() * zoom, target.height() * zoom
    else:
        sw, sh = max(1, src_img.width()), max(1, src_img.height())
        scale_w = target.width() / sw
        scale_h = target.height() / sh
        base = max(scale_w, scale_h) if slot.fit_mode == "cover" else min(scale_w, scale_h)
        w, h = sw * base * zoom, sh * base * zoom
    draw_rect = QRectF(
        target.center().x() - w / 2.0 + slot.inner_offset_x,
        target.center().y() - h / 2.0 + slot.inner_offset_y,
        w,
        h,
    )
    painter.drawImage(draw_rect, src_img, QRectF(src_img.rect()))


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

    # Calcular vectores unitarios, largos de arista y distancia tangente deseada en cada esquina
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
        theta = math.pi - alpha  # giro exterior en la esquina
        thetas.append(theta)
        if alpha < 1e-3 or theta < 1e-3:
            cutbacks.append(0.0)
        else:
            tan_half = max(0.15, math.tan(alpha * 0.5))
            cutbacks.append(r_list[i] / tan_half)

    # Limitar simétricamente los recortes para que esquinas vecinas nunca se solapen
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

    # Trazar contorno con curvas cúbicas circulares exactas en cada esquina redondeada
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


def render_slot_layer(
    slot: ArtSlot,
    src_img: QImage,
    canvas_w: int,
    canvas_h: int,
    supersample: int = 2,
    template_img: Optional[QImage] = None,
) -> QImage:
    """Renderiza una zona (vector de N esquinas o disc) en un QImage RGBA8888."""
    ss = max(1, int(supersample))
    ss_w = max(1, int(canvas_w) * ss)
    ss_h = max(1, int(canvas_h) * ss)

    layer_ss = QImage(ss_w, ss_h, QImage.Format.Format_RGBA8888)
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
        _draw_fitted_qimage(p, src_img, QRectF(cx - r_out, cy - r_out, r_out * 2.0, r_out * 2.0), slot)

    elif len(slot.points) >= 3:  # vector (y compatibilidad quad)
        radii = slot.ensure_corner_radii()
        clip_path = build_rounded_polygon_path(slot.points, radii, scale=float(ss))
        p.setClipPath(clip_path)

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
                _draw_fitted_qimage(p, src_img, src_rect, slot)
                p.restore()
                warped_drawn = True

        if not warped_drawn:
            _draw_fitted_qimage(p, src_img, clip_path.boundingRect(), slot)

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

    return layer


def render_template(
    template: ArtTemplate,
    slot_images: dict[str, str | Path | QImage],
    supersample: int = 2,
) -> QImage:
    """Compone todas las zonas y la imagen del template en un QImage RGBA8888 final."""
    w, h = max(1, int(template.canvas_width)), max(1, int(template.canvas_height))
    canvas = QImage(w, h, QImage.Format.Format_RGBA8888)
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
        render_queue.append((int(slot.z_index), idx, "slot", slot))
    if template_img is not None:
        render_queue.append((int(template.template_z_index), len(template.slots) + 1, "template", template_img))

    render_queue.sort(key=lambda item: (item[0], item[1]))

    cp = QPainter(canvas)
    cp.setRenderHint(QPainter.RenderHint.Antialiasing, True)
    cp.setRenderHint(QPainter.RenderHint.SmoothPixmapTransform, True)

    for _, _, kind, obj in render_queue:
        if kind == "template":
            cp.save()
            cp.setOpacity(max(0.0, min(1.0, float(template.template_opacity))))
            cp.setCompositionMode(_composition_mode(template.template_blend_mode))
            cp.drawImage(QRectF(0, 0, w, h), obj, QRectF(obj.rect()))  # type: ignore[arg-type]
            cp.restore()
        else:
            slot: ArtSlot = obj  # type: ignore[assignment]
            src_ref = slot_images.get(slot.id) or slot.sample_image_path
            if not src_ref:
                continue
            if isinstance(src_ref, QImage):
                src_im = src_ref
            elif os.path.isfile(str(src_ref)):
                src_im = QImage(str(src_ref))
            else:
                continue
            if src_im.isNull():
                continue
            layer = render_slot_layer(slot, src_im, w, h, supersample=supersample, template_img=template_img)
            cp.save()
            cp.setOpacity(max(0.0, min(1.0, float(slot.opacity))))
            cp.setCompositionMode(_composition_mode(slot.blend_mode))
            cp.drawImage(0, 0, layer)
            cp.restore()

    cp.end()
    return canvas


def batch_render_template(
    template: ArtTemplate,
    items: Sequence[tuple[str, str | Path]],
    slot_id: str,
    output_dir: str | Path,
    output_ext: str = ".png",
    supersample: int = 2,
    progress_cb: Optional[Callable[[int, int, str], None]] = None,
    cancel_event: Optional[threading.Event] = None,
) -> tuple[int, int, list[str]]:
    """Genera artes en lote para una lista de (output_stem, source_image_path)."""
    out_root = Path(output_dir)
    out_root.mkdir(parents=True, exist_ok=True)
    ext = output_ext if output_ext.startswith(".") else f".{output_ext}"
    ext = ext.lower()
    fmt = "JPEG" if ext in (".jpg", ".jpeg") else ("WEBP" if ext == ".webp" else "PNG")
    quality = 92 if fmt in ("JPEG", "WEBP") else -1

    total = len(items)
    ok_count = 0
    err_count = 0
    generated: list[str] = []

    for idx, (stem, src_path) in enumerate(items, start=1):
        if cancel_event and cancel_event.is_set():
            break
        if progress_cb:
            progress_cb(idx, total, str(stem))
        try:
            result = render_template(template, {slot_id: str(src_path)}, supersample=supersample)
            out_file = out_root / f"{stem}{ext}"
            if result.save(str(out_file), fmt, quality):
                generated.append(str(out_file))
                ok_count += 1
            else:
                err_count += 1
        except Exception:
            err_count += 1

    return ok_count, err_count, generated
