"""Canvas interactivo WYSIWYG para PlayNexus Art Studio.

Soporta zoom/paneo, fondo de transparencia, preview en tiempo real con
QTransform.quadToQuad, edición de esquinas/radios con lupa de precisión,
deshacer/rehacer y Drag & Drop directo de imágenes sobre zonas.
"""

from __future__ import annotations

import copy
import math
import os
from typing import Optional

from PySide6.QtCore import QPoint, QPointF, QRectF, Qt, Signal
from PySide6.QtGui import (
    QBrush,
    QColor,
    QDragEnterEvent,
    QDropEvent,
    QFont,
    QKeyEvent,
    QMouseEvent,
    QPainter,
    QPainterPath,
    QPen,
    QPixmap,
    QPolygonF,
    QTransform,
    QWheelEvent,
)
from PySide6.QtWidgets import QWidget

from playnexus.services.art_studio import ArtSlot, ArtTemplate, build_rounded_polygon_path


_IMAGE_EXTS = {".png", ".jpg", ".jpeg", ".webp", ".bmp"}

_SLOT_PALETTE = [
    QColor(0, 212, 255, 110),   # Cian
    QColor(255, 196, 64, 110),  # Ámbar
    QColor(74, 222, 128, 110),  # Verde
    QColor(244, 114, 182, 110), # Magenta
    QColor(167, 139, 250, 110), # Violeta
    QColor(251, 146, 60, 110),  # Naranja
]


def _composition_mode(blend_mode: str) -> QPainter.CompositionMode:
    if blend_mode == "multiply":
        return QPainter.CompositionMode.CompositionMode_Multiply
    if blend_mode == "screen":
        return QPainter.CompositionMode.CompositionMode_Screen
    return QPainter.CompositionMode.CompositionMode_SourceOver


class ArtStudioCanvas(QWidget):
    """Lienzo interactivo para editar templates de Art Studio."""

    slot_selected = Signal(str)
    slot_modified = Signal(str)
    corners_selected = Signal()
    image_dropped_on_slot = Signal(str, str)
    template_image_dropped = Signal(str)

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

        self._zoom: float = 0.6
        self._pan: QPointF = QPointF(40.0, 40.0)
        self._pixmap_cache: dict[str, QPixmap] = {}

        # Estado de interacción
        self._drag_mode: Optional[str] = None  # "handle", "move_slot", "pan"
        self._drag_handle_idx: int = -1
        self._drag_start_view: QPointF = QPointF()
        self._drag_start_canvas: QPointF = QPointF()
        self._drag_start_points: list[list[float]] = []
        self._drag_start_pan: QPointF = QPointF()
        self._cursor_view_pos: Optional[QPointF] = None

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

    def set_template(self, template: ArtTemplate, reset_view: bool = True) -> None:
        self.template = template
        self.selected_slot_id = template.slots[0].id if template.slots else None
        self.selected_corner_indices.clear()
        self._undo_stack.clear()
        self._redo_stack.clear()
        if reset_view:
            self.fit_to_view()
        self.update()

    def clear_pixmap_cache(self) -> None:
        self._pixmap_cache.clear()
        self.update()

    def _get_pixmap(self, path: str) -> Optional[QPixmap]:
        if not path or not os.path.isfile(path):
            return None
        pm = self._pixmap_cache.get(path)
        if pm is None:
            pm = QPixmap(path)
            if pm.isNull():
                return None
            self._pixmap_cache[path] = pm
        return pm

    def push_undo(self) -> None:
        self._undo_stack.append(copy.deepcopy(self.template.to_dict()))
        if len(self._undo_stack) > 40:
            self._undo_stack.pop(0)
        self._redo_stack.clear()

    def undo(self) -> bool:
        if not self._undo_stack:
            return False
        self._redo_stack.append(copy.deepcopy(self.template.to_dict()))
        self.template = ArtTemplate.from_dict(self._undo_stack.pop())
        if self.selected_slot_id and not self._find_slot(self.selected_slot_id):
            self.selected_slot_id = self.template.slots[0].id if self.template.slots else None
        self.update()
        return True

    def redo(self) -> bool:
        if not self._redo_stack:
            return False
        self._undo_stack.append(copy.deepcopy(self.template.to_dict()))
        self.template = ArtTemplate.from_dict(self._redo_stack.pop())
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

    def _paint_scene(self, painter: QPainter) -> None:
        cw, ch = self.template.canvas_width, self.template.canvas_height
        canvas_rect = QRectF(
            self._pan.x(),
            self._pan.y(),
            cw * self._zoom,
            ch * self._zoom,
        )

        # Fondo ajedrezado de transparencia
        painter.save()
        painter.setClipRect(canvas_rect)
        painter.fillRect(canvas_rect, self._checker_brush)
        painter.restore()

        # Pila de capas ordenada por z_index
        queue: list[tuple[int, int, str, object]] = []
        for idx, slot in enumerate(self.template.slots):
            queue.append((int(slot.z_index), idx, "slot", slot))
        tpl_pm = self._get_pixmap(self.template.template_image_path)
        if tpl_pm is not None:
            queue.append((int(self.template.template_z_index), len(self.template.slots) + 1, "template", tpl_pm))
        queue.sort(key=lambda item: (item[0], item[1]))

        painter.save()
        painter.translate(self._pan)
        painter.scale(self._zoom, self._zoom)

        for _, _, kind, obj in queue:
            if kind == "template":
                painter.save()
                painter.setOpacity(max(0.0, min(1.0, self.template.template_opacity)))
                painter.setCompositionMode(_composition_mode(self.template.template_blend_mode))
                painter.drawPixmap(QRectF(0, 0, cw, ch), obj, QRectF(obj.rect()))  # type: ignore[arg-type]
                painter.restore()
            else:
                self._paint_slot(painter, obj)  # type: ignore[arg-type]

        if self.edit_mode and self.show_guides:
            for slot in self.template.slots:
                self._paint_slot_guides(painter, slot, is_selected=(slot.id == self.selected_slot_id))

        painter.restore()

        # Borde del lienzo
        painter.setPen(QPen(QColor(95, 102, 118), 1.5))
        painter.setBrush(Qt.BrushStyle.NoBrush)
        painter.drawRect(canvas_rect)

    def _paint_slot(self, painter: QPainter, slot: ArtSlot) -> None:
        pm = self._get_pixmap(slot.sample_image_path)
        if pm is None:
            # Relleno de vista previa en su z_index real (en Crear Template y Usar Template)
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
            elif len(slot.points) >= 3:
                painter.drawPath(build_rounded_polygon_path(slot.points, slot.ensure_corner_radii()))
            painter.restore()
            return

        painter.save()
        painter.setOpacity(max(0.0, min(1.0, slot.opacity)))
        painter.setCompositionMode(_composition_mode(slot.blend_mode))

        if slot.shape == "disc" and slot.points:
            cx, cy = slot.points[0][0], slot.points[0][1]
            r_out = max(4.0, slot.outer_radius)
            r_in = max(0.0, min(r_out - 1.0, slot.inner_radius))
            path = QPainterPath()
            path.addEllipse(QPointF(cx, cy), r_out, r_out)
            if r_in > 0.5:
                hole = QPainterPath()
                hole.addEllipse(QPointF(cx, cy), r_in, r_in)
                path = path.subtracted(hole)
            painter.setClipPath(path)
            target = QRectF(cx - r_out, cy - r_out, r_out * 2.0, r_out * 2.0)
            self._draw_fitted_pixmap(painter, pm, target, slot)

        elif len(slot.points) >= 3:
            clip_path = build_rounded_polygon_path(slot.points, slot.ensure_corner_radii())
            painter.setClipPath(clip_path)

            warped_drawn = False
            if len(slot.points) == 4:
                pts = [QPointF(p[0], p[1]) for p in slot.points[:4]]
                dst_poly = QPolygonF(pts)
                top_w = math.hypot(pts[1].x() - pts[0].x(), pts[1].y() - pts[0].y())
                bot_w = math.hypot(pts[2].x() - pts[3].x(), pts[2].y() - pts[3].y())
                left_h = math.hypot(pts[3].x() - pts[0].x(), pts[3].y() - pts[0].y())
                right_h = math.hypot(pts[2].x() - pts[1].x(), pts[2].y() - pts[1].y())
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
                    painter.save()
                    painter.setTransform(tx, combine=True)
                    self._draw_fitted_pixmap(painter, pm, src_rect, slot)
                    painter.restore()
                    warped_drawn = True

            if not warped_drawn:
                self._draw_fitted_pixmap(painter, pm, clip_path.boundingRect(), slot)

        painter.restore()

    @staticmethod
    def _draw_fitted_pixmap(painter: QPainter, pm: QPixmap, target: QRectF, slot: ArtSlot) -> None:
        if target.width() <= 0 or target.height() <= 0:
            return
        zoom = max(0.1, float(slot.inner_zoom))
        if slot.fit_mode == "stretch":
            w, h = target.width() * zoom, target.height() * zoom
        else:
            sw, sh = pm.width(), pm.height()
            scale_w = target.width() / max(1, sw)
            scale_h = target.height() / max(1, sh)
            base = max(scale_w, scale_h) if slot.fit_mode == "cover" else min(scale_w, scale_h)
            w, h = sw * base * zoom, sh * base * zoom
        draw_rect = QRectF(
            target.center().x() - w / 2.0 + slot.inner_offset_x,
            target.center().y() - h / 2.0 + slot.inner_offset_y,
            w,
            h,
        )
        painter.drawPixmap(draw_rect, pm, QRectF(pm.rect()))

    def _paint_slot_guides(self, painter: QPainter, slot: ArtSlot, is_selected: bool) -> None:
        color = QColor(0, 212, 255) if is_selected else QColor(255, 196, 64, 170)
        pen = QPen(color, 2.0 / self._zoom)
        if not is_selected:
            pen.setStyle(Qt.PenStyle.DashLine)
        painter.setPen(pen)
        painter.setBrush(QColor(0, 212, 255, 24) if is_selected and not slot.sample_image_path else Qt.BrushStyle.NoBrush)

        if slot.shape == "disc" and slot.points:
            cx, cy = slot.points[0][0], slot.points[0][1]
            painter.drawEllipse(QPointF(cx, cy), slot.outer_radius, slot.outer_radius)
            painter.drawEllipse(QPointF(cx, cy), slot.inner_radius, slot.inner_radius)
            if is_selected:
                self._draw_handle(painter, QPointF(cx, cy), QColor(255, 220, 80))
                self._draw_handle(painter, QPointF(cx + slot.outer_radius, cy), color)
                self._draw_handle(painter, QPointF(cx, cy - slot.inner_radius), QColor(255, 110, 140))

        elif len(slot.points) >= 3:
            radii = slot.ensure_corner_radii()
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
                    is_corner_sel = (not slot.uniform_corners) and (idx in self.selected_corner_indices)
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
            painter.drawPixmap(QRectF(0, 0, self.template.canvas_width, self.template.canvas_height), tpl_pm, QRectF(tpl_pm.rect()))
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
    # Mouse / Wheel / Keyboard / Drag&Drop
    # ------------------------------------------------------------------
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
        """Devuelve el índice i de la arista (i -> i+1) cercana al clic, o -1."""
        if slot.shape == "disc" or len(slot.points) < 3:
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
        for slot in reversed(self.template.slots):
            if slot.shape == "disc" and slot.points:
                cx, cy = slot.points[0][0], slot.points[0][1]
                if math.hypot(canvas_pt.x() - cx, canvas_pt.y() - cy) <= slot.outer_radius:
                    return slot
            elif len(slot.points) >= 3:
                poly = QPolygonF([QPointF(p[0], p[1]) for p in slot.points])
                if poly.containsPoint(canvas_pt, Qt.FillRule.OddEvenFill):
                    return slot
        return None

    def mousePressEvent(self, event: QMouseEvent) -> None:  # noqa: N802
        pos = event.position()
        self._cursor_view_pos = pos
        if event.button() == Qt.MouseButton.MiddleButton:
            self._drag_mode = "pan"
            self._drag_start_view = pos
            self._drag_start_pan = QPointF(self._pan)
            return

        canvas_pt = self.view_to_canvas(pos)

        # Clic derecho sobre una esquina de un Vector -> eliminar esa esquina (mínimo 3)
        if event.button() == Qt.MouseButton.RightButton:
            if self.edit_mode:
                sel = self._find_slot(self.selected_slot_id)
                if sel is not None and not sel.locked and sel.shape != "disc" and len(sel.points) > 3:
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
                        self.slot_modified.emit(sel.id)
                        self.corners_selected.emit()
                        self.update()
            return

        if event.button() != Qt.MouseButton.LeftButton:
            return

        if not self.edit_mode:
            hit = self._hit_test_slot_body(canvas_pt)
            if hit is not None:
                self.selected_slot_id = hit.id
                self.slot_selected.emit(hit.id)
                self.update()
            else:
                self._drag_mode = "pan"
                self._drag_start_view = pos
                self._drag_start_pan = QPointF(self._pan)
            return

        sel = self._find_slot(self.selected_slot_id)
        if sel is not None and not sel.locked:
            h_idx = self._hit_test_handle(canvas_pt, sel)
            if h_idx >= 0:
                if sel.shape != "disc":
                    mods = event.modifiers()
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
            self.update()
        else:
            self._drag_mode = "pan"
            self._drag_start_view = pos
            self._drag_start_pan = QPointF(self._pan)

    def mouseDoubleClickEvent(self, event: QMouseEvent) -> None:  # noqa: N802
        if not self.edit_mode or event.button() != Qt.MouseButton.LeftButton:
            return
        sel = self._find_slot(self.selected_slot_id)
        if sel is None or sel.locked or sel.shape == "disc":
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
        if self._drag_mode == "handle":
            if sel.shape == "disc" and sel.points:
                cx, cy = sel.points[0][0], sel.points[0][1]
                if self._drag_handle_idx == 0:
                    sel.points[0] = [round(canvas_pt.x(), 1), round(canvas_pt.y(), 1)]
                elif self._drag_handle_idx == 1:
                    sel.outer_radius = max(10.0, round(math.hypot(canvas_pt.x() - cx, canvas_pt.y() - cy), 1))
                elif self._drag_handle_idx == 2:
                    sel.inner_radius = max(0.0, min(sel.outer_radius - 2.0, round(math.hypot(canvas_pt.x() - cx, canvas_pt.y() - cy), 1)))
            elif 0 <= self._drag_handle_idx < len(sel.points):
                sel.points[self._drag_handle_idx] = [round(canvas_pt.x(), 1), round(canvas_pt.y(), 1)]
            self.slot_modified.emit(sel.id)
            self.update()

        elif self._drag_mode == "move_slot":
            dx = canvas_pt.x() - self._drag_start_canvas.x()
            dy = canvas_pt.y() - self._drag_start_canvas.y()
            sel.points = [[round(p[0] + dx, 1), round(p[1] + dy, 1)] for p in self._drag_start_points]
            self.slot_modified.emit(sel.id)
            self.update()

    def mouseReleaseEvent(self, event: QMouseEvent) -> None:  # noqa: N802
        self._drag_mode = None
        self._drag_handle_idx = -1
        self.update()

    def wheelEvent(self, event: QWheelEvent) -> None:  # noqa: N802
        delta = event.angleDelta().y()
        if delta == 0:
            return
        factor = 1.12 if delta > 0 else 1.0 / 1.12
        mouse_pos = event.position()
        before = self.view_to_canvas(mouse_pos)
        self._zoom = max(0.08, min(6.0, self._zoom * factor))
        after = self.canvas_to_view(before)
        self._pan += mouse_pos - after
        self.update()

    def keyPressEvent(self, event: QKeyEvent) -> None:  # noqa: N802
        if event.modifiers() & Qt.KeyboardModifier.ControlModifier:
            if event.key() == Qt.Key.Key_Z:
                self.undo()
                return
            if event.key() == Qt.Key.Key_Y:
                self.redo()
                return
        super().keyPressEvent(event)

    def dragEnterEvent(self, event: QDragEnterEvent) -> None:  # noqa: N802
        if event.mimeData().hasUrls():
            for url in event.mimeData().urls():
                ext = os.path.splitext(url.toLocalFile())[1].lower()
                if ext in _IMAGE_EXTS:
                    event.acceptProposedAction()
                    return
        event.ignore()

    def dropEvent(self, event: QDropEvent) -> None:  # noqa: N802
        for url in event.mimeData().urls():
            path = url.toLocalFile()
            if os.path.splitext(path)[1].lower() not in _IMAGE_EXTS:
                continue
            canvas_pt = self.view_to_canvas(event.position())
            target_slot = self._hit_test_slot_body(canvas_pt) or self._find_slot(self.selected_slot_id)
            if target_slot is not None:
                self.push_undo()
                target_slot.sample_image_path = path
                self.selected_slot_id = target_slot.id
                self.slot_selected.emit(target_slot.id)
                self.image_dropped_on_slot.emit(target_slot.id, path)
                self.update()
            else:
                self.template_image_dropped.emit(path)
            event.acceptProposedAction()
            return
