"""PlayNexus Art Studio — Motor de composición, perspectiva y generación en lote.

Permite definir templates reutilizables (.pnart en JSON) con zonas deformables
(quad de 4 esquinas, disco con agujero central, rectángulo redondeado),
modos de fusión y exportación individual o masiva usando Pillow + NumPy.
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


VALID_SHAPES = ("quad", "disc", "rounded_rect")
VALID_FIT_MODES = ("cover", "contain", "stretch")
VALID_BLEND_MODES = ("normal", "multiply", "screen")


@dataclass
class ArtSlot:
    """Zona de imagen dentro de un template de Art Studio."""

    id: str = field(default_factory=lambda: uuid.uuid4().hex[:8])
    name: str = "Zona 1"
    shape: str = "quad"
    # quad: [[x0,y0], [x1,y1], [x2,y2], [x3,y3]] (TL, TR, BR, BL)
    # disc: [[cx, cy]]
    # rounded_rect: [[x, y], [x + w, y + h]]
    points: list[list[float]] = field(
        default_factory=lambda: [[100.0, 100.0], [500.0, 100.0], [500.0, 600.0], [100.0, 600.0]]
    )
    outer_radius: float = 250.0
    inner_radius: float = 45.0
    corner_radius: float = 24.0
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

    def to_dict(self) -> dict:
        return asdict(self)

    @classmethod
    def from_dict(cls, data: dict) -> "ArtSlot":
        valid_fields = {f.name for f in cls.__dataclass_fields__.values()}
        filtered = {k: v for k, v in data.items() if k in valid_fields}
        return cls(**filtered)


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
    target_media_type: str = "boxart"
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
            "target_media_type": self.target_media_type,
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
            target_media_type=str(data.get("target_media_type", "boxart")),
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


def render_slot_layer(
    slot: ArtSlot,
    src_img: QImage,
    canvas_w: int,
    canvas_h: int,
    supersample: int = 2,
    template_img: Optional[QImage] = None,
) -> QImage:
    """Renderiza una zona (quad, disc o rounded_rect) en un QImage RGBA8888."""
    ss = max(1, int(supersample))
    ss_w = max(1, int(canvas_w) * ss)
    ss_h = max(1, int(canvas_h) * ss)

    layer_ss = QImage(ss_w, ss_h, QImage.Format.Format_RGBA8888)
    layer_ss.fill(Qt.GlobalColor.transparent)
    p = QPainter(layer_ss)
    p.setRenderHint(QPainter.RenderHint.Antialiasing, True)
    p.setRenderHint(QPainter.RenderHint.SmoothPixmapTransform, True)

    if slot.shape == "quad" and len(slot.points) >= 4:
        dst_poly = QPolygonF([QPointF(float(pt[0]) * ss, float(pt[1]) * ss) for pt in slot.points[:4]])
        clip_path = QPainterPath()
        clip_path.addPolygon(dst_poly)
        clip_path.closeSubpath()
        p.setClipPath(clip_path)

        src_rect = QRectF(0, 0, src_img.width(), src_img.height())
        src_poly = QPolygonF([
            src_rect.topLeft(),
            src_rect.topRight(),
            src_rect.bottomRight(),
            src_rect.bottomLeft(),
        ])
        tx = QTransform()
        if QTransform.quadToQuad(src_poly, dst_poly, tx):
            p.setTransform(tx, combine=True)
            p.drawImage(0, 0, src_img)

    elif slot.shape == "disc":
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

    else:  # rounded_rect
        if len(slot.points) >= 2:
            x0, y0 = float(slot.points[0][0]) * ss, float(slot.points[0][1]) * ss
            x1, y1 = float(slot.points[1][0]) * ss, float(slot.points[1][1]) * ss
        else:
            x0, y0, x1, y1 = 0.0, 0.0, float(ss_w), float(ss_h)
        rect = QRectF(min(x0, x1), min(y0, y1), abs(x1 - x0), abs(y1 - y0))
        path = QPainterPath()
        path.addRoundedRect(rect, float(slot.corner_radius) * ss, float(slot.corner_radius) * ss)
        p.setClipPath(path)
        _draw_fitted_qimage(p, src_img, rect, slot)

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
