"""Canvas interactivo WYSIWYG para PlayNexus Art Studio.

Soporta:
- Zoom/paneo (rueda, botón central o Espacio + arrastrar) y fondo ajedrezado o color sólido.
- Renderizado 100% fiel con estilos de capa (sombra, trazo, resplandor), ajustes de color/blur,
  máscara alfa del template en vivo, stickers y texto artístico 3D con metadatos dinámicos.
- 4 modos de herramienta:
  1. Vértices / Perspectiva 3D ('vertex') con lupa 3x, multi-selección y restricción Shift 0°/45°/90°.
  2. Caja de Transformación ('bbox') con 8 tiradores de escala y manija superior de rotación libre.
  3. Reencuadre Interno ('pan_inner' o Alt + Arrastrar, y directo en Generar Media).
  4. Varita Mágica ('magic_wand') para auto-detectar huecos transparentes o de color en 1 clic.
- Guías magnéticas inteligentes (Smart Guides & Snap), ajuste con flechas (1 px / 10 px),
  alineación rápida, deshacer/rehacer sincronizado y Drag & Drop directo.
"""

from __future__ import annotations

import copy
import json
import math
import os
from pathlib import Path
from typing import Any, Optional

from PySide6.QtCore import QPointF, QRectF, Qt, Signal
from PySide6.QtGui import (
    QBrush,
    QColor,
    QDragEnterEvent,
    QDropEvent,
    QFont,
    QImage,
    QKeyEvent,
    QMouseEvent,
    QPainter,
    QPainterPath,
    QPen,
    QPixmap,
    QPolygonF,
    QWheelEvent,
)
from PySide6.QtWidgets import QWidget

from playnexus.i18n import tr
from playnexus.services.art_studio import (
    ArtSlot,
    ArtTemplate,
    SlotSubImage,
    build_rounded_polygon_path,
    composition_mode_for_blend,
    detect_template_window_quad,
    render_slot_layer,
)


_IMAGE_EXTS = {".png", ".jpg", ".jpeg", ".webp", ".bmp"}

_SLOT_PALETTE = [
    QColor(0, 212, 255, 110),   # Cian
    QColor(255, 196, 64, 110),  # Ámbar
    QColor(74, 222, 128, 110),  # Verde
    QColor(244, 114, 182, 110), # Magenta
    QColor(167, 139, 250, 110), # Violeta
    QColor(251, 146, 60, 110),  # Naranja
]

_BBOX_HANDLES = ("nw", "n", "ne", "e", "se", "s", "sw", "w")


class ArtStudioCanvas(QWidget):
    """Lienzo interactivo profesional para editar y previsualizar templates de Art Studio."""

    slot_selected = Signal(str)
    slot_modified = Signal(str)
    corners_selected = Signal()
    image_dropped_on_slot = Signal(str, str)
    template_image_dropped = Signal(str)
    history_changed = Signal()
    tool_mode_changed = Signal(str)
    magic_wand_result = Signal(bool, str)  # (success, message)

    def __init__(self, parent: Optional[QWidget] = None):
        super().__init__(parent)
        self.setAcceptDrops(True)
        self.setMouseTracking(True)
        self.setFocusPolicy(Qt.FocusPolicy.StrongFocus)

        self.template: ArtTemplate = ArtTemplate()
        self.selected_slot_id: Optional[str] = None
        self.selected_corner_indices: set[int] = set()
        self.show_guides: bool = True
        self.edit_mode: bool = True
        self.snap_enabled: bool = True
        self.magic_wand_tolerance: int = 30
        self.tool_mode: str = "vertex"  # 'vertex', 'bbox', 'pan_inner', 'magic_wand'

        # Contexto opcional para previsualizar juegos reales en Generar Media
        self.preview_game_context: Optional[dict[str, Any]] = None
        self.slot_image_overrides: dict[str, str] = {}
        self.selected_sub_image_by_slot: dict[str, str] = {}

        self._zoom: float = 0.6
        self._pan: QPointF = QPointF(40.0, 40.0)
        self._pixmap_cache: dict[str, tuple[int, QPixmap]] = {}
        self._qimage_cache: dict[str, tuple[int, QImage]] = {}
        self._slot_render_cache: dict[str, tuple[str, QPixmap]] = {}

        # Estado de interacción
        self._space_pressed: bool = False
        self._drag_mode: Optional[str] = None
        self._drag_handle_idx: int = -1
        self._drag_bbox_handle: str = ""
        self._drag_start_view: QPointF = QPointF()
        self._drag_start_canvas: QPointF = QPointF()
        self._drag_start_points: list[list[float]] = []
        self._drag_start_bbox: QRectF = QRectF()
        self._drag_start_radii: tuple[float, float] = (0.0, 0.0)
        self._drag_start_inner_offset: tuple[float, float] = (0.0, 0.0)
        self._drag_start_inner_rot: float = 0.0
        self._drag_start_angle: float = 0.0
        self._live_rotation_deg: Optional[float] = None
        self._drag_start_pan: QPointF = QPointF()
        self._cursor_view_pos: Optional[QPointF] = None
        self._active_snap_lines: list[tuple[str, float]] = []

        # Undo / Redo
        self._undo_stack: list[dict] = []
        self._redo_stack: list[dict] = []

        self._checker_brush = self._build_checker_brush()

    @staticmethod
    def _build_checker_brush() -> QBrush:
        tile = QPixmap(24, 24)
        tile.fill(QColor(42, 45, 52))
        p = QPainter(tile)
        p.fillRect(0, 0, 12, 12, QColor(54, 58, 66))
        p.fillRect(12, 12, 12, 12, QColor(54, 58, 66))
        p.end()
        return QBrush(tile)

    def set_tool_mode(self, mode: str) -> None:
        norm = mode if mode in ("vertex", "bbox", "pan_inner", "magic_wand") else "vertex"
        if self.tool_mode != norm:
            self.tool_mode = norm
            if norm == "magic_wand":
                self.setCursor(Qt.CursorShape.CrossCursor)
            elif norm == "pan_inner":
                self.setCursor(Qt.CursorShape.OpenHandCursor)
            else:
                self.setCursor(Qt.CursorShape.ArrowCursor)
            self.tool_mode_changed.emit(norm)
            self.update()

    def set_template(self, template: ArtTemplate, reset_view: bool = True) -> None:
        self.template = template
        self.selected_slot_id = template.slots[0].id if template.slots else None
        self.selected_corner_indices.clear()
        self.slot_image_overrides.clear()
        self.selected_sub_image_by_slot.clear()
        for s in template.slots:
            if s.sub_images:
                self.selected_sub_image_by_slot[s.id] = s.sub_images[-1].id
        self._slot_render_cache.clear()
        self._undo_stack.clear()
        self._redo_stack.clear()
        if reset_view:
            self.fit_to_view()
        self.update()

    def get_active_sub_image(self, slot: Optional[ArtSlot] = None) -> Optional[SlotSubImage]:
        target_slot = slot if slot is not None else self._find_slot(self.selected_slot_id)
        if target_slot is None or not target_slot.sub_images:
            return None
        wanted_id = self.selected_sub_image_by_slot.get(target_slot.id, "")
        for sub in target_slot.sub_images:
            if sub.id == wanted_id:
                return sub
        top_sub = target_slot.sub_images[-1]
        self.selected_sub_image_by_slot[target_slot.id] = top_sub.id
        return top_sub

    def set_active_sub_image(self, slot_id: str, sub_id: str) -> None:
        self.selected_sub_image_by_slot[slot_id] = sub_id

    def get_framing_target(self, slot: Optional[ArtSlot] = None) -> Optional[ArtSlot | SlotSubImage]:
        target_slot = slot if slot is not None else self._find_slot(self.selected_slot_id)
        if target_slot is None:
            return None
        if target_slot.sub_images:
            return self.get_active_sub_image(target_slot)
        return target_slot

    def add_sub_image_to_slot(self, slot: ArtSlot, image_path: str) -> SlotSubImage:
        is_first = len(slot.sub_images) == 0
        sub = SlotSubImage(
            name=Path(image_path).name,
            image_path=image_path,
            visible=True,
            opacity=1.0,
            blend_mode="normal",
            fit_mode=slot.fit_mode if is_first else "contain",
            inner_zoom=float(slot.inner_zoom) if is_first else 1.0,
            inner_offset_x=float(slot.inner_offset_x) if is_first else 0.0,
            inner_offset_y=float(slot.inner_offset_y) if is_first else 0.0,
            inner_rotation=float(slot.inner_rotation) if is_first else 0.0,
            flip_h=bool(slot.flip_h) if is_first else False,
            flip_v=bool(slot.flip_v) if is_first else False,
        )
        slot.sub_images.append(sub)
        self.selected_sub_image_by_slot[slot.id] = sub.id
        self.invalidate_render_cache(slot.id)
        return sub

    def clear_pixmap_cache(self) -> None:
        self._pixmap_cache.clear()
        self._qimage_cache.clear()
        self._slot_render_cache.clear()
        self.update()

    def invalidate_render_cache(self, slot_id: Optional[str] = None) -> None:
        if slot_id:
            self._slot_render_cache.pop(slot_id, None)
        else:
            self._slot_render_cache.clear()

    def _file_mtime_ns(self, path: str) -> int:
        try:
            return os.stat(path).st_mtime_ns
        except OSError:
            return 0

    def _get_pixmap(self, path: str) -> Optional[QPixmap]:
        if not path or not os.path.isfile(path):
            return None
        mt = self._file_mtime_ns(path)
        cached = self._pixmap_cache.get(path)
        if cached is not None and cached[0] == mt:
            return cached[1]
        pm = QPixmap(path)
        if pm.isNull():
            return None
        self._pixmap_cache[path] = (mt, pm)
        return pm

    def _get_qimage(self, path: str) -> Optional[QImage]:
        if not path or not os.path.isfile(path):
            return None
        mt = self._file_mtime_ns(path)
        cached = self._qimage_cache.get(path)
        if cached is not None and cached[0] == mt:
            return cached[1]
        im = QImage(path)
        if im.isNull():
            return None
        rgba = im.convertToFormat(QImage.Format.Format_RGBA8888)
        self._qimage_cache[path] = (mt, rgba)
        return rgba

    def push_undo(self) -> None:
        self._undo_stack.append(copy.deepcopy(self.template.to_dict()))
        if len(self._undo_stack) > 50:
            self._undo_stack.pop(0)
        self._redo_stack.clear()

    def undo(self) -> bool:
        if not self._undo_stack:
            return False
        self._redo_stack.append(copy.deepcopy(self.template.to_dict()))
        self.template = ArtTemplate.from_dict(self._undo_stack.pop())
        self._slot_render_cache.clear()
        if self.selected_slot_id and not self._find_slot(self.selected_slot_id):
            self.selected_slot_id = self.template.slots[0].id if self.template.slots else None
        self.history_changed.emit()
        self.update()
        return True

    def redo(self) -> bool:
        if not self._redo_stack:
            return False
        self._undo_stack.append(copy.deepcopy(self.template.to_dict()))
        self.template = ArtTemplate.from_dict(self._redo_stack.pop())
        self._slot_render_cache.clear()
        self.history_changed.emit()
        self.update()
        return True

    def fit_to_view(self) -> None:
        vw, vh = max(1, self.width()), max(1, self.height())
        cw, ch = max(1, self.template.canvas_width), max(1, self.template.canvas_height)
        margin = 48.0
        scale = min((vw - margin) / cw, (vh - margin) / ch)
        self._zoom = max(0.08, min(4.0, scale))
        self._pan = QPointF((vw - cw * self._zoom) / 2.0, (vh - ch * self._zoom) / 2.0)
        self.update()

    def set_zoom(self, zoom: float) -> None:
        self._zoom = max(0.08, min(6.0, float(zoom)))
        self.update()

    def canvas_to_view(self, pt: QPointF) -> QPointF:
        return QPointF(pt.x() * self._zoom + self._pan.x(), pt.y() * self._zoom + self._pan.y())

    def view_to_canvas(self, pt: QPointF) -> QPointF:
        return QPointF((pt.x() - self._pan.x()) / self._zoom, (pt.y() - self._pan.y()) / self._zoom)

    def _find_slot(self, slot_id: Optional[str]) -> Optional[ArtSlot]:
        if not slot_id:
            return None
        for s in self.template.slots:
            if s.id == slot_id:
                return s
        return None

    # ------------------------------------------------------------------
    # Alineación Rápida y Espejado
    # ------------------------------------------------------------------
    def align_selected_slot(self, action: str) -> bool:
        """Aplica alineación rápida ('center_h', 'center_v', 'fit_canvas', 'square_rect') a la capa activa."""
        sel = self._find_slot(self.selected_slot_id)
        if sel is None or sel.locked:
            return False
        cw, ch = float(self.template.canvas_width), float(self.template.canvas_height)
        br = sel.bounding_rect()
        self.push_undo()

        if action == "center_h":
            dx = (cw * 0.5) - br.center().x()
            sel.points = [[round(p[0] + dx, 1), round(p[1], 1)] for p in sel.points]
        elif action == "center_v":
            dy = (ch * 0.5) - br.center().y()
            sel.points = [[round(p[0], 1), round(p[1] + dy, 1)] for p in sel.points]
        elif action == "fit_canvas":
            if sel.shape == "disc":
                sel.points = [[round(cw * 0.5, 1), round(ch * 0.5, 1)]]
                sel.outer_radius = round(min(cw, ch) * 0.48, 1)
            else:
                sel.points = [[0.0, 0.0], [cw, 0.0], [cw, ch], [0.0, ch]]
                sel.ensure_corner_radii()
        elif action == "square_rect" and sel.shape != "disc":
            sel.points = [
                [round(br.left(), 1), round(br.top(), 1)],
                [round(br.right(), 1), round(br.top(), 1)],
                [round(br.right(), 1), round(br.bottom(), 1)],
                [round(br.left(), 1), round(br.bottom(), 1)],
            ]
            sel.ensure_corner_radii()
        else:
            return False

        self.invalidate_render_cache(sel.id)
        self.slot_modified.emit(sel.id)
        self.update()
        return True

    def flip_selected_slot(self, horizontal: bool = True) -> bool:
        sel = self._find_slot(self.selected_slot_id)
        if sel is None or sel.locked:
            return False
        self.push_undo()
        if horizontal:
            sel.flip_h = not sel.flip_h
        else:
            sel.flip_v = not sel.flip_v
        self.invalidate_render_cache(sel.id)
        self.slot_modified.emit(sel.id)
        self.update()
        return True

    # ------------------------------------------------------------------
    # Snapping / Guías Magnéticas Inteligentes
    # ------------------------------------------------------------------
    def _snap_point(self, pt: QPointF, exclude_slot_id: Optional[str], exclude_vertex_idx: int = -1) -> QPointF:
        self._active_snap_lines.clear()
        if not self.snap_enabled:
            return pt

        cw, ch = float(self.template.canvas_width), float(self.template.canvas_height)
        tol = 7.0 / max(0.15, self._zoom)

        x_targets = [0.0, cw * 0.5, cw]
        y_targets = [0.0, ch * 0.5, ch]

        for s in self.template.slots:
            if not s.visible:
                continue
            if s.id == exclude_slot_id:
                for idx, p in enumerate(s.points):
                    if idx != exclude_vertex_idx and exclude_vertex_idx >= 0:
                        x_targets.append(float(p[0]))
                        y_targets.append(float(p[1]))
                continue
            br = s.bounding_rect()
            x_targets.extend([br.left(), br.center().x(), br.right()])
            y_targets.extend([br.top(), br.center().y(), br.bottom()])
            for p in s.points:
                x_targets.append(float(p[0]))
                y_targets.append(float(p[1]))

        sx, sy = pt.x(), pt.y()
        best_dx = tol + 1.0
        snap_x: Optional[float] = None
        for tx in x_targets:
            d = abs(sx - tx)
            if d <= tol and d < best_dx:
                best_dx = d
                snap_x = tx

        best_dy = tol + 1.0
        snap_y: Optional[float] = None
        for ty in y_targets:
            d = abs(sy - ty)
            if d <= tol and d < best_dy:
                best_dy = d
                snap_y = ty

        if snap_x is not None:
            sx = snap_x
            self._active_snap_lines.append(("v", snap_x))
        if snap_y is not None:
            sy = snap_y
            self._active_snap_lines.append(("h", snap_y))
        return QPointF(round(sx, 1), round(sy, 1))

    # ------------------------------------------------------------------
    # Painting
    # ------------------------------------------------------------------
    def paintEvent(self, event) -> None:  # noqa: N802
        painter = QPainter(self)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing, True)
        painter.setRenderHint(QPainter.RenderHint.SmoothPixmapTransform, True)

        painter.fillRect(self.rect(), QColor(24, 26, 31))
        self._paint_scene(painter)

        if self._drag_mode == "handle" and self._cursor_view_pos is not None:
            self._paint_magnifier(painter, self._cursor_view_pos)

    def _get_template_scaled_qimage(self) -> Optional[QImage]:
        if not self.template.template_image_path:
            return None
        im = self._get_qimage(self.template.template_image_path)
        if im is None:
            return None
        cw, ch = max(1, self.template.canvas_width), max(1, self.template.canvas_height)
        if im.width() != cw or im.height() != ch:
            return im.scaled(cw, ch, Qt.AspectRatioMode.IgnoreAspectRatio, Qt.TransformationMode.SmoothTransformation)
        return im

    def _paint_scene(self, painter: QPainter) -> None:
        cw, ch = max(1, self.template.canvas_width), max(1, self.template.canvas_height)
        canvas_rect = QRectF(
            self._pan.x(),
            self._pan.y(),
            cw * self._zoom,
            ch * self._zoom,
        )

        # Fondo ajedrezado o color sólido configurado en el template
        painter.save()
        painter.setClipRect(canvas_rect)
        bg_col = (self.template.background_color or "").strip()
        if bg_col and QColor(bg_col).isValid():
            painter.fillRect(canvas_rect, QColor(bg_col))
        else:
            painter.fillRect(canvas_rect, self._checker_brush)
        painter.restore()

        # Pila de capas visibles ordenada por z_index
        queue: list[tuple[int, int, str, object]] = []
        for idx, slot in enumerate(self.template.slots):
            if slot.visible:
                queue.append((int(slot.z_index), idx, "slot", slot))
        tpl_pm = self._get_pixmap(self.template.template_image_path) if self.template.template_visible else None
        if tpl_pm is not None:
            queue.append((int(self.template.template_z_index), len(self.template.slots) + 1, "template", tpl_pm))
        queue.sort(key=lambda item: (item[0], item[1]))

        tpl_qimg: Optional[QImage] = None
        if any(s.visible and s.use_template_alpha_mask for s in self.template.slots):
            tpl_qimg = self._get_template_scaled_qimage()

        painter.save()
        painter.translate(self._pan)
        painter.scale(self._zoom, self._zoom)

        for _, _, kind, obj in queue:
            if kind == "template":
                painter.save()
                painter.setOpacity(max(0.0, min(1.0, self.template.template_opacity)))
                painter.setCompositionMode(composition_mode_for_blend(self.template.template_blend_mode))
                painter.drawPixmap(QRectF(0, 0, cw, ch), obj, QRectF(obj.rect()))  # type: ignore[arg-type]
                painter.restore()
            else:
                self._paint_slot(painter, obj, tpl_qimg)  # type: ignore[arg-type]

        # Guías de zonas y controles de transformación
        if self.edit_mode and self.show_guides:
            for slot in self.template.slots:
                if slot.visible:
                    self._paint_slot_guides(painter, slot, is_selected=(slot.id == self.selected_slot_id))
        elif not self.edit_mode:
            sel = self._find_slot(self.selected_slot_id)
            if sel is not None and sel.visible and sel.is_media_zone:
                self._paint_gen_selection_outline(painter, sel)

        # Guías magnéticas activas durante arrastre
        if self._active_snap_lines:
            painter.save()
            snap_pen = QPen(QColor(244, 114, 182, 230), 1.4 / self._zoom, Qt.PenStyle.DashLine)
            painter.setPen(snap_pen)
            for axis, val in self._active_snap_lines:
                if axis == "v":
                    painter.drawLine(QPointF(val, 0.0), QPointF(val, float(ch)))
                else:
                    painter.drawLine(QPointF(0.0, val), QPointF(float(cw), val))
            painter.restore()

        painter.restore()

        # Borde del lienzo
        painter.setPen(QPen(QColor(95, 102, 118), 1.5))
        painter.setBrush(Qt.BrushStyle.NoBrush)
        painter.drawRect(canvas_rect)

    def _resolve_slot_source_path(self, slot: ArtSlot) -> str:
        if slot.id in self.slot_image_overrides:
            return self.slot_image_overrides[slot.id]
        if slot.shape == "sticker":
            return slot.sticker_image_path or slot.sample_image_path
        return slot.sample_image_path

    def _paint_slot(self, painter: QPainter, slot: ArtSlot, tpl_qimg: Optional[QImage]) -> None:
        cw, ch = max(1, self.template.canvas_width), max(1, self.template.canvas_height)
        has_sub_stack = slot.is_media_zone and bool(slot.sub_images)
        sub_entries: Optional[list[tuple[SlotSubImage, QImage]]] = None
        sub_mtime_sig = ""
        src_path = ""
        src_im: Optional[QImage] = None

        if has_sub_stack:
            sub_entries = []
            sig_parts: list[str] = []
            for sub in slot.sub_images:
                if not sub.visible or not sub.image_path:
                    continue
                qim_sub = self._get_qimage(sub.image_path)
                if qim_sub is not None:
                    mt_sub = self._file_mtime_ns(sub.image_path)
                    sig_parts.append(f"{sub.id}:{sub.image_path}:{mt_sub}")
                    sub_entries.append((sub, qim_sub))
            if not sub_entries:
                return
            sub_mtime_sig = ";".join(sig_parts)
        else:
            src_path = self._resolve_slot_source_path(slot)
            src_im = None if slot.shape == "text" else self._get_qimage(src_path)

        if not has_sub_stack and slot.shape != "text" and src_im is None:
            # Relleno translúcido de guía cuando una zona aún no tiene imagen cargada
            painter.save()
            try:
                slot_idx = next(i for i, s in enumerate(self.template.slots) if s.id == slot.id)
            except StopIteration:
                slot_idx = 0
            fill_c = _SLOT_PALETTE[slot_idx % len(_SLOT_PALETTE)]
            painter.setBrush(fill_c)
            painter.setPen(Qt.PenStyle.NoPen)
            if slot.shape == "disc" and slot.points:
                cx, cy = slot.points[0][0], slot.points[0][1]
                path = QPainterPath()
                path.addEllipse(QPointF(cx, cy), slot.outer_radius, slot.outer_radius)
                if slot.inner_radius > 0.5:
                    hole = QPainterPath()
                    hole.addEllipse(QPointF(cx, cy), slot.inner_radius, slot.inner_radius)
                    path = path.subtracted(hole)
                painter.drawPath(path)
                label_rect = QRectF(cx - slot.outer_radius, cy - slot.outer_radius, slot.outer_radius * 2, slot.outer_radius * 2)
            elif len(slot.points) >= 3:
                poly_path = build_rounded_polygon_path(slot.points, slot.ensure_corner_radii())
                painter.drawPath(poly_path)
                label_rect = poly_path.boundingRect()
            else:
                label_rect = QRectF()
            if label_rect.width() > 40 and label_rect.height() > 24:
                painter.setPen(QColor(248, 250, 252, 210))
                f = QFont("Segoe UI", max(10, int(min(label_rect.width(), label_rect.height()) * 0.08)), QFont.Weight.Bold)
                painter.setFont(f)
                painter.drawText(label_rect, Qt.AlignmentFlag.AlignCenter, slot.name)
            painter.restore()
            return

        # Construir clave de caché ligera para renderizado 100% WYSIWYG con efectos y máscara alfa
        ctx_sig = ""
        if slot.shape == "text" and self.preview_game_context:
            ctx_sig = json.dumps(self.preview_game_context, sort_keys=True, default=str)
        tpl_mtime = self._file_mtime_ns(self.template.template_image_path) if slot.use_template_alpha_mask else 0
        src_mtime = self._file_mtime_ns(src_path) if src_path else 0
        cache_sig = (
            f"{cw}x{ch}|{src_path}:{src_mtime}|{sub_mtime_sig}|{tpl_mtime}|"
            f"{ctx_sig}|{json.dumps(slot.to_dict(), sort_keys=True)}"
        )

        cached_entry = self._slot_render_cache.get(slot.id)
        if cached_entry is not None and cached_entry[0] == cache_sig:
            rendered_pm = cached_entry[1]
        else:
            qimg = render_slot_layer(
                slot,
                src_im,
                cw,
                ch,
                supersample=1,
                template_img=tpl_qimg,
                game_context=self.preview_game_context,
                sub_entries=sub_entries,
            )
            rendered_pm = QPixmap.fromImage(qimg)
            # Evitar inflar caché durante arrastre continuo; guardar solo la última revisión por slot
            self._slot_render_cache[slot.id] = (cache_sig, rendered_pm)

        if not rendered_pm.isNull():
            painter.save()
            painter.setOpacity(max(0.0, min(1.0, slot.opacity)))
            painter.setCompositionMode(composition_mode_for_blend(slot.blend_mode))
            painter.drawPixmap(0, 0, rendered_pm)
            painter.restore()

    def _paint_gen_selection_outline(self, painter: QPainter, slot: ArtSlot) -> None:
        painter.save()
        pen = QPen(QColor(56, 189, 248, 210), 2.0 / self._zoom, Qt.PenStyle.DashLine)
        painter.setPen(pen)
        painter.setBrush(Qt.BrushStyle.NoBrush)
        if slot.shape == "disc" and slot.points:
            cx, cy = slot.points[0][0], slot.points[0][1]
            painter.drawEllipse(QPointF(cx, cy), slot.outer_radius, slot.outer_radius)
        elif len(slot.points) >= 3:
            painter.drawPath(build_rounded_polygon_path(slot.points, slot.ensure_corner_radii()))
        painter.restore()

    def _get_bbox_handle_points(self, br: QRectF) -> dict[str, QPointF]:
        cx, cy = br.center().x(), br.center().y()
        rot_offset = 28.0 / self._zoom
        return {
            "nw": br.topLeft(),
            "n": QPointF(cx, br.top()),
            "ne": br.topRight(),
            "e": QPointF(br.right(), cy),
            "se": br.bottomRight(),
            "s": QPointF(cx, br.bottom()),
            "sw": br.bottomLeft(),
            "w": QPointF(br.left(), cy),
            "rot": QPointF(cx, br.top() - rot_offset),
        }

    def _paint_slot_guides(self, painter: QPainter, slot: ArtSlot, is_selected: bool) -> None:
        color = QColor(0, 212, 255) if is_selected else QColor(255, 196, 64, 165)
        pen = QPen(color, 2.0 / self._zoom)
        if not is_selected:
            pen.setStyle(Qt.PenStyle.DashLine)
        painter.setPen(pen)
        painter.setBrush(Qt.BrushStyle.NoBrush)

        # Modo Caja de Transformación (8 handles de escala + manija de rotación)
        if is_selected and self.tool_mode == "bbox":
            if slot.shape != "disc" and len(slot.points) >= 3:
                sub_pen = QPen(QColor(0, 212, 255, 110), 1.2 / self._zoom, Qt.PenStyle.DotLine)
                painter.setPen(sub_pen)
                painter.drawPath(build_rounded_polygon_path(slot.points, slot.ensure_corner_radii()))
            br = slot.bounding_rect()
            painter.setPen(QPen(QColor(56, 189, 248), 2.0 / self._zoom))
            painter.drawRect(br)

            handles = self._get_bbox_handle_points(br)
            # Tallo hacia la manija circular de rotación
            painter.drawLine(handles["n"], handles["rot"])
            self._draw_handle(painter, handles["rot"], QColor(74, 222, 128), highlighted=True)

            sq_r = 6.5 / self._zoom
            for hk in _BBOX_HANDLES:
                hp = handles[hk]
                painter.save()
                painter.setPen(QPen(QColor(15, 23, 42), 1.8 / self._zoom))
                painter.setBrush(QColor(56, 189, 248))
                painter.drawRect(QRectF(hp.x() - sq_r, hp.y() - sq_r, sq_r * 2.0, sq_r * 2.0))
                painter.restore()

            if self._live_rotation_deg is not None:
                painter.save()
                f = QFont("Segoe UI")
                f.setPixelSize(max(10, int(round(12.0 / self._zoom))))
                f.setBold(True)
                painter.setFont(f)
                painter.setPen(QColor(74, 222, 128))
                painter.drawText(
                    QPointF(handles["rot"].x() + 12.0 / self._zoom, handles["rot"].y()),
                    f"{self._live_rotation_deg:+.1f}°",
                )
                painter.restore()
            return

        if slot.shape == "disc" and slot.points:
            cx, cy = slot.points[0][0], slot.points[0][1]
            painter.drawEllipse(QPointF(cx, cy), slot.outer_radius, slot.outer_radius)
            painter.drawEllipse(QPointF(cx, cy), slot.inner_radius, slot.inner_radius)
            if is_selected:
                self._draw_handle(painter, QPointF(cx, cy), QColor(255, 220, 80))
                self._draw_handle(painter, QPointF(cx + slot.outer_radius, cy), color)
                self._draw_handle(painter, QPointF(cx, cy - slot.inner_radius), QColor(255, 110, 140))

        elif len(slot.points) >= 3:
            radii = slot.ensure_corner_radii() if slot.shape in ("vector", "sticker") else [0.0] * len(slot.points)
            rounded_path = build_rounded_polygon_path(slot.points, radii)
            painter.drawPath(rounded_path)

            if is_selected:
                if any(r > 0.5 for r in radii):
                    painter.save()
                    hull_pen = QPen(QColor(148, 163, 184, 120), 1.2 / self._zoom, Qt.PenStyle.DotLine)
                    painter.setPen(hull_pen)
                    painter.setBrush(Qt.BrushStyle.NoBrush)
                    painter.drawPolygon(QPolygonF([QPointF(p[0], p[1]) for p in slot.points]))
                    painter.restore()

                lbl_font = QFont()
                lbl_font.setPixelSize(max(8, int(round(11.0 / self._zoom))))
                lbl_font.setBold(True)
                for idx, p in enumerate(slot.points):
                    pt = QPointF(p[0], p[1])
                    is_corner_sel = idx in self.selected_corner_indices
                    h_col = QColor(250, 204, 21) if is_corner_sel else color
                    self._draw_handle(painter, pt, h_col, highlighted=is_corner_sel)
                    painter.save()
                    painter.setFont(lbl_font)
                    painter.setPen(QColor(250, 204, 21) if is_corner_sel else QColor(226, 232, 240))
                    offset = 10.0 / self._zoom
                    painter.drawText(QPointF(pt.x() + offset, pt.y() - offset * 0.4), f"{idx + 1}")
                    painter.restore()

    def _draw_handle(self, painter: QPainter, pos: QPointF, color: QColor, highlighted: bool = False) -> None:
        r = (8.5 if highlighted else 7.0) / self._zoom
        painter.save()
        if highlighted:
            halo_r = 12.5 / self._zoom
            painter.setPen(QPen(QColor(250, 204, 21, 190), 1.8 / self._zoom))
            painter.setBrush(Qt.BrushStyle.NoBrush)
            painter.drawEllipse(pos, halo_r, halo_r)
        painter.setPen(QPen(QColor(15, 18, 24), 2.0 / self._zoom))
        painter.setBrush(color)
        painter.drawEllipse(pos, r, r)
        painter.restore()

    def _paint_magnifier(self, painter: QPainter, view_pos: QPointF) -> None:
        """Dibuja una lupa de precisión 3x en la esquina superior derecha."""
        size = 136
        margin = 16
        loupe_rect = QRectF(self.width() - size - margin, margin, size, size)
        canvas_pt = self.view_to_canvas(view_pos)

        painter.save()
        clip = QPainterPath()
        clip.addEllipse(loupe_rect)
        painter.setClipPath(clip)
        painter.fillRect(loupe_rect, QColor(20, 22, 27))

        mag_zoom = self._zoom * 2.5
        painter.translate(loupe_rect.center() - QPointF(canvas_pt.x() * mag_zoom, canvas_pt.y() * mag_zoom))
        painter.scale(mag_zoom, mag_zoom)

        tpl_pm = self._get_pixmap(self.template.template_image_path)
        if tpl_pm is not None:
            painter.drawPixmap(
                QRectF(0, 0, self.template.canvas_width, self.template.canvas_height),
                tpl_pm,
                QRectF(tpl_pm.rect()),
            )
        painter.restore()

        painter.save()
        painter.setPen(QPen(QColor(0, 212, 255), 2.5))
        painter.setBrush(Qt.BrushStyle.NoBrush)
        painter.drawEllipse(loupe_rect)
        c = loupe_rect.center()
        painter.setPen(QPen(QColor(255, 80, 100, 200), 1.2))
        painter.drawLine(QPointF(c.x() - 12, c.y()), QPointF(c.x() + 12, c.y()))
        painter.drawLine(QPointF(c.x(), c.y() - 12), QPointF(c.x(), c.y() + 12))
        painter.restore()

    # ------------------------------------------------------------------
    # Hit Testing & Magic Wand
    # ------------------------------------------------------------------
    def _hit_test_bbox_handle(self, canvas_pt: QPointF, slot: ArtSlot) -> str:
        tol = 12.0 / self._zoom
        handles = self._get_bbox_handle_points(slot.bounding_rect())
        if math.hypot(canvas_pt.x() - handles["rot"].x(), canvas_pt.y() - handles["rot"].y()) <= tol:
            return "rot"
        for hk in _BBOX_HANDLES:
            hp = handles[hk]
            if math.hypot(canvas_pt.x() - hp.x(), canvas_pt.y() - hp.y()) <= tol:
                return hk
        return ""

    def _hit_test_handle(self, canvas_pt: QPointF, slot: ArtSlot) -> int:
        tol = 12.0 / self._zoom
        if slot.shape == "disc" and slot.points:
            cx, cy = slot.points[0][0], slot.points[0][1]
            pts = [
                (cx, cy),
                (cx + slot.outer_radius, cy),
                (cx, cy - slot.inner_radius),
            ]
            for i, (hx, hy) in enumerate(pts):
                if math.hypot(canvas_pt.x() - hx, canvas_pt.y() - hy) <= tol:
                    return i
        else:
            for i, p in enumerate(slot.points):
                if math.hypot(canvas_pt.x() - p[0], canvas_pt.y() - p[1]) <= tol:
                    return i
        return -1

    def _hit_test_edge(self, canvas_pt: QPointF, slot: ArtSlot) -> int:
        if slot.shape != "vector" or len(slot.points) < 3:
            return -1
        tol = 12.0 / self._zoom
        n = len(slot.points)
        px, py = canvas_pt.x(), canvas_pt.y()
        best_edge = -1
        best_dist = tol
        for i in range(n):
            ax, ay = slot.points[i][0], slot.points[i][1]
            bx, by = slot.points[(i + 1) % n][0], slot.points[(i + 1) % n][1]
            dx, dy = bx - ax, by - ay
            len_sq = dx * dx + dy * dy
            if len_sq < 1e-6:
                continue
            t = max(0.0, min(1.0, ((px - ax) * dx + (py - ay) * dy) / len_sq))
            proj_x = ax + t * dx
            proj_y = ay + t * dy
            dist = math.hypot(px - proj_x, py - proj_y)
            if dist <= best_dist:
                best_dist = dist
                best_edge = i
        return best_edge

    def _hit_test_slot_body(self, canvas_pt: QPointF) -> Optional[ArtSlot]:
        ordered = sorted(self.template.slots, key=lambda s: int(s.z_index), reverse=True)
        for slot in ordered:
            if not slot.visible:
                continue
            if slot.shape == "disc" and slot.points:
                cx, cy = slot.points[0][0], slot.points[0][1]
                if math.hypot(canvas_pt.x() - cx, canvas_pt.y() - cy) <= slot.outer_radius:
                    return slot
            elif len(slot.points) >= 3:
                poly = QPolygonF([QPointF(p[0], p[1]) for p in slot.points])
                if poly.containsPoint(canvas_pt, Qt.FillRule.OddEvenFill):
                    return slot
        return None

    def _apply_magic_wand_at(self, canvas_pt: QPointF) -> None:
        cw, ch = max(1, self.template.canvas_width), max(1, self.template.canvas_height)
        tpl_img = self._get_template_scaled_qimage()
        if tpl_img is None:
            # Fallback: buscar algún sticker visible
            for s in sorted(self.template.slots, key=lambda x: int(x.z_index), reverse=True):
                if s.visible and s.shape == "sticker" and s.sticker_image_path:
                    st_im = self._get_qimage(s.sticker_image_path)
                    if st_im is not None:
                        tpl_img = st_im.scaled(cw, ch, Qt.AspectRatioMode.IgnoreAspectRatio, Qt.TransformationMode.SmoothTransformation)
                        break

        if tpl_img is None:
            self.magic_wand_result.emit(
                False,
                tr("art_studio.wand.no_template", "Import a template image first to detect transparent or colored windows."),
            )
            return

        quad = detect_template_window_quad(
            tpl_img,
            canvas_pt.x(),
            canvas_pt.y(),
            cw,
            ch,
            tolerance=self.magic_wand_tolerance,
        )
        if not quad:
            self.magic_wand_result.emit(
                False,
                tr("art_studio.wand.not_found", "Could not detect a closed window around that point."),
            )
            return

        self.push_undo()
        sel = self._find_slot(self.selected_slot_id)
        if sel is not None and not sel.locked and sel.shape == "vector":
            sel.points = quad
            sel.corner_radii = [sel.corner_radius if sel.uniform_corners else 0.0] * 4
            sel.ensure_corner_radii()
            target_id = sel.id
        else:
            idx = sum(1 for s in self.template.slots if s.shape == "vector") + 1
            new_slot = ArtSlot(
                name=f"{tr('art_studio.shape.vector', 'Vector')} {idx}",
                shape="vector",
                points=quad,
                corner_radius=0.0,
                corner_radii=[0.0, 0.0, 0.0, 0.0],
                uniform_corners=True,
                z_index=max(0, self.template.template_z_index - 5),
            )
            self.template.slots.append(new_slot)
            self.selected_slot_id = new_slot.id
            target_id = new_slot.id

        self.selected_corner_indices.clear()
        self.invalidate_render_cache(target_id)
        self.set_tool_mode("vertex")
        self.slot_selected.emit(target_id)
        self.slot_modified.emit(target_id)
        self.magic_wand_result.emit(
            True,
            tr("art_studio.wand.applied", "Window detected and 4 corners fitted automatically."),
        )
        self.update()

    # ------------------------------------------------------------------
    # Mouse / Wheel / Keyboard / Drag&Drop
    # ------------------------------------------------------------------
    def mousePressEvent(self, event: QMouseEvent) -> None:  # noqa: N802
        self.setFocus()
        pos = event.position()
        self._cursor_view_pos = pos
        if event.button() == Qt.MouseButton.MiddleButton or (
            event.button() == Qt.MouseButton.LeftButton and self._space_pressed
        ):
            self._drag_mode = "pan"
            self._drag_start_view = pos
            self._drag_start_pan = QPointF(self._pan)
            self.setCursor(Qt.CursorShape.ClosedHandCursor)
            return

        canvas_pt = self.view_to_canvas(pos)

        # Clic derecho sobre una esquina de un Vector -> eliminar esa esquina (mínimo 3)
        if event.button() == Qt.MouseButton.RightButton:
            if self.edit_mode:
                sel = self._find_slot(self.selected_slot_id)
                if sel is not None and not sel.locked and sel.shape == "vector" and len(sel.points) > 3:
                    h_idx = self._hit_test_handle(canvas_pt, sel)
                    if h_idx >= 0:
                        self.push_undo()
                        sel.ensure_corner_radii()
                        sel.points.pop(h_idx)
                        sel.corner_radii.pop(h_idx)
                        self.selected_corner_indices = {
                            (i - 1 if i > h_idx else i)
                            for i in self.selected_corner_indices
                            if i != h_idx
                        }
                        self.invalidate_render_cache(sel.id)
                        self.slot_modified.emit(sel.id)
                        self.corners_selected.emit()
                        self.update()
            return

        if event.button() != Qt.MouseButton.LeftButton:
            return

        # Modo Generar Media (edit_mode == False): clic selecciona zona y arrastrar reencuadra la sub-imagen activa
        if not self.edit_mode:
            hit = self._hit_test_slot_body(canvas_pt)
            if hit is not None and hit.is_media_zone:
                if self.selected_slot_id != hit.id:
                    self.selected_slot_id = hit.id
                    self.slot_selected.emit(hit.id)
                has_loaded_img = bool(hit.sub_images) or bool(self._resolve_slot_source_path(hit))
                target = self.get_framing_target(hit)
                if has_loaded_img and target is not None:
                    self._drag_mode = "pan_inner"
                    self._drag_start_canvas = canvas_pt
                    self._drag_start_inner_offset = (target.inner_offset_x, target.inner_offset_y)
                    self.setCursor(Qt.CursorShape.ClosedHandCursor)
                self.update()
            else:
                self._drag_mode = "pan"
                self._drag_start_view = pos
                self._drag_start_pan = QPointF(self._pan)
            return

        # Herramienta Varita Mágica
        if self.tool_mode == "magic_wand":
            self._apply_magic_wand_at(canvas_pt)
            return

        mods = event.modifiers()
        sel = self._find_slot(self.selected_slot_id)

        # Alt + Arrastrar o modo 'pan_inner' -> mover imagen interna dentro de la máscara
        if (mods & Qt.KeyboardModifier.AltModifier) or self.tool_mode == "pan_inner":
            hit_inner = self._hit_test_slot_body(canvas_pt) or sel
            if hit_inner is not None and not hit_inner.locked:
                if self.selected_slot_id != hit_inner.id:
                    self.selected_slot_id = hit_inner.id
                    self.slot_selected.emit(hit_inner.id)
                target = self.get_framing_target(hit_inner)
                if target is not None:
                    self.push_undo()
                    self._drag_mode = "pan_inner"
                    self._drag_start_canvas = canvas_pt
                    self._drag_start_inner_offset = (target.inner_offset_x, target.inner_offset_y)
                    self.setCursor(Qt.CursorShape.ClosedHandCursor)
                    self.update()
                    return

        # Modo Caja de Transformación (8 handles de escala + rotación)
        if self.tool_mode == "bbox" and sel is not None and sel.visible and not sel.locked:
            bh = self._hit_test_bbox_handle(canvas_pt, sel)
            if bh:
                self.push_undo()
                self._drag_start_canvas = canvas_pt
                self._drag_start_points = [list(p) for p in sel.points]
                self._drag_start_bbox = sel.bounding_rect()
                self._drag_start_radii = (sel.outer_radius, sel.inner_radius)
                self._drag_start_inner_rot = sel.inner_rotation
                if bh == "rot":
                    self._drag_mode = "bbox_rotate"
                    c = self._drag_start_bbox.center()
                    self._drag_start_angle = math.atan2(canvas_pt.y() - c.y(), canvas_pt.x() - c.x())
                    self._live_rotation_deg = 0.0
                else:
                    self._drag_mode = "bbox_scale"
                    self._drag_bbox_handle = bh
                self.update()
                return

        # Modo Vértices estándar
        if sel is not None and sel.visible and not sel.locked and self.tool_mode == "vertex":
            h_idx = self._hit_test_handle(canvas_pt, sel)
            if h_idx >= 0:
                if sel.shape != "disc":
                    if mods & (Qt.KeyboardModifier.ControlModifier | Qt.KeyboardModifier.ShiftModifier):
                        if h_idx in self.selected_corner_indices:
                            self.selected_corner_indices.discard(h_idx)
                        else:
                            self.selected_corner_indices.add(h_idx)
                        self.corners_selected.emit()
                        self.update()
                        return
                    self.selected_corner_indices = {h_idx}
                    self.corners_selected.emit()
                self.push_undo()
                self._drag_mode = "handle"
                self._drag_handle_idx = h_idx
                self._drag_start_canvas = canvas_pt
                self._drag_start_points = [list(p) for p in sel.points]
                self.update()
                return

        hit = self._hit_test_slot_body(canvas_pt)
        if hit is not None:
            if self.selected_slot_id != hit.id:
                self.selected_slot_id = hit.id
                self.selected_corner_indices.clear()
                self.slot_selected.emit(hit.id)
            if not hit.locked:
                self.push_undo()
                self._drag_mode = "move_slot"
                self._drag_start_canvas = canvas_pt
                self._drag_start_points = [list(p) for p in hit.points]
                self._drag_start_bbox = hit.bounding_rect()
            self.update()
        else:
            self._drag_mode = "pan"
            self._drag_start_view = pos
            self._drag_start_pan = QPointF(self._pan)

    def mouseDoubleClickEvent(self, event: QMouseEvent) -> None:  # noqa: N802
        if not self.edit_mode or event.button() != Qt.MouseButton.LeftButton:
            return
        sel = self._find_slot(self.selected_slot_id)
        if sel is None or sel.locked or sel.shape != "vector":
            return
        canvas_pt = self.view_to_canvas(event.position())
        if self._hit_test_handle(canvas_pt, sel) >= 0:
            return
        edge_idx = self._hit_test_edge(canvas_pt, sel)
        if edge_idx >= 0:
            self.push_undo()
            sel.ensure_corner_radii()
            insert_at = edge_idx + 1
            sel.points.insert(insert_at, [round(canvas_pt.x(), 1), round(canvas_pt.y(), 1)])
            new_r = max(0.0, float(sel.corner_radius)) if sel.uniform_corners else 0.0
            sel.corner_radii.insert(insert_at, new_r)
            self.selected_corner_indices = {insert_at}
            self.invalidate_render_cache(sel.id)
            self.slot_modified.emit(sel.id)
            self.corners_selected.emit()
            self.update()

    def mouseMoveEvent(self, event: QMouseEvent) -> None:  # noqa: N802
        pos = event.position()
        self._cursor_view_pos = pos
        if self._drag_mode == "pan":
            delta = pos - self._drag_start_view
            self._pan = self._drag_start_pan + delta
            self.update()
            return

        sel = self._find_slot(self.selected_slot_id)
        if sel is None:
            return

        canvas_pt = self.view_to_canvas(pos)
        mods = event.modifiers()

        if self._drag_mode == "pan_inner":
            target = self.get_framing_target(sel)
            if target is not None:
                dx = canvas_pt.x() - self._drag_start_canvas.x()
                dy = canvas_pt.y() - self._drag_start_canvas.y()
                target.inner_offset_x = round(self._drag_start_inner_offset[0] + dx, 1)
                target.inner_offset_y = round(self._drag_start_inner_offset[1] + dy, 1)
                self.invalidate_render_cache(sel.id)
                self.slot_modified.emit(sel.id)
                self.update()
            return

        if self._drag_mode == "bbox_rotate":
            c = self._drag_start_bbox.center()
            cur_ang = math.atan2(canvas_pt.y() - c.y(), canvas_pt.x() - c.x())
            delta_rad = cur_ang - self._drag_start_angle
            delta_deg = math.degrees(delta_rad)
            if mods & Qt.KeyboardModifier.ShiftModifier:
                delta_deg = round(delta_deg / 15.0) * 15.0
                delta_rad = math.radians(delta_deg)
            self._live_rotation_deg = delta_deg
            if sel.shape == "disc":
                sel.inner_rotation = round(((self._drag_start_inner_rot + delta_deg + 180.0) % 360.0) - 180.0, 1)
            else:
                cos_a, sin_a = math.cos(delta_rad), math.sin(delta_rad)
                new_pts: list[list[float]] = []
                for px, py in self._drag_start_points:
                    rx, ry = px - c.x(), py - c.y()
                    nx = c.x() + rx * cos_a - ry * sin_a
                    ny = c.y() + rx * sin_a + ry * cos_a
                    new_pts.append([round(nx, 1), round(ny, 1)])
                sel.points = new_pts
            self.invalidate_render_cache(sel.id)
            self.slot_modified.emit(sel.id)
            self.update()
            return

        if self._drag_mode == "bbox_scale":
            sb = self._drag_start_bbox
            x0, y0, x1, y1 = sb.left(), sb.top(), sb.right(), sb.bottom()
            dx = canvas_pt.x() - self._drag_start_canvas.x()
            dy = canvas_pt.y() - self._drag_start_canvas.y()
            hk = self._drag_bbox_handle

            if "w" in hk:
                x0 = min(x1 - 12.0, x0 + dx)
            if "e" in hk:
                x1 = max(x0 + 12.0, x1 + dx)
            if "n" in hk:
                y0 = min(y1 - 12.0, y0 + dy)
            if "s" in hk:
                y1 = max(y0 + 12.0, y1 + dy)

            nw, nh = x1 - x0, y1 - y0
            ow, oh = max(1.0, sb.width()), max(1.0, sb.height())

            if (mods & Qt.KeyboardModifier.ShiftModifier) or sel.shape == "disc":
                ratio = ow / oh
                if hk in ("n", "s"):
                    nw = nh * ratio
                    cx = sb.center().x()
                    x0, x1 = cx - nw * 0.5, cx + nw * 0.5
                else:
                    nh = nw / max(1e-4, ratio)
                    if "n" in hk:
                        y0 = y1 - nh
                    elif "s" in hk:
                        y1 = y0 + nh
                    else:
                        cy = sb.center().y()
                        y0, y1 = cy - nh * 0.5, cy + nh * 0.5

            if sel.shape == "disc":
                new_cx, new_cy = (x0 + x1) * 0.5, (y0 + y1) * 0.5
                scale_f = max(0.05, min(nw, nh) / max(1.0, min(ow, oh)))
                sel.points = [[round(new_cx, 1), round(new_cy, 1)]]
                sel.outer_radius = max(10.0, round(self._drag_start_radii[0] * scale_f, 1))
                sel.inner_radius = max(0.0, min(sel.outer_radius - 2.0, round(self._drag_start_radii[1] * scale_f, 1)))
            else:
                new_pts = []
                for px, py in self._drag_start_points:
                    u = (px - sb.left()) / ow
                    v = (py - sb.top()) / oh
                    new_pts.append([round(x0 + u * (x1 - x0), 1), round(y0 + v * (y1 - y0), 1)])
                sel.points = new_pts

            self.invalidate_render_cache(sel.id)
            self.slot_modified.emit(sel.id)
            self.update()
            return

        if self._drag_mode == "handle":
            target_pt = canvas_pt
            # Shift restringe movimiento del vértice a ejes 0°, 45° o 90°
            if (mods & Qt.KeyboardModifier.ShiftModifier) and 0 <= self._drag_handle_idx < len(self._drag_start_points):
                ox, oy = self._drag_start_points[self._drag_handle_idx]
                vx, vy = target_pt.x() - ox, target_pt.y() - oy
                dist = math.hypot(vx, vy)
                if dist > 1.0:
                    snapped_ang = round(math.atan2(vy, vx) / (math.pi / 4.0)) * (math.pi / 4.0)
                    target_pt = QPointF(ox + math.cos(snapped_ang) * dist, oy + math.sin(snapped_ang) * dist)

            if not (mods & Qt.KeyboardModifier.ControlModifier):
                target_pt = self._snap_point(target_pt, sel.id, exclude_vertex_idx=self._drag_handle_idx)
            else:
                self._active_snap_lines.clear()

            if sel.shape == "disc" and sel.points:
                cx, cy = sel.points[0][0], sel.points[0][1]
                if self._drag_handle_idx == 0:
                    sel.points[0] = [round(target_pt.x(), 1), round(target_pt.y(), 1)]
                elif self._drag_handle_idx == 1:
                    sel.outer_radius = max(10.0, round(math.hypot(target_pt.x() - cx, target_pt.y() - cy), 1))
                elif self._drag_handle_idx == 2:
                    sel.inner_radius = max(
                        0.0,
                        min(sel.outer_radius - 2.0, round(math.hypot(target_pt.x() - cx, target_pt.y() - cy), 1)),
                    )
            elif 0 <= self._drag_handle_idx < len(sel.points):
                sel.points[self._drag_handle_idx] = [round(target_pt.x(), 1), round(target_pt.y(), 1)]
            self.invalidate_render_cache(sel.id)
            self.slot_modified.emit(sel.id)
            self.update()

        elif self._drag_mode == "move_slot":
            dx = canvas_pt.x() - self._drag_start_canvas.x()
            dy = canvas_pt.y() - self._drag_start_canvas.y()
            if self.snap_enabled and not (mods & Qt.KeyboardModifier.ControlModifier):
                orig_c = self._drag_start_bbox.center()
                cand_c = QPointF(orig_c.x() + dx, orig_c.y() + dy)
                snapped_c = self._snap_point(cand_c, sel.id)
                dx += snapped_c.x() - cand_c.x()
                dy += snapped_c.y() - cand_c.y()
            else:
                self._active_snap_lines.clear()

            sel.points = [[round(p[0] + dx, 1), round(p[1] + dy, 1)] for p in self._drag_start_points]
            self.invalidate_render_cache(sel.id)
            self.slot_modified.emit(sel.id)
            self.update()

    def mouseReleaseEvent(self, event: QMouseEvent) -> None:  # noqa: N802
        self._drag_mode = None
        self._drag_handle_idx = -1
        self._drag_bbox_handle = ""
        self._live_rotation_deg = None
        self._active_snap_lines.clear()
        if self.tool_mode == "magic_wand":
            self.setCursor(Qt.CursorShape.CrossCursor)
        elif self.tool_mode == "pan_inner":
            self.setCursor(Qt.CursorShape.OpenHandCursor)
        else:
            self.setCursor(Qt.CursorShape.ArrowCursor)
        self.update()

    def wheelEvent(self, event: QWheelEvent) -> None:  # noqa: N802
        delta = event.angleDelta().y()
        if delta == 0:
            return
        # Alt + Rueda (o Ctrl + Rueda en Generar Media) -> Zoom interno de la sub-imagen activa en la zona seleccionada
        mods = event.modifiers()
        if (mods & Qt.KeyboardModifier.AltModifier) or (not self.edit_mode and (mods & Qt.KeyboardModifier.ControlModifier)):
            sel = self._find_slot(self.selected_slot_id)
            if sel is not None and not sel.locked:
                target = self.get_framing_target(sel)
                if target is not None:
                    z_fac = 1.06 if delta > 0 else (1.0 / 1.06)
                    target.inner_zoom = round(max(0.05, min(8.0, target.inner_zoom * z_fac)), 3)
                    self.invalidate_render_cache(sel.id)
                    self.slot_modified.emit(sel.id)
                    self.update()
                    return

        factor = 1.12 if delta > 0 else 1.0 / 1.12
        mouse_pos = event.position()
        before = self.view_to_canvas(mouse_pos)
        self._zoom = max(0.08, min(6.0, self._zoom * factor))
        after = self.canvas_to_view(before)
        self._pan += mouse_pos - after
        self.update()

    def keyPressEvent(self, event: QKeyEvent) -> None:  # noqa: N802
        if event.key() == Qt.Key.Key_Space and not event.isAutoRepeat():
            self._space_pressed = True
            self.setCursor(Qt.CursorShape.OpenHandCursor)
            return

        mods = event.modifiers()
        if mods & Qt.KeyboardModifier.ControlModifier:
            if event.key() == Qt.Key.Key_Z:
                self.undo()
                return
            if event.key() == Qt.Key.Key_Y:
                self.redo()
                return

        # Desplazamiento milimétrico con flechas del teclado (1 px o 10 px con Shift)
        arrow_map = {
            Qt.Key.Key_Left: (-1.0, 0.0),
            Qt.Key.Key_Right: (1.0, 0.0),
            Qt.Key.Key_Up: (0.0, -1.0),
            Qt.Key.Key_Down: (0.0, 1.0),
        }
        if event.key() in arrow_map:
            sel = self._find_slot(self.selected_slot_id)
            if sel is not None and not sel.locked:
                step = 10.0 if (mods & Qt.KeyboardModifier.ShiftModifier) else 1.0
                dx, dy = arrow_map[event.key()][0] * step, arrow_map[event.key()][1] * step
                if (mods & Qt.KeyboardModifier.AltModifier) or self.tool_mode == "pan_inner" or not self.edit_mode:
                    target = self.get_framing_target(sel)
                    if target is not None:
                        if self.edit_mode:
                            self.push_undo()
                        target.inner_offset_x = round(target.inner_offset_x + dx, 1)
                        target.inner_offset_y = round(target.inner_offset_y + dy, 1)
                elif self.edit_mode:
                    self.push_undo()
                    if sel.shape != "disc" and self.selected_corner_indices:
                        for idx in self.selected_corner_indices:
                            if 0 <= idx < len(sel.points):
                                sel.points[idx][0] = round(sel.points[idx][0] + dx, 1)
                                sel.points[idx][1] = round(sel.points[idx][1] + dy, 1)
                    else:
                        sel.points = [[round(p[0] + dx, 1), round(p[1] + dy, 1)] for p in sel.points]
                self.invalidate_render_cache(sel.id)
                self.slot_modified.emit(sel.id)
                self.update()
                return

        super().keyPressEvent(event)

    def keyReleaseEvent(self, event: QKeyEvent) -> None:  # noqa: N802
        if event.key() == Qt.Key.Key_Space and not event.isAutoRepeat():
            self._space_pressed = False
            if self._drag_mode != "pan":
                self.set_tool_mode(self.tool_mode)
            return
        super().keyReleaseEvent(event)

    def dragEnterEvent(self, event: QDragEnterEvent) -> None:  # noqa: N802
        if event.mimeData().hasUrls():
            for url in event.mimeData().urls():
                ext = os.path.splitext(url.toLocalFile())[1].lower()
                if ext in _IMAGE_EXTS:
                    event.acceptProposedAction()
                    return
        event.ignore()

    def dropEvent(self, event: QDropEvent) -> None:  # noqa: N802
        paths = [
            url.toLocalFile()
            for url in event.mimeData().urls()
            if os.path.splitext(url.toLocalFile())[1].lower() in _IMAGE_EXTS
        ]
        if not paths:
            return
        canvas_pt = self.view_to_canvas(event.position())
        target_slot = self._hit_test_slot_body(canvas_pt) or self._find_slot(self.selected_slot_id)
        if target_slot is not None and target_slot.shape != "text":
            if self.edit_mode:
                self.push_undo()
                if target_slot.shape == "sticker":
                    target_slot.sticker_image_path = paths[0]
                else:
                    target_slot.sample_image_path = paths[0]
            else:
                if target_slot.is_media_zone:
                    for p in paths:
                        self.add_sub_image_to_slot(target_slot, p)
            self.selected_slot_id = target_slot.id
            self.invalidate_render_cache(target_slot.id)
            self.slot_selected.emit(target_slot.id)
            self.image_dropped_on_slot.emit(target_slot.id, paths[-1])
            self.update()
        elif self.edit_mode:
            self.template_image_dropped.emit(paths[0])
        event.acceptProposedAction()
