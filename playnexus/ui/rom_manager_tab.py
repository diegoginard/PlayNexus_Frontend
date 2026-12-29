"""
Pestaña Rom Manager para el Configurador de PlayNexus.

Permite seleccionar una lista de ROMs y un diseño visual (Layout),
auditar qué archivos de media existen y cuáles faltan según el MEDIA_REQUIREMENTS
explícito del layout, previsualizar imágenes (con soporte de transparencia) y videos,
y asignar, renombrar o eliminar archivos de media directamente.
"""
from __future__ import annotations

import html
import os
import subprocess
import sys
from pathlib import Path
from typing import Any

from PySide6.QtCore import Qt, QThread, Signal, QTimer, QUrl, QRect, QSize, QPoint
from PySide6.QtGui import (
    QColor, QFont, QImage, QPainter, QPen, QPixmap, QBrush, QDragEnterEvent, QDropEvent
)
from PySide6.QtMultimedia import QMediaPlayer, QAudioOutput, QVideoSink
from PySide6.QtWidgets import (
    QWidget, QVBoxLayout, QHBoxLayout, QLabel, QPushButton, QComboBox,
    QLineEdit, QTableWidget, QTableWidgetItem, QSplitter,
    QFrame, QSlider, QCheckBox, QFileDialog, QMessageBox,
    QAbstractItemView, QProgressBar, QSizePolicy, QListWidget,
    QListWidgetItem, QApplication, QMenu, QLayout, QLayoutItem, QDialog,
    QToolButton, QRadioButton, QStyle, QStyleOptionSlider, QGroupBox, QFormLayout, QScrollArea
)

from playnexus.db import Database
from playnexus.i18n import tr
from playnexus.services.media import clear_media_cache, IMAGE_EXTS, VIDEO_EXTS
from playnexus.services.rom_manager import (
    AuditSummary,
    ExportRomsMediaResult,
    GameDeletionPlan,
    MediaRequirementSpec,
    OrphanMediaFile,
    RomAuditResult,
    SlotAuditResult,
    assign_media_file,
    audit_list_media,
    build_requirement_specs,
    collect_game_deletion_targets,
    delete_game_and_assets,
    delete_media_file,
    export_audit_csv,
    export_list_roms_and_media,
    find_fuzzy_media_candidates,
    format_file_size,
    get_list_folder_for_media_key,
    is_list_bezel_hud_enabled,
    rename_orphan_media_file,
    replace_game_rom_file,
)
from playnexus.services.themes import get_layout_media_spec
from playnexus.ui.layouts import get_available_layouts
from playnexus.ui.table_utils import configure_details_table, paused_table_sorting


def _format_ms(ms: int) -> str:
    if ms <= 0:
        return "00:00"
    total_sec = ms // 1000
    mins, secs = divmod(total_sec, 60)
    hours, mins = divmod(mins, 60)
    if hours > 0:
        return f"{hours:d}:{mins:02d}:{secs:02d}"
    return f"{mins:02d}:{secs:02d}"


def _open_in_file_explorer(path: str, is_dir: bool = False):
    """Abre la ubicación del archivo o carpeta en el explorador del sistema."""
    if not path:
        return
    norm = os.path.normpath(path)
    try:
        if sys.platform.startswith("win"):
            if not is_dir and os.path.isfile(norm):
                subprocess.Popen(["explorer", "/select,", norm])
            elif os.path.isdir(norm):
                os.startfile(norm)
            elif os.path.isdir(os.path.dirname(norm)):
                os.startfile(os.path.dirname(norm))
        elif sys.platform == "darwin":
            target = norm if os.path.isdir(norm) else os.path.dirname(norm)
            subprocess.Popen(["open", target])
        else:
            target = norm if os.path.isdir(norm) else os.path.dirname(norm)
            subprocess.Popen(["xdg-open", target])
    except Exception:
        pass


class RomMediaScanWorker(QThread):
    """Ejecuta la auditoría de carpetas de media en segundo plano sin congelar la UI."""

    progress = Signal(int, int, str)
    finished_audit = Signal(object)  # AuditSummary
    failed = Signal(str)

    def __init__(
        self,
        list_row: dict[str, Any],
        games: list[dict[str, Any]],
        raw_spec: list[dict[str, Any]],
        layout_name: str,
        parent=None,
    ):
        super().__init__(parent)
        self.list_row = dict(list_row)
        self.games = [dict(g) for g in games]
        self.raw_spec = [dict(s) for s in raw_spec]
        self.layout_name = layout_name
        self._cancelled = False

    def cancel(self):
        self._cancelled = True

    def run(self):
        try:
            clear_media_cache()
            summary = audit_list_media(
                list_row=self.list_row,
                games=self.games,
                raw_spec=self.raw_spec,
                layout_name=self.layout_name,
                progress_cb=lambda cur, tot, msg: self.progress.emit(cur, tot, msg),
                cancel_check=lambda: self._cancelled,
            )
            if not self._cancelled:
                self.finished_audit.emit(summary)
        except Exception as exc:
            if not self._cancelled:
                self.failed.emit(str(exc))


class SortableTableItem(QTableWidgetItem):
    """Ítem de tabla que permite ordenar por un valor auxiliar oculto."""

    SORT_ROLE = Qt.UserRole + 10

    def __lt__(self, other: QTableWidgetItem) -> bool:
        v1 = self.data(self.SORT_ROLE)
        v2 = other.data(self.SORT_ROLE)
        if v1 is not None and v2 is not None and type(v1) is type(v2):
            return v1 < v2
        return super().__lt__(other)


class MediaCanvasWidget(QWidget):
    """
    Lienzo unificado para previsualizar imágenes (con fondo damero opcional
    para comprobar transparencias PNG), frames de video (vía QVideoSink) y zona Dropzone.
    """

    file_dropped = Signal(str)
    double_clicked = Signal()

    def __init__(self, parent=None):
        super().__init__(parent)
        self.setMinimumSize(220, 140)
        self.setSizePolicy(QSizePolicy.Expanding, QSizePolicy.Expanding)
        self.setAcceptDrops(True)

        self._mode: str = "empty"  # "empty" | "image" | "video"
        self._pixmap: QPixmap | None = None
        self._video_image: QImage | None = None
        self._checkerboard: bool = True
        self._can_drop: bool = False
        self._drag_active: bool = False
        self._empty_title: str = tr("rom_mgr.no_selection", "No selection")
        self._empty_subtitle: str = ""
        self._allowed_drop_exts: tuple[str, ...] = ()

        self._gpu_video_player = None
        try:
            from playnexus.ui.gpu_renderer import GpuVideoPlayerWidget
            self._gpu_video_player = GpuVideoPlayerWidget(
                self,
                background_color=QColor("#0d1017"),
                render_backend="auto",
            )
            self._gpu_video_player.setAttribute(Qt.WA_TransparentForMouseEvents, True)
            self._gpu_video_player.hide()
        except Exception:
            self._gpu_video_player = None

    def set_checkerboard(self, enabled: bool):
        self._checkerboard = bool(enabled)
        self.update()

    def set_drop_config(self, can_drop: bool, allowed_exts: tuple[str, ...] = ()):
        self._can_drop = bool(can_drop)
        self._allowed_drop_exts = tuple(e.lower() for e in (allowed_exts or ()))

    def _hide_gpu_video(self):
        if self._gpu_video_player is not None:
            try:
                self._gpu_video_player.clear_frame()
                if self._gpu_video_player.isVisible():
                    self._gpu_video_player.hide()
            except Exception:
                pass

    def resizeEvent(self, event):
        super().resizeEvent(event)
        if self._gpu_video_player is not None:
            inner = self.rect().adjusted(8, 8, -8, -8)
            self._gpu_video_player.setGeometry(inner)

    def show_empty(self, title: str, subtitle: str = ""):
        self._hide_gpu_video()
        self._mode = "empty"
        self._pixmap = None
        self._video_image = None
        self._empty_title = title
        self._empty_subtitle = subtitle
        self.update()

    def show_image(self, pixmap: QPixmap | None, error_text: str = ""):
        self._hide_gpu_video()
        if pixmap is None or pixmap.isNull():
            self.show_empty(tr("rom_mgr.image_load_error", "Could not load image"), error_text)
            return
        self._mode = "image"
        self._video_image = None
        self._pixmap = pixmap
        self.update()

    def show_video_waiting(self, filename: str):
        self._hide_gpu_video()
        self._mode = "video"
        self._pixmap = None
        self._video_image = None
        self._empty_title = tr("rom_mgr.loading_video", "Loading video…")
        self._empty_subtitle = filename
        self.update()

    def present_video_frame(self, frame) -> bool:
        """Presenta un `QVideoFrame` directo en GPU VRAM sin `frame.toImage()` cuando OpenGL está activo."""
        if not frame or not frame.isValid():
            return False
        self._mode = "video"
        self._pixmap = None
        gp = self._gpu_video_player
        if gp is not None and gp.is_gpu_active():
            if gp.present_frame(frame):
                self._video_image = None
                inner = self.rect().adjusted(8, 8, -8, -8)
                if gp.geometry() != inner:
                    gp.setGeometry(inner)
                if not gp.isVisible():
                    gp.show()
                return True
        if gp is not None and gp.isVisible():
            gp.hide()
        img = frame.toImage()
        if img.isNull():
            return False
        self._video_image = img
        self.update()
        return True

    def _paint_checkerboard(self, painter: QPainter, rect: QRect):
        tile = 14
        c1 = QColor("#1a1e2a")
        c2 = QColor("#242a3a")
        painter.fillRect(rect, c1)
        painter.save()
        painter.setClipRect(rect)
        y = rect.top()
        row = 0
        while y < rect.bottom():
            x = rect.left() + (tile if row % 2 else 0)
            while x < rect.right():
                painter.fillRect(x, y, tile, tile, c2)
                x += tile * 2
            y += tile
            row += 1
        painter.restore()

    def paintEvent(self, event):
        painter = QPainter(self)
        painter.setRenderHint(QPainter.Antialiasing)
        painter.setRenderHint(QPainter.SmoothPixmapTransform)

        full_rect = self.rect()
        bg_color = QColor("#0d1017") if self._mode == "video" else QColor("#12151f")
        painter.fillRect(full_rect, bg_color)

        inner = full_rect.adjusted(8, 8, -8, -8)
        if inner.width() <= 10 or inner.height() <= 10:
            return

        if self._mode == "image" and self._pixmap and not self._pixmap.isNull():
            scaled_size = self._pixmap.size().scaled(inner.size(), Qt.KeepAspectRatio)
            draw_x = inner.x() + (inner.width() - scaled_size.width()) // 2
            draw_y = inner.y() + (inner.height() - scaled_size.height()) // 2
            target_rect = QRect(draw_x, draw_y, scaled_size.width(), scaled_size.height())
            if self._checkerboard:
                self._paint_checkerboard(painter, target_rect)
            painter.drawPixmap(target_rect, self._pixmap)

        elif self._mode == "video":
            if self._video_image and not self._video_image.isNull():
                img_size = self._video_image.size().scaled(inner.size(), Qt.KeepAspectRatio)
                draw_x = inner.x() + (inner.width() - img_size.width()) // 2
                draw_y = inner.y() + (inner.height() - img_size.height()) // 2
                target_rect = QRect(draw_x, draw_y, img_size.width(), img_size.height())
                painter.drawImage(target_rect, self._video_image)
            else:
                painter.setPen(QColor("#94a3b8"))
                painter.setFont(QFont("Segoe UI", 10, QFont.Bold))
                painter.drawText(
                    inner,
                    Qt.AlignCenter | Qt.TextWordWrap,
                    f"{self._empty_title}\n{self._empty_subtitle}".strip(),
                )
        else:
            pen = QPen(QColor("#31394f"), 1.5, Qt.DashLine)
            painter.setPen(pen)
            painter.setBrush(QBrush(QColor("#171b27")))
            painter.drawRoundedRect(inner, 10, 10)

            painter.setPen(QColor("#cbd5e1"))
            title_rect = QRect(inner.x() + 16, inner.y() + 16, inner.width() - 32, inner.height() // 2)
            painter.setFont(QFont("Segoe UI", 11, QFont.Bold))
            painter.drawText(title_rect, Qt.AlignHCenter | Qt.AlignBottom | Qt.TextWordWrap, self._empty_title)

            if self._empty_subtitle:
                sub_rect = QRect(
                    inner.x() + 20,
                    inner.y() + inner.height() // 2 + 8,
                    inner.width() - 40,
                    inner.height() // 2 - 20,
                )
                painter.setPen(QColor("#8894ab"))
                painter.setFont(QFont("Segoe UI", 9))
                painter.drawText(sub_rect, Qt.AlignHCenter | Qt.AlignTop | Qt.TextWordWrap, self._empty_subtitle)

        # Borde de resaltado al arrastrar un archivo válido encima
        border_col = QColor("#7c69ef") if self._drag_active else QColor("#2a3144")
        border_style = Qt.DashLine if self._drag_active else Qt.SolidLine
        painter.setPen(QPen(border_col, 2 if self._drag_active else 1, border_style))
        painter.setBrush(Qt.NoBrush)
        painter.drawRoundedRect(full_rect.adjusted(1, 1, -1, -1), 8, 8)

    def mouseDoubleClickEvent(self, event):
        if event.button() == Qt.LeftButton:
            self.double_clicked.emit()
        super().mouseDoubleClickEvent(event)

    def _extract_valid_drop_file(self, mime_data) -> str | None:
        if not self._can_drop or not mime_data.hasUrls():
            return None
        for url in mime_data.urls():
            if not url.isLocalFile():
                continue
            local = url.toLocalFile()
            if not os.path.isfile(local):
                continue
            ext = Path(local).suffix.lower()
            valid = self._allowed_drop_exts or (IMAGE_EXTS + VIDEO_EXTS)
            if ext in valid:
                return local
        return None

    def dragEnterEvent(self, event: QDragEnterEvent):
        if self._extract_valid_drop_file(event.mimeData()):
            self._drag_active = True
            self.update()
            event.acceptProposedAction()
        else:
            event.ignore()

    def dragLeaveEvent(self, event):
        self._drag_active = False
        self.update()
        super().dragLeaveEvent(event)

    def dropEvent(self, event: QDropEvent):
        self._drag_active = False
        self.update()
        path = self._extract_valid_drop_file(event.mimeData())
        if path:
            event.acceptProposedAction()
            self.file_dropped.emit(path)
        else:
            event.ignore()


class _VideoSeekSlider(QSlider):
    """Slider horizontal de línea de tiempo con salto directo al hacer clic sobre la barra."""

    def __init__(self, parent=None):
        super().__init__(Qt.Horizontal, parent)
        self._direct_drag = False
        self.setCursor(Qt.PointingHandCursor)

    def _value_from_x(self, x: int) -> int:
        opt = QStyleOptionSlider()
        self.initStyleOption(opt)
        groove = self.style().subControlRect(QStyle.CC_Slider, opt, QStyle.SC_SliderGroove, self)
        handle = self.style().subControlRect(QStyle.CC_Slider, opt, QStyle.SC_SliderHandle, self)
        if groove.width() <= 0:
            span = max(1, self.width())
            pos = max(0, min(span, x))
        else:
            half_handle = handle.width() // 2
            span = max(1, groove.width() - handle.width())
            pos = max(0, min(span, x - groove.x() - half_handle))
        return QStyle.sliderValueFromPosition(self.minimum(), self.maximum(), pos, span, opt.upsideDown)

    def mousePressEvent(self, event):
        if event.button() == Qt.LeftButton and self.maximum() > self.minimum():
            opt = QStyleOptionSlider()
            self.initStyleOption(opt)
            handle = self.style().subControlRect(QStyle.CC_Slider, opt, QStyle.SC_SliderHandle, self)
            if not handle.contains(event.position().toPoint()):
                self._direct_drag = True
                val = self._value_from_x(int(event.position().x()))
                self.setSliderDown(True)
                self.sliderPressed.emit()
                self.setValue(val)
                self.sliderMoved.emit(val)
                event.accept()
                return
        super().mousePressEvent(event)

    def mouseMoveEvent(self, event):
        if self._direct_drag:
            val = self._value_from_x(int(event.position().x()))
            self.setValue(val)
            self.sliderMoved.emit(val)
            event.accept()
            return
        super().mouseMoveEvent(event)

    def mouseReleaseEvent(self, event):
        if self._direct_drag and event.button() == Qt.LeftButton:
            self._direct_drag = False
            val = self._value_from_x(int(event.position().x()))
            self.setValue(val)
            self.setSliderDown(False)
            self.sliderReleased.emit()
            event.accept()
            return
        super().mouseReleaseEvent(event)


class MediaPreviewWidget(QWidget):
    """
    Previsualizador dual completo para el Rom Manager:
    - Imágenes estáticas y transparentes (.png/.webp/.jpg) con dimensiones y peso.
    - Videos (.mp4/.mkv/.avi/.webm) con Play/Pausa/Stop, línea de tiempo, mute y volumen.
    - Interacciones directas: Drag & Drop sobre el visor, sugerencias difusas y asignación de carpeta faltante.
    """

    assign_file_requested = Signal(str)       # source_path ("" = abrir diálogo)
    assign_folder_requested = Signal(str)     # media key
    rename_orphan_requested = Signal(str)     # source_path de archivo huérfano
    delete_file_requested = Signal(str)       # file_path actual

    def __init__(self, parent=None):
        super().__init__(parent)
        self._current_rom: RomAuditResult | None = None
        self._current_spec: MediaRequirementSpec | None = None
        self._current_slot: SlotAuditResult | None = None
        self._current_video_path: str = ""
        self._video_dims: tuple[int, int] | None = None
        self._seeking = False
        self._auto_play = True
        self._loop_video = True

        self._build_ui()
        self._setup_player()

    def _build_ui(self):
        layout = QVBoxLayout(self)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.setSpacing(8)

        # Cabecera del slot previsualizado
        header_row = QHBoxLayout()
        header_row.setSpacing(8)
        self.slot_title_lbl = QLabel(tr("rom_mgr.select_game_media", "Select a game and media type"))
        self.slot_title_lbl.setStyleSheet("font-weight: bold; font-size: 10.5pt; color: #e2e8f0;")
        self.slot_title_lbl.setWordWrap(True)
        header_row.addWidget(self.slot_title_lbl, 1)

        self.btn_checkerboard = QCheckBox(tr("rom_mgr.png_bg_cb", "PNG Background"))
        self.btn_checkerboard.setChecked(True)
        self.btn_checkerboard.setToolTip(
            tr("rom_mgr.png_bg_tip", "Show transparency checkerboard behind PNG/WEBP images")
        )
        self.btn_checkerboard.setStyleSheet("font-size: 8.5pt; color: #9aa5b8;")
        self.btn_checkerboard.toggled.connect(self._on_checkerboard_toggled)
        header_row.addWidget(self.btn_checkerboard)
        layout.addLayout(header_row)

        # Lienzo unificado (Imagen / Video / Vacío)
        self.canvas = MediaCanvasWidget(self)
        self.canvas.file_dropped.connect(self._on_file_dropped)
        self.canvas.double_clicked.connect(self._on_canvas_double_clicked)
        layout.addWidget(self.canvas, 1)

        # Barra de metadatos del archivo actual
        self.meta_lbl = QLabel("—")
        self.meta_lbl.setStyleSheet("color: #9ba7bc; font-size: 8.5pt;")
        self.meta_lbl.setWordWrap(True)
        layout.addWidget(self.meta_lbl)

        # Barra de controles de video (oculta cuando es imagen o vacío)
        self.video_controls_frame = QFrame()
        self.video_controls_frame.setObjectName("rmVideoControls")
        self.video_controls_frame.setStyleSheet(
            "#rmVideoControls { background-color: #161a24; border: 1px solid #2b3348; border-radius: 8px; }"
        )
        vc_layout = QVBoxLayout(self.video_controls_frame)
        vc_layout.setContentsMargins(10, 8, 10, 8)
        vc_layout.setSpacing(6)

        # Fila 1: Línea de tiempo dedicada a todo lo ancho + indicador temporal fijo
        seek_row = QHBoxLayout()
        seek_row.setContentsMargins(0, 0, 0, 0)
        seek_row.setSpacing(10)

        self.seek_slider = _VideoSeekSlider(self.video_controls_frame)
        self.seek_slider.setRange(0, 0)
        self.seek_slider.setToolTip(tr("rom_mgr.seek_slider_tip", "Video timeline (click or drag to seek)"))
        self.seek_slider.setStyleSheet(
            "QSlider { min-height: 22px; background: transparent; }"
            "QSlider::groove:horizontal { height: 6px; background: #262e42; border-radius: 3px; }"
            "QSlider::sub-page:horizontal { background: #7c69ef; border-radius: 3px; }"
            "QSlider::add-page:horizontal { background: #262e42; border-radius: 3px; }"
            "QSlider::handle:horizontal { background: #c4b5fd; border: 2px solid #7c69ef; "
            "width: 12px; height: 12px; margin: -5px 0; border-radius: 8px; }"
            "QSlider::handle:horizontal:hover { background: #ede9fe; border-color: #a78bfa; }"
            "QSlider::handle:horizontal:disabled { background: #475569; border-color: #334155; }"
        )
        self.seek_slider.sliderPressed.connect(self._on_seek_pressed)
        self.seek_slider.sliderReleased.connect(self._on_seek_released)
        self.seek_slider.sliderMoved.connect(self._on_seek_moved)

        self.time_lbl = QLabel("00:00 / 00:00")
        self.time_lbl.setAlignment(Qt.AlignRight | Qt.AlignVCenter)
        self.time_lbl.setMinimumWidth(92)
        self.time_lbl.setStyleSheet(
            "color: #cbd5e1; font-size: 8.5pt; font-family: Consolas, monospace; background: transparent;"
        )

        seek_row.addWidget(self.seek_slider, 1)
        seek_row.addWidget(self.time_lbl)
        vc_layout.addLayout(seek_row)

        # Fila 2: Controles de reproducción, volumen y opciones
        audio_row = QHBoxLayout()
        audio_row.setContentsMargins(0, 0, 0, 0)
        audio_row.setSpacing(6)

        transport_btn_css = (
            "QPushButton { background-color: #212737; border: 1px solid #323b52; border-radius: 6px; "
            "color: #e2e8f0; font-size: 9.5pt; padding: 0px; }"
            "QPushButton:hover { background-color: #2c354c; border-color: #7c69ef; }"
            "QPushButton:pressed { background-color: #1b2030; }"
        )

        self.btn_play_pause = QPushButton("▶")
        self.btn_play_pause.setFixedSize(28, 26)
        self.btn_play_pause.setCursor(Qt.PointingHandCursor)
        self.btn_play_pause.setStyleSheet(transport_btn_css)
        self.btn_play_pause.setToolTip(tr("rom_mgr.play_pause_tip", "Play / Pause video"))
        self.btn_play_pause.clicked.connect(self.toggle_play_pause)

        self.btn_stop = QPushButton("⏹")
        self.btn_stop.setFixedSize(28, 26)
        self.btn_stop.setCursor(Qt.PointingHandCursor)
        self.btn_stop.setStyleSheet(transport_btn_css)
        self.btn_stop.setToolTip(tr("rom_mgr.stop_video_tip", "Stop video"))
        self.btn_stop.clicked.connect(self.stop_video)

        self.btn_mute = QPushButton("🔊")
        self.btn_mute.setFixedSize(28, 26)
        self.btn_mute.setCursor(Qt.PointingHandCursor)
        self.btn_mute.setStyleSheet(transport_btn_css)
        self.btn_mute.setToolTip(tr("rom_mgr.mute_tip", "Mute / Unmute preview audio"))
        self.btn_mute.clicked.connect(self._toggle_mute)

        self.vol_slider = QSlider(Qt.Horizontal)
        self.vol_slider.setRange(0, 100)
        self.vol_slider.setValue(70)
        self.vol_slider.setMinimumWidth(58)
        self.vol_slider.setMaximumWidth(94)
        self.vol_slider.setCursor(Qt.PointingHandCursor)
        self.vol_slider.setToolTip(tr("rom_mgr.volume_tip", "Preview volume"))
        self.vol_slider.setStyleSheet(
            "QSlider { min-height: 20px; background: transparent; }"
            "QSlider::groove:horizontal { height: 4px; background: #262e42; border-radius: 2px; }"
            "QSlider::sub-page:horizontal { background: #64748b; border-radius: 2px; }"
            "QSlider::add-page:horizontal { background: #262e42; border-radius: 2px; }"
            "QSlider::handle:horizontal { background: #e2e8f0; border: 1px solid #64748b; "
            "width: 10px; height: 10px; margin: -4px 0; border-radius: 6px; }"
            "QSlider::handle:horizontal:hover { background: #ffffff; border-color: #7c69ef; }"
        )
        self.vol_slider.valueChanged.connect(self._on_volume_changed)

        self.chk_loop = QCheckBox(tr("rom_mgr.loop_cb", "Loop"))
        self.chk_loop.setChecked(True)
        self.chk_loop.setStyleSheet("font-size: 8.5pt; color: #cbd5e1;")
        self.chk_loop.toggled.connect(lambda c: setattr(self, "_loop_video", bool(c)))

        self.chk_autoplay = QCheckBox(tr("rom_mgr.autoplay_cb", "Auto-play"))
        self.chk_autoplay.setChecked(True)
        self.chk_autoplay.setStyleSheet("font-size: 8.5pt; color: #cbd5e1;")
        self.chk_autoplay.toggled.connect(lambda c: setattr(self, "_auto_play", bool(c)))

        audio_row.addWidget(self.btn_play_pause)
        audio_row.addWidget(self.btn_stop)
        audio_row.addSpacing(4)
        audio_row.addWidget(self.btn_mute)
        audio_row.addWidget(self.vol_slider)
        audio_row.addStretch(1)
        audio_row.addWidget(self.chk_loop)
        audio_row.addWidget(self.chk_autoplay)
        vc_layout.addLayout(audio_row)

        self.video_controls_frame.setVisible(False)
        layout.addWidget(self.video_controls_frame)

        # Panel de sugerencias difusas (visible cuando falta la media y hay archivos huérfanos parecidos)
        self.suggestions_frame = QFrame()
        self.suggestions_frame.setStyleSheet(
            "QFrame { background-color: #1b1f2d; border: 1px solid #353f59; border-radius: 6px; padding: 6px; }"
        )
        self.suggestions_layout = QVBoxLayout(self.suggestions_frame)
        self.suggestions_layout.setContentsMargins(8, 6, 8, 6)
        self.suggestions_layout.setSpacing(4)
        self.suggestions_frame.setVisible(False)
        layout.addWidget(self.suggestions_frame)

        # Botón para asignar carpeta de media faltante (visible solo si falta configurar carpeta)
        self.btn_set_folder = QPushButton(tr("rom_mgr.btn_assign_folder", "📁 Assign Folder…"))
        self.btn_set_folder.clicked.connect(self._on_assign_folder_clicked)
        self.btn_set_folder.setVisible(False)
        layout.addWidget(self.btn_set_folder)

        # Botón para examinar y asignar archivo manualmente (visible cuando falta la media en carpeta válida)
        self.btn_browse_media = QPushButton(tr("rom_mgr.btn_browse_media", "📂 Browse…"))
        self.btn_browse_media.setStyleSheet(
            "QPushButton { background-color: #212737; border: 1px solid #3c4763; border-radius: 6px; "
            "color: #e2e8f0; font-weight: 600; padding: 6px 12px; }"
            "QPushButton:hover { background-color: #2c354c; border-color: #7c69ef; }"
        )
        self.btn_browse_media.setToolTip(
            tr("rom_mgr.btn_browse_media_tip", "Open file explorer to pick an image, video or manual for this ROM")
        )
        self.btn_browse_media.clicked.connect(self._on_browse_media_clicked)
        self.btn_browse_media.setVisible(False)
        layout.addWidget(self.btn_browse_media)

    def _setup_player(self):
        self.player = QMediaPlayer(self)
        self.audio_output = QAudioOutput(self)
        self.audio_output.setVolume(0.70)
        self.player.setAudioOutput(self.audio_output)

        self.video_sink = QVideoSink(self)
        self.player.setVideoSink(self.video_sink)
        self.video_sink.videoFrameChanged.connect(self._on_video_frame)

        self.player.playbackStateChanged.connect(self._on_playback_state_changed)
        self.player.positionChanged.connect(self._on_position_changed)
        self.player.durationChanged.connect(self._on_duration_changed)
        self.player.mediaStatusChanged.connect(self._on_media_status_changed)
        self.player.errorOccurred.connect(self._on_player_error)

    def _on_checkerboard_toggled(self, checked: bool):
        self.canvas.set_checkerboard(checked)

    def _on_assign_folder_clicked(self):
        if self._current_spec:
            self.assign_folder_requested.emit(self._current_spec.key)

    def _on_browse_media_clicked(self):
        if self._current_rom and self._current_spec and self._current_spec.folder_exists and self._current_rom.stem:
            self.assign_file_requested.emit("")

    def _on_file_dropped(self, source_path: str):
        if self._current_rom and self._current_spec and self._current_spec.folder_exists:
            self.assign_file_requested.emit(source_path)

    def _on_canvas_double_clicked(self):
        if self._current_video_path:
            self.toggle_play_pause()
        elif self._current_slot and self._current_slot.file_path and os.path.isfile(self._current_slot.file_path):
            _open_in_file_explorer(self._current_slot.file_path, is_dir=False)
        elif self._current_rom and self._current_spec and self._current_spec.folder_exists and self._current_rom.stem:
            self.assign_file_requested.emit("")

    def stop_and_release(self, flush_events: bool = True):
        """Detiene el reproductor y libera el handle de archivo en Windows/Media Foundation."""
        self._current_video_path = ""
        self._video_dims = None
        try:
            self.player.stop()
            self.player.setSource(QUrl())
            if flush_events:
                app = QApplication.instance()
                if app:
                    app.processEvents()
        except Exception:
            pass
        self.seek_slider.setRange(0, 0)
        self.time_lbl.setText("00:00 / 00:00")
        self.btn_play_pause.setText("▶")

    def toggle_play_pause(self):
        if not self._current_video_path:
            return
        state = self.player.playbackState()
        if state == QMediaPlayer.PlaybackState.PlayingState:
            self.player.pause()
        else:
            if not self.player.source().isValid() or self.player.source().toLocalFile() != self._current_video_path:
                self.player.setSource(QUrl.fromLocalFile(self._current_video_path))
            elif self.player.mediaStatus() == QMediaPlayer.MediaStatus.EndOfMedia:
                self.player.setPosition(0)
            self.player.play()

    def stop_video(self):
        if not self._current_video_path:
            return
        self.player.stop()
        self.seek_slider.setValue(0)
        dur = self.player.duration()
        self.time_lbl.setText(f"00:00 / {_format_ms(dur)}")

    def _toggle_mute(self):
        muted = not self.audio_output.isMuted()
        self.audio_output.setMuted(muted)
        self.btn_mute.setText("🔇" if muted else "🔊")

    def _on_volume_changed(self, value: int):
        self.audio_output.setVolume(max(0.0, min(1.0, value / 100.0)))
        if value == 0:
            self.btn_mute.setText("🔇")
        elif not self.audio_output.isMuted():
            self.btn_mute.setText("🔊")

    def _on_seek_pressed(self):
        self._seeking = True

    def _on_seek_released(self):
        self._seeking = False
        self.player.setPosition(self.seek_slider.value())

    def _on_seek_moved(self, pos: int):
        dur = self.player.duration()
        self.time_lbl.setText(f"{_format_ms(pos)} / {_format_ms(dur)}")

    def _on_playback_state_changed(self, state):
        if state == QMediaPlayer.PlaybackState.PlayingState:
            self.btn_play_pause.setText("⏸")
        else:
            self.btn_play_pause.setText("▶")

    def _on_position_changed(self, pos: int):
        if not self._seeking:
            self.seek_slider.setValue(pos)
            dur = self.player.duration()
            self.time_lbl.setText(f"{_format_ms(pos)} / {_format_ms(dur)}")

    def _on_duration_changed(self, dur: int):
        self.seek_slider.setRange(0, max(0, dur))
        pos = self.player.position()
        self.time_lbl.setText(f"{_format_ms(pos)} / {_format_ms(dur)}")

    def _on_media_status_changed(self, status):
        if status == QMediaPlayer.MediaStatus.EndOfMedia and self._loop_video and self._current_video_path:
            self.player.setPosition(0)
            self.player.play()

    def _on_player_error(self, error, error_string=""):
        if self._current_video_path:
            self.canvas.show_empty(
                tr("rom_mgr.video_play_error", "Error playing video"),
                error_string or tr("rom_mgr.video_codec_unsupported", "Unsupported codec or file"),
            )

    def _on_video_frame(self, frame):
        if not frame or not frame.isValid():
            return
        if not self.canvas.present_video_frame(frame):
            return
        if self._video_dims is None:
            sz = frame.size()
            if sz.isValid() and sz.width() > 0 and sz.height() > 0:
                self._video_dims = (sz.width(), sz.height())
                self._refresh_meta_label()

    def _refresh_meta_label(self):
        slot = self._current_slot
        if not slot or not slot.file_path:
            return
        fname = os.path.basename(slot.file_path)
        size_str = format_file_size(slot.size_bytes)
        parts = [fname, size_str]
        if self._video_dims:
            parts.insert(1, f"{self._video_dims[0]} × {self._video_dims[1]} px")
        if slot.note:
            parts.append(f"⚠ {slot.note}")
        self.meta_lbl.setText("  ·  ".join(parts))

    def _rebuild_suggestions(self, candidates: list[tuple[OrphanMediaFile, float]]):
        while self.suggestions_layout.count():
            item = self.suggestions_layout.takeAt(0)
            w = item.widget()
            if w:
                w.setParent(None)
                w.deleteLater()

        if not candidates or not self._current_rom:
            self.suggestions_frame.setVisible(False)
            return

        lbl = QLabel(
            tr(
                "rom_mgr.fuzzy_matches_header",
                "✨ <b>Possible matches in folder</b> (no associated ROM — click to rename to "
                "<code>{stem}</code>):",
                stem=self._current_rom.stem,
            )
        )
        lbl.setStyleSheet("color: #c4b5fd; font-size: 8.5pt;")
        lbl.setWordWrap(True)
        self.suggestions_layout.addWidget(lbl)

        for orphan, score in candidates[:3]:
            pct = int(round(score * 100))
            btn = QPushButton(
                tr("rom_mgr.btn_rename_orphan", "🪄 Rename: {filename}  ({pct}%)", filename=orphan.filename, pct=pct)
            )
            btn.setStyleSheet(
                "QPushButton { text-align: left; padding: 5px 8px; font-size: 8.5pt; "
                "background-color: #24293d; border-color: #4b5578; }"
                "QPushButton:hover { background-color: #343c5c; }"
            )
            btn.clicked.connect(lambda checked=False, p=orphan.file_path: self.rename_orphan_requested.emit(p))
            self.suggestions_layout.addWidget(btn)

        self.suggestions_frame.setVisible(True)

    def clear_preview(self, message: str | None = None):
        if message is None:
            message = tr("rom_mgr.preview_default_msg", "Select a list and scan to begin.")
        self.stop_and_release()
        self._current_rom = None
        self._current_spec = None
        self._current_slot = None
        self.slot_title_lbl.setText(tr("rom_mgr.media_previewer_title", "Media Previewer"))
        self.meta_lbl.setText("—")
        self.video_controls_frame.setVisible(False)
        self.btn_checkerboard.setVisible(False)
        self.suggestions_frame.setVisible(False)
        self.btn_set_folder.setVisible(False)
        self.btn_browse_media.setVisible(False)
        self._set_pdf_button_path("")
        self.canvas.set_drop_config(False)
        self.canvas.show_empty(tr("rom_mgr.no_selection", "No selection"), message)

    def display_slot(
        self,
        rom: RomAuditResult | None,
        spec: MediaRequirementSpec | None,
        slot: SlotAuditResult | None,
        fuzzy_candidates: list[tuple[OrphanMediaFile, float]] | None = None,
    ):
        self.stop_and_release()
        self._current_rom = rom
        self._current_spec = spec
        self._current_slot = slot

        if not rom or not spec or not slot:
            self.clear_preview(tr("rom_mgr.select_row_preview", "Select a row in the table to preview its media."))
            return

        req_badge = (
            tr("rom_mgr.badge_required", "★ Required")
            if spec.required
            else tr("rom_mgr.badge_optional", "Optional")
        )
        self.slot_title_lbl.setText(f"{spec.label} ({req_badge}) — {rom.title}")

        can_drop = bool(spec.folder_exists and rom.stem)
        kind_exts = VIDEO_EXTS if spec.media_kind == "video" else ((".pdf",) if spec.media_kind == "pdf" else IMAGE_EXTS)
        allowed_drop = spec.extensions + kind_exts
        self.canvas.set_drop_config(can_drop, allowed_drop)

        self.btn_set_folder.setVisible(not spec.folder_exists)
        self._set_pdf_button_path(slot.file_path if (slot.media_kind == "pdf" and slot.file_path and os.path.isfile(slot.file_path)) else "")

        # Hay archivo existente para previsualizar
        if slot.file_path and os.path.isfile(slot.file_path):
            self.suggestions_frame.setVisible(False)
            self.btn_browse_media.setVisible(False)

            if slot.media_kind == "video":
                self.btn_checkerboard.setVisible(False)
                self.video_controls_frame.setVisible(True)
                self._current_video_path = slot.file_path
                self._video_dims = None
                self._refresh_meta_label()
                self.canvas.show_video_waiting(os.path.basename(slot.file_path))
                self.player.setSource(QUrl.fromLocalFile(slot.file_path))
                if self._auto_play:
                    self.player.play()
            elif slot.media_kind == "pdf":
                self.video_controls_frame.setVisible(False)
                self.btn_checkerboard.setVisible(False)
                pix = self._build_pdf_preview_pixmap(slot.file_path)
                note_txt = f"  ·  ⚠ {slot.note}" if slot.note else ""
                self.meta_lbl.setText(
                    tr(
                        "rom_mgr.pdf_doc_meta",
                        "{filename}  ·  PDF Document  ·  {size}{note}",
                        filename=os.path.basename(slot.file_path),
                        size=format_file_size(slot.size_bytes),
                        note=note_txt,
                    )
                )
                self.canvas.show_image(pix, slot.file_path)
            else:
                self.video_controls_frame.setVisible(False)
                self.btn_checkerboard.setVisible(True)
                pix = QPixmap(slot.file_path)
                if not pix.isNull():
                    dims = f"{pix.width()} × {pix.height()} px"
                    note_txt = f"  ·  ⚠ {slot.note}" if slot.note else ""
                    self.meta_lbl.setText(
                        f"{os.path.basename(slot.file_path)}  ·  {dims}  ·  "
                        f"{format_file_size(slot.size_bytes)}{note_txt}"
                    )
                else:
                    self.meta_lbl.setText(
                        tr(
                            "rom_mgr.unreadable_image_meta",
                            "{filename} (unreadable or corrupted image)",
                            filename=os.path.basename(slot.file_path),
                        )
                    )
                self.canvas.show_image(pix, slot.file_path)
            return

        # Archivo faltante o sin carpeta
        self.video_controls_frame.setVisible(False)
        self.btn_checkerboard.setVisible(False)

        ext_list = ", ".join(spec.extensions)
        if not spec.folder_exists:
            subtitle = tr(
                "rom_mgr.no_folder_subtitle",
                "The list has no valid folder configured for '{label}'.\n"
                "Assign a folder so PlayNexus can look for '{stem}' ({exts}).",
                label=spec.label,
                stem=rom.stem,
                exts=ext_list,
            )
            self.canvas.show_empty(tr("rom_mgr.no_folder_canvas_title", "📁 Media folder not configured"), subtitle)
            self.meta_lbl.setText(slot.note or tr("rom_mgr.no_folder_meta", "No folder configured"))
            self.suggestions_frame.setVisible(False)
            self.btn_browse_media.setVisible(False)
        else:
            expected_file = f"{rom.stem}{spec.extensions[0] if spec.extensions else ''}"
            subtitle = tr(
                "rom_mgr.missing_media_subtitle",
                "Expected file: {expected}\n"
                "Layout supported extensions: {exts}\n"
                "Folder: {folder}\n\n"
                "💡 You can drag and drop a file here or click Browse… to copy and rename it automatically.",
                expected=expected_file,
                exts=ext_list,
                folder=spec.folder_path,
            )
            title = (
                tr("rom_mgr.missing_req_title", "❌ Missing required media")
                if spec.required
                else tr("rom_mgr.missing_opt_title", "⚪ Missing optional media")
            )
            self.canvas.show_empty(title, subtitle)
            self.meta_lbl.setText(
                slot.note or tr("rom_mgr.not_found_in_folder", "Not found in {folder}", folder=spec.folder_path)
            )
            self.btn_browse_media.setVisible(bool(rom.stem))
            self._rebuild_suggestions(fuzzy_candidates or [])

    def _set_pdf_button_path(self, pdf_path: str):
        self._current_pdf_path = str(pdf_path or "")
        if not hasattr(self, "btn_open_pdf"):
            self.btn_open_pdf = QPushButton(tr("rom_mgr.btn_open_pdf", "📖 Open PDF Manual…"))
            self.btn_open_pdf.setStyleSheet(
                "QPushButton { background-color: #2e245c; border-color: #7c3aed; color: #f5f3ff; font-weight: 700; padding: 6px 12px; }"
                "QPushButton:hover { background-color: #4c1d95; }"
            )
            self.btn_open_pdf.clicked.connect(self._open_current_pdf)
            lay = self.layout()
            if lay is not None:
                idx = max(0, lay.count() - 1)
                lay.insertWidget(idx, self.btn_open_pdf)
        self.btn_open_pdf.setVisible(bool(self._current_pdf_path))

    def _open_current_pdf(self):
        p = getattr(self, "_current_pdf_path", "")
        if not p or not os.path.isfile(p):
            return
        from playnexus.ui.manual_viewer import ManualViewerDialog

        title = self._current_rom.title if getattr(self, "_current_rom", None) else Path(p).stem
        dlg = ManualViewerDialog(p, game_title=title, parent=self)
        dlg.exec()

    def _build_pdf_preview_pixmap(self, pdf_path: str) -> QPixmap:
        from PySide6.QtCore import QSize
        from PySide6.QtGui import QColor, QFont, QPainter
        from playnexus.ui.manual_viewer import render_pdf_first_page_pixmap

        pix, pages = render_pdf_first_page_pixmap(pdf_path, QSize(520, 400))
        if not pix.isNull():
            self.btn_open_pdf.setText(tr("rom_mgr.btn_open_pdf_pages", "📖 Open PDF Manual ({pages} p.)…", pages=pages))
            return pix
        self.btn_open_pdf.setText(tr("rom_mgr.btn_open_pdf", "📖 Open PDF Manual…"))
        card = QPixmap(360, 440)
        card.fill(QColor("#141926"))
        painter = QPainter(card)
        painter.setPen(QColor("#7c3aed"))
        painter.drawRect(8, 8, 344, 424)
        painter.setPen(QColor("#f8fafc"))
        painter.setFont(QFont("Segoe UI", 18, QFont.Bold))
        painter.drawText(
            card.rect().adjusted(20, -40, -20, 0),
            Qt.AlignCenter,
            tr("rom_mgr.pdf_card_label", "📖\nPDF MANUAL"),
        )
        painter.setPen(QColor("#94a3b8"))
        painter.setFont(QFont("Segoe UI", 10))
        painter.drawText(card.rect().adjusted(20, 80, -20, -20), Qt.AlignCenter | Qt.TextWordWrap, Path(pdf_path).name)
        painter.end()
        return card


class _FlowLayout(QLayout):
    """Layout adaptable que distribuye botones o chips en varias filas sin comprimir la barra."""

    def __init__(self, parent=None, margin: int = 0, h_spacing: int = 8, v_spacing: int = 6):
        super().__init__(parent)
        self._items: list[QLayoutItem] = []
        self._h_space = max(0, int(h_spacing))
        self._v_space = max(0, int(v_spacing))
        self.setContentsMargins(margin, margin, margin, margin)

    def addItem(self, item: QLayoutItem):
        self._items.append(item)

    def addStretch(self, stretch: int = 0):  # noqa: ARG002
        return

    def count(self) -> int:
        return len(self._items)

    def itemAt(self, index: int):
        if 0 <= index < len(self._items):
            return self._items[index]
        return None

    def takeAt(self, index: int):
        if 0 <= index < len(self._items):
            return self._items.pop(index)
        return None

    def expandingDirections(self) -> Qt.Orientations:
        return Qt.Orientation(0)

    def hasHeightForWidth(self) -> bool:
        return True

    def heightForWidth(self, width: int) -> int:
        return self._do_layout(QRect(0, 0, width, 0), test_only=True)

    def setGeometry(self, rect: QRect):
        super().setGeometry(rect)
        self._do_layout(rect, test_only=False)

    def sizeHint(self) -> QSize:
        return self.minimumSize()

    def minimumSize(self) -> QSize:
        size = QSize()
        for item in self._items:
            w_item = item.widget()
            if w_item is not None and not w_item.isVisibleTo(self.parentWidget()):
                continue
            size = size.expandedTo(item.minimumSize())
        m = self.contentsMargins()
        size += QSize(m.left() + m.right(), m.top() + m.bottom())
        return size

    def _do_layout(self, rect: QRect, test_only: bool) -> int:
        m = self.contentsMargins()
        eff = rect.adjusted(m.left(), m.top(), -m.right(), -m.bottom())
        x = eff.x()
        y = eff.y()
        line_h = 0

        for item in self._items:
            w_item = item.widget()
            if w_item is not None and not w_item.isVisible():
                continue
            hint = item.sizeHint()
            next_x = x + hint.width() + self._h_space
            if line_h > 0 and next_x - self._h_space > eff.right():
                x = eff.x()
                y = y + line_h + self._v_space
                next_x = x + hint.width() + self._h_space
                line_h = 0
            if not test_only:
                item.setGeometry(QRect(QPoint(x, y), hint))
            x = next_x
            line_h = max(line_h, hint.height())

        return (y + line_h - rect.y()) + m.bottom()


class _DeleteGameConfirmDialog(QDialog):
    """Confirmación explícita para eliminar un juego del disco (ROM + todas sus artes) y de la lista."""

    def __init__(self, plan: GameDeletionPlan, list_name: str, parent=None):
        super().__init__(parent)
        self.plan = plan
        self.setWindowTitle(tr("rom_mgr.del_game_title", "Delete Game from Disk — {title}", title=plan.title))
        self.resize(700, 480)
        self.setMinimumSize(540, 380)

        root = QVBoxLayout(self)
        root.setContentsMargins(16, 14, 16, 14)
        root.setSpacing(10)

        safe_title = html.escape(plan.title)
        safe_list = html.escape(list_name)
        warn_lbl = QLabel(
            tr(
                "rom_mgr.del_game_warn",
                "<b>Permanently delete '{title}'?</b><br>"
                "<span style='color:#fca5a5;'>This action will irreversibly delete the checked files from disk "
                "and remove the game from the list <b>{list_name}</b>.</span>",
                title=safe_title,
                list_name=safe_list,
            )
        )
        warn_lbl.setWordWrap(True)
        root.addWidget(warn_lbl)

        if plan.rom_target is None and plan.rom_path:
            missing_lbl = QLabel(
                tr(
                    "rom_mgr.del_game_missing_rom",
                    "<i>Note: the ROM file is no longer on disk (<code>{path}</code>); "
                    "found artwork and the list entry will be removed.</i>",
                    path=html.escape(plan.rom_path),
                )
            )
            missing_lbl.setStyleSheet("color: #94a3b8; font-size: 8.5pt;")
            missing_lbl.setWordWrap(True)
            root.addWidget(missing_lbl)

        if plan.other_list_refs:
            other_names = ", ".join(dict.fromkeys(ref[2] for ref in plan.other_list_refs))
            refs_lbl = QLabel(
                tr(
                    "rom_mgr.del_game_other_refs",
                    "⚠ This same ROM also appears in <b>{count}</b> entry/entries in other lists "
                    "(<b>{names}</b>). If you delete the physical ROM file, those orphan references will also be cleaned up.",
                    count=len(plan.other_list_refs),
                    names=html.escape(other_names),
                )
            )
            refs_lbl.setStyleSheet(
                "background-color: #2b2114; border: 1px solid #8a5a19; border-radius: 6px; "
                "padding: 6px 10px; color: #fcd34d; font-size: 8.5pt;"
            )
            refs_lbl.setWordWrap(True)
            root.addWidget(refs_lbl)

        self.files_list = QListWidget()
        self.files_list.setStyleSheet(
            "QListWidget { background-color: #141720; border: 1px solid #2b3144; border-radius: 6px; }"
            "QListWidget::item { padding: 4px 6px; }"
        )
        for tgt in plan.all_targets:
            prefix = "🎮" if tgt.is_rom else "🖼"
            txt = f"{prefix}  [{tgt.label}]  {tgt.file_path}  ({format_file_size(tgt.size_bytes)})"
            it = QListWidgetItem(txt)
            it.setFlags(it.flags() | Qt.ItemIsUserCheckable | Qt.ItemIsEnabled)
            it.setCheckState(Qt.Checked)
            it.setData(Qt.UserRole, tgt.file_path)
            it.setData(Qt.UserRole + 1, int(tgt.size_bytes or 0))
            it.setData(Qt.UserRole + 2, bool(tgt.is_rom))
            if tgt.is_rom:
                it.setForeground(QColor("#fca5a5"))
            self.files_list.addItem(it)
        if self.files_list.count() == 0:
            empty_it = QListWidgetItem(
                tr(
                    "rom_mgr.del_game_no_files",
                    "No ROM or artwork files found on disk (will only be removed from the list).",
                )
            )
            empty_it.setFlags(Qt.ItemIsEnabled)
            empty_it.setForeground(QColor("#94a3b8"))
            self.files_list.addItem(empty_it)
        self.files_list.itemChanged.connect(lambda _it: self._update_totals())
        root.addWidget(self.files_list, 1)

        tools_row = QHBoxLayout()
        tools_row.setSpacing(8)
        self.btn_check_all = QPushButton(tr("rom_mgr.btn_check_all", "Select all"))
        self.btn_check_all.clicked.connect(lambda: self._set_media_checked(True, include_rom=True))
        self.btn_only_rom = QPushButton(tr("rom_mgr.btn_only_rom", "ROM + list only (keep artwork)"))
        self.btn_only_rom.clicked.connect(lambda: self._set_media_checked(False, include_rom=True))
        if not plan.all_targets:
            self.btn_check_all.setEnabled(False)
            self.btn_only_rom.setEnabled(False)
        elif not plan.media_targets:
            self.btn_only_rom.setEnabled(False)

        self.totals_lbl = QLabel("")
        self.totals_lbl.setStyleSheet("color: #cbd5e1; font-size: 9pt;")
        tools_row.addWidget(self.btn_check_all)
        tools_row.addWidget(self.btn_only_rom)
        tools_row.addStretch(1)
        tools_row.addWidget(self.totals_lbl)
        root.addLayout(tools_row)

        btn_row = QHBoxLayout()
        btn_row.addStretch(1)
        self.btn_cancel = QPushButton(tr("rom_mgr.btn_cancel", "Cancel"))
        self.btn_cancel.clicked.connect(self.reject)
        self.btn_confirm = QPushButton(tr("rom_mgr.btn_confirm_delete", "🗑 Delete permanently"))
        self.btn_confirm.setObjectName("danger")
        self.btn_confirm.clicked.connect(self.accept)
        btn_row.addWidget(self.btn_cancel)
        btn_row.addWidget(self.btn_confirm)
        root.addLayout(btn_row)

        self.btn_cancel.setDefault(True)
        self.btn_cancel.setFocus()
        self._update_totals()

    def _set_media_checked(self, checked: bool, include_rom: bool = True):
        state_media = Qt.Checked if checked else Qt.Unchecked
        self.files_list.blockSignals(True)
        for i in range(self.files_list.count()):
            it = self.files_list.item(i)
            if not (it.flags() & Qt.ItemIsUserCheckable):
                continue
            is_rom = bool(it.data(Qt.UserRole + 2))
            if is_rom:
                if include_rom:
                    it.setCheckState(Qt.Checked)
            else:
                it.setCheckState(state_media)
        self.files_list.blockSignals(False)
        self._update_totals()

    def _update_totals(self):
        count = 0
        total_b = 0
        for i in range(self.files_list.count()):
            it = self.files_list.item(i)
            if (it.flags() & Qt.ItemIsUserCheckable) and it.checkState() == Qt.Checked:
                count += 1
                total_b += int(it.data(Qt.UserRole + 1) or 0)
        self.totals_lbl.setText(
            tr(
                "rom_mgr.del_selected_totals",
                "Selected: <b>{count}</b> file(s) · <b>{size}</b>",
                count=count,
                size=format_file_size(total_b),
            )
        )

    def selected_paths(self) -> list[str]:
        out: list[str] = []
        for i in range(self.files_list.count()):
            it = self.files_list.item(i)
            if (it.flags() & Qt.ItemIsUserCheckable) and it.checkState() == Qt.Checked:
                fp = str(it.data(Qt.UserRole) or "").strip()
                if fp:
                    out.append(fp)
        return out


class _ReplaceRomDialog(QDialog):
    """Opciones claras al reemplazar el archivo ROM de un juego en Rom Manager."""

    def __init__(self, rom: RomAuditResult, new_source_path: str, has_list_rom_dir: bool, parent=None):
        super().__init__(parent)
        self.setWindowTitle(tr("rom_mgr.replace_rom_title", "Replace ROM — {title}", title=rom.title))
        self.resize(620, 310)
        self.setMinimumWidth(500)

        new_p = Path(new_source_path)
        old_stem = rom.stem or (Path(rom.rom_path).stem if rom.rom_path else "")
        new_stem = new_p.stem

        root = QVBoxLayout(self)
        root.setContentsMargins(16, 14, 16, 14)
        root.setSpacing(10)

        info_lbl = QLabel(
            tr(
                "rom_mgr.replace_rom_info",
                "<b>Game:</b> {title}<br>"
                "<b>Current ROM:</b> <code>{cur_rom}</code><br>"
                "<b>New ROM:</b> <code>{new_rom}</code>",
                title=html.escape(rom.title),
                cur_rom=html.escape(rom.rom_path or tr("rom_mgr.undefined_rom", "Undefined")),
                new_rom=html.escape(str(new_p).replace(chr(92), "/")),
            )
        )
        info_lbl.setWordWrap(True)
        root.addWidget(info_lbl)

        self.rb_keep_stem = QRadioButton(
            tr(
                "rom_mgr.rb_keep_stem",
                "Keep current base name ('{stem}{ext}') — keeps all artwork intact",
                stem=old_stem,
                ext=new_p.suffix,
            )
            if old_stem
            else tr("rom_mgr.rb_keep_stem_fallback", "Copy to ROMs folder keeping current name")
        )
        self.rb_use_new = QRadioButton(
            tr("rom_mgr.rb_use_new", "Use the new name '{name}' and update the list", name=new_p.name)
        )
        if old_stem:
            self.rb_keep_stem.setChecked(True)
        else:
            self.rb_keep_stem.setEnabled(False)
            self.rb_use_new.setChecked(True)

        self.chk_copy_dir = QCheckBox(
            tr("rom_mgr.chk_copy_dir", "Copy the new ROM into the list's ROMs folder")
        )
        self.chk_copy_dir.setChecked(has_list_rom_dir)
        self.chk_copy_dir.setEnabled(has_list_rom_dir)

        self.chk_rename_media = QCheckBox(
            tr(
                "rom_mgr.chk_rename_media",
                "Rename existing artwork/media from '{old_stem}' to '{new_stem}'",
                old_stem=old_stem,
                new_stem=new_stem,
            )
            if old_stem
            else tr("rom_mgr.chk_rename_media_fallback", "Rename existing artwork to the new name")
        )
        self.chk_rename_media.setChecked(bool(old_stem) and new_stem.lower() != old_stem.lower())

        self.chk_remove_old = QCheckBox(
            tr(
                "rom_mgr.chk_remove_old",
                "Delete the old ROM file from disk after completing the replacement",
            )
        )
        old_exists = bool(rom.rom_path and os.path.isfile(rom.rom_path))
        self.chk_remove_old.setChecked(old_exists)
        self.chk_remove_old.setEnabled(old_exists)

        def _sync_mode():
            use_new = self.rb_use_new.isChecked()
            self.chk_copy_dir.setVisible(use_new and has_list_rom_dir)
            self.chk_rename_media.setVisible(use_new and bool(old_stem) and new_stem.lower() != old_stem.lower())

        self.rb_keep_stem.toggled.connect(_sync_mode)
        self.rb_use_new.toggled.connect(_sync_mode)

        root.addWidget(self.rb_keep_stem)
        root.addWidget(self.rb_use_new)
        root.addWidget(self.chk_copy_dir)
        root.addWidget(self.chk_rename_media)
        root.addWidget(self.chk_remove_old)
        _sync_mode()

        btn_row = QHBoxLayout()
        btn_row.addStretch(1)
        btn_cancel = QPushButton(tr("rom_mgr.btn_cancel", "Cancel"))
        btn_cancel.clicked.connect(self.reject)
        btn_ok = QPushButton(tr("rom_mgr.btn_replace_rom", "🔁 Replace ROM"))
        btn_ok.setObjectName("primary")
        btn_ok.clicked.connect(self.accept)
        btn_row.addWidget(btn_cancel)
        btn_row.addWidget(btn_ok)
        root.addLayout(btn_row)

        btn_ok.setDefault(True)

    def values(self) -> tuple[bool, bool, bool, bool]:
        keep_stem = self.rb_keep_stem.isChecked()
        copy_dir = True if keep_stem else self.chk_copy_dir.isChecked()
        remove_old = self.chk_remove_old.isChecked()
        rename_media = False if keep_stem else self.chk_rename_media.isChecked()
        return keep_stem, copy_dir, remove_old, rename_media


class RomManagerWidget(QWidget):
    """
    Pestaña principal del Rom Manager dentro del Configurador de PlayNexus.
    """

    list_updated = Signal(int)        # Emite list_id cuando se actualiza layout o carpeta de una lista
    games_metadata_updated = Signal(int)  # Emite list_id cuando el scraper actualiza metadatos de juegos

    def __init__(self, db: Database, parent=None):
        super().__init__(parent)
        self.db = db
        self._lists_by_id: dict[int, dict[str, Any]] = {}
        self._summary: AuditSummary | None = None
        self._visible_filtered_roms: list[RomAuditResult] = []
        self._worker: RomMediaScanWorker | None = None
        self._selected_game_id: int | None = None
        self._selected_key: str | None = None
        self._applied_table_headers: tuple[str, ...] | None = None
        self._syncing_controls = False
        self._sources_initialized = False

        self._search_timer = QTimer(self)
        self._search_timer.setSingleShot(True)
        self._search_timer.setInterval(130)
        self._search_timer.timeout.connect(self._populate_table)

        self._build_ui()
        self.refresh_sources()
        self._sources_initialized = True

    def _build_ui(self):
        root = QVBoxLayout(self)
        root.setContentsMargins(14, 12, 14, 12)
        root.setSpacing(10)

        # -------------------------------------------------------------
        # 1. TARJETA DE CONFIGURACIÓN: SELECCIÓN Y ACCIONES
        # -------------------------------------------------------------
        top_card = QFrame()
        top_card.setStyleSheet(
            "QFrame#rmTopCard { background-color: #1b1e2a; border: 1px solid #2b3144; border-radius: 8px; }"
            "QFrame#rmTopCard QLabel { background: transparent; }"
        )
        top_card.setObjectName("rmTopCard")
        top_sp = QSizePolicy(QSizePolicy.Expanding, QSizePolicy.Minimum)
        top_sp.setHeightForWidth(True)
        top_card.setSizePolicy(top_sp)
        top_vbox = QVBoxLayout(top_card)
        top_vbox.setContentsMargins(14, 10, 14, 10)
        top_vbox.setSpacing(10)

        # Fila 1: Selección de Lista y Layout
        select_row = QHBoxLayout()
        select_row.setSpacing(10)

        lbl_l = QLabel(tr("rom_mgr.rom_list_label", "<b>ROM List:</b>"))
        lbl_l.setStyleSheet("background: transparent;")
        self.list_combo = QComboBox()
        self.list_combo.setMinimumWidth(150)
        self.list_combo.setMinimumHeight(32)
        self.list_combo.setSizeAdjustPolicy(QComboBox.AdjustToMinimumContentsLengthWithIcon)
        self.list_combo.setMinimumContentsLength(12)
        self.list_combo.currentIndexChanged.connect(self._on_list_combo_changed)

        lbl_lay = QLabel(tr("rom_mgr.layout_audit_label", "<b>Layout to audit:</b>"))
        lbl_lay.setStyleSheet("background: transparent;")
        self.layout_combo = QComboBox()
        self.layout_combo.setMinimumWidth(160)
        self.layout_combo.setMinimumHeight(32)
        self.layout_combo.setSizeAdjustPolicy(QComboBox.AdjustToMinimumContentsLengthWithIcon)
        self.layout_combo.setMinimumContentsLength(12)
        self.layout_combo.currentTextChanged.connect(self._on_layout_combo_changed)

        self.btn_apply_layout = QPushButton(tr("rom_mgr.btn_apply_layout", "💾 Apply Layout"))
        self.btn_apply_layout.setMinimumHeight(32)
        self.btn_apply_layout.setToolTip(
            tr("rom_mgr.tip_apply_layout", "Save the selected layout as this list's visual theme")
        )
        self.btn_apply_layout.clicked.connect(self._apply_layout_to_list)
        self.btn_apply_layout.setVisible(False)

        select_row.addWidget(lbl_l)
        select_row.addWidget(self.list_combo, 1)
        select_row.addSpacing(4)
        select_row.addWidget(lbl_lay)
        select_row.addWidget(self.layout_combo, 1)
        select_row.addWidget(self.btn_apply_layout)
        top_vbox.addLayout(select_row)

        # Fila 2: Botones de acción con distribución adaptable (flujo automático sin aplastarse)
        actions_bar = QWidget()
        actions_bar.setStyleSheet("background: transparent;")
        ab_sp = QSizePolicy(QSizePolicy.Expanding, QSizePolicy.Minimum)
        ab_sp.setHeightForWidth(True)
        actions_bar.setSizePolicy(ab_sp)
        actions_flow = _FlowLayout(actions_bar, margin=0, h_spacing=8, v_spacing=6)

        self.btn_scan = QPushButton(tr("rom_mgr.btn_scan_media", "🔍  Scan Media"))
        self.btn_scan.setObjectName("primary")
        self.btn_scan.setMinimumHeight(34)
        self.btn_scan.clicked.connect(self.start_scan)

        self.btn_scrape = QPushButton(tr("rom_mgr.btn_scrape_missing", "🌐  Scrape Missing…"))
        self.btn_scrape.setMinimumHeight(34)
        self.btn_scrape.setToolTip(
            tr("rom_mgr.tip_scrape_missing", "Search and download online the missing media declared in the layout")
        )
        self.btn_scrape.clicked.connect(self._open_batch_scrape)
        self.btn_scrape.setEnabled(False)

        self.btn_scraper_cfg = QPushButton(tr("rom_mgr.btn_scraper_cfg", "⚙ Scraper"))
        self.btn_scraper_cfg.setMinimumHeight(34)
        self.btn_scraper_cfg.setToolTip(
            tr("rom_mgr.tip_scraper_cfg", "Configure online providers, regions, and ScreenScraper credentials")
        )
        self.btn_scraper_cfg.clicked.connect(self._open_scraper_settings)

        self.btn_toolkit = QPushButton(tr("rom_mgr.btn_toolkit", "🛠 Pro Toolkit…"))
        self.btn_toolkit.setMinimumHeight(34)
        self.btn_toolkit.setToolTip(
            tr(
                "rom_mgr.tip_toolkit",
                "Wheels/Logos Auto-Trim, Video Normalizer (ffmpeg), and 1G1R / Duplicates Auditor",
            )
        )
        self.btn_toolkit.clicked.connect(self._open_pro_toolkit)

        self.btn_export = QPushButton(tr("rom_mgr.btn_export_csv", "📄 Export CSV"))
        self.btn_export.setMinimumHeight(34)
        self.btn_export.setToolTip(tr("rom_mgr.tip_export_csv", "Export audit and missing media report to CSV"))
        self.btn_export.clicked.connect(self._export_report)
        self.btn_export.setEnabled(False)

        self.btn_export_files = QPushButton(tr("rom_mgr.btn_export_files", "📦 Export ROMs / Media…"))
        self.btn_export_files.setMinimumHeight(34)
        self.btn_export_files.setToolTip(
            tr("rom_mgr.tip_export_files", "Copy or move ROMs and their media files to a chosen folder")
        )
        self.btn_export_files.clicked.connect(self._open_export_roms_media)
        self.btn_export_files.setEnabled(False)

        for btn in (
            self.btn_scan,
            self.btn_scrape,
            self.btn_toolkit,
            self.btn_export,
            self.btn_export_files,
        ):
            actions_flow.addWidget(btn)
        top_vbox.addWidget(actions_bar)

        # Barra de progreso (solo visible durante escaneos largos)
        self.progress_bar = QProgressBar()
        self.progress_bar.setMaximumHeight(14)
        self.progress_bar.setTextVisible(True)
        self.progress_bar.setStyleSheet(
            "QProgressBar { border: 1px solid #2e3549; border-radius: 5px; background: #141720; text-align: center; font-size: 8pt; }"
            "QProgressBar::chunk { background-color: #5d48d9; border-radius: 4px; }"
        )
        self.progress_bar.setVisible(False)
        top_vbox.addWidget(self.progress_bar)

        root.addWidget(top_card)

        # -------------------------------------------------------------
        # 2. BARRA DE RESUMEN KPI + FILTROS Y BÚSQUEDA
        # -------------------------------------------------------------
        filter_row = QHBoxLayout()
        filter_row.setSpacing(10)

        self.summary_label = QLabel(
            tr("rom_mgr.initial_summary", "Select a list and a layout, then press <b>Scan Media</b>.")
        )
        self.summary_label.setStyleSheet("color: #cbd5e1; font-size: 9.5pt;")
        self.summary_label.setMinimumWidth(0)
        self.summary_label.setSizePolicy(QSizePolicy.Ignored, QSizePolicy.Preferred)
        filter_row.addWidget(self.summary_label, 1)

        self.filter_combo = QComboBox()
        self.filter_combo.setMinimumWidth(180)
        self.filter_combo.setSizeAdjustPolicy(QComboBox.AdjustToMinimumContentsLengthWithIcon)
        self.filter_combo.setMinimumContentsLength(16)
        self.filter_combo.addItem(tr("rom_mgr.filter_all", "Show: All"), "all")
        self.filter_combo.addItem(tr("rom_mgr.filter_missing_req", "❌ Missing required"), "missing_required")
        self.filter_combo.addItem(tr("rom_mgr.filter_missing_any", "⚠️ Missing any media (req. or opt.)"), "missing_any")
        self.filter_combo.addItem(tr("rom_mgr.filter_wrong_ext", "🔶 Non-suggested extension"), "wrong_ext")
        self.filter_combo.addItem(tr("rom_mgr.filter_complete", "✅ 100% Complete"), "complete")
        self.filter_combo.addItem(tr("rom_mgr.filter_rom_missing", "🚫 ROM missing on disk"), "rom_missing")
        self.filter_combo.currentIndexChanged.connect(self._populate_table)

        self.search_edit = QLineEdit()
        self.search_edit.setPlaceholderText(tr("rom_mgr.search_placeholder", "Filter by title or ROM name…"))
        self.search_edit.setMaximumWidth(280)
        self.search_edit.textChanged.connect(lambda: self._search_timer.start())

        filter_row.addWidget(self.filter_combo)
        filter_row.addWidget(self.search_edit)
        root.addLayout(filter_row)

        # -------------------------------------------------------------
        # 3. ÁREA CENTRAL DIVIDIDA: TABLA DE ROMS + INSPECTOR Y PREVIEWER
        # -------------------------------------------------------------
        splitter = QSplitter(Qt.Horizontal)

        # Izquierda: Tabla Maestra de ROMs
        table_container = QWidget()
        table_vbox = QVBoxLayout(table_container)
        table_vbox.setContentsMargins(0, 0, 0, 0)
        table_vbox.setSpacing(4)

        self.table = QTableWidget()
        configure_details_table(
            self.table,
            sorting=True,
            selection_behavior=QAbstractItemView.SelectItems,
            hide_vertical_header=True,
            alternating_rows=True,
            apply_columns=False,
        )
        self.table.verticalHeader().setMinimumSectionSize(32)
        self.table.verticalHeader().setDefaultSectionSize(34)
        self.table.setStyleSheet(
            "QTableWidget { alternate-background-color: #191d29; gridline-color: #252b3d; }"
            "QTableWidget::item { padding: 5px 8px; }"
            "QTableWidget::item:selected { background-color: #4938ab; color: #ffffff; }"
        )
        self.table.currentCellChanged.connect(self._on_table_cell_changed)
        self.table.cellClicked.connect(self._on_table_cell_clicked)
        self.table.setContextMenuPolicy(Qt.CustomContextMenu)
        self.table.customContextMenuRequested.connect(self._on_table_context_menu)
        table_vbox.addWidget(self.table, 1)

        self.visible_count_lbl = QLabel(tr("rom_mgr.zero_roms_shown", "0 ROMs shown"))
        self.visible_count_lbl.setStyleSheet("color: #8e9bb0; font-size: 8.5pt;")
        table_vbox.addWidget(self.visible_count_lbl)
        splitter.addWidget(table_container)

        # Derecha: Inspector de Slots de la ROM + Previsualizador Dual (en ScrollArea para no aplastar el menú superior)
        right_panel = QFrame()
        right_panel.setStyleSheet(
            "QFrame#inspector_panel { background-color: #171a24; border: 1px solid #282f42; border-radius: 8px; }"
        )
        right_panel.setObjectName("inspector_panel")
        right_outer_vbox = QVBoxLayout(right_panel)
        right_outer_vbox.setContentsMargins(2, 2, 2, 2)
        right_outer_vbox.setSpacing(0)

        right_scroll = QScrollArea(right_panel)
        right_scroll.setWidgetResizable(True)
        right_scroll.setFrameShape(QFrame.NoFrame)
        right_scroll.setHorizontalScrollBarPolicy(Qt.ScrollBarAlwaysOff)
        right_scroll.setStyleSheet("QScrollArea { background: transparent; border: none; }")
        right_outer_vbox.addWidget(right_scroll, 1)

        right_content = QWidget()
        right_content.setStyleSheet("background: transparent;")
        right_vbox = QVBoxLayout(right_content)
        right_vbox.setContentsMargins(8, 8, 8, 8)
        right_vbox.setSpacing(8)

        # Cabecera de la ROM seleccionada
        info_head_row = QHBoxLayout()
        info_head_row.setSpacing(6)
        self.rom_info_title = QLabel(tr("rom_mgr.no_rom_selected", "No ROM selected"))
        self.rom_info_title.setFont(QFont("Segoe UI", 11.5, QFont.Bold))
        self.rom_info_title.setWordWrap(True)
        info_head_row.addWidget(self.rom_info_title, 1)

        self.btn_scrape_single = QPushButton(tr("rom_mgr.btn_scrape_single", "🌐 Search Online…"))
        self.btn_scrape_single.setToolTip(
            tr("rom_mgr.tip_scrape_single", "Search online candidates and download media for this ROM")
        )
        self.btn_scrape_single.setEnabled(False)
        self.btn_scrape_single.clicked.connect(lambda: self._open_single_rom_scrape())
        info_head_row.addWidget(self.btn_scrape_single)

        self.btn_delete_game = QPushButton(tr("rom_mgr.btn_delete_game", "🗑 Delete Game…"))
        self.btn_delete_game.setObjectName("danger")
        self.btn_delete_game.setToolTip(
            tr(
                "rom_mgr.tip_delete_game",
                "Literally delete this game from disk (ROM file + all its artwork) and remove it from the list",
            )
        )
        self.btn_delete_game.setEnabled(False)
        self.btn_delete_game.clicked.connect(lambda: self._confirm_and_delete_game())
        info_head_row.addWidget(self.btn_delete_game)
        right_vbox.addLayout(info_head_row)

        self.rom_info_sub = QLabel("—")
        self.rom_info_sub.setStyleSheet("color: #94a3b8; font-size: 8.5pt;")
        self.rom_info_sub.setWordWrap(True)
        self.rom_info_sub.setTextInteractionFlags(Qt.TextSelectableByMouse)
        right_vbox.addWidget(self.rom_info_sub)

        # Lista de slots de media del layout para esta ROM
        slots_lbl = QLabel(tr("rom_mgr.slots_requested_label", "Media requested by layout:"))
        slots_lbl.setStyleSheet("color: #cbd5e1; font-weight: 600; font-size: 9pt;")
        right_vbox.addWidget(slots_lbl)

        self.slots_list = QListWidget()
        self.slots_list.setMaximumHeight(145)
        self.slots_list.setMinimumHeight(85)
        self.slots_list.currentItemChanged.connect(self._on_slot_item_changed)
        right_vbox.addWidget(self.slots_list)

        # Previsualizador Dual (Imagen y Video)
        self.previewer = MediaPreviewWidget(self)
        self.previewer.assign_file_requested.connect(self._handle_assign_file)
        self.previewer.assign_folder_requested.connect(self._handle_assign_folder)
        self.previewer.rename_orphan_requested.connect(self._handle_rename_orphan)
        self.previewer.delete_file_requested.connect(self._handle_delete_file)
        right_vbox.addWidget(self.previewer, 1)

        right_scroll.setWidget(right_content)
        right_panel.setMinimumSize(360, 200)
        splitter.addWidget(right_panel)
        splitter.setSizes([760, 480])

        root.addWidget(splitter, 1)

    # -----------------------------------------------------------------
    # CARGA Y SINCRONIZACIÓN DE LISTAS Y LAYOUTS
    # -----------------------------------------------------------------
    def _format_list_combo_label(self, rd: dict[str, Any]) -> str:
        lid = int(rd["id"])
        ltype = rd.get("list_type", "games")
        if ltype == "menu":
            icon = "🧭"
            count_txt = tr("rom_mgr.list_count_systems", "{count} systems", count=len(self.db.get_menu_items(lid)))
        elif ltype == "filtered":
            icon = "⚡"
            count_txt = tr("rom_mgr.list_count_games", "{count} games", count=rd.get("game_count", 0))
        elif ltype == "combined":
            icon = "🧩"
            count_txt = tr("rom_mgr.list_count_games", "{count} games", count=rd.get("game_count", 0))
        else:
            icon = "🎮"
            count_txt = tr("rom_mgr.list_count_roms", "{count} ROMs", count=rd.get("game_count", 0))
        return f"{icon}  {rd['name']}  ({count_txt})"

    def _refresh_list_combo_counts(self):
        """Actualiza textos/contadores del selector de listas sin reiniciar la auditoría visible."""
        rows_by_id = {int(r["id"]): dict(r) for r in self.db.get_lists(with_counts=True)}
        self.list_combo.blockSignals(True)
        try:
            for idx in range(self.list_combo.count()):
                lid = self.list_combo.itemData(idx)
                if lid is None:
                    continue
                rd = rows_by_id.get(int(lid))
                if rd:
                    self._lists_by_id[int(lid)] = rd
                    self.list_combo.setItemText(idx, self._format_list_combo_label(rd))
        finally:
            self.list_combo.blockSignals(False)

    def refresh_sources(self, select_list_id: int | None = None, auto_scan: bool = False):
        """Recarga la lista de listas de la DB y los layouts disponibles."""
        prev_list_id = select_list_id if select_list_id is not None else self.list_combo.currentData()
        prev_layout = self.layout_combo.currentText()

        self._syncing_controls = True
        try:
            self.list_combo.blockSignals(True)
            self.list_combo.clear()
            self._lists_by_id.clear()

            rows = self.db.get_lists(with_counts=True)
            # Ordenar poniendo listas de juegos y filtradas primero, y menús al final
            rows_sorted = sorted(
                rows,
                key=lambda r: (1 if r.get("list_type") == "menu" else 0, str(r.get("name") or "").lower()),
            )

            for r in rows_sorted:
                rd = dict(r)
                lid = int(rd["id"])
                self._lists_by_id[lid] = rd
                self.list_combo.addItem(self._format_list_combo_label(rd), lid)

            if prev_list_id is not None:
                idx = self.list_combo.findData(int(prev_list_id))
                if idx >= 0:
                    self.list_combo.setCurrentIndex(idx)
            self.list_combo.blockSignals(False)

            self.layout_combo.blockSignals(True)
            self.layout_combo.clear()
            layouts = get_available_layouts()
            self.layout_combo.addItems(layouts)
            self.layout_combo.blockSignals(False)

            if prev_list_id is not None and select_list_id is None and prev_layout in layouts:
                self.layout_combo.setCurrentText(prev_layout)
            else:
                self._sync_layout_from_selected_list()
        finally:
            self._syncing_controls = False

        cur_id = self.list_combo.currentData()
        if cur_id is None:
            self._reset_audit_view(tr("rom_mgr.no_lists_msg", "No lists available in the database."))
            return

        cur_rd = self._lists_by_id.get(int(cur_id))
        expected_count = (
            len(self.db.get_menu_items(int(cur_id)))
            if (cur_rd and cur_rd.get("list_type") == "menu")
            else int(cur_rd.get("game_count", 0) if cur_rd else 0)
        )
        prev_bezel_spec = (
            next((sp for sp in self._summary.specs if sp.key == "bezel_hud"), None)
            if self._summary
            else None
        )
        want_bezel_hud = is_list_bezel_hud_enabled(cur_rd)
        bezel_hud_dir = get_list_folder_for_media_key(cur_rd, "bezel_hud")
        bezel_hud_changed = (
            self._summary is not None
            and (
                (prev_bezel_spec is not None) != want_bezel_hud
                or (prev_bezel_spec is not None and prev_bezel_spec.folder_path != bezel_hud_dir)
            )
        )
        summary_stale = (
            self._sources_initialized
            and (
                self._summary is None
                or int(self._summary.list_id) != int(cur_id)
                or int(self._summary.total_roms) != expected_count
                or bezel_hud_changed
            )
        )
        if auto_scan or summary_stale:
            self.start_scan()

    def focus_list(self, list_id: int, auto_scan: bool = True):
        """Selecciona una lista concreta desde otra pestaña y opcionalmente la escanea."""
        self.refresh_sources(select_list_id=list_id, auto_scan=auto_scan)

    def _current_list_row(self) -> dict[str, Any] | None:
        lid = self.list_combo.currentData()
        if lid is None:
            return None
        row = self.db.get_list(int(lid))
        return dict(row) if row else self._lists_by_id.get(int(lid))

    def _sync_layout_from_selected_list(self):
        row = self._current_list_row()
        if not row:
            return
        assigned_layout = (row.get("layout") or "").strip()
        if assigned_layout:
            idx = self.layout_combo.findText(assigned_layout, Qt.MatchFixedString)
            if idx < 0:
                from playnexus.ui.layouts import resolve_theme_name
                resolved = resolve_theme_name(assigned_layout)
                if resolved:
                    idx = self.layout_combo.findText(resolved, Qt.MatchFixedString)
            if idx >= 0:
                self.layout_combo.blockSignals(True)
                self.layout_combo.setCurrentIndex(idx)
                self.layout_combo.blockSignals(False)
        self._update_apply_layout_button()

    def _update_apply_layout_button(self):
        row = self._current_list_row()
        cur_lay = self.layout_combo.currentText().strip()
        if not row or not cur_lay:
            self.btn_apply_layout.setVisible(False)
            return
        assigned = (row.get("layout") or "").strip()
        self.btn_apply_layout.setVisible(assigned.lower() != cur_lay.lower())

    def _on_list_combo_changed(self, _index: int):
        if self._syncing_controls:
            return
        self._sync_layout_from_selected_list()
        self._reset_audit_view(
            tr("rom_mgr.list_changed_msg", "List changed. Press <b>Scan Media</b> or start analysis.")
        )
        if self.list_combo.currentData():
            self.start_scan()

    def _on_layout_combo_changed(self, _layout_name: str):
        if self._syncing_controls:
            return
        self._update_apply_layout_button()
        if self._summary is not None and self.list_combo.currentData():
            self.start_scan()

    def _apply_layout_to_list(self):
        row = self._current_list_row()
        layout_name = self.layout_combo.currentText().strip()
        if not row or not layout_name:
            return
        lid = int(row["id"])
        self.db.update_list(lid, layout=layout_name)
        self._update_apply_layout_button()
        self.list_updated.emit(lid)
        QMessageBox.information(
            self,
            tr("rom_mgr.layout_applied_title", "Layout Applied"),
            tr(
                "rom_mgr.layout_applied_msg",
                "Assigned visual layout '{layout}' to list '{name}'.",
                layout=layout_name,
                name=row["name"],
            ),
        )

    def _reset_audit_view(self, message: str):
        self.previewer.stop_and_release()
        self.previewer.clear_preview()
        self._summary = None
        self._visible_filtered_roms = []
        self.btn_export.setEnabled(False)
        self.btn_scrape.setEnabled(False)
        self.btn_scrape_single.setEnabled(False)
        self.btn_delete_game.setEnabled(False)
        self.table.setRowCount(0)
        self.table.setColumnCount(0)
        self._applied_table_headers = ()
        self.slots_list.clear()
        self.rom_info_title.setText(tr("rom_mgr.no_rom_selected", "No ROM selected"))
        self.rom_info_sub.setText("—")
        self.visible_count_lbl.setText(tr("rom_mgr.zero_roms_shown", "0 ROMs shown"))
        self.summary_label.setText(message)

    # -----------------------------------------------------------------
    # ESCANEO ASÍNCRONO DE MEDIA
    # -----------------------------------------------------------------
    def _collect_games_for_list(self, list_row: dict[str, Any]) -> list[dict[str, Any]]:
        lid = int(list_row["id"])
        if list_row.get("list_type") == "menu":
            targets = self.db.get_menu_items(lid)
            items = []
            for t in targets:
                td = dict(t)
                items.append({
                    "id": td["id"],
                    "title": td["name"],
                    "platform": td.get("platform") or td["name"],
                    "rom_path": "",
                    "rom_name": td["name"],
                    "is_menu_target": True,
                })
            return items
        return [dict(g) for g in self.db.get_games(lid, enriched=False)]

    def start_scan(self):
        row = self._current_list_row()
        layout_name = self.layout_combo.currentText().strip()
        if not row or not layout_name:
            QMessageBox.information(
                self,
                tr("rom_mgr.data_required_title", "Data Required"),
                tr("rom_mgr.scan_data_required_msg", "Select a list and a layout to scan."),
            )
            return

        # Cancelar worker previo si sigue ejecutándose
        if self._worker and self._worker.isRunning():
            self._worker.cancel()
            self._worker.wait(500)

        self.previewer.stop_and_release()

        # Resolver MEDIA_REQUIREMENTS y datos de DB siempre en el hilo principal (regla Qt/PySide6)
        raw_spec = get_layout_media_spec(layout_name)
        games = self._collect_games_for_list(row)

        self.btn_scan.setEnabled(False)
        self.btn_scan.setText(tr("rom_mgr.btn_scanning", "⏳ Scanning…"))
        self.progress_bar.setRange(0, max(1, len(games)))
        self.progress_bar.setValue(0)
        self.progress_bar.setVisible(True)
        self.summary_label.setText(
            tr(
                "rom_mgr.scanning_summary",
                "Scanning {count} item(s) against <b>{layout}</b>…",
                count=len(games),
                layout=layout_name,
            )
        )

        self._worker = RomMediaScanWorker(row, games, raw_spec, layout_name, self)
        self._worker.progress.connect(self._on_scan_progress)
        self._worker.finished_audit.connect(self._on_scan_finished)
        self._worker.failed.connect(self._on_scan_failed)
        self._worker.start()

    def _on_scan_progress(self, cur: int, total: int, msg: str):
        self.progress_bar.setMaximum(max(1, total))
        self.progress_bar.setValue(min(cur, max(1, total)))
        self.progress_bar.setFormat(msg)

    def _on_scan_failed(self, err: str):
        self.progress_bar.setVisible(False)
        self.btn_scan.setEnabled(True)
        self.btn_scan.setText(tr("rom_mgr.btn_scan_media", "🔍  Scan Media"))
        QMessageBox.critical(
            self,
            tr("rom_mgr.scan_error_title", "Scan Error"),
            tr("rom_mgr.scan_error_msg", "Could not complete audit:\n{err}", err=err),
        )

    def _on_scan_finished(self, summary: AuditSummary):
        self.progress_bar.setVisible(False)
        self.btn_scan.setEnabled(True)
        self.btn_scan.setText(tr("rom_mgr.btn_scan_media", "🔍  Scan Media"))
        self._summary = summary
        self.btn_export.setEnabled(summary.total_roms > 0)
        self.btn_export_files.setEnabled(summary.total_roms > 0 and summary.list_type != "menu")
        self.btn_scrape.setEnabled(summary.total_roms > 0 and summary.list_type != "menu")

        self._update_summary_banner()
        self._populate_table()

    def _update_summary_banner(self):
        s = self._summary
        if not s:
            return
        pct = int(round((s.ready_roms / s.total_roms) * 100)) if s.total_roms else 0
        rom_disk_txt = (
            tr(
                "rom_mgr.summary_roms_missing",
                "  |  <span style='color:#fca5a5;'>ROMs missing on disk: <b>{count}</b></span>",
                count=s.roms_missing_on_disk,
            )
            if s.roms_missing_on_disk > 0
            else ""
        )
        self.summary_label.setText(
            tr(
                "rom_mgr.summary_banner",
                "<b>{list_name}</b> vs <b>{layout_name}</b>: "
                "Total <b>{total}</b>  |  "
                "<span style='color:#4ade80;'>Ready (req. OK): <b>{ready}</b> ({pct}%)</span>  |  "
                "<span style='color:#86efac;'>100% Complete: <b>{complete}</b></span>  |  "
                "<span style='color:#f87171;'>Missing required: <b>{incomplete}</b></span>"
                "{missing_disk}",
                list_name=s.list_name,
                layout_name=s.layout_name,
                total=s.total_roms,
                ready=s.ready_roms,
                pct=pct,
                complete=s.complete_roms,
                incomplete=s.incomplete_required_roms,
                missing_disk=rom_disk_txt,
            )
        )

    # -----------------------------------------------------------------
    # TABLA DE RESULTADOS Y FILTROS
    # -----------------------------------------------------------------
    def _matches_active_filters(self, item: RomAuditResult, term: str, mode: str) -> bool:
        if term:
            hay = f"{item.title} {item.stem} {item.rom_name}".lower()
            if term not in hay:
                return False

        if mode == "missing_required":
            return item.missing_required_count > 0
        if mode == "missing_any":
            return (item.missing_required_count + item.missing_optional_count) > 0
        if mode == "wrong_ext":
            return item.wrong_ext_count > 0
        if mode == "complete":
            return item.overall_status == "complete"
        if mode == "rom_missing":
            return (not item.is_menu_target) and (not item.rom_exists)
        return True

    def _slot_cell_presentation(self, slot: SlotAuditResult) -> tuple[str, QColor, int]:
        if slot.status == "ok":
            return f"✅ {slot.extension}", QColor("#86efac"), 0
        if slot.status == "wrong_ext":
            return f"⚠️ {slot.extension}", QColor("#fcd34d"), 1
        if slot.status == "no_folder":
            color = QColor("#f87171") if slot.is_required else QColor("#94a3b8")
            return tr("rom_mgr.cell_no_folder", "📁 No folder"), color, 3 if slot.is_required else 2
        if slot.status == "missing_required":
            return tr("rom_mgr.cell_missing_req", "❌ Missing"), QColor("#f87171"), 3
        return tr("rom_mgr.cell_optional", "⚪ Optional"), QColor("#94a3b8"), 2

    def _build_rom_row_cells(self, row_idx: int, item: RomAuditResult):
        # Col 0: Estado general
        if item.overall_status == "complete":
            st_txt, st_col, st_sort = tr("rom_mgr.row_status_ok", "✅ OK"), QColor("#4ade80"), 0
        elif item.overall_status == "missing_optional":
            st_txt, st_col, st_sort = (
                tr("rom_mgr.row_status_miss_opt", "⚪ -{count} opt.", count=item.missing_optional_count),
                QColor("#cbd5e1"),
                1,
            )
        else:
            st_txt, st_col, st_sort = (
                tr("rom_mgr.row_status_miss_req", "❌ -{count} req.", count=item.missing_required_count),
                QColor("#f87171"),
                2,
            )

        it_st = SortableTableItem(st_txt)
        it_st.setForeground(st_col)
        it_st.setTextAlignment(Qt.AlignCenter)
        it_st.setData(Qt.UserRole, (item.game_id, None))
        it_st.setData(SortableTableItem.SORT_ROLE, st_sort)
        self.table.setItem(row_idx, 0, it_st)

        # Col 1: Título
        title_txt = (
            item.title
            if item.rom_exists
            else tr("rom_mgr.title_rom_missing", "{title}  [🚫 ROM not found]", title=item.title)
        )
        it_title = SortableTableItem(title_txt)
        if not item.rom_exists:
            it_title.setForeground(QColor("#fca5a5"))
        it_title.setData(Qt.UserRole, (item.game_id, None))
        it_title.setData(SortableTableItem.SORT_ROLE, item.title.lower())
        self.table.setItem(row_idx, 1, it_title)

        # Col 2: ROM stem
        it_stem = SortableTableItem(item.stem or "—")
        it_stem.setForeground(QColor("#a5b4fc"))
        it_stem.setData(Qt.UserRole, (item.game_id, None))
        it_stem.setData(SortableTableItem.SORT_ROLE, (item.stem or "").lower())
        self.table.setItem(row_idx, 2, it_stem)

        # Cols 3+: Slots dinámicos del layout
        for col_offset, spec in enumerate(self._summary.specs):
            slot = item.slots.get(spec.key)
            if not slot:
                continue
            txt, col, sort_key = self._slot_cell_presentation(slot)
            cell = SortableTableItem(txt)
            cell.setForeground(col)
            cell.setTextAlignment(Qt.AlignCenter)
            cell.setData(Qt.UserRole, (item.game_id, spec.key))
            cell.setData(SortableTableItem.SORT_ROLE, sort_key)
            if slot.note:
                cell.setToolTip(slot.note)
            elif slot.file_path:
                cell.setToolTip(slot.file_path)
            self.table.setItem(row_idx, 3 + col_offset, cell)

        # Columna final: Progreso en caché de RetroAchievements (O(1))
        ra_col = 3 + len(self._summary.specs)
        if item.is_menu_target:
            ra_cell = SortableTableItem("—")
            ra_cell.setForeground(QColor("#64748b"))
            ra_cell.setData(SortableTableItem.SORT_ROLE, -1)
        else:
            from playnexus.services.retroachievements import format_ra_badge_text, get_cached_ra_progress_summary
            ra_sum = get_cached_ra_progress_summary(self.db, {"id": item.game_id, "rom_path": item.rom_path})
            if ra_sum and ra_sum.get("matched"):
                ra_txt = format_ra_badge_text(ra_sum)
                ra_color = QColor("#fde047") if float(ra_sum.get("pct") or 0) > 0 else QColor("#93c5fd")
                ra_sort = float(ra_sum.get("pct") or 0)
            elif ra_sum:
                ra_txt = tr("rom_mgr.ra_na", "N/A")
                ra_color = QColor("#64748b")
                ra_sort = -0.5
            else:
                ra_txt = "—"
                ra_color = QColor("#64748b")
                ra_sort = -1
            ra_cell = SortableTableItem(ra_txt)
            ra_cell.setForeground(ra_color)
            ra_cell.setData(SortableTableItem.SORT_ROLE, ra_sort)
        ra_cell.setTextAlignment(Qt.AlignCenter)
        ra_cell.setData(Qt.UserRole, (item.game_id, None))
        self.table.setItem(row_idx, ra_col, ra_cell)

        # Columna de Opciones por fila (Abrir carpeta, Reemplazar ROM, Eliminar juego)
        opts_col = ra_col + 1
        opts_item = SortableTableItem("—" if item.is_menu_target else "")
        opts_item.setTextAlignment(Qt.AlignCenter)
        opts_item.setData(Qt.UserRole, (item.game_id, None))
        opts_item.setData(SortableTableItem.SORT_ROLE, -1 if item.is_menu_target else 0)
        if item.is_menu_target:
            opts_item.setForeground(QColor("#64748b"))
        self.table.setItem(row_idx, opts_col, opts_item)
        if not item.is_menu_target:
            self.table.setCellWidget(row_idx, opts_col, self._build_rom_options_widget(item))

    def _build_rom_options_widget(self, item: RomAuditResult) -> QWidget:
        """Construye los botones de acción rápida (Abrir carpeta, Reemplazar ROM, Eliminar) para una fila."""
        container = QWidget()
        container.setStyleSheet("background: transparent;")
        hbox = QHBoxLayout(container)
        hbox.setContentsMargins(4, 2, 4, 2)
        hbox.setSpacing(4)
        hbox.setAlignment(Qt.AlignCenter)

        base_btn_css = (
            "QToolButton { background-color: #202534; border: 1px solid #323a50; border-radius: 5px; "
            "color: #e2e8f0; font-size: 10.5pt; padding: 0px; }"
            "QToolButton:hover { background-color: #2b3348; border-color: #7c69ef; }"
            "QToolButton:disabled { background-color: #161922; color: #475569; border-color: #232838; }"
        )
        danger_btn_css = (
            "QToolButton { background-color: #2b1a22; border: 1px solid #6b2937; border-radius: 5px; "
            "color: #fca5a5; font-size: 10.5pt; padding: 0px; }"
            "QToolButton:hover { background-color: #5b1e29; border-color: #f87171; color: #ffffff; }"
            "QToolButton:disabled { background-color: #161922; color: #475569; border-color: #232838; }"
        )

        gid = int(item.game_id)

        btn_open = QToolButton(container)
        btn_open.setText("📂")
        btn_open.setFixedSize(26, 24)
        btn_open.setCursor(Qt.PointingHandCursor)
        btn_open.setFocusPolicy(Qt.NoFocus)
        btn_open.setStyleSheet(base_btn_css)
        has_open_dir = item.rom_exists or (bool(item.rom_path) and os.path.isdir(os.path.dirname(item.rom_path)))
        btn_open.setEnabled(has_open_dir or bool(getattr(self, "_list_has_rom_dir", False)))
        btn_open.setToolTip(
            tr("rom_mgr.tip_open_rom_folder", "Open folder containing the ROM")
            if btn_open.isEnabled()
            else tr("rom_mgr.tip_open_rom_folder_disabled", "No valid folder found for this ROM")
        )
        btn_open.setAccessibleName(tr("rom_mgr.acc_open_rom_folder", "Open folder containing the ROM"))
        btn_open.clicked.connect(lambda _chk=False, target_gid=gid: self._open_rom_folder(target_gid))

        btn_replace = QToolButton(container)
        btn_replace.setText("🔁")
        btn_replace.setFixedSize(26, 24)
        btn_replace.setCursor(Qt.PointingHandCursor)
        btn_replace.setFocusPolicy(Qt.NoFocus)
        btn_replace.setStyleSheet(base_btn_css)
        btn_replace.setToolTip(tr("rom_mgr.tip_replace_rom", "Replace ROM file…"))
        btn_replace.setAccessibleName(tr("rom_mgr.acc_replace_rom", "Replace ROM"))
        btn_replace.clicked.connect(lambda _chk=False, target_gid=gid: self._confirm_and_replace_rom(target_gid))

        btn_delete = QToolButton(container)
        btn_delete.setText("🗑")
        btn_delete.setFixedSize(26, 24)
        btn_delete.setCursor(Qt.PointingHandCursor)
        btn_delete.setFocusPolicy(Qt.NoFocus)
        btn_delete.setStyleSheet(danger_btn_css)
        btn_delete.setToolTip(tr("rom_mgr.tip_delete_rom_row", "Delete game from disk (ROM + all artwork)…"))
        btn_delete.setAccessibleName(tr("rom_mgr.acc_delete_rom_row", "Delete ROM and artwork"))
        btn_delete.clicked.connect(lambda _chk=False, target_gid=gid: self._confirm_and_delete_game(target_gid))

        hbox.addWidget(btn_open)
        hbox.addWidget(btn_replace)
        hbox.addWidget(btn_delete)
        return container

    def _populate_table(self):
        s = self._summary
        if not s:
            return

        row_cur = self._lists_by_id.get(int(s.list_id)) or self._current_list_row() or {}
        self._list_has_rom_dir = any(
            os.path.isdir(c.strip())
            for c in str(row_cur.get("roms_path") or "").split(";")
            if c.strip()
        )

        term = self.search_edit.text().strip().lower()
        mode = self.filter_combo.currentData() or "all"
        filtered = [r for r in s.results if self._matches_active_filters(r, term, mode)]
        self._visible_filtered_roms = filtered

        prev_game_id = self._selected_game_id
        prev_key = self._selected_key

        self.table.blockSignals(True)
        col_headers = [
            tr("rom_mgr.col_status", "Status"),
            tr("rom_mgr.col_game_title", "Game / Title"),
            tr("rom_mgr.col_rom_stem", "ROM (stem)"),
        ]
        for spec in s.specs:
            star = "★ " if spec.required else ""
            col_headers.append(f"{star}{spec.label}")
        col_headers.append(tr("rom_mgr.col_ra", "🏆 RA Achievements"))
        col_headers.append(tr("rom_mgr.col_options", "Options"))

        schema_key = tuple(col_headers)
        schema_changed = (
            schema_key != self._applied_table_headers
            or self.table.columnCount() != len(col_headers)
        )
        if schema_changed:
            self.table.setColumnCount(len(col_headers))
            self.table.setHorizontalHeaderLabels(col_headers)
            init_widths = [95, 240, 175] + [115] * len(s.specs) + [115, 118]
            configure_details_table(
                self.table,
                col_widths=init_widths,
                sorting=True,
                selection_behavior=QAbstractItemView.SelectItems,
                hide_vertical_header=True,
                alternating_rows=True,
            )
            self._applied_table_headers = schema_key

        with paused_table_sorting(self.table, reenable=True):
            self.table.clearContents()
            self.table.setRowCount(len(filtered))

            target_col = 0
            if prev_key:
                for c_idx, spec in enumerate(s.specs):
                    if spec.key == prev_key:
                        target_col = 3 + c_idx
                        break

            target_item: QTableWidgetItem | None = None
            target_gid: int | None = None
            for r_idx, item in enumerate(filtered):
                self._build_rom_row_cells(r_idx, item)
                if r_idx == 0 and target_item is None:
                    target_item = self.table.item(r_idx, target_col) or self.table.item(r_idx, 0)
                    target_gid = item.game_id
                if prev_game_id is not None and item.game_id == prev_game_id:
                    target_item = self.table.item(r_idx, target_col) or self.table.item(r_idx, 0)
                    target_gid = item.game_id

        self.table.blockSignals(False)

        self.visible_count_lbl.setText(
            tr("rom_mgr.visible_count", "{shown} of {total} item(s) shown", shown=len(filtered), total=s.total_roms)
        )

        if target_item is not None and target_gid is not None:
            self.table.setCurrentItem(target_item)
            self._select_game_and_slot(target_gid, prev_key)
        else:
            self._selected_game_id = None
            self.btn_scrape_single.setEnabled(False)
            self.btn_delete_game.setEnabled(False)
            self.slots_list.clear()
            self.rom_info_title.setText(tr("rom_mgr.no_rom_match_filter", "No ROM matches the filter"))
            self.rom_info_sub.setText("—")
            self.previewer.clear_preview(
                tr("rom_mgr.no_items_for_filter", "No items to display with the current filter.")
            )

    def _find_rom_result(self, game_id: int | None) -> RomAuditResult | None:
        if not self._summary or game_id is None:
            return None
        return next((r for r in self._summary.results if r.game_id == game_id), None)

    def _on_table_cell_clicked(self, row: int, col: int):
        item = self.table.item(row, col)
        if not item:
            return
        data = item.data(Qt.UserRole)
        if not data:
            return
        gid, slot_key = data
        self._select_game_and_slot(gid, slot_key)

    def _on_table_cell_changed(self, cur_row: int, cur_col: int, _prev_row: int, _prev_col: int):
        if cur_row < 0 or cur_col < 0:
            return
        item = self.table.item(cur_row, cur_col)
        if not item:
            return
        data = item.data(Qt.UserRole)
        if not data:
            return
        gid, slot_key = data
        if gid != self._selected_game_id or (slot_key and slot_key != self._selected_key):
            self._select_game_and_slot(gid, slot_key)

    def _on_table_context_menu(self, pos):
        item = self.table.itemAt(pos)
        if not item:
            return
        data = item.data(Qt.UserRole)
        if not data:
            return
        gid, slot_key = data
        self._select_game_and_slot(gid, slot_key)
        rom = self._find_rom_result(gid)
        if not rom:
            return

        menu = QMenu(self)
        spec = self._get_spec(slot_key) if slot_key else None
        slot = rom.slots.get(slot_key) if slot_key else None

        act_assign = None
        act_open_media = None
        act_del = None
        if spec and slot:
            if spec.folder_exists and rom.stem:
                act_assign = menu.addAction(
                    tr("rom_mgr.ctx_assign_media", "📥 Assign/Replace {label}…", label=spec.label)
                )
            if slot.file_path:
                act_open_media = menu.addAction(tr("rom_mgr.ctx_open_media_loc", "📂 Open this file's location"))
                act_del = menu.addAction(tr("rom_mgr.ctx_delete_media", "🗑 Delete media file"))
            menu.addSeparator()

        act_scrape_single = None
        act_ra_single = None
        act_scrape_single = None
        act_ra_single = None
        act_manual = None
        act_art_studio = None
        if not rom.is_menu_target and rom.stem:
            act_scrape_single = menu.addAction(
                tr("rom_mgr.ctx_scrape_single", "🌐 Search online media for '{title}'…", title=rom.title)
            )
            act_art_studio = menu.addAction(
                tr("rom_mgr.ctx_art_studio", "🖼️ Create art in Art Studio…")
            )
            act_ra_single = menu.addAction(tr("rom_mgr.ctx_ra_single", "🏆 View / Sync RetroAchievements…"))
            from playnexus.services.media import resolve_game_manual_pdf
            g_row = self.db.get_game(rom.game_id) or {"id": rom.game_id, "rom_path": rom.rom_path}
            if resolve_game_manual_pdf(g_row, list_row=self._current_list_row()):
                act_manual = menu.addAction(tr("rom_mgr.btn_open_pdf", "📖 Open PDF Manual…"))

        act_open_rom = None
        if rom.rom_path and (os.path.exists(rom.rom_path) or os.path.isdir(os.path.dirname(rom.rom_path))):
            act_open_rom = menu.addAction(tr("rom_mgr.ctx_open_rom_loc", "📂 Open ROM location"))

        act_replace_rom = None
        act_delete_game = None
        if not rom.is_menu_target:
            menu.addSeparator()
            act_replace_rom = menu.addAction(tr("rom_mgr.ctx_replace_rom", "🔁 Replace ROM file…"))
            act_delete_game = menu.addAction(
                tr("rom_mgr.ctx_delete_game", "🗑 Delete '{title}' from disk (ROM + art)…", title=rom.title)
            )

        chosen = menu.exec(self.table.viewport().mapToGlobal(pos))
        if chosen is None:
            return
        if chosen == act_assign:
            self._handle_assign_file("")
        elif chosen == act_open_media and slot and slot.file_path:
            _open_in_file_explorer(slot.file_path, is_dir=False)
        elif chosen == act_del and slot and slot.file_path:
            self._handle_delete_file(slot.file_path)
        elif act_scrape_single and chosen == act_scrape_single:
            self._open_single_rom_scrape(rom.game_id)
        elif act_art_studio and chosen == act_art_studio:
            self._send_to_art_studio(rom, getattr(slot, "key", None) if slot else None)
        elif act_ra_single and chosen == act_ra_single:
            self._open_ra_single(rom.game_id)
        elif act_manual and chosen == act_manual:
            self._open_manual_for_rom(rom.game_id)
        elif act_open_rom and chosen == act_open_rom:
            self._open_rom_folder(rom.game_id)
        elif act_replace_rom and chosen == act_replace_rom:
            self._confirm_and_replace_rom(rom.game_id)
        elif act_delete_game and chosen == act_delete_game:
            self._confirm_and_delete_game(rom.game_id)

    def _send_to_art_studio(self, rom, spec_key: str | None) -> None:
        img_path = ""
        if spec_key and spec_key in rom.slots and rom.slots[spec_key].file_path:
            img_path = rom.slots[spec_key].file_path
        else:
            for k in ("boxart", "flyer", "screenshot", "cartart", "discart"):
                if k in rom.slots and rom.slots[k].file_path:
                    img_path = rom.slots[k].file_path
                    break
        mw = self.window()
        if hasattr(mw, "main_tabs") and hasattr(mw, "_art_studio_container"):
            mw.main_tabs.setCurrentWidget(mw._art_studio_container)
            if getattr(mw, "art_studio_tab", None) is not None and img_path:
                slot = mw.art_studio_tab.canvas._find_slot(mw.art_studio_tab.canvas.selected_slot_id)
                if slot is not None:
                    mw.art_studio_tab.canvas.push_undo()
                    slot.sample_image_path = img_path
                    mw.art_studio_tab.canvas.update()

    def _get_spec(self, key: str | None) -> MediaRequirementSpec | None:
        if not self._summary or not key:
            return None
        return next((sp for sp in self._summary.specs if sp.key == key), None)

    def _select_game_and_slot(self, game_id: int, preferred_key: str | None = None):
        rom = self._find_rom_result(game_id)
        if not rom or not self._summary:
            return

        self._selected_game_id = game_id
        self.btn_scrape_single.setEnabled(not rom.is_menu_target and bool(rom.stem))
        self.btn_delete_game.setEnabled(not rom.is_menu_target)
        self.rom_info_title.setText(rom.title)
        if rom.is_menu_target:
            self.rom_info_sub.setText(
                tr("rom_mgr.menu_item_sub", "System Menu Item  ·  Base name: {stem}", stem=rom.stem)
            )
        else:
            disk_state = (
                tr("rom_mgr.rom_verified_disk", "✅ ROM verified on disk")
                if rom.rom_exists
                else tr("rom_mgr.rom_missing_disk", "🚫 ROM file not found on disk")
            )
            self.rom_info_sub.setText(
                tr(
                    "rom_mgr.rom_info_sub_html",
                    "Stem: <code>{stem}</code>  ·  {state}<br>{path}",
                    stem=rom.stem,
                    state=disk_state,
                    path=rom.rom_path,
                )
            )

        target_key = preferred_key
        if not target_key or target_key not in rom.slots:
            if self._selected_key and self._selected_key in rom.slots:
                target_key = self._selected_key
            elif self._summary.specs:
                # Priorizar el primer slot faltante obligatorio o con archivo para mostrar algo útil
                missing_req = next(
                    (sp.key for sp in self._summary.specs if rom.slots.get(sp.key) and rom.slots[sp.key].status == "missing_required"),
                    None,
                )
                target_key = missing_req or self._summary.specs[0].key

        self._selected_key = target_key

        self.slots_list.blockSignals(True)
        self.slots_list.clear()
        sel_row = 0
        for spec in self._summary.specs:
            slot = rom.slots.get(spec.key)
            if not slot:
                continue
            status_txt, status_col, _ = self._slot_cell_presentation(slot)
            star = "★ " if spec.required else ""
            kind_icon = "🎬" if spec.media_kind == "video" else ("📖" if spec.media_kind == "pdf" else "🖼")
            size_txt = f" ({format_file_size(slot.size_bytes)})" if slot.file_path else ""
            li = QListWidgetItem(f"{kind_icon} {star}{spec.label}:  {status_txt}{size_txt}")
            li.setForeground(status_col)
            li.setData(Qt.UserRole, spec.key)
            self.slots_list.addItem(li)
            if spec.key == target_key:
                sel_row = self.slots_list.count() - 1
        if self.slots_list.count() > 0:
            self.slots_list.setCurrentRow(sel_row)
        self.slots_list.blockSignals(False)

        self._show_selected_slot_preview()

    def _on_slot_item_changed(self, current: QListWidgetItem | None, _previous):
        if not current:
            return
        self._selected_key = current.data(Qt.UserRole)
        self._show_selected_slot_preview()

    def _show_selected_slot_preview(self):
        rom = self._find_rom_result(self._selected_game_id)
        spec = self._get_spec(self._selected_key)
        slot = rom.slots.get(self._selected_key) if (rom and self._selected_key) else None

        candidates: list[tuple[OrphanMediaFile, float]] = []
        if rom and spec and slot and slot.status in ("missing_required", "missing_optional") and self._summary:
            orphans = self._summary.orphan_files_by_key.get(spec.key, [])
            candidates = find_fuzzy_media_candidates(rom.stem, rom.title, orphans)

        self.previewer.display_slot(rom, spec, slot, fuzzy_candidates=candidates)

    # -----------------------------------------------------------------
    # ACCIONES DE ASIGNACIÓN, RENOMBRADO, ELIMINACIÓN Y EXPORTACIÓN
    # -----------------------------------------------------------------
    def _handle_assign_folder(self, key: str):
        row = self._current_list_row()
        if not row:
            return
        specs = build_requirement_specs(get_layout_media_spec(self.layout_combo.currentText()), row)
        spec = next((sp for sp in specs if sp.key == key), None)
        if not spec:
            return

        initial_dir = spec.folder_path if spec.folder_exists else ""
        chosen = QFileDialog.getExistingDirectory(
            self,
            tr("rom_mgr.pick_slot_folder_title", "Select '{label}' folder for '{name}'", label=spec.label, name=row["name"]),
            initial_dir,
        )
        if not chosen:
            return

        norm = chosen.strip().replace("\\", "/")
        self.db.update_list(int(row["id"]), **{spec.db_field: norm})
        clear_media_cache()
        self.list_updated.emit(int(row["id"]))
        self.start_scan()

    def _handle_assign_file(self, source_path: str):
        rom = self._find_rom_result(self._selected_game_id)
        spec = self._get_spec(self._selected_key)
        if not rom or not spec or not spec.folder_exists:
            return

        if not source_path:
            extra_exts = VIDEO_EXTS if spec.media_kind == "video" else ((".pdf",) if spec.media_kind == "pdf" else IMAGE_EXTS)
            valid_exts = sorted(set(spec.extensions) | set(extra_exts))
            filt_str = " ".join(f"*{e}" for e in valid_exts)
            kind_lbl = (
                tr("rom_mgr.kind_videos", "Videos")
                if spec.media_kind == "video"
                else (
                    tr("rom_mgr.kind_pdfs", "PDF Manuals")
                    if spec.media_kind == "pdf"
                    else tr("rom_mgr.kind_images", "Images")
                )
            )
            source_path, _ = QFileDialog.getOpenFileName(
                self,
                tr("rom_mgr.pick_slot_file_title", "Select {label} for '{title}'", label=spec.label, title=rom.title),
                "",
                tr("rom_mgr.pick_slot_file_filter", "{kind} ({exts});;All files (*.*)", kind=kind_lbl, exts=filt_str),
            )
            if not source_path:
                return

        slot = rom.slots.get(spec.key)
        if slot and slot.file_path and os.path.isfile(slot.file_path):
            if os.path.abspath(source_path) == os.path.abspath(slot.file_path):
                return
            ans = QMessageBox.question(
                self,
                tr("rom_mgr.replace_media_title", "Replace Existing Media"),
                tr(
                    "rom_mgr.replace_media_msg",
                    "A file is already assigned for '{title}':\n{filename}\n\n"
                    "Do you want to replace it by copying and renaming the new file to '{stem}'?",
                    title=rom.title,
                    filename=os.path.basename(slot.file_path),
                    stem=rom.stem,
                ),
                QMessageBox.Yes | QMessageBox.No,
                QMessageBox.Yes,
            )
            if ans != QMessageBox.Yes:
                return

        # Liberar video antes de sobrescribir si el reproductor lo tiene abierto
        self.previewer.stop_and_release()

        extra_exts = VIDEO_EXTS if spec.media_kind == "video" else ((".pdf",) if spec.media_kind == "pdf" else IMAGE_EXTS)
        allowed = spec.extensions + extra_exts
        try:
            dest_path = assign_media_file(
                source_path=source_path,
                target_folder=spec.folder_path,
                target_stem=rom.stem,
                remove_existing_for_stem=True,
                allowed_exts=allowed,
                move=False,
            )
        except Exception as exc:
            QMessageBox.critical(self, tr("rom_mgr.assign_file_error_title", "Error Assigning File"), str(exc))
            self._show_selected_slot_preview()
            return

        self._update_single_slot_after_file_change(rom, spec, dest_path)

    def _handle_rename_orphan(self, source_path: str):
        rom = self._find_rom_result(self._selected_game_id)
        spec = self._get_spec(self._selected_key)
        if not rom or not spec or not os.path.isfile(source_path):
            return

        src_name = os.path.basename(source_path)
        ext = Path(source_path).suffix.lower()
        target_name = f"{rom.stem}{ext}"
        ans = QMessageBox.question(
            self,
            tr("rom_mgr.rename_orphan_title", "Rename Matching File"),
            tr(
                "rom_mgr.rename_orphan_msg",
                "Rename '{src}' to '{target}' inside the '{label}' folder?",
                src=src_name,
                target=target_name,
                label=spec.label,
            ),
            QMessageBox.Yes | QMessageBox.No,
            QMessageBox.Yes,
        )
        if ans != QMessageBox.Yes:
            return

        self.previewer.stop_and_release()
        try:
            new_path = rename_orphan_media_file(source_path, rom.stem)
        except Exception as exc:
            QMessageBox.critical(self, tr("rom_mgr.rename_error_title", "Error Renaming"), str(exc))
            return

        # Quitar de huérfanos y actualizar el slot
        if self._summary and spec.key in self._summary.orphan_files_by_key:
            self._summary.orphan_files_by_key[spec.key] = [
                o for o in self._summary.orphan_files_by_key[spec.key]
                if os.path.abspath(o.file_path) != os.path.abspath(source_path)
            ]
        self._update_single_slot_after_file_change(rom, spec, new_path)

    def _handle_delete_file(self, file_path: str):
        rom = self._find_rom_result(self._selected_game_id)
        spec = self._get_spec(self._selected_key)
        if not rom or not spec or not os.path.isfile(file_path):
            return

        ans = QMessageBox.question(
            self,
            tr("rom_mgr.delete_media_title", "Delete Media File"),
            tr("rom_mgr.delete_media_msg", "Permanently delete this file from disk?\n\n{path}", path=file_path),
            QMessageBox.Yes | QMessageBox.No,
            QMessageBox.No,
        )
        if ans != QMessageBox.Yes:
            return

        self.previewer.stop_and_release()
        try:
            delete_media_file(file_path)
        except Exception as exc:
            QMessageBox.critical(self, tr("rom_mgr.delete_error_title", "Error Deleting"), str(exc))
            self._show_selected_slot_preview()
            return

        self._update_single_slot_after_file_change(rom, spec, None)

    def _open_rom_folder(self, game_id: int | None = None):
        gid = game_id if game_id is not None else self._selected_game_id
        rom = self._find_rom_result(gid)
        if not rom:
            return
        if rom.rom_path:
            parent_dir = os.path.dirname(rom.rom_path)
            if os.path.exists(rom.rom_path) or (parent_dir and os.path.isdir(parent_dir)):
                _open_in_file_explorer(rom.rom_path, is_dir=False)
                return
        list_row = self._current_list_row()
        if list_row:
            for chunk in str(list_row.get("roms_path") or "").split(";"):
                c = chunk.strip()
                if c and os.path.isdir(c):
                    _open_in_file_explorer(c, is_dir=True)
                    return
        QMessageBox.information(
            self,
            tr("rom_mgr.folder_not_found_title", "Folder Not Found"),
            tr("rom_mgr.folder_not_found_msg", "Disk location not found for:\n{target}", target=(rom.rom_path or rom.title)),
        )

    def _confirm_and_replace_rom(self, game_id: int | None = None):
        if not self._summary:
            return
        gid = game_id if game_id is not None else self._selected_game_id
        rom = self._find_rom_result(gid)
        list_row = self._current_list_row()
        if not rom or not list_row or rom.is_menu_target:
            return

        exts_raw = str(list_row.get("allowed_extensions") or "").strip()
        ext_tokens: list[str] = []
        for raw_t in exts_raw.replace(",", " ").replace(";", " ").split():
            tok = raw_t.strip().lower().lstrip("*")
            if not tok:
                continue
            if not tok.startswith("."):
                tok = f".{tok}"
            pat = f"*{tok}"
            if pat not in ext_tokens:
                ext_tokens.append(pat)
        if ext_tokens:
            dlg_filter = tr(
                "rom_mgr.compatible_roms_filter",
                "Compatible ROMs ({exts});;All files (*.*)",
                exts=" ".join(ext_tokens),
            )
        else:
            dlg_filter = tr("rom_mgr.all_files_filter", "All files (*.*)")

        start_dir = ""
        if rom.rom_path and os.path.isdir(os.path.dirname(rom.rom_path)):
            start_dir = os.path.dirname(rom.rom_path)
        else:
            for chunk in str(list_row.get("roms_path") or "").split(";"):
                c = chunk.strip()
                if c and os.path.isdir(c):
                    start_dir = c
                    break

        chosen_path, _ = QFileDialog.getOpenFileName(
            self,
            tr("rom_mgr.pick_new_rom_title", "Select new ROM for '{title}'", title=rom.title),
            start_dir,
            dlg_filter,
        )
        if not chosen_path:
            return

        has_list_rom_dir = bool(rom.rom_path and os.path.isdir(os.path.dirname(rom.rom_path))) or any(
            os.path.isdir(c.strip())
            for c in str(list_row.get("roms_path") or "").split(";")
            if c.strip()
        )
        dlg = _ReplaceRomDialog(rom, chosen_path, has_list_rom_dir, self)
        if dlg.exec() != QDialog.Accepted:
            return

        keep_stem, copy_dir, remove_old, rename_media = dlg.values()
        self.previewer.stop_and_release(flush_events=True)
        clear_media_cache()

        try:
            res = replace_game_rom_file(
                self.db,
                list_row,
                rom,
                chosen_path,
                keep_existing_stem=keep_stem,
                copy_to_list_folder=copy_dir,
                remove_old_rom=remove_old,
                rename_media_on_new_stem=rename_media,
            )
        except Exception as exc:
            QMessageBox.critical(self, tr("rom_mgr.replace_rom_err_title", "Error Replacing ROM"), str(exc))
            self._show_selected_slot_preview()
            return

        updated_game = self.db.get_game(int(rom.game_id))
        s = self._summary
        if updated_game:
            raw_spec = get_layout_media_spec(s.layout_name)
            fresh_audit = audit_list_media(dict(list_row), [dict(updated_game)], raw_spec, s.layout_name)
            if fresh_audit.results:
                fresh_rom = fresh_audit.results[0]
                for i, existing in enumerate(s.results):
                    if existing.game_id == rom.game_id:
                        s.results[i] = fresh_rom
                        break
        s.roms_missing_on_disk = sum(1 for r in s.results if (not r.is_menu_target) and (not r.rom_exists))

        self._selected_game_id = int(rom.game_id)
        self._recompute_summary_counts()
        self._update_summary_banner()
        self._populate_table()
        self._refresh_list_combo_counts()
        self.games_metadata_updated.emit(int(list_row["id"]))

        warns = res.get("warnings") or []
        if warns:
            QMessageBox.warning(
                self,
                tr("rom_mgr.replace_rom_warn_title", "Replacement Completed with Warnings"),
                tr(
                    "rom_mgr.replace_rom_warn_msg",
                    "The ROM was updated successfully, with the following notes:\n\n• {warnings}",
                    warnings="\n• ".join(str(w) for w in warns[:10]),
                ),
            )

    def _confirm_and_delete_game(self, game_id: int | None = None):
        if not self._summary:
            return
        gid = game_id if game_id is not None else self._selected_game_id
        rom = self._find_rom_result(gid)
        list_row = self._current_list_row()
        if not rom or not list_row or rom.is_menu_target:
            return

        plan = collect_game_deletion_targets(
            self.db,
            list_row,
            rom,
            specs=self._summary.specs,
        )
        dlg = _DeleteGameConfirmDialog(
            plan,
            list_row.get("name") or tr("rom_mgr.default_list_name", "List"),
            self,
        )
        if dlg.exec() != QDialog.Accepted:
            return

        selected_paths = dlg.selected_paths()

        # Determinar la fila vecina visible antes de quitar la ROM de la tabla
        next_gid: int | None = None
        vis_row = self.table.currentRow()
        if 0 <= vis_row < self.table.rowCount():
            cur_it = self.table.item(vis_row, 0)
            cur_data = cur_it.data(Qt.UserRole) if cur_it else None
            if cur_data and cur_data[0] == rom.game_id:
                for nr in (vis_row + 1, vis_row - 1):
                    if 0 <= nr < self.table.rowCount():
                        nit = self.table.item(nr, 0)
                        ndata = nit.data(Qt.UserRole) if nit else None
                        if ndata and ndata[0] != rom.game_id:
                            next_gid = int(ndata[0])
                            break
        if next_gid is None and self._visible_filtered_roms:
            for idx_r, item_r in enumerate(self._visible_filtered_roms):
                if item_r.game_id == rom.game_id:
                    if idx_r + 1 < len(self._visible_filtered_roms):
                        next_gid = self._visible_filtered_roms[idx_r + 1].game_id
                    elif idx_r > 0:
                        next_gid = self._visible_filtered_roms[idx_r - 1].game_id
                    break

        self.previewer.stop_and_release(flush_events=True)
        self.previewer.clear_preview(tr("rom_mgr.deleting_game_status", "Deleting game and files…"))
        clear_media_cache()

        res = delete_game_and_assets(self.db, plan, selected_paths=selected_paths)

        removed_set = set(res.get("removed_game_ids") or [rom.game_id])
        s = self._summary
        s.results = [r for r in s.results if r.game_id not in removed_set]
        s.total_roms = len(s.results)
        s.roms_missing_on_disk = sum(1 for r in s.results if (not r.is_menu_target) and (not r.rom_exists))

        self._selected_game_id = next_gid
        self.btn_export.setEnabled(s.total_roms > 0)
        self.btn_export_files.setEnabled(s.total_roms > 0 and s.list_type != "menu")
        self.btn_scrape.setEnabled(s.total_roms > 0 and s.list_type != "menu")
        self._recompute_summary_counts()
        self._update_summary_banner()
        self._populate_table()
        self._refresh_list_combo_counts()

        self.games_metadata_updated.emit(int(list_row["id"]))

        errs = res.get("errors") or []
        if errs:
            QMessageBox.warning(
                self,
                tr("rom_mgr.partial_delete_title", "Partial Deletion"),
                tr(
                    "rom_mgr.partial_delete_msg",
                    "The game was removed from the list, but some files could not be deleted:\n\n• {errors}",
                    errors="\n• ".join(str(e) for e in errs[:12]),
                ),
            )

    def _recompute_summary_counts(self):
        s = self._summary
        if not s:
            return
        s.complete_roms = 0
        s.ready_roms = 0
        s.incomplete_required_roms = 0
        for sp in s.specs:
            s.slot_totals[sp.key] = {"present": 0, "wrong_ext": 0, "missing": 0, "no_folder": 0, "total": s.total_roms}

        for r in s.results:
            miss_req = 0
            miss_opt = 0
            wrong = 0
            pres = 0
            for sp in s.specs:
                sl = r.slots[sp.key]
                tot = s.slot_totals[sp.key]
                if sl.status == "ok":
                    pres += 1
                    tot["present"] += 1
                elif sl.status == "wrong_ext":
                    pres += 1
                    wrong += 1
                    tot["present"] += 1
                    tot["wrong_ext"] += 1
                elif sl.status == "no_folder":
                    tot["no_folder"] += 1
                    tot["missing"] += 1
                    if sp.required:
                        miss_req += 1
                    else:
                        miss_opt += 1
                elif sl.status == "missing_required":
                    tot["missing"] += 1
                    miss_req += 1
                else:
                    tot["missing"] += 1
                    miss_opt += 1
            r.missing_required_count = miss_req
            r.missing_optional_count = miss_opt
            r.wrong_ext_count = wrong
            r.present_count = pres
            if miss_req > 0:
                r.overall_status = "missing_required"
                s.incomplete_required_roms += 1
            elif miss_opt > 0:
                r.overall_status = "missing_optional"
                s.ready_roms += 1
            else:
                r.overall_status = "complete"
                s.ready_roms += 1
                s.complete_roms += 1

    def _update_single_slot_after_file_change(self, rom: RomAuditResult, spec: MediaRequirementSpec, new_path: str | None):
        if new_path and os.path.isfile(new_path):
            ext = Path(new_path).suffix.lower()
            size = os.path.getsize(new_path)
            is_strict = ext in spec.extensions
            rom.slots[spec.key] = SlotAuditResult(
                key=spec.key,
                label=spec.label,
                status="ok" if is_strict else "wrong_ext",
                file_path=new_path,
                extension=ext,
                size_bytes=size,
                expected_stem=rom.stem,
                expected_folder=spec.folder_path,
                is_required=spec.required,
                media_kind=spec.media_kind,
                note=""
                if is_strict
                else tr(
                    "rom_mgr.wrong_ext_note",
                    "Found as '{ext}', layout declares: {exts}",
                    ext=ext,
                    exts=", ".join(spec.extensions),
                ),
            )
        else:
            rom.slots[spec.key] = SlotAuditResult(
                key=spec.key,
                label=spec.label,
                status="missing_required" if spec.required else "missing_optional",
                file_path=None,
                extension="",
                size_bytes=0,
                expected_stem=rom.stem,
                expected_folder=spec.folder_path,
                is_required=spec.required,
                media_kind=spec.media_kind,
            )

        self._recompute_summary_counts()
        self._update_summary_banner()
        self._populate_table()
        self.list_updated.emit(self._summary.list_id if self._summary else 0)

    def _export_report(self):
        if not self._summary:
            return
        safe_name = "".join(c if c.isalnum() or c in " _-" else "_" for c in self._summary.list_name).strip()
        default_name = f"media_report_{safe_name or 'lista'}.csv"
        out_path, _ = QFileDialog.getSaveFileName(
            self,
            tr("rom_mgr.export_csv_title", "Export Audit Report (CSV)"),
            default_name,
            tr("rom_mgr.export_csv_filter", "CSV Files (*.csv);;All (*.*)"),
        )
        if not out_path:
            return

        ans = QMessageBox.question(
            self,
            tr("rom_mgr.export_opts_title", "Export Options"),
            tr(
                "rom_mgr.export_opts_msg",
                "Export only ROMs with missing media?\n\n"
                "• Yes = Incomplete only (ideal to see what needs downloading)\n"
                "• No = All ROMs in the list",
            ),
            QMessageBox.Yes | QMessageBox.No,
            QMessageBox.Yes,
        )
        only_inc = (ans == QMessageBox.Yes)
        try:
            count = export_audit_csv(self._summary, out_path, only_incomplete=only_inc)
            QMessageBox.information(
                self,
                tr("rom_mgr.export_ok_title", "Report Exported"),
                tr("rom_mgr.export_ok_msg", "Successfully exported {count} row(s) to:\n{path}", count=count, path=out_path),
            )
        except Exception as exc:
            QMessageBox.critical(self, tr("rom_mgr.export_err_title", "Export Error"), str(exc))

    def _open_export_roms_media(self):
        row = self._current_list_row()
        if not row or not self._summary:
            QMessageBox.information(
                self,
                tr("rom_mgr.scan_required_title", "Scan Required"),
                tr("rom_mgr.scan_required_msg", "Scan a list against a layout first."),
            )
            return
        if self._summary.list_type == "menu":
            return

        self.previewer.stop_and_release(flush_events=True)
        dlg = ExportRomsMediaDialog(
            db=self.db,
            list_row=row,
            all_roms=self._summary.results,
            visible_roms=self._visible_filtered_roms or self._summary.results,
            parent=self,
        )
        dlg.exec()
        if dlg.mutated_db or dlg.moved_media:
            clear_media_cache()
            self.list_updated.emit(int(row["id"]))
            self.games_metadata_updated.emit(int(row["id"]))
            self.start_scan()

    # -----------------------------------------------------------------
    # SCRAPER ONLINE INTEGRADO
    # -----------------------------------------------------------------
    def _open_scraper_settings(self):
        from playnexus.ui.scraper_dialogs import ScraperSettingsDialog

        dlg = ScraperSettingsDialog(self.db, self)
        dlg.exec()

    def _open_batch_scrape(self):
        row = self._current_list_row()
        if not row or not self._summary:
            QMessageBox.information(
                self,
                tr("rom_mgr.scan_required_title", "Scan Required"),
                tr("rom_mgr.scan_required_msg", "Scan a list against a layout first."),
            )
            return
        if self._summary.list_type == "menu":
            QMessageBox.information(
                self,
                tr("rom_mgr.unsupported_list_title", "Unsupported List"),
                tr("rom_mgr.scrape_unsupported_list_msg", "Automatic scraping only applies to game/ROM lists."),
            )
            return

        from playnexus.ui.scraper_dialogs import BatchScrapeDialog

        games_rows = self.db.get_games(int(row["id"]), enriched=False)
        games_by_id = {int(g["id"]): dict(g) for g in games_rows}
        dlg = BatchScrapeDialog(
            db=self.db,
            list_row=row,
            summary=self._summary,
            visible_roms=self._visible_filtered_roms or self._summary.results,
            games_by_id=games_by_id,
            release_media_cb=lambda: self.previewer.stop_and_release(flush_events=True),
            parent=self,
        )
        dlg.exec()

        if dlg.has_folder_changes or dlg.has_media_changes:
            clear_media_cache()
            self.list_updated.emit(int(row["id"]))
            self.start_scan()
        if dlg.has_metadata_changes:
            self.games_metadata_updated.emit(int(row["id"]))

    def _open_single_rom_scrape(self, game_id: int | None = None):
        row = self._current_list_row()
        if not row or not self._summary:
            return
        gid = game_id if game_id is not None else self._selected_game_id
        rom = self._find_rom_result(gid)
        if not rom or rom.is_menu_target or not rom.stem:
            return

        from playnexus.ui.scraper_dialogs import SingleRomScrapeDialog

        game_row = self.db.get_game(rom.game_id)
        dlg = SingleRomScrapeDialog(
            db=self.db,
            list_row=row,
            rom=rom,
            game_row=dict(game_row) if game_row else None,
            specs=self._summary.specs,
            layout_name=self._summary.layout_name,
            release_media_cb=lambda: self.previewer.stop_and_release(flush_events=True),
            parent=self,
        )
        dlg.exec()

        if dlg.downloaded_any or getattr(dlg, "has_folder_changes", False):
            clear_media_cache()
            self.list_updated.emit(int(row["id"]))
            self.start_scan()
        if dlg.metadata_updated:
            self.games_metadata_updated.emit(int(row["id"]))

    # -----------------------------------------------------------------
    # CICLO DE VIDA Y LIMPIEZA SEGURA
    # -----------------------------------------------------------------
    def stop_media(self, flush_events: bool = True):
        """Detiene el previsualizador de video al cambiar de pestaña o lanzar juego."""
        if hasattr(self, "previewer") and self.previewer:
            self.previewer.stop_and_release(flush_events=flush_events)

    def cleanup(self):
        """Libera hilos y reproductores al cerrar el configurador."""
        self.stop_media(flush_events=False)
        if self._worker and self._worker.isRunning():
            self._worker.cancel()
            self._worker.wait(500)

    def _open_pro_toolkit(self):
        row = self._current_list_row()
        if not row:
            QMessageBox.information(
                self,
                tr("rom_mgr.list_required_title", "List Required"),
                tr("rom_mgr.list_required_msg", "Select a list first."),
            )
            return
        from playnexus.ui.toolkit_dialogs import RomToolkitDialog

        self.previewer.stop_and_release(flush_events=True)
        games = self.db.get_games(int(row["id"]), enriched=True) if row.get("list_type") != "menu" else []
        dlg = RomToolkitDialog(self.db, row, games, parent=self)
        dlg.media_mutated.connect(lambda: self.start_scan())
        def _on_lib_mutated():
            self.refresh_sources(auto_scan=True)
            self.list_updated.emit(int(row["id"]))
        dlg.library_mutated.connect(_on_lib_mutated)
        dlg.exec()

    def _open_retroachievements(self):
        row = self._current_list_row()
        if not row:
            QMessageBox.information(
                self,
                tr("rom_mgr.list_required_title", "List Required"),
                tr("rom_mgr.list_required_msg", "Select a list first."),
            )
            return
        if row.get("list_type") == "menu":
            QMessageBox.information(
                self,
                tr("rom_mgr.not_applicable_title", "Not Applicable"),
                tr("rom_mgr.ra_menu_not_applicable_msg", "System menus do not have direct ROMs for RetroAchievements."),
            )
            return
        from playnexus.ui.ra_dialogs import RABatchSyncDialog

        games = self.db.get_games(int(row["id"]), enriched=True)
        dlg = RABatchSyncDialog(self.db, row, games, parent=self)
        dlg.sync_finished.connect(self._populate_table)
        dlg.exec()

    def _open_ra_single(self, game_id: int):
        g = self.db.get_game(game_id)
        if not g:
            return
        from playnexus.ui.ra_dialogs import RAGameDetailDialog

        dlg = RAGameDetailDialog(self.db, g, list_row=self._current_list_row(), parent=self)
        dlg.progress_updated.connect(lambda _d: self._populate_table())
        dlg.exec()

    def _open_manual_for_rom(self, game_id: int):
        g = self.db.get_game(game_id)
        if not g:
            return
        from playnexus.services.media import resolve_game_manual_pdf
        from playnexus.ui.manual_viewer import ManualViewerDialog

        pdf = resolve_game_manual_pdf(g, list_row=self._current_list_row())
        if not pdf:
            QMessageBox.information(
                self,
                tr("rom_mgr.no_manual_title", "No Manual"),
                tr("rom_mgr.no_manual_msg", "This game does not have a PDF manual file assigned."),
            )
            return
        ManualViewerDialog(pdf, game_title=g.get("title", ""), db=self.db, parent=self).exec()


class _ExportRomsMediaWorker(QThread):
    """Hilo en segundo plano para copiar o mover ROMs y sus archivos media."""

    progress = Signal(int, int, str)
    finished_ok = Signal(object)

    def __init__(
        self,
        db: Database,
        list_id: int | None,
        roms: list[RomAuditResult],
        rom_mode: str,
        roms_dest_dir: str,
        media_mode: str,
        media_dest_dir: str,
        overwrite: bool,
        update_db_paths: bool,
        update_media_db_paths: bool,
        parent=None,
    ):
        super().__init__(parent)
        self._db = db
        self._list_id = list_id
        self._roms = roms
        self._rom_mode = rom_mode
        self._roms_dest_dir = roms_dest_dir
        self._media_mode = media_mode
        self._media_dest_dir = media_dest_dir
        self._overwrite = overwrite
        self._update_db_paths = update_db_paths
        self._update_media_db_paths = update_media_db_paths
        self._cancelled = False

    def cancel(self):
        self._cancelled = True

    def run(self):
        res = export_list_roms_and_media(
            self._db,
            self._roms,
            list_id=self._list_id,
            rom_mode=self._rom_mode,
            roms_dest_dir=self._roms_dest_dir,
            media_mode=self._media_mode,
            media_dest_dir=self._media_dest_dir,
            overwrite=self._overwrite,
            update_db_paths=self._update_db_paths,
            update_media_db_paths=self._update_media_db_paths,
            progress_cb=lambda cur, tot, msg: self.progress.emit(cur, tot, msg),
            cancel_check=lambda: self._cancelled,
        )
        self.finished_ok.emit(res)


class ExportRomsMediaDialog(QDialog):
    """Diálogo para copiar o mover ROMs y/o sus archivos media a carpetas elegidas."""

    def __init__(
        self,
        db: Database,
        list_row: dict[str, Any],
        all_roms: list[RomAuditResult],
        visible_roms: list[RomAuditResult],
        parent=None,
    ):
        super().__init__(parent)
        self.db = db
        self.list_row = list_row
        self.all_roms = all_roms
        self.visible_roms = visible_roms
        self._worker: _ExportRomsMediaWorker | None = None
        self.mutated_db = False
        self.moved_media = False

        self.setWindowTitle(
            tr("rom_mgr.exp_dlg.title", "Export / Move ROMs & Media — {name}", name=list_row.get("name", ""))
        )
        self.setMinimumWidth(560)
        self._build_ui()
        self._update_state()

    def _build_ui(self):
        root = QVBoxLayout(self)
        root.setSpacing(10)

        # 1. Alcance
        scope_grp = QGroupBox(tr("rom_mgr.exp_dlg.scope_grp", "Scope"))
        scope_form = QFormLayout(scope_grp)
        self.scope_combo = QComboBox()
        self.scope_combo.addItem(
            tr("rom_mgr.exp_dlg.scope_all", "All ROMs in list ({count})", count=len(self.all_roms)),
            "all",
        )
        self.scope_combo.addItem(
            tr("rom_mgr.exp_dlg.scope_visible", "Only currently filtered/visible ROMs ({count})", count=len(self.visible_roms)),
            "visible",
        )
        scope_form.addRow(tr("rom_mgr.exp_dlg.scope_lbl", "ROMs to process:"), self.scope_combo)
        root.addWidget(scope_grp)

        # 2. ROMs
        roms_grp = QGroupBox(tr("rom_mgr.exp_dlg.roms_grp", "ROM Files"))
        roms_form = QFormLayout(roms_grp)

        self.rom_mode_combo = QComboBox()
        self.rom_mode_combo.addItem(tr("rom_mgr.exp_dlg.mode_none", "Do not export ROMs"), "none")
        self.rom_mode_combo.addItem(tr("rom_mgr.exp_dlg.mode_copy_roms", "📋 Copy ROMs to destination"), "copy")
        self.rom_mode_combo.addItem(tr("rom_mgr.exp_dlg.mode_move_roms", "✂️ Move (cut) ROMs to destination"), "move")
        self.rom_mode_combo.setCurrentIndex(1)
        self.rom_mode_combo.currentIndexChanged.connect(self._update_state)
        roms_form.addRow(tr("rom_mgr.exp_dlg.action_lbl", "Action:"), self.rom_mode_combo)

        rom_dir_row = QHBoxLayout()
        self.rom_dest_edit = QLineEdit()
        self.rom_dest_edit.setPlaceholderText(tr("rom_mgr.exp_dlg.rom_dest_ph", "Choose destination folder for ROMs…"))
        self.rom_dest_edit.textChanged.connect(self._update_state)
        self.rom_browse_btn = QPushButton(tr("dlg.btn.browse", "Browse…"))
        self.rom_browse_btn.clicked.connect(self._pick_rom_dest)
        rom_dir_row.addWidget(self.rom_dest_edit, 1)
        rom_dir_row.addWidget(self.rom_browse_btn)
        roms_form.addRow(tr("rom_mgr.exp_dlg.dest_lbl", "Destination folder:"), rom_dir_row)

        self.chk_update_db = QCheckBox(
            tr("rom_mgr.exp_dlg.update_db", "Update ROM paths in PlayNexus list after moving")
        )
        self.chk_update_db.setChecked(True)
        roms_form.addRow("", self.chk_update_db)
        root.addWidget(roms_grp)

        # 3. Media
        media_grp = QGroupBox(tr("rom_mgr.exp_dlg.media_grp", "Media Files (Box Art, Wheel, Video, etc.)"))
        media_form = QFormLayout(media_grp)

        self.media_mode_combo = QComboBox()
        self.media_mode_combo.addItem(tr("rom_mgr.exp_dlg.mode_none_media", "Do not export media"), "none")
        self.media_mode_combo.addItem(tr("rom_mgr.exp_dlg.mode_copy_media", "📋 Copy media to destination"), "copy")
        self.media_mode_combo.addItem(tr("rom_mgr.exp_dlg.mode_move_media", "✂️ Move (cut) media to destination"), "move")
        self.media_mode_combo.setCurrentIndex(1)
        self.media_mode_combo.currentIndexChanged.connect(self._update_state)
        media_form.addRow(tr("rom_mgr.exp_dlg.action_lbl", "Action:"), self.media_mode_combo)

        media_dir_row = QHBoxLayout()
        self.media_dest_edit = QLineEdit()
        self.media_dest_edit.setPlaceholderText(
            tr("rom_mgr.exp_dlg.media_dest_ph", "Choose root folder for media (subfolders boxart, wheel, video… will be created)…")
        )
        self.media_dest_edit.textChanged.connect(self._update_state)
        self.media_browse_btn = QPushButton(tr("dlg.btn.browse", "Browse…"))
        self.media_browse_btn.clicked.connect(self._pick_media_dest)
        media_dir_row.addWidget(self.media_dest_edit, 1)
        media_dir_row.addWidget(self.media_browse_btn)
        media_form.addRow(tr("rom_mgr.exp_dlg.dest_lbl", "Destination folder:"), media_dir_row)

        self.chk_update_media_db = QCheckBox(
            tr("rom_mgr.exp_dlg.update_media_db", "Update media folder paths in PlayNexus list after moving")
        )
        self.chk_update_media_db.setChecked(True)
        media_form.addRow("", self.chk_update_media_db)
        root.addWidget(media_grp)

        # 4. Opciones
        self.chk_overwrite = QCheckBox(tr("rom_mgr.exp_dlg.overwrite", "Overwrite existing files in destination"))
        self.chk_overwrite.setChecked(False)
        root.addWidget(self.chk_overwrite)

        # 5. Progreso
        self.progress_bar = QProgressBar()
        self.progress_bar.setVisible(False)
        root.addWidget(self.progress_bar)

        self.status_lbl = QLabel("")
        self.status_lbl.setStyleSheet("color: #9aa5b5; font-size: 8.5pt;")
        self.status_lbl.setWordWrap(True)
        root.addWidget(self.status_lbl)

        # 6. Botones
        btn_row = QHBoxLayout()
        btn_row.addStretch()
        self.btn_cancel = QPushButton(tr("common.close", "Close"))
        self.btn_cancel.clicked.connect(self._on_cancel)
        self.btn_start = QPushButton(tr("rom_mgr.exp_dlg.start_btn", "▶ Start Export"))
        self.btn_start.setObjectName("primary")
        self.btn_start.clicked.connect(self._start_export)
        btn_row.addWidget(self.btn_cancel)
        btn_row.addWidget(self.btn_start)
        root.addLayout(btn_row)

    def _pick_rom_dest(self):
        d = QFileDialog.getExistingDirectory(self, tr("rom_mgr.exp_dlg.pick_rom_dir", "Select destination folder for ROMs"))
        if d:
            self.rom_dest_edit.setText(d)

    def _pick_media_dest(self):
        d = QFileDialog.getExistingDirectory(self, tr("rom_mgr.exp_dlg.pick_media_dir", "Select destination folder for Media"))
        if d:
            self.media_dest_edit.setText(d)

    def _update_state(self):
        rom_mode = self.rom_mode_combo.currentData()
        media_mode = self.media_mode_combo.currentData()

        rom_active = rom_mode in ("copy", "move")
        self.rom_dest_edit.setEnabled(rom_active)
        self.rom_browse_btn.setEnabled(rom_active)
        self.chk_update_db.setEnabled(rom_mode == "move")

        media_active = media_mode in ("copy", "move")
        self.media_dest_edit.setEnabled(media_active)
        self.media_browse_btn.setEnabled(media_active)
        self.chk_update_media_db.setEnabled(media_mode == "move")

        rom_ok = (not rom_active) or bool(self.rom_dest_edit.text().strip())
        media_ok = (not media_active) or bool(self.media_dest_edit.text().strip())
        any_active = rom_active or media_active
        self.btn_start.setEnabled(any_active and rom_ok and media_ok and self._worker is None)

    def _start_export(self):
        rom_mode = self.rom_mode_combo.currentData()
        media_mode = self.media_mode_combo.currentData()
        roms = self.visible_roms if self.scope_combo.currentData() == "visible" else self.all_roms
        if not roms:
            return

        if rom_mode == "move" or media_mode == "move":
            ans = QMessageBox.question(
                self,
                tr("rom_mgr.exp_dlg.confirm_move_title", "Confirm Move"),
                tr(
                    "rom_mgr.exp_dlg.confirm_move_msg",
                    "You selected to MOVE (cut) files from their current location.\n"
                    "Are you sure you want to continue?",
                ),
                QMessageBox.Yes | QMessageBox.No,
                QMessageBox.No,
            )
            if ans != QMessageBox.Yes:
                return

        self.progress_bar.setRange(0, len(roms))
        self.progress_bar.setValue(0)
        self.progress_bar.setVisible(True)
        self.btn_start.setEnabled(False)
        self.btn_cancel.setText(tr("common.cancel", "Cancel"))

        self._worker = _ExportRomsMediaWorker(
            db=self.db,
            list_id=int(self.list_row["id"]) if self.list_row.get("id") else None,
            roms=list(roms),
            rom_mode=rom_mode,
            roms_dest_dir=self.rom_dest_edit.text().strip(),
            media_mode=media_mode,
            media_dest_dir=self.media_dest_edit.text().strip(),
            overwrite=self.chk_overwrite.isChecked(),
            update_db_paths=self.chk_update_db.isChecked(),
            update_media_db_paths=self.chk_update_media_db.isChecked(),
            parent=self,
        )
        self._worker.progress.connect(self._on_progress)
        self._worker.finished_ok.connect(self._on_finished)
        self._worker.start()

    def _on_progress(self, cur: int, tot: int, title: str):
        self.progress_bar.setMaximum(max(1, tot))
        self.progress_bar.setValue(cur)
        self.status_lbl.setText(f"[{cur}/{tot}] {title}")

    def _on_finished(self, res: ExportRomsMediaResult):
        self._worker = None
        self.btn_cancel.setText(tr("common.close", "Close"))
        self._update_state()

        if res.db_updated > 0:
            self.mutated_db = True
        if res.media_moved > 0:
            self.moved_media = True

        summary_msg = tr(
            "rom_mgr.exp_dlg.done_summary",
            "ROMs copied: {rc} · ROMs moved: {rm} · ROMs skipped: {rs} · ROMs missing: {rmiss}\n"
            "Media copied: {mc} · Media moved: {mm} · Media skipped: {ms}",
            rc=res.roms_copied,
            rm=res.roms_moved,
            rs=res.roms_skipped,
            rmiss=res.roms_missing,
            mc=res.media_copied,
            mm=res.media_moved,
            ms=res.media_skipped,
        )
        if res.errors:
            summary_msg += "\n\n" + tr("rom_mgr.exp_dlg.errors_hdr", "Errors ({count}):", count=len(res.errors))
            summary_msg += "\n" + "\n".join(res.errors[:10])
        self.status_lbl.setText(summary_msg)

        QMessageBox.information(
            self,
            tr("rom_mgr.exp_dlg.done_title", "Export Finished"),
            summary_msg,
        )

    def _on_cancel(self):
        if self._worker and self._worker.isRunning():
            self._worker.cancel()
            self.btn_cancel.setEnabled(False)
            return
        self.reject()
