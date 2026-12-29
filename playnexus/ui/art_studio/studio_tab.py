"""Pestaña principal de PlayNexus Art Studio.

Organizada en 2 pestañas independientes:
1. Crear Template: diseño visual profesional de zonas (vectores N-vértices 3D, discos),
   stickers/overlays ilimitados, texto artístico/dinámico, varita mágica, caja de transformación,
   guías magnéticas, estilos de capa (sombra, trazo, resplandor), ajustes de color/blur y guardado (.pnart).
2. Generar Media: selección de template guardado, reencuadre interactivo y exportación
   individual o masiva desde carpeta.
"""

from __future__ import annotations

import os
import shutil
import threading
from pathlib import Path
from typing import Any, Optional

from PySide6.QtCore import QPoint, QRect, QSize, Qt, QThread, Signal
from PySide6.QtGui import QColor, QFontDatabase, QImageReader
from PySide6.QtWidgets import (
    QAbstractItemView,
    QButtonGroup,
    QCheckBox,
    QColorDialog,
    QComboBox,
    QDoubleSpinBox,
    QFileDialog,
    QFormLayout,
    QFrame,
    QGridLayout,
    QGroupBox,
    QHBoxLayout,
    QInputDialog,
    QLabel,
    QLayout,
    QLineEdit,
    QListWidget,
    QListWidgetItem,
    QMenu,
    QMessageBox,
    QProgressDialog,
    QPushButton,
    QScrollArea,
    QSizePolicy,
    QSlider,
    QSpinBox,
    QSplitter,
    QTabWidget,
    QTreeWidget,
    QTreeWidgetItem,
    QVBoxLayout,
    QWidget,
)

from playnexus.i18n import tr
from playnexus.services.art_studio import (
    CANVAS_PRESETS,
    VALID_BLEND_MODES,
    VALID_FIT_MODES,
    ArtSlot,
    ArtTemplate,
    SlotSubImage,
    batch_render_template,
    load_custom_font_family,
    render_template,
    shape_display_name,
)
from playnexus.services.media import clear_media_cache
from playnexus.ui.art_studio.canvas import ArtStudioCanvas


_TEMPLATES_DIR = Path("art_studio_templates")

_MEDIA_BINDING_KEYS: tuple[tuple[str, str, str], ...] = (
    ("", "art_studio.bind.manual", "Auto / Manual"),
    ("boxart", "art_studio.bind.boxart", "Boxart / Cover (boxart)"),
    ("snap", "art_studio.bind.snap", "Gameplay Snap (snap)"),
    ("titles", "art_studio.bind.titles", "Title Screen (titles)"),
    ("flyer", "art_studio.bind.flyer", "Arcade Flyer (flyer)"),
    ("wheel", "art_studio.bind.wheel", "Wheel Logo (wheel)"),
    ("cartart", "art_studio.bind.cartart", "Cartridge / Disc (cartart)"),
    ("marquee", "art_studio.bind.marquee", "Marquee (marquee)"),
    ("cabinet", "art_studio.bind.cabinet", "Cabinet (cabinet)"),
)


def _color_btn_style(hex_color: str) -> str:
    col = hex_color if (hex_color and QColor(hex_color).isValid()) else "#1e293b"
    qcol = QColor(col)
    lum = 0.299 * qcol.red() + 0.587 * qcol.green() + 0.114 * qcol.blue()
    fg = "#0f172a" if lum > 145 else "#f8fafc"
    return (
        f"QPushButton {{ background-color: {col}; color: {fg}; font-weight: bold; "
        f"border: 1px solid #475569; border-radius: 4px; padding: 3px 8px; }} "
        f"QPushButton:disabled {{ background-color: #1e293b; color: #64748b; border: 1px solid #334155; }}"
    )


_GLOW_SLIDER_CSS = (
    "QSlider { min-height: 22px; background: transparent; }"
    "QSlider::groove:horizontal { height: 6px; background: #2c364d; border-radius: 3px; }"
    "QSlider::sub-page:horizontal { background: #0ea5e9; border-radius: 3px; }"
    "QSlider::add-page:horizontal { background: #2c364d; border-radius: 3px; }"
    "QSlider::handle:horizontal { background: #1d4ed8; border: 2px solid #38bdf8; "
    "width: 14px; height: 14px; margin: -6px 0; border-radius: 9px; }"
    "QSlider::handle:horizontal:hover { background: #0ea5e9; border-color: #e0f2fe; }"
    "QSlider::handle:horizontal:disabled { background: #334155; border-color: #475569; }"
    "QSlider::sub-page:horizontal:disabled { background: #475569; }"
)


class _GlowSliderRow(QWidget):
    """Control desplazable horizontal moderno con barra azul, perilla circular y badge de valor en vivo."""

    value_changed = Signal(float)

    def __init__(
        self,
        min_val: float,
        max_val: float,
        default_val: float,
        suffix: str = " px",
        scale: float = 1.0,
        parent: Optional[QWidget] = None,
    ):
        super().__init__(parent)
        self._scale = float(scale)
        self._suffix = suffix
        self._min_val = float(min_val)
        self._max_val = float(max_val)

        lay = QHBoxLayout(self)
        lay.setContentsMargins(0, 0, 0, 0)
        lay.setSpacing(6)

        self.slider = QSlider(Qt.Orientation.Horizontal, self)
        self.slider.setRange(int(round(min_val * self._scale)), int(round(max_val * self._scale)))
        self.slider.setCursor(Qt.CursorShape.PointingHandCursor)
        self.slider.setStyleSheet(_GLOW_SLIDER_CSS)

        self.badge = QLabel("", self)
        self.badge.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self.badge.setFixedWidth(52)
        self.badge.setStyleSheet(
            "background-color: #1e3a8a; color: #f8fafc; font-weight: bold; "
            "font-size: 11px; border-radius: 4px; padding: 2px 4px;"
        )

        lay.addWidget(self.slider, 1)
        lay.addWidget(self.badge)

        self.slider.valueChanged.connect(self._on_slider_changed)
        self.set_value(default_val)

    def _format(self, raw_val: float) -> str:
        if self._suffix.strip() == "%":
            return f"{int(round(raw_val * 100.0))}%"
        return f"{int(round(raw_val))}{self._suffix}"

    def _on_slider_changed(self, int_val: int) -> None:
        fv = float(int_val) / self._scale
        self.badge.setText(self._format(fv))
        self.value_changed.emit(fv)

    def set_value(self, val: float) -> None:
        clamped = max(self._min_val, min(self._max_val, float(val)))
        self.slider.blockSignals(True)
        self.slider.setValue(int(round(clamped * self._scale)))
        self.slider.blockSignals(False)
        self.badge.setText(self._format(clamped))

    def value(self) -> float:
        return float(self.slider.value()) / self._scale

    def setEnabled(self, enabled: bool) -> None:  # noqa: N802
        super().setEnabled(enabled)
        self.slider.setEnabled(enabled)
        self.badge.setStyleSheet(
            "background-color: #1e3a8a; color: #f8fafc; font-weight: bold; font-size: 11px; border-radius: 4px; padding: 2px 4px;"
            if enabled
            else "background-color: #1e293b; color: #64748b; font-weight: bold; font-size: 11px; border-radius: 4px; padding: 2px 4px;"
        )


class _FlowLayout(QLayout):
    """Layout envolvente automático: acomoda botones en múltiples filas cuando el panel es angosto."""

    def __init__(self, parent: Optional[QWidget] = None, margin: int = 0, h_spacing: int = 4, v_spacing: int = 4):
        super().__init__(parent)
        self._items: list[Any] = []
        self._h_space = h_spacing
        self._v_space = v_spacing
        self.setContentsMargins(margin, margin, margin, margin)

    def addItem(self, item) -> None:  # noqa: N802
        self._items.append(item)

    def count(self) -> int:
        return len(self._items)

    def itemAt(self, index: int):  # noqa: N802
        return self._items[index] if 0 <= index < len(self._items) else None

    def takeAt(self, index: int):  # noqa: N802
        return self._items.pop(index) if 0 <= index < len(self._items) else None

    def expandingDirections(self) -> Qt.Orientation:  # noqa: N802
        return Qt.Orientation(0)

    def hasHeightForWidth(self) -> bool:  # noqa: N802
        return True

    def heightForWidth(self, width: int) -> int:  # noqa: N802
        return self._do_layout(QRect(0, 0, width, 0), test_only=True)

    def setGeometry(self, rect: QRect) -> None:  # noqa: N802
        super().setGeometry(rect)
        self._do_layout(rect, test_only=False)

    def sizeHint(self) -> QSize:  # noqa: N802
        return self.minimumSize()

    def minimumSize(self) -> QSize:  # noqa: N802
        sz = QSize(0, 0)
        for item in self._items:
            sz = sz.expandedTo(item.minimumSize())
        m = self.contentsMargins()
        return sz + QSize(m.left() + m.right(), m.top() + m.bottom())

    def _do_layout(self, rect: QRect, test_only: bool) -> int:
        left, top, right, bottom = self.getContentsMargins()
        eff = rect.adjusted(left, top, -right, -bottom)
        x = eff.x()
        y = eff.y()
        line_h = 0
        for item in self._items:
            w_hint = item.sizeHint()
            next_x = x + w_hint.width() + self._h_space
            if next_x - self._h_space > eff.right() and line_h > 0:
                x = eff.x()
                y += line_h + self._v_space
                next_x = x + w_hint.width() + self._h_space
                line_h = 0
            if not test_only:
                item.setGeometry(QRect(QPoint(x, y), w_hint))
            x = next_x
            line_h = max(line_h, w_hint.height())
        return y + line_h - rect.y() + bottom


class _TemplateTreeWidget(QTreeWidget):
    """Árbol de carpetas y templates con Drag & Drop para mover templates."""

    template_moved = Signal(str, str)  # (pnart_path, target_folder_name)

    def __init__(self, allow_drag: bool = True, parent: Optional[QWidget] = None):
        super().__init__(parent)
        self.setHeaderHidden(True)
        if allow_drag:
            self.setDragEnabled(True)
            self.setAcceptDrops(True)
            self.setDropIndicatorShown(True)
            self.setDragDropMode(QAbstractItemView.DragDropMode.InternalMove)

    def dropEvent(self, event) -> None:  # noqa: N802
        dragged = self.currentItem()
        if dragged is None:
            event.ignore()
            return
        data = dragged.data(0, Qt.ItemDataRole.UserRole)
        if not isinstance(data, tuple) or data[0] != "template":
            event.ignore()
            return
        pnart_path = data[1]

        target_item = self.itemAt(event.position().toPoint())
        target_folder = ""
        if target_item is not None:
            tdata = target_item.data(0, Qt.ItemDataRole.UserRole)
            if isinstance(tdata, tuple):
                if tdata[0] == "folder":
                    target_folder = tdata[1]
                elif tdata[0] == "template" and target_item.parent() is not None:
                    pdata = target_item.parent().data(0, Qt.ItemDataRole.UserRole)
                    if isinstance(pdata, tuple) and pdata[0] == "folder":
                        target_folder = pdata[1]

        event.ignore()
        self.template_moved.emit(pnart_path, target_folder)


class _BatchWorker(QThread):
    progress = Signal(int, int, str)
    finished_batch = Signal(int, int)

    def __init__(
        self,
        template: ArtTemplate,
        items: list[Any],
        slot_id: str,
        output_dir: str,
        output_ext: str = ".png",
        supersample: int = 2,
        sub_image_id: str = "",
    ):
        super().__init__()
        self.template = template
        self.items = items
        self.slot_id = slot_id
        self.output_dir = output_dir
        self.output_ext = output_ext
        self.supersample = supersample
        self.sub_image_id = sub_image_id
        self.cancel_event = threading.Event()

    def run(self) -> None:
        ok, err, _ = batch_render_template(
            self.template,
            self.items,
            slot_id=self.slot_id,
            output_dir=self.output_dir,
            output_ext=self.output_ext,
            supersample=self.supersample,
            progress_cb=lambda idx, total, stem: self.progress.emit(idx, total, stem),
            cancel_event=self.cancel_event,
            sub_image_id=self.sub_image_id,
        )
        self.finished_batch.emit(ok, err)


class ArtStudioWidget(QWidget):
    """Interfaz completa de PlayNexus Art Studio con herramientas profesionales de diseño y generación."""

    def __init__(self, db=None, parent: Optional[QWidget] = None):
        super().__init__(parent)
        self.db = db
        self._syncing_ui = False
        self._is_dirty = False
        self._batch_worker: Optional[_BatchWorker] = None
        self._current_pnart_path: Optional[Path] = None

        self._build_ui()
        self.canvas.set_template(ArtTemplate(name="", slots=[]))
        self.gen_canvas.set_template(ArtTemplate(name="", slots=[]))
        self.refresh_templates_list()
        self.tpl_list.blockSignals(True)
        self.tpl_list.clearSelection()
        self.tpl_list.setCurrentItem(None)
        self.tpl_list.blockSignals(False)
        self._sync_ui_from_template()
        self._sync_gen_inspector()
        self._set_template_editable(False)

    def _build_ui(self) -> None:
        root = QVBoxLayout(self)
        root.setContentsMargins(6, 6, 6, 6)
        root.setSpacing(6)

        self.studio_tabs = QTabWidget(self)
        root.addWidget(self.studio_tabs, 1)

        self.studio_tabs.addTab(
            self._build_create_tab(),
            tr("art_studio.tab.create", "🛠️ Create Template"),
        )
        self.studio_tabs.addTab(
            self._build_generate_tab(),
            tr("art_studio.tab.generate", "🎨 Generate Media"),
        )

        self._sync_ui_from_template()

    # ------------------------------------------------------------------
    # Pestaña 1: Crear Template
    # ------------------------------------------------------------------
    def _build_create_tab(self) -> QWidget:
        tab = QWidget()
        lay = QHBoxLayout(tab)
        lay.setContentsMargins(4, 4, 4, 4)

        splitter = QSplitter(Qt.Orientation.Horizontal, tab)
        splitter.setChildrenCollapsible(False)
        lay.addWidget(splitter)

        # ---------------- IZQUIERDA: Árbol de Templates + Agregar Capa ----------------
        left_scroll = QScrollArea()
        left_scroll.setWidgetResizable(True)
        left_scroll.setFrameShape(QFrame.Shape.NoFrame)
        left_scroll.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        left_scroll.setMinimumWidth(205)
        left_scroll.setMaximumWidth(290)

        left = QWidget()
        left_lay = QVBoxLayout(left)
        left_lay.setContentsMargins(4, 4, 4, 4)
        left_lay.setSpacing(6)

        hdr_tpl = QHBoxLayout()
        hdr_tpl.addWidget(QLabel(f"<b>{tr('art_studio.templates_hdr', 'Templates')}</b>"), 1)
        btn_new_folder = QPushButton("📁+")
        btn_new_folder.setFixedSize(32, 26)
        btn_new_folder.setStyleSheet("padding: 0px;")
        btn_new_folder.setToolTip(tr("art_studio.new_folder_tip", "New Folder"))
        btn_new_folder.clicked.connect(self._on_new_folder)
        btn_new_tpl = QPushButton(tr("art_studio.btn_new", "+ New"))
        btn_new_tpl.clicked.connect(self._on_new_template)
        hdr_tpl.addWidget(btn_new_folder)
        hdr_tpl.addWidget(btn_new_tpl)
        left_lay.addLayout(hdr_tpl)

        self.tpl_list = _TemplateTreeWidget(allow_drag=True)
        self.tpl_list.itemClicked.connect(self._on_tpl_item_clicked)
        self.tpl_list.currentItemChanged.connect(self._on_tpl_current_changed)
        self.tpl_list.itemDoubleClicked.connect(lambda *_: self._on_edit_selected_template())
        self.tpl_list.template_moved.connect(self._move_template_to_folder)
        self.tpl_list.setContextMenuPolicy(Qt.ContextMenuPolicy.CustomContextMenu)
        self.tpl_list.customContextMenuRequested.connect(self._on_tpl_context_menu)
        left_lay.addWidget(self.tpl_list, 1)

        grid_tpl_btns = QGridLayout()
        grid_tpl_btns.setSpacing(4)
        self.btn_edit_tpl = QPushButton(tr("art_studio.btn_edit", "✏️ Edit"))
        self.btn_edit_tpl.clicked.connect(self._on_edit_selected_template)
        self.btn_save_tpl = QPushButton(tr("art_studio.btn_save", "💾 Save"))
        self.btn_save_tpl.clicked.connect(self._on_save_template)
        self.btn_dup_tpl = QPushButton(tr("art_studio.btn_duplicate", "⧉ Duplicate"))
        self.btn_dup_tpl.clicked.connect(self._on_duplicate_template)
        self.btn_del_tpl = QPushButton(tr("art_studio.btn_delete", "🗑 Delete"))
        self.btn_del_tpl.clicked.connect(self._on_delete_template)
        grid_tpl_btns.addWidget(self.btn_edit_tpl, 0, 0)
        grid_tpl_btns.addWidget(self.btn_save_tpl, 0, 1)
        grid_tpl_btns.addWidget(self.btn_dup_tpl, 1, 0)
        grid_tpl_btns.addWidget(self.btn_del_tpl, 1, 1)
        left_lay.addLayout(grid_tpl_btns)

        self.btn_import_tpl = QPushButton(tr("art_studio.btn_import_base", "🖼️ Import Template PNG..."))
        self.btn_import_tpl.clicked.connect(self._on_import_template_png)
        left_lay.addWidget(self.btn_import_tpl)

        self.grp_add = QGroupBox(tr("art_studio.grp_add_layer", "Add Zone / Layer"))
        add_grid = QGridLayout(self.grp_add)
        add_grid.setSpacing(4)

        btn_add_vec = QPushButton(tr("art_studio.add_vector", "+ Vector / 3D"))
        btn_add_vec.setToolTip(
            tr("art_studio.add_vector_tip", "Add deformable polygon zone (3D perspective on 4 corners + corner rounding)")
        )
        btn_add_vec.clicked.connect(lambda: self._add_slot("vector"))

        btn_add_disc = QPushButton(tr("art_studio.add_disc", "+ Disc / CD"))
        btn_add_disc.setToolTip(tr("art_studio.add_disc_tip", "Add circular disc zone with adjustable center hole"))
        btn_add_disc.clicked.connect(lambda: self._add_slot("disc"))

        btn_add_sticker = QPushButton(tr("art_studio.add_sticker", "+ Image / Overlay"))
        btn_add_sticker.setToolTip(
            tr("art_studio.add_sticker_tip", "Add static PNG/WebP overlay (plastic glare, shadow, console logo, sticker)")
        )
        btn_add_sticker.clicked.connect(lambda: self._add_slot("sticker"))

        btn_add_text = QPushButton(tr("art_studio.add_text", "+ Text / Title"))
        btn_add_text.setToolTip(
            tr("art_studio.add_text_tip", "Add artistic or dynamic metadata text ({title}, {year}, etc.) with 3D warp")
        )
        btn_add_text.clicked.connect(lambda: self._add_slot("text"))

        for _b in (self.btn_import_tpl, btn_add_vec, btn_add_disc, btn_add_sticker, btn_add_text):
            _b.setStyleSheet("padding: 4px 6px;")

        add_grid.addWidget(btn_add_vec, 0, 0)
        add_grid.addWidget(btn_add_disc, 0, 1)
        add_grid.addWidget(btn_add_sticker, 1, 0)
        add_grid.addWidget(btn_add_text, 1, 1)
        left_lay.addWidget(self.grp_add)
        left_scroll.setWidget(left)

        # ---------------- CENTRO: Barras de Herramientas Responsivas + Lienzo ----------------
        center = QWidget()
        center.setMinimumWidth(260)
        center_lay = QVBoxLayout(center)
        center_lay.setContentsMargins(0, 0, 0, 0)
        center_lay.setSpacing(4)

        # Fila 1 (FlowLayout): Modos de herramienta, Imantar, Guías, Zoom, Undo/Redo
        tb1 = _FlowLayout(margin=2, h_spacing=5, v_spacing=4)

        self.tool_btn_group = QButtonGroup(self)
        self.tool_btn_group.setExclusive(True)

        _tool_style = (
            "QPushButton { padding: 4px 8px; border-radius: 4px; font-weight: bold; } "
            "QPushButton:checked { background-color: #0284c7; color: #ffffff; border: 1px solid #38bdf8; } "
            "QPushButton:disabled { background-color: #1e293b; color: #64748b; border: 1px solid #334155; }"
        )

        self.btn_tool_vertex = QPushButton(tr("art_studio.tool.vertex", "❖ Vertices / 3D"))
        self.btn_tool_vertex.setCheckable(True)
        self.btn_tool_vertex.setChecked(True)
        self.btn_tool_vertex.setStyleSheet(_tool_style)
        self.btn_tool_vertex.setToolTip(
            tr("art_studio.tool.vertex_tip", "Edit individual corners (Shift: 0°/45°/90°, Double-click edge: add, Right-click: remove)")
        )
        self.btn_tool_vertex.clicked.connect(lambda: self.canvas.set_tool_mode("vertex"))

        self.btn_tool_bbox = QPushButton(tr("art_studio.tool.bbox", "🔲 Scale / Rotate"))
        self.btn_tool_bbox.setCheckable(True)
        self.btn_tool_bbox.setStyleSheet(_tool_style)
        self.btn_tool_bbox.setToolTip(
            tr("art_studio.tool.bbox_tip", "Transform box with 8 resize handles (Shift: lock aspect) and top rotation handle")
        )
        self.btn_tool_bbox.clicked.connect(lambda: self.canvas.set_tool_mode("bbox"))

        self.btn_tool_pan_inner = QPushButton(tr("art_studio.tool.pan_inner", "✋ Frame Inner"))
        self.btn_tool_pan_inner.setCheckable(True)
        self.btn_tool_pan_inner.setStyleSheet(_tool_style)
        self.btn_tool_pan_inner.setToolTip(
            tr("art_studio.tool.pan_inner_tip", "Pan image inside the zone mask (also available anytime via Alt + Drag)")
        )
        self.btn_tool_pan_inner.clicked.connect(lambda: self.canvas.set_tool_mode("pan_inner"))

        self.btn_tool_wand = QPushButton(tr("art_studio.tool.wand", "🪄 Magic Wand"))
        self.btn_tool_wand.setCheckable(True)
        self.btn_tool_wand.setStyleSheet(_tool_style)
        self.btn_tool_wand.setToolTip(
            tr("art_studio.tool.wand_tip", "Click inside a transparent or solid-color window of the template PNG to auto-fit 4 corners")
        )
        self.btn_tool_wand.clicked.connect(lambda: self.canvas.set_tool_mode("magic_wand"))

        for idx_t, b_t in enumerate((self.btn_tool_vertex, self.btn_tool_bbox, self.btn_tool_pan_inner, self.btn_tool_wand)):
            self.tool_btn_group.addButton(b_t, idx_t)
            tb1.addWidget(b_t)

        self.chk_snap = QCheckBox(tr("art_studio.chk_snap", "🧲 Snap"))
        self.chk_snap.setChecked(True)
        self.chk_snap.setToolTip(tr("art_studio.chk_snap_tip", "Magnetic alignment to canvas center, borders, and other corners (hold Ctrl to bypass)"))
        self.chk_snap.toggled.connect(self._on_toggle_snap)
        tb1.addWidget(self.chk_snap)

        self.chk_guides = QCheckBox(tr("art_studio.chk_guides", "👁 Guides"))
        self.chk_guides.setChecked(True)
        self.chk_guides.toggled.connect(self._on_toggle_guides)
        tb1.addWidget(self.chk_guides)

        btn_z_out = QPushButton("−")
        btn_z_out.setFixedWidth(28)
        btn_z_out.setToolTip(tr("art_studio.zoom_out", "Zoom Out"))
        btn_z_out.clicked.connect(lambda: self.canvas.set_zoom(self.canvas._zoom / 1.2))
        btn_fit = QPushButton(tr("art_studio.btn_fit", "Fit"))
        btn_fit.clicked.connect(lambda: self.canvas.fit_to_view())
        btn_z_in = QPushButton("+")
        btn_z_in.setFixedWidth(28)
        btn_z_in.setToolTip(tr("art_studio.zoom_in", "Zoom In"))
        btn_z_in.clicked.connect(lambda: self.canvas.set_zoom(self.canvas._zoom * 1.2))

        self.btn_undo = QPushButton(tr("art_studio.btn_undo", "↶ Undo"))
        self.btn_undo.clicked.connect(self._on_undo)
        self.btn_redo = QPushButton(tr("art_studio.btn_redo", "↷ Redo"))
        self.btn_redo.clicked.connect(self._on_redo)

        for w in (btn_z_out, btn_fit, btn_z_in, self.btn_undo, self.btn_redo):
            tb1.addWidget(w)
        center_lay.addLayout(tb1)

        # Fila 2 (FlowLayout): Alineación Rápida y Espejado
        self.align_bar_widget = QWidget()
        tb2 = _FlowLayout(self.align_bar_widget, margin=0, h_spacing=4, v_spacing=4)

        btn_al_ch = QPushButton(tr("art_studio.align.center_h", "⬌ Center H"))
        btn_al_ch.clicked.connect(lambda: self._on_quick_align("center_h"))
        btn_al_cv = QPushButton(tr("art_studio.align.center_v", "⬍ Center V"))
        btn_al_cv.clicked.connect(lambda: self._on_quick_align("center_v"))
        btn_al_fit = QPushButton(tr("art_studio.align.fit_canvas", "⛶ Fit Canvas"))
        btn_al_fit.clicked.connect(lambda: self._on_quick_align("fit_canvas"))
        btn_al_sq = QPushButton(tr("art_studio.align.square", "▭ Square Rect"))
        btn_al_sq.clicked.connect(lambda: self._on_quick_align("square_rect"))
        btn_flip_h = QPushButton(tr("art_studio.align.flip_h", "⇆ Flip H"))
        btn_flip_h.clicked.connect(lambda: self._on_quick_flip(True))
        btn_flip_v = QPushButton(tr("art_studio.align.flip_v", "⇅ Flip V"))
        btn_flip_v.clicked.connect(lambda: self._on_quick_flip(False))

        for b_a in (btn_al_ch, btn_al_cv, btn_al_fit, btn_al_sq, btn_flip_h, btn_flip_v):
            b_a.setStyleSheet("padding: 3px 7px; font-size: 11px;")
            tb2.addWidget(b_a)

        center_lay.addWidget(self.align_bar_widget)

        self.canvas = ArtStudioCanvas()
        self.canvas.edit_mode = True
        self.canvas.slot_selected.connect(self._on_canvas_slot_selected)
        self.canvas.slot_modified.connect(self._on_canvas_slot_modified)
        self.canvas.corners_selected.connect(self._on_canvas_corners_selected)
        self.canvas.image_dropped_on_slot.connect(self._on_image_dropped_on_slot)
        self.canvas.template_image_dropped.connect(self._load_template_image)
        self.canvas.history_changed.connect(self._on_canvas_history_changed)
        self.canvas.tool_mode_changed.connect(self._on_canvas_tool_mode_changed)
        self.canvas.magic_wand_result.connect(self._on_magic_wand_result)
        center_lay.addWidget(self.canvas, 1)

        self.lbl_canvas_status = QLabel(
            tr("art_studio.status_hint", "Arrows: 1px (Shift: 10px) · Alt+Drag: inner pan · Space+Drag: pan view")
        )
        self.lbl_canvas_status.setStyleSheet("color: #94a3b8; font-size: 11px; padding: 2px 4px;")
        self.lbl_canvas_status.setWordWrap(True)
        self.lbl_canvas_status.setSizePolicy(QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Preferred)
        center_lay.addWidget(self.lbl_canvas_status)

        # ---------------- DERECHA: Inspector Organizado ----------------
        right_scroll = QScrollArea()
        right_scroll.setWidgetResizable(True)
        right_scroll.setFrameShape(QFrame.Shape.NoFrame)
        right_scroll.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAsNeeded)
        right_scroll.setMinimumWidth(315)

        right = QWidget()
        right_lay = QVBoxLayout(right)
        right_lay.setContentsMargins(4, 4, 8, 8)
        right_lay.setSpacing(8)

        # 1. Lienzo y Template Base
        self.grp_tpl = QGroupBox(tr("art_studio.grp_canvas_tpl", "Canvas & Base Template"))
        form_tpl = QFormLayout(self.grp_tpl)
        form_tpl.setSpacing(5)

        self.ed_tpl_name = QLineEdit()
        self.ed_tpl_name.editingFinished.connect(self._apply_tpl_props)
        form_tpl.addRow(tr("art_studio.lbl_name", "Name:"), self.ed_tpl_name)

        self.cb_canvas_preset = QComboBox()
        self.cb_canvas_preset.addItem(tr("art_studio.preset.custom", "Custom Resolution"), "")
        preset_labels = {
            "cd_disc": tr("art_studio.preset.cd_disc", "CD / Disc (1000 × 1000)"),
            "box3d_v": tr("art_studio.preset.box3d_v", "3D Box Vertical (900 × 1260)"),
            "box3d_h": tr("art_studio.preset.box3d_h", "3D Box Horizontal (1260 × 900)"),
            "cartridge": tr("art_studio.preset.cartridge", "Cartridge (800 × 900)"),
            "wheel_logo": tr("art_studio.preset.wheel_logo", "Wheel Logo (800 × 350)"),
            "bezel_fhd": tr("art_studio.preset.bezel_fhd", "Full HD Bezel (1920 × 1080)"),
            "flyer_poster": tr("art_studio.preset.flyer_poster", "Flyer / Poster (1080 × 1520)"),
        }
        for pkey, pw, ph in CANVAS_PRESETS:
            self.cb_canvas_preset.addItem(preset_labels.get(pkey, f"{pw} × {ph}"), (pw, ph))
        self.cb_canvas_preset.currentIndexChanged.connect(self._on_canvas_preset_chosen)
        form_tpl.addRow(tr("art_studio.lbl_preset", "Preset:"), self.cb_canvas_preset)

        row_res = QHBoxLayout()
        self.sp_canvas_w = QSpinBox()
        self.sp_canvas_w.setRange(32, 8192)
        self.sp_canvas_w.setSingleStep(10)
        self.sp_canvas_w.setSuffix(" px")
        self.sp_canvas_w.editingFinished.connect(self._on_canvas_size_edited)
        self.sp_canvas_h = QSpinBox()
        self.sp_canvas_h.setRange(32, 8192)
        self.sp_canvas_h.setSingleStep(10)
        self.sp_canvas_h.setSuffix(" px")
        self.sp_canvas_h.editingFinished.connect(self._on_canvas_size_edited)
        row_res.addWidget(self.sp_canvas_w, 1)
        row_res.addWidget(QLabel("×"))
        row_res.addWidget(self.sp_canvas_h, 1)
        form_tpl.addRow(tr("art_studio.lbl_size", "Size:"), row_res)

        row_bg = QHBoxLayout()
        self.btn_bg_color = QPushButton(tr("art_studio.bg_transparent", "Transparent"))
        self.btn_bg_color.clicked.connect(self._on_pick_canvas_bg_color)
        self.btn_bg_clear = QPushButton("✕")
        self.btn_bg_clear.setFixedWidth(28)
        self.btn_bg_clear.setToolTip(tr("art_studio.bg_clear_tip", "Restore transparent background"))
        self.btn_bg_clear.clicked.connect(self._on_clear_canvas_bg_color)
        row_bg.addWidget(self.btn_bg_color, 1)
        row_bg.addWidget(self.btn_bg_clear)
        form_tpl.addRow(tr("art_studio.lbl_bg", "Background:"), row_bg)

        self.chk_auto_trim = QCheckBox(tr("art_studio.chk_auto_trim", "✂️ Auto-Trim transparent margins on export"))
        self.chk_auto_trim.toggled.connect(self._apply_tpl_props)
        form_tpl.addRow("", self.chk_auto_trim)

        row_tpl_fx = QHBoxLayout()
        self.cb_tpl_blend = QComboBox()
        self.cb_tpl_blend.addItems(list(VALID_BLEND_MODES))
        self.cb_tpl_blend.currentTextChanged.connect(self._apply_tpl_props)
        self.sp_tpl_opacity = QDoubleSpinBox()
        self.sp_tpl_opacity.setRange(0.0, 1.0)
        self.sp_tpl_opacity.setSingleStep(0.05)
        self.sp_tpl_opacity.setValue(1.0)
        self.sp_tpl_opacity.valueChanged.connect(self._apply_tpl_props)
        row_tpl_fx.addWidget(self.cb_tpl_blend, 1)
        row_tpl_fx.addWidget(self.sp_tpl_opacity)
        form_tpl.addRow(tr("art_studio.lbl_tpl_blend", "Base PNG:"), row_tpl_fx)

        right_lay.addWidget(self.grp_tpl)

        # 2. Pila de Capas Estilo Photoshop + Sub-pestañas de Propiedades
        self.grp_slots = QGroupBox(tr("art_studio.grp_layers", "Layers (Top = Front)"))
        slots_lay = QVBoxLayout(self.grp_slots)
        slots_lay.setSpacing(6)

        self.slot_list = QListWidget()
        self.slot_list.setMinimumHeight(125)
        self.slot_list.setMaximumHeight(175)
        self.slot_list.setStyleSheet(
            "QListWidget::item { padding: 1px; border: none; } "
            "QListWidget::item:selected { background: rgba(56, 189, 248, 50); border: none; border-radius: 4px; }"
        )
        self.slot_list.currentRowChanged.connect(self._on_slot_row_changed)
        slots_lay.addWidget(self.slot_list)

        row_layer_order = QHBoxLayout()
        btn_layer_up = QPushButton(tr("art_studio.layer_up", "⬆ Move Up"))
        btn_layer_up.clicked.connect(lambda: self._move_layer(-1))
        btn_layer_down = QPushButton(tr("art_studio.layer_down", "⬇ Move Down"))
        btn_layer_down.clicked.connect(lambda: self._move_layer(1))
        row_layer_order.addWidget(btn_layer_up)
        row_layer_order.addWidget(btn_layer_down)
        slots_lay.addLayout(row_layer_order)

        # Sub-pestañas para Geometría/Texto vs Estilos/Color
        self.prop_tabs = QTabWidget()
        self.prop_tabs.addTab(self._build_layer_geom_subtab(), tr("art_studio.subtab.geom", "📐 Layer & Geometry"))
        self.prop_tabs.addTab(self._build_layer_fx_subtab(), tr("art_studio.subtab.fx", "✨ Styles & Color"))
        slots_lay.addWidget(self.prop_tabs)

        right_lay.addWidget(self.grp_slots)
        right_lay.addStretch(1)

        right_scroll.setWidget(right)

        splitter.addWidget(left_scroll)
        splitter.addWidget(center)
        splitter.addWidget(right_scroll)
        splitter.setStretchFactor(0, 0)
        splitter.setStretchFactor(1, 1)
        splitter.setStretchFactor(2, 0)
        splitter.setSizes([230, 560, 340])
        return tab

    def _build_layer_geom_subtab(self) -> QWidget:
        page = QWidget()
        lay = QVBoxLayout(page)
        lay.setContentsMargins(6, 8, 6, 6)
        lay.setSpacing(6)

        form_slot = QFormLayout()
        form_slot.setSpacing(5)
        self.ed_slot_name = QLineEdit()
        self.ed_slot_name.editingFinished.connect(self._apply_slot_props)

        row_blend_op = QHBoxLayout()
        self.cb_slot_blend = QComboBox()
        self.cb_slot_blend.addItems(list(VALID_BLEND_MODES))
        self.cb_slot_blend.currentTextChanged.connect(self._apply_slot_props)
        self.sp_slot_opacity = QDoubleSpinBox()
        self.sp_slot_opacity.setRange(0.0, 1.0)
        self.sp_slot_opacity.setSingleStep(0.05)
        self.sp_slot_opacity.setValue(1.0)
        self.sp_slot_opacity.valueChanged.connect(self._apply_slot_props)
        row_blend_op.addWidget(self.cb_slot_blend, 1)
        row_blend_op.addWidget(self.sp_slot_opacity)

        self.cb_slot_binding = QComboBox()
        for bkey, i18n_k, fb in _MEDIA_BINDING_KEYS:
            self.cb_slot_binding.addItem(tr(i18n_k, fb), bkey)
        self.cb_slot_binding.currentIndexChanged.connect(self._apply_slot_props)

        self.chk_tpl_alpha = QCheckBox(tr("art_studio.chk_alpha_mask", "Clip to base template alpha"))
        self.chk_tpl_alpha.toggled.connect(self._apply_slot_props)

        form_slot.addRow(tr("art_studio.lbl_zone_name", "Layer name:"), self.ed_slot_name)
        form_slot.addRow(tr("art_studio.lbl_blend_op", "Blend / Op.:"), row_blend_op)
        form_slot.addRow(tr("art_studio.lbl_default_bind", "Batch source:"), self.cb_slot_binding)
        form_slot.addRow("", self.chk_tpl_alpha)
        lay.addLayout(form_slot)

        # Grupo de Reencuadre Interno (activo para vector, disc y sticker)
        self.inner_frame_group = QGroupBox(tr("art_studio.grp_inner_frame", "Inner Image Framing"))
        if_form = QFormLayout(self.inner_frame_group)
        if_form.setSpacing(4)

        row_fit_zoom = QHBoxLayout()
        self.cb_slot_fit = QComboBox()
        self.cb_slot_fit.addItems(list(VALID_FIT_MODES))
        self.cb_slot_fit.currentTextChanged.connect(self._apply_slot_inner_framing)
        self.sp_slot_zoom = QDoubleSpinBox()
        self.sp_slot_zoom.setRange(0.1, 8.0)
        self.sp_slot_zoom.setSingleStep(0.05)
        self.sp_slot_zoom.setValue(1.0)
        self.sp_slot_zoom.setSuffix("×")
        self.sp_slot_zoom.valueChanged.connect(self._apply_slot_inner_framing)
        row_fit_zoom.addWidget(self.cb_slot_fit, 1)
        row_fit_zoom.addWidget(self.sp_slot_zoom)
        if_form.addRow(tr("art_studio.lbl_fit_zoom", "Fit / Zoom:"), row_fit_zoom)

        row_off = QHBoxLayout()
        self.sp_slot_off_x = QDoubleSpinBox()
        self.sp_slot_off_x.setRange(-4000.0, 4000.0)
        self.sp_slot_off_x.setSingleStep(2.0)
        self.sp_slot_off_x.setDecimals(1)
        self.sp_slot_off_x.valueChanged.connect(self._apply_slot_inner_framing)
        self.sp_slot_off_y = QDoubleSpinBox()
        self.sp_slot_off_y.setRange(-4000.0, 4000.0)
        self.sp_slot_off_y.setSingleStep(2.0)
        self.sp_slot_off_y.setDecimals(1)
        self.sp_slot_off_y.valueChanged.connect(self._apply_slot_inner_framing)
        row_off.addWidget(self.sp_slot_off_x, 1)
        row_off.addWidget(self.sp_slot_off_y, 1)
        if_form.addRow(tr("art_studio.lbl_offset_xy", "Offset X / Y:"), row_off)

        row_irot = QHBoxLayout()
        self.sp_slot_irot = QDoubleSpinBox()
        self.sp_slot_irot.setRange(-180.0, 180.0)
        self.sp_slot_irot.setSingleStep(1.0)
        self.sp_slot_irot.setDecimals(1)
        self.sp_slot_irot.setSuffix("°")
        self.sp_slot_irot.valueChanged.connect(self._apply_slot_inner_framing)
        btn_reset_inner = QPushButton(tr("art_studio.btn_reset_inner", "↺ Center"))
        btn_reset_inner.clicked.connect(self._on_reset_slot_inner_framing)
        row_irot.addWidget(self.sp_slot_irot, 1)
        row_irot.addWidget(btn_reset_inner)
        if_form.addRow(tr("art_studio.lbl_inner_rot", "Inner Rot.:"), row_irot)

        self.btn_load_sample_img = QPushButton(tr("art_studio.btn_sample_img", "🖼️ Choose Image..."))
        self.btn_load_sample_img.clicked.connect(lambda: self._on_load_slot_image(self.canvas))
        if_form.addRow("", self.btn_load_sample_img)
        lay.addWidget(self.inner_frame_group)

        # Controles exactos de Disco
        self.disc_props_widget = QGroupBox(tr("art_studio.grp_disc_geom", "Disc Geometry"))
        disc_form = QFormLayout(self.disc_props_widget)
        row_dc = QHBoxLayout()
        self.sp_disc_cx = QDoubleSpinBox()
        self.sp_disc_cx.setRange(-4000.0, 8192.0)
        self.sp_disc_cx.setDecimals(1)
        self.sp_disc_cx.valueChanged.connect(self._on_disc_geom_changed)
        self.sp_disc_cy = QDoubleSpinBox()
        self.sp_disc_cy.setRange(-4000.0, 8192.0)
        self.sp_disc_cy.setDecimals(1)
        self.sp_disc_cy.valueChanged.connect(self._on_disc_geom_changed)
        row_dc.addWidget(self.sp_disc_cx, 1)
        row_dc.addWidget(self.sp_disc_cy, 1)
        disc_form.addRow(tr("art_studio.lbl_disc_center", "Center X / Y:"), row_dc)

        row_dr = QHBoxLayout()
        self.sp_disc_rout = QDoubleSpinBox()
        self.sp_disc_rout.setRange(10.0, 4096.0)
        self.sp_disc_rout.setDecimals(1)
        self.sp_disc_rout.setSuffix(" px")
        self.sp_disc_rout.valueChanged.connect(self._on_disc_geom_changed)
        self.sp_disc_rin = QDoubleSpinBox()
        self.sp_disc_rin.setRange(0.0, 4096.0)
        self.sp_disc_rin.setDecimals(1)
        self.sp_disc_rin.setSuffix(" px")
        self.sp_disc_rin.valueChanged.connect(self._on_disc_geom_changed)
        row_dr.addWidget(self.sp_disc_rout, 1)
        row_dr.addWidget(self.sp_disc_rin, 1)
        disc_form.addRow(tr("art_studio.lbl_disc_radii", "Outer / Hole R:"), row_dr)
        lay.addWidget(self.disc_props_widget)

        # Controles de Texto Artístico / Dinámico
        self.text_props_widget = QGroupBox(tr("art_studio.grp_text", "Typography & Metadata"))
        tx_lay = QVBoxLayout(self.text_props_widget)
        tx_lay.setSpacing(5)

        self.ed_text_content = QLineEdit()
        self.ed_text_content.setPlaceholderText("{title}")
        self.ed_text_content.textChanged.connect(self._on_text_props_changed)
        tx_lay.addWidget(self.ed_text_content)

        self.cb_text_vars = QComboBox()
        self.cb_text_vars.addItem(tr("art_studio.insert_var", "＋ Insert dynamic variable…"), "")
        for tok, desc in (
            ("{title}", "{title}"),
            ("{year}", "{year}"),
            ("{manufacturer}", "{manufacturer}"),
            ("{genre}", "{genre}"),
            ("{players}", "{players}"),
            ("{rom_name}", "{rom_name}"),
        ):
            self.cb_text_vars.addItem(desc, tok)
        self.cb_text_vars.activated.connect(self._on_insert_text_var)
        tx_lay.addWidget(self.cb_text_vars)

        row_font = QHBoxLayout()
        self.cb_font_family = QComboBox()
        self.cb_font_family.addItems(QFontDatabase.families())
        self.cb_font_family.currentTextChanged.connect(self._on_text_props_changed)
        btn_pick_ttf = QPushButton("📂")
        btn_pick_ttf.setFixedWidth(30)
        btn_pick_ttf.setToolTip(tr("art_studio.pick_font_tip", "Load custom .ttf / .otf font file"))
        btn_pick_ttf.clicked.connect(self._on_pick_custom_font)
        row_font.addWidget(self.cb_font_family, 1)
        row_font.addWidget(btn_pick_ttf)
        tx_lay.addLayout(row_font)

        row_fstyle = QHBoxLayout()
        self.sp_font_size = QSpinBox()
        self.sp_font_size.setRange(8, 500)
        self.sp_font_size.setValue(64)
        self.sp_font_size.setSuffix(" px")
        self.sp_font_size.valueChanged.connect(self._on_text_props_changed)
        self.chk_font_bold = QCheckBox("B")
        self.chk_font_bold.setStyleSheet("font-weight: bold;")
        self.chk_font_bold.toggled.connect(self._on_text_props_changed)
        self.chk_font_italic = QCheckBox("I")
        self.chk_font_italic.setStyleSheet("font-style: italic;")
        self.chk_font_italic.toggled.connect(self._on_text_props_changed)
        self.cb_text_align = QComboBox()
        self.cb_text_align.addItem(tr("art_studio.align_left", "Left"), "left")
        self.cb_text_align.addItem(tr("art_studio.align_center", "Center"), "center")
        self.cb_text_align.addItem(tr("art_studio.align_right", "Right"), "right")
        self.cb_text_align.currentIndexChanged.connect(self._on_text_props_changed)
        row_fstyle.addWidget(self.sp_font_size, 1)
        row_fstyle.addWidget(self.chk_font_bold)
        row_fstyle.addWidget(self.chk_font_italic)
        row_fstyle.addWidget(self.cb_text_align)
        tx_lay.addLayout(row_fstyle)

        row_tcol = QHBoxLayout()
        self.btn_text_color = QPushButton("#FFFFFF")
        self.btn_text_color.clicked.connect(lambda: self._pick_slot_color("text_color", self.btn_text_color))
        self.chk_text_grad = QCheckBox(tr("art_studio.chk_gradient", "Gradient"))
        self.chk_text_grad.toggled.connect(self._on_text_props_changed)
        self.btn_text_color2 = QPushButton("#38BDF8")
        self.btn_text_color2.clicked.connect(lambda: self._pick_slot_color("text_color2", self.btn_text_color2))
        row_tcol.addWidget(self.btn_text_color, 1)
        row_tcol.addWidget(self.chk_text_grad)
        row_tcol.addWidget(self.btn_text_color2, 1)
        tx_lay.addLayout(row_tcol)

        row_tout = QHBoxLayout()
        row_tout.addWidget(QLabel(tr("art_studio.lbl_text_outline", "Outline:")))
        self.sp_text_outline_w = QDoubleSpinBox()
        self.sp_text_outline_w.setRange(0.0, 60.0)
        self.sp_text_outline_w.setSingleStep(0.5)
        self.sp_text_outline_w.setSuffix(" px")
        self.sp_text_outline_w.valueChanged.connect(self._on_text_props_changed)
        self.btn_text_outline_color = QPushButton("#0F172A")
        self.btn_text_outline_color.clicked.connect(
            lambda: self._pick_slot_color("text_outline_color", self.btn_text_outline_color)
        )
        row_tout.addWidget(self.sp_text_outline_w)
        row_tout.addWidget(self.btn_text_outline_color, 1)
        tx_lay.addLayout(row_tout)
        lay.addWidget(self.text_props_widget)

        # Controles de Esquinas y Redondeo (Vector / Sticker / Texto)
        self.vec_props_widget = QGroupBox(tr("art_studio.grp_corners", "Corners & Rounding"))
        vec_lay = QVBoxLayout(self.vec_props_widget)
        vec_lay.setContentsMargins(8, 6, 8, 8)
        vec_lay.setSpacing(6)

        row_vxy = QHBoxLayout()
        row_vxy.addWidget(QLabel(tr("art_studio.lbl_vertex_xy", "Corner X/Y:")))
        self.sp_vertex_x = QDoubleSpinBox()
        self.sp_vertex_x.setRange(-4000.0, 8192.0)
        self.sp_vertex_x.setDecimals(1)
        self.sp_vertex_x.valueChanged.connect(self._on_selected_vertex_xy_edited)
        self.sp_vertex_y = QDoubleSpinBox()
        self.sp_vertex_y.setRange(-4000.0, 8192.0)
        self.sp_vertex_y.setDecimals(1)
        self.sp_vertex_y.valueChanged.connect(self._on_selected_vertex_xy_edited)
        row_vxy.addWidget(self.sp_vertex_x, 1)
        row_vxy.addWidget(self.sp_vertex_y, 1)
        vec_lay.addLayout(row_vxy)

        form_vec_top = QFormLayout()
        form_vec_top.setContentsMargins(0, 0, 0, 0)
        self.sp_vertex_count = QSpinBox()
        self.sp_vertex_count.setRange(3, 64)
        self.sp_vertex_count.setValue(4)
        self.sp_vertex_count.valueChanged.connect(self._on_vertex_count_changed)
        form_vec_top.addRow(tr("art_studio.lbl_corners_cnt", "Corners:"), self.sp_vertex_count)

        self.sp_corner_radius = QDoubleSpinBox()
        self.sp_corner_radius.setRange(0.0, 1000.0)
        self.sp_corner_radius.setSingleStep(2.0)
        self.sp_corner_radius.setDecimals(1)
        self.sp_corner_radius.setSuffix(" px")
        self.sp_corner_radius.valueChanged.connect(self._on_corner_radius_changed)
        form_vec_top.addRow(tr("art_studio.lbl_rounding", "Rounding:"), self.sp_corner_radius)
        vec_lay.addLayout(form_vec_top)

        self.chk_uniform_corners = QCheckBox(tr("art_studio.chk_uniform_corners", "Uniform radius on all corners"))
        self.chk_uniform_corners.setChecked(True)
        self.chk_uniform_corners.toggled.connect(self._on_uniform_corners_toggled)
        vec_lay.addWidget(self.chk_uniform_corners)

        self.corner_sel_widget = QWidget()
        csel_lay = QVBoxLayout(self.corner_sel_widget)
        csel_lay.setContentsMargins(0, 4, 0, 2)
        csel_lay.setSpacing(6)

        self.lbl_corner_target = QLabel("")
        self.lbl_corner_target.setWordWrap(True)
        self.lbl_corner_target.setStyleSheet("font-size: 11px; color: #94a3b8;")
        csel_lay.addWidget(self.lbl_corner_target)

        csel_btns = QHBoxLayout()
        csel_btns.setSpacing(6)
        btn_sel_all = QPushButton(tr("art_studio.btn_sel_all_corners", "Select all"))
        btn_sel_all.setMinimumHeight(25)
        btn_sel_all.setStyleSheet("padding: 2px 8px; font-size: 11px;")
        btn_sel_all.clicked.connect(self._on_select_all_corners)
        btn_sel_none = QPushButton(tr("art_studio.btn_clear_corners", "Clear"))
        btn_sel_none.setMinimumHeight(25)
        btn_sel_none.setStyleSheet("padding: 2px 8px; font-size: 11px;")
        btn_sel_none.clicked.connect(self._on_select_no_corners)
        csel_btns.addWidget(btn_sel_all, 1)
        csel_btns.addWidget(btn_sel_none, 1)
        csel_lay.addLayout(csel_btns)

        self.corner_chips_host = QWidget()
        self.corner_chips_grid = QGridLayout(self.corner_chips_host)
        self.corner_chips_grid.setContentsMargins(0, 2, 0, 2)
        self.corner_chips_grid.setSpacing(5)
        csel_lay.addWidget(self.corner_chips_host)

        vec_lay.addWidget(self.corner_sel_widget)
        lay.addWidget(self.vec_props_widget)
        lay.addStretch(1)
        return page

    def _build_layer_fx_subtab(self) -> QWidget:
        page = QWidget()
        lay = QVBoxLayout(page)
        lay.setContentsMargins(6, 8, 6, 6)
        lay.setSpacing(7)

        # 1. Sombra Paralela (Drop Shadow)
        grp_sh = QGroupBox(tr("art_studio.fx.grp_shadow", "🌑 Drop Shadow"))
        sh_form = QFormLayout(grp_sh)
        sh_form.setSpacing(4)
        self.chk_shadow = QCheckBox(tr("art_studio.fx.enable_shadow", "Enable Drop Shadow"))
        self.chk_shadow.toggled.connect(self._on_fx_props_changed)
        sh_form.addRow("", self.chk_shadow)

        row_sh_col = QHBoxLayout()
        self.btn_shadow_color = QPushButton("#000000")
        self.btn_shadow_color.clicked.connect(lambda: self._pick_slot_color("shadow_color", self.btn_shadow_color))
        self.sp_shadow_opacity = QDoubleSpinBox()
        self.sp_shadow_opacity.setRange(0.0, 1.0)
        self.sp_shadow_opacity.setSingleStep(0.05)
        self.sp_shadow_opacity.valueChanged.connect(self._on_fx_props_changed)
        row_sh_col.addWidget(self.btn_shadow_color, 1)
        row_sh_col.addWidget(self.sp_shadow_opacity)
        sh_form.addRow(tr("art_studio.fx.color_op", "Color / Op.:"), row_sh_col)

        row_sh_off = QHBoxLayout()
        self.sp_shadow_ox = QDoubleSpinBox()
        self.sp_shadow_ox.setRange(-300.0, 300.0)
        self.sp_shadow_ox.setDecimals(1)
        self.sp_shadow_ox.valueChanged.connect(self._on_fx_props_changed)
        self.sp_shadow_oy = QDoubleSpinBox()
        self.sp_shadow_oy.setRange(-300.0, 300.0)
        self.sp_shadow_oy.setDecimals(1)
        self.sp_shadow_oy.valueChanged.connect(self._on_fx_props_changed)
        row_sh_off.addWidget(self.sp_shadow_ox, 1)
        row_sh_off.addWidget(self.sp_shadow_oy, 1)
        sh_form.addRow(tr("art_studio.fx.offset_xy", "Offset X / Y:"), row_sh_off)

        self.sp_shadow_blur = QDoubleSpinBox()
        self.sp_shadow_blur.setRange(0.0, 120.0)
        self.sp_shadow_blur.setSingleStep(1.0)
        self.sp_shadow_blur.setSuffix(" px")
        self.sp_shadow_blur.valueChanged.connect(self._on_fx_props_changed)
        sh_form.addRow(tr("art_studio.fx.blur", "Blur:"), self.sp_shadow_blur)
        lay.addWidget(grp_sh)

        # 2. Trazo Exterior (Stroke)
        grp_st = QGroupBox(tr("art_studio.fx.grp_stroke", "✒️ Outer Stroke / Outline"))
        st_form = QFormLayout(grp_st)
        st_form.setSpacing(4)
        self.chk_stroke = QCheckBox(tr("art_studio.fx.enable_stroke", "Enable Outer Stroke"))
        self.chk_stroke.toggled.connect(self._on_fx_props_changed)
        st_form.addRow("", self.chk_stroke)

        row_st = QHBoxLayout()
        self.btn_stroke_color = QPushButton("#FFFFFF")
        self.btn_stroke_color.clicked.connect(lambda: self._pick_slot_color("stroke_color", self.btn_stroke_color))
        self.sp_stroke_width = QDoubleSpinBox()
        self.sp_stroke_width.setRange(0.5, 80.0)
        self.sp_stroke_width.setSingleStep(0.5)
        self.sp_stroke_width.setSuffix(" px")
        self.sp_stroke_width.valueChanged.connect(self._on_fx_props_changed)
        self.sp_stroke_opacity = QDoubleSpinBox()
        self.sp_stroke_opacity.setRange(0.0, 1.0)
        self.sp_stroke_opacity.setSingleStep(0.05)
        self.sp_stroke_opacity.valueChanged.connect(self._on_fx_props_changed)
        row_st.addWidget(self.btn_stroke_color, 1)
        row_st.addWidget(self.sp_stroke_width)
        row_st.addWidget(self.sp_stroke_opacity)
        st_form.addRow(tr("art_studio.fx.stroke_cfg", "Color/W/Op:"), row_st)
        lay.addWidget(grp_st)

        # 3. Resplandor Exterior (Outer Glow)
        grp_gl = QGroupBox(tr("art_studio.fx.grp_glow", "🌟 Outer Glow"))
        gl_form = QFormLayout(grp_gl)
        gl_form.setSpacing(4)
        self.chk_glow = QCheckBox(tr("art_studio.fx.enable_glow", "Enable Outer Glow"))
        self.chk_glow.toggled.connect(self._on_fx_props_changed)
        gl_form.addRow("", self.chk_glow)

        self.btn_glow_color = QPushButton("#38BDF8")
        self.btn_glow_color.setStyleSheet(_color_btn_style("#38BDF8"))
        self.btn_glow_color.clicked.connect(lambda: self._pick_slot_color("glow_color", self.btn_glow_color))
        gl_form.addRow(tr("art_studio.fx.glow_color", "Color:"), self.btn_glow_color)

        self.sl_glow_blur = _GlowSliderRow(1.0, 150.0, 24.0, suffix=" px", scale=1.0)
        self.sl_glow_blur.value_changed.connect(self._on_fx_props_changed)
        gl_form.addRow(tr("art_studio.fx.glow_size", "Size:"), self.sl_glow_blur)

        self.sl_glow_choke = _GlowSliderRow(0.0, 1.0, 0.35, suffix="%", scale=100.0)
        self.sl_glow_choke.value_changed.connect(self._on_fx_props_changed)
        gl_form.addRow(tr("art_studio.fx.glow_choke", "Intensity:"), self.sl_glow_choke)

        self.sl_glow_opacity = _GlowSliderRow(0.0, 1.0, 0.85, suffix="%", scale=100.0)
        self.sl_glow_opacity.value_changed.connect(self._on_fx_props_changed)
        gl_form.addRow(tr("art_studio.fx.glow_opacity", "Opacity:"), self.sl_glow_opacity)
        lay.addWidget(grp_gl)

        # 3b. Resplandor Interno (Inner Glow estilo Photoshop)
        grp_igl = QGroupBox(tr("art_studio.fx.grp_inner_glow", "💫 Inner Glow"))
        igl_form = QFormLayout(grp_igl)
        igl_form.setSpacing(4)
        self.chk_inner_glow = QCheckBox(tr("art_studio.fx.enable_inner_glow", "Enable Inner Glow"))
        self.chk_inner_glow.toggled.connect(self._on_fx_props_changed)
        igl_form.addRow("", self.chk_inner_glow)

        self.btn_inner_glow_color = QPushButton("#000000")
        self.btn_inner_glow_color.setStyleSheet(_color_btn_style("#000000"))
        self.btn_inner_glow_color.clicked.connect(
            lambda: self._pick_slot_color("inner_glow_color", self.btn_inner_glow_color)
        )
        igl_form.addRow(tr("art_studio.fx.glow_color", "Color:"), self.btn_inner_glow_color)

        self.sl_inner_glow_blur = _GlowSliderRow(1.0, 150.0, 24.0, suffix=" px", scale=1.0)
        self.sl_inner_glow_blur.value_changed.connect(self._on_fx_props_changed)
        igl_form.addRow(tr("art_studio.fx.glow_size", "Size:"), self.sl_inner_glow_blur)

        self.sl_inner_glow_choke = _GlowSliderRow(0.0, 1.0, 0.35, suffix="%", scale=100.0)
        self.sl_inner_glow_choke.value_changed.connect(self._on_fx_props_changed)
        igl_form.addRow(tr("art_studio.fx.glow_choke", "Intensity:"), self.sl_inner_glow_choke)

        self.sl_inner_glow_opacity = _GlowSliderRow(0.0, 1.0, 0.85, suffix="%", scale=100.0)
        self.sl_inner_glow_opacity.value_changed.connect(self._on_fx_props_changed)
        igl_form.addRow(tr("art_studio.fx.glow_opacity", "Opacity:"), self.sl_inner_glow_opacity)

        self.cb_inner_glow_blend = QComboBox()
        self.cb_inner_glow_blend.addItems(list(VALID_BLEND_MODES))
        self.cb_inner_glow_blend.setCurrentText("normal")
        self.cb_inner_glow_blend.currentTextChanged.connect(self._on_fx_props_changed)
        igl_form.addRow(tr("art_studio.fx.glow_blend", "Blend mode:"), self.cb_inner_glow_blend)
        lay.addWidget(grp_igl)

        # 4. Ajustes de Color y Desenfoque
        self.grp_color_adj = QGroupBox(tr("art_studio.fx.grp_adjust", "🎚 Color & Blur Adjustments"))
        adj_form = QFormLayout(self.grp_color_adj)
        adj_form.setSpacing(4)

        self.sp_adj_bright = QDoubleSpinBox()
        self.sp_adj_bright.setRange(-100.0, 100.0)
        self.sp_adj_bright.setSingleStep(5.0)
        self.sp_adj_bright.valueChanged.connect(self._on_fx_props_changed)
        adj_form.addRow(tr("art_studio.fx.brightness", "Brightness:"), self.sp_adj_bright)

        self.sp_adj_contrast = QDoubleSpinBox()
        self.sp_adj_contrast.setRange(-100.0, 100.0)
        self.sp_adj_contrast.setSingleStep(5.0)
        self.sp_adj_contrast.valueChanged.connect(self._on_fx_props_changed)
        adj_form.addRow(tr("art_studio.fx.contrast", "Contrast:"), self.sp_adj_contrast)

        self.sp_adj_sat = QDoubleSpinBox()
        self.sp_adj_sat.setRange(-100.0, 100.0)
        self.sp_adj_sat.setSingleStep(5.0)
        self.sp_adj_sat.valueChanged.connect(self._on_fx_props_changed)
        adj_form.addRow(tr("art_studio.fx.saturation", "Saturation:"), self.sp_adj_sat)

        self.sp_adj_blur = QDoubleSpinBox()
        self.sp_adj_blur.setRange(0.0, 60.0)
        self.sp_adj_blur.setSingleStep(1.0)
        self.sp_adj_blur.setSuffix(" px")
        self.sp_adj_blur.valueChanged.connect(self._on_fx_props_changed)
        adj_form.addRow(tr("art_studio.fx.image_blur", "Image Blur:"), self.sp_adj_blur)

        btn_reset_adj = QPushButton(tr("art_studio.fx.reset_adjust", "↺ Reset Adjustments"))
        btn_reset_adj.clicked.connect(self._on_reset_color_adjustments)
        adj_form.addRow("", btn_reset_adj)
        lay.addWidget(self.grp_color_adj)

        lay.addStretch(1)
        return page

    # ------------------------------------------------------------------
    # Pestaña 2: Generar Media (Individual + Lote)
    # ------------------------------------------------------------------
    def _build_generate_tab(self) -> QWidget:
        tab = QWidget()
        lay = QHBoxLayout(tab)
        lay.setContentsMargins(4, 4, 4, 4)

        splitter = QSplitter(Qt.Orientation.Horizontal, tab)
        splitter.setChildrenCollapsible(False)
        lay.addWidget(splitter)

        # Izquierda: Selector de Templates guardados
        left = QWidget()
        left.setMinimumWidth(190)
        left.setMaximumWidth(275)
        left_lay = QVBoxLayout(left)
        left_lay.setContentsMargins(4, 4, 4, 4)
        left_lay.setSpacing(6)
        left_lay.addWidget(QLabel(f"<b>{tr('art_studio.gen.choose_tpl', 'Choose Template')}</b>"))
        self.gen_tpl_list = _TemplateTreeWidget(allow_drag=False)
        self.gen_tpl_list.itemClicked.connect(self._on_gen_select_template)
        left_lay.addWidget(self.gen_tpl_list, 1)

        # Centro: Vista previa interactiva
        center = QWidget()
        center.setMinimumWidth(260)
        center_lay = QVBoxLayout(center)
        center_lay.setContentsMargins(0, 0, 0, 0)
        center_lay.setSpacing(6)

        tb = _FlowLayout(margin=2, h_spacing=5, v_spacing=4)
        btn_z_out = QPushButton("−")
        btn_z_out.setFixedWidth(28)
        btn_z_out.clicked.connect(lambda: self.gen_canvas.set_zoom(self.gen_canvas._zoom / 1.2))
        btn_fit = QPushButton(tr("art_studio.btn_fit", "Fit"))
        btn_fit.clicked.connect(lambda: self.gen_canvas.fit_to_view())
        btn_z_in = QPushButton("+")
        btn_z_in.setFixedWidth(28)
        btn_z_in.clicked.connect(lambda: self.gen_canvas.set_zoom(self.gen_canvas._zoom * 1.2))
        for w in (btn_z_out, btn_fit, btn_z_in):
            tb.addWidget(w)

        center_lay.addLayout(tb)

        self.gen_canvas = ArtStudioCanvas()
        self.gen_canvas.edit_mode = False
        self.gen_canvas.slot_selected.connect(lambda _: self._sync_gen_inspector())
        self.gen_canvas.slot_modified.connect(lambda _: self._sync_gen_subimg_controls())
        self.gen_canvas.image_dropped_on_slot.connect(lambda *_: self._sync_gen_inspector())
        center_lay.addWidget(self.gen_canvas, 1)

        lbl_hint = QLabel(tr("art_studio.gen.drag_hint", "Drag inside a zone to pan · Ctrl+Wheel to zoom"))
        lbl_hint.setStyleSheet("color: #94a3b8; font-size: 11px; padding: 2px 4px;")
        lbl_hint.setWordWrap(True)
        lbl_hint.setSizePolicy(QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Preferred)
        center_lay.addWidget(lbl_hint)

        # Derecha: Reencuadre Multi-Imagen por Vector y Exportación
        right_scroll = QScrollArea()
        right_scroll.setWidgetResizable(True)
        right_scroll.setFrameShape(QFrame.Shape.NoFrame)
        right_scroll.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAsNeeded)
        right_scroll.setMinimumWidth(320)

        right = QWidget()
        right_lay = QVBoxLayout(right)
        right_lay.setContentsMargins(4, 4, 8, 8)
        right_lay.setSpacing(8)

        # 1. Reencuadre y Pila de Imágenes de la Zona Seleccionada
        grp_gen_slots = QGroupBox(tr("art_studio.gen.grp_framing", "1. Active Zone Framing"))
        gen_slots_lay = QVBoxLayout(grp_gen_slots)
        gen_slots_lay.setSpacing(6)

        lbl_zones = QLabel(tr("art_studio.gen.lbl_zones", "Template Zones:"))
        lbl_zones.setStyleSheet("color: #94a3b8; font-size: 11px; font-weight: bold;")
        gen_slots_lay.addWidget(lbl_zones)

        self.gen_slot_list = QListWidget()
        self.gen_slot_list.setMaximumHeight(82)
        self.gen_slot_list.currentRowChanged.connect(self._on_gen_slot_row_changed)
        gen_slots_lay.addWidget(self.gen_slot_list)

        lbl_stack = QLabel(tr("art_studio.gen.lbl_zone_imgs", "Images in Zone (Top = Front):"))
        lbl_stack.setStyleSheet("color: #94a3b8; font-size: 11px; font-weight: bold;")
        gen_slots_lay.addWidget(lbl_stack)

        row_sub_btns = QHBoxLayout()
        row_sub_btns.setSpacing(4)
        self.btn_gen_add_img = QPushButton(tr("art_studio.gen.btn_add_subimg", "＋ Add Image..."))
        self.btn_gen_add_img.setToolTip(tr("art_studio.gen.tip_add_subimg", "Overlay a new image inside this same vector/disc"))
        self.btn_gen_add_img.clicked.connect(self._on_gen_add_sub_images)

        self.btn_gen_replace_img = QPushButton(tr("art_studio.gen.btn_replace_subimg", "🔄 Replace..."))
        self.btn_gen_replace_img.setToolTip(tr("art_studio.gen.tip_replace_subimg", "Replace only the selected image in this zone"))
        self.btn_gen_replace_img.clicked.connect(self._on_gen_replace_sub_image)

        self.btn_gen_sub_up = QPushButton("▲")
        self.btn_gen_sub_up.setFixedWidth(28)
        self.btn_gen_sub_up.setStyleSheet("padding: 2px 0px;")
        self.btn_gen_sub_up.setToolTip(tr("art_studio.gen.tip_sub_up", "Move image forward (on top)"))
        self.btn_gen_sub_up.clicked.connect(lambda: self._move_gen_sub_image(-1))

        self.btn_gen_sub_down = QPushButton("▼")
        self.btn_gen_sub_down.setFixedWidth(28)
        self.btn_gen_sub_down.setStyleSheet("padding: 2px 0px;")
        self.btn_gen_sub_down.setToolTip(tr("art_studio.gen.tip_sub_down", "Move image backward (underneath)"))
        self.btn_gen_sub_down.clicked.connect(lambda: self._move_gen_sub_image(1))

        row_sub_btns.addWidget(self.btn_gen_add_img, 1)
        row_sub_btns.addWidget(self.btn_gen_replace_img, 1)
        row_sub_btns.addWidget(self.btn_gen_sub_up)
        row_sub_btns.addWidget(self.btn_gen_sub_down)
        gen_slots_lay.addLayout(row_sub_btns)

        self.gen_subimg_list = QListWidget()
        self.gen_subimg_list.setMinimumHeight(88)
        self.gen_subimg_list.setMaximumHeight(136)
        self.gen_subimg_list.currentRowChanged.connect(self._on_gen_subimg_row_changed)
        gen_slots_lay.addWidget(self.gen_subimg_list)

        form_fit = QFormLayout()
        form_fit.setSpacing(4)
        self.cb_gen_fit = QComboBox()
        self.cb_gen_fit.addItems(list(VALID_FIT_MODES))
        self.cb_gen_fit.currentTextChanged.connect(self._apply_gen_props)

        row_gblend = QHBoxLayout()
        self.cb_gen_blend = QComboBox()
        self.cb_gen_blend.addItems(list(VALID_BLEND_MODES))
        self.cb_gen_blend.currentTextChanged.connect(self._apply_gen_props)
        self.sp_gen_opacity = QDoubleSpinBox()
        self.sp_gen_opacity.setRange(0.0, 1.0)
        self.sp_gen_opacity.setSingleStep(0.05)
        self.sp_gen_opacity.setDecimals(2)
        self.sp_gen_opacity.setValue(1.0)
        self.sp_gen_opacity.valueChanged.connect(self._apply_gen_props)
        row_gblend.addWidget(self.cb_gen_blend, 1)
        row_gblend.addWidget(self.sp_gen_opacity)

        self.sp_gen_zoom = QDoubleSpinBox()
        self.sp_gen_zoom.setRange(0.05, 8.0)
        self.sp_gen_zoom.setSingleStep(0.05)
        self.sp_gen_zoom.setValue(1.0)
        self.sp_gen_zoom.setSuffix("×")
        self.sp_gen_zoom.valueChanged.connect(self._apply_gen_props)

        row_goff = QHBoxLayout()
        self.sp_gen_off_x = QDoubleSpinBox()
        self.sp_gen_off_x.setRange(-4000.0, 4000.0)
        self.sp_gen_off_x.setDecimals(1)
        self.sp_gen_off_x.valueChanged.connect(self._apply_gen_props)
        self.sp_gen_off_y = QDoubleSpinBox()
        self.sp_gen_off_y.setRange(-4000.0, 4000.0)
        self.sp_gen_off_y.setDecimals(1)
        self.sp_gen_off_y.valueChanged.connect(self._apply_gen_props)
        row_goff.addWidget(self.sp_gen_off_x, 1)
        row_goff.addWidget(self.sp_gen_off_y, 1)

        row_grot = QHBoxLayout()
        row_grot.setSpacing(3)
        self.sp_gen_irot = QDoubleSpinBox()
        self.sp_gen_irot.setRange(-180.0, 180.0)
        self.sp_gen_irot.setDecimals(1)
        self.sp_gen_irot.setSuffix("°")
        self.sp_gen_irot.valueChanged.connect(self._apply_gen_props)

        self.btn_gen_fliph = QPushButton("↔")
        self.btn_gen_fliph.setCheckable(True)
        self.btn_gen_fliph.setFixedWidth(28)
        self.btn_gen_fliph.setStyleSheet("padding: 2px 0px;")
        self.btn_gen_fliph.setToolTip(tr("art_studio.tip_flip_h", "Flip Horizontal"))
        self.btn_gen_fliph.toggled.connect(self._apply_gen_props)

        self.btn_gen_flipv = QPushButton("↕")
        self.btn_gen_flipv.setCheckable(True)
        self.btn_gen_flipv.setFixedWidth(28)
        self.btn_gen_flipv.setStyleSheet("padding: 2px 0px;")
        self.btn_gen_flipv.setToolTip(tr("art_studio.tip_flip_v", "Flip Vertical"))
        self.btn_gen_flipv.toggled.connect(self._apply_gen_props)

        self.btn_gen_center = QPushButton(tr("art_studio.btn_reset_inner", "↺ Center"))
        self.btn_gen_center.clicked.connect(self._on_reset_gen_framing)
        row_grot.addWidget(self.sp_gen_irot, 1)
        row_grot.addWidget(self.btn_gen_fliph)
        row_grot.addWidget(self.btn_gen_flipv)
        row_grot.addWidget(self.btn_gen_center)

        form_fit.addRow(tr("art_studio.gen.lbl_fit", "Fit mode:"), self.cb_gen_fit)
        form_fit.addRow(tr("art_studio.lbl_blend_op", "Blend / Op.:"), row_gblend)
        form_fit.addRow(tr("art_studio.gen.lbl_zoom", "Inner zoom:"), self.sp_gen_zoom)
        form_fit.addRow(tr("art_studio.lbl_offset_xy", "Offset X / Y:"), row_goff)
        form_fit.addRow(tr("art_studio.lbl_inner_rot", "Inner Rot.:"), row_grot)
        gen_slots_lay.addLayout(form_fit)

        # Resplandor Interno individual por sub-imagen (estilo Photoshop)
        grp_gen_iglow = QGroupBox(tr("art_studio.fx.grp_inner_glow", "💫 Inner Glow"))
        gig_form = QFormLayout(grp_gen_iglow)
        gig_form.setSpacing(4)
        self.chk_gen_iglow = QCheckBox(tr("art_studio.fx.enable_inner_glow", "Enable Inner Glow"))
        self.chk_gen_iglow.toggled.connect(self._apply_gen_props)
        gig_form.addRow("", self.chk_gen_iglow)

        self.btn_gen_iglow_color = QPushButton("#000000")
        self.btn_gen_iglow_color.setStyleSheet(_color_btn_style("#000000"))
        self.btn_gen_iglow_color.clicked.connect(
            lambda: self._pick_gen_subimg_color("inner_glow_color", self.btn_gen_iglow_color)
        )
        gig_form.addRow(tr("art_studio.fx.glow_color", "Color:"), self.btn_gen_iglow_color)

        self.sl_gen_iglow_blur = _GlowSliderRow(1.0, 150.0, 24.0, suffix=" px", scale=1.0)
        self.sl_gen_iglow_blur.value_changed.connect(self._apply_gen_props)
        gig_form.addRow(tr("art_studio.fx.glow_size", "Size:"), self.sl_gen_iglow_blur)

        self.sl_gen_iglow_choke = _GlowSliderRow(0.0, 1.0, 0.35, suffix="%", scale=100.0)
        self.sl_gen_iglow_choke.value_changed.connect(self._apply_gen_props)
        gig_form.addRow(tr("art_studio.fx.glow_choke", "Intensity:"), self.sl_gen_iglow_choke)

        self.sl_gen_iglow_opacity = _GlowSliderRow(0.0, 1.0, 0.85, suffix="%", scale=100.0)
        self.sl_gen_iglow_opacity.value_changed.connect(self._apply_gen_props)
        gig_form.addRow(tr("art_studio.fx.glow_opacity", "Opacity:"), self.sl_gen_iglow_opacity)

        self.cb_gen_iglow_blend = QComboBox()
        self.cb_gen_iglow_blend.addItems(list(VALID_BLEND_MODES))
        self.cb_gen_iglow_blend.setCurrentText("normal")
        self.cb_gen_iglow_blend.currentTextChanged.connect(self._apply_gen_props)
        gig_form.addRow(tr("art_studio.fx.glow_blend", "Blend mode:"), self.cb_gen_iglow_blend)
        gen_slots_lay.addWidget(grp_gen_iglow)

        # Resplandor Exterior individual por sub-imagen
        grp_gen_oglow = QGroupBox(tr("art_studio.fx.grp_glow", "🌟 Outer Glow"))
        gog_form = QFormLayout(grp_gen_oglow)
        gog_form.setSpacing(4)
        self.chk_gen_oglow = QCheckBox(tr("art_studio.fx.enable_glow", "Enable Outer Glow"))
        self.chk_gen_oglow.toggled.connect(self._apply_gen_props)
        gog_form.addRow("", self.chk_gen_oglow)

        self.btn_gen_oglow_color = QPushButton("#38BDF8")
        self.btn_gen_oglow_color.setStyleSheet(_color_btn_style("#38BDF8"))
        self.btn_gen_oglow_color.clicked.connect(
            lambda: self._pick_gen_subimg_color("glow_color", self.btn_gen_oglow_color)
        )
        gog_form.addRow(tr("art_studio.fx.glow_color", "Color:"), self.btn_gen_oglow_color)

        self.sl_gen_oglow_blur = _GlowSliderRow(1.0, 150.0, 24.0, suffix=" px", scale=1.0)
        self.sl_gen_oglow_blur.value_changed.connect(self._apply_gen_props)
        gog_form.addRow(tr("art_studio.fx.glow_size", "Size:"), self.sl_gen_oglow_blur)

        self.sl_gen_oglow_choke = _GlowSliderRow(0.0, 1.0, 0.35, suffix="%", scale=100.0)
        self.sl_gen_oglow_choke.value_changed.connect(self._apply_gen_props)
        gog_form.addRow(tr("art_studio.fx.glow_choke", "Intensity:"), self.sl_gen_oglow_choke)

        self.sl_gen_oglow_opacity = _GlowSliderRow(0.0, 1.0, 0.85, suffix="%", scale=100.0)
        self.sl_gen_oglow_opacity.value_changed.connect(self._apply_gen_props)
        gog_form.addRow(tr("art_studio.fx.glow_opacity", "Opacity:"), self.sl_gen_oglow_opacity)
        gen_slots_lay.addWidget(grp_gen_oglow)

        right_lay.addWidget(grp_gen_slots)

        # 2. Exportación y Calidad
        grp_exp = QGroupBox(tr("art_studio.gen.grp_export", "2. Output & Batch Export"))
        exp_lay = QVBoxLayout(grp_exp)
        exp_form = QFormLayout()
        exp_form.setSpacing(4)

        self.cb_gen_format = QComboBox()
        self.cb_gen_format.addItem("PNG (RGBA Transparente)", ".png")
        self.cb_gen_format.addItem("WebP (RGBA Ligero)", ".webp")
        self.cb_gen_format.addItem("JPEG (.jpg)", ".jpg")
        exp_form.addRow(tr("art_studio.gen.lbl_format", "Format:"), self.cb_gen_format)

        self.cb_gen_ss = QComboBox()
        self.cb_gen_ss.addItem(tr("art_studio.gen.ss_2x", "2× High Quality (Fast)"), 2)
        self.cb_gen_ss.addItem(tr("art_studio.gen.ss_4x", "4× Ultra Supersampling"), 4)
        exp_form.addRow(tr("art_studio.gen.lbl_quality", "Quality:"), self.cb_gen_ss)

        self.chk_gen_autotrim = QCheckBox(tr("art_studio.chk_auto_trim", "✂️ Auto-Trim transparent margins on export"))
        exp_form.addRow("", self.chk_gen_autotrim)
        exp_lay.addLayout(exp_form)

        btn_export = QPushButton(tr("art_studio.gen.btn_export_single", "💾 Export Current Image..."))
        btn_export.clicked.connect(self._on_export_single)
        btn_batch = QPushButton(tr("art_studio.gen.btn_export_batch", "⚡ Batch Generate All..."))
        btn_batch.setStyleSheet(
            "QPushButton { background-color: #0284c7; color: #ffffff; font-weight: bold; padding: 7px 12px; border-radius: 5px; } "
            "QPushButton:hover { background-color: #0369a1; } "
            "QPushButton:disabled { background-color: #1e293b; color: #64748b; border: 1px solid #334155; }"
        )
        btn_batch.clicked.connect(self._on_batch_generate)
        exp_lay.addWidget(btn_export)
        exp_lay.addWidget(btn_batch)
        right_lay.addWidget(grp_exp)

        right_lay.addStretch(1)
        right_scroll.setWidget(right)

        splitter.addWidget(left)
        splitter.addWidget(center)
        splitter.addWidget(right_scroll)
        splitter.setStretchFactor(0, 0)
        splitter.setStretchFactor(1, 1)
        splitter.setStretchFactor(2, 0)
        splitter.setSizes([215, 580, 340])
        return tab

    # ------------------------------------------------------------------
    # Eventos de Barra Superior, Undo/Redo, Alineación y Varita Mágica
    # ------------------------------------------------------------------
    def _on_undo(self) -> None:
        if self.canvas.edit_mode:
            self.canvas.undo()

    def _on_redo(self) -> None:
        if self.canvas.edit_mode:
            self.canvas.redo()

    def _on_canvas_history_changed(self) -> None:
        self._mark_dirty()
        self._sync_ui_from_template()

    def _on_canvas_tool_mode_changed(self, mode: str) -> None:
        mapping = {
            "vertex": self.btn_tool_vertex,
            "bbox": self.btn_tool_bbox,
            "pan_inner": self.btn_tool_pan_inner,
            "magic_wand": self.btn_tool_wand,
        }
        btn = mapping.get(mode)
        if btn and not btn.isChecked():
            btn.setChecked(True)

    def _on_magic_wand_result(self, ok: bool, msg: str) -> None:
        self.lbl_canvas_status.setText(f"{'✨' if ok else '⚠'} {msg}")
        self.lbl_canvas_status.setStyleSheet(
            f"color: {'#4ade80' if ok else '#fbbf24'}; font-size: 11px; font-weight: bold;"
        )
        if ok:
            self._mark_dirty()
            self._sync_ui_from_template()

    def _on_toggle_guides(self, checked: bool) -> None:
        self.canvas.show_guides = checked
        self.canvas.update()

    def _on_toggle_snap(self, checked: bool) -> None:
        self.canvas.snap_enabled = checked
        self.canvas.update()

    def _on_quick_align(self, action: str) -> None:
        if self.canvas.edit_mode and self.canvas.align_selected_slot(action):
            self._mark_dirty()
            self._sync_slot_inspector()

    def _on_quick_flip(self, horizontal: bool) -> None:
        if self.canvas.edit_mode and self.canvas.flip_selected_slot(horizontal=horizontal):
            self._mark_dirty()
            self._sync_slot_inspector()

    # ------------------------------------------------------------------
    # Gestión de Templates (.pnart)
    # ------------------------------------------------------------------
    def _select_tree_item_by_path(self, target_path: Optional[Path]) -> None:
        self.tpl_list.blockSignals(True)
        try:
            self.tpl_list.clearSelection()
            self.tpl_list.setCurrentItem(None)
            if target_path is None:
                return
            target_resolved = target_path.resolve()

            def _walk(parent_item: Optional[QTreeWidgetItem]) -> bool:
                cnt = self.tpl_list.topLevelItemCount() if parent_item is None else parent_item.childCount()
                for i in range(cnt):
                    it = self.tpl_list.topLevelItem(i) if parent_item is None else parent_item.child(i)
                    if it is None:
                        continue
                    data = it.data(0, Qt.ItemDataRole.UserRole)
                    if isinstance(data, tuple) and data[0] == "template":
                        try:
                            if Path(data[1]).resolve() == target_resolved:
                                self.tpl_list.setCurrentItem(it)
                                it.setSelected(True)
                                return True
                        except OSError:
                            pass
                    if _walk(it):
                        return True
                return False

            _walk(None)
        finally:
            self.tpl_list.blockSignals(False)

    def refresh_templates_list(self) -> None:
        self.tpl_list.blockSignals(True)
        self.tpl_list.clear()
        self.tpl_list.blockSignals(False)
        self.gen_tpl_list.clear()
        if not _TEMPLATES_DIR.is_dir():
            self._select_tree_item_by_path(None)
            if hasattr(self, "btn_edit_tpl"):
                self._set_template_editable(self.canvas.edit_mode and self._current_pnart_path is not None)
            return

        folders: dict[str, list[Path]] = {}
        root_templates: list[Path] = []
        for entry in sorted(_TEMPLATES_DIR.iterdir(), key=lambda x: x.name.lower()):
            if not entry.is_dir():
                if entry.suffix == ".pnart":
                    root_templates.append(entry)
                continue
            direct_pnart = list(entry.glob("*.pnart"))
            if direct_pnart:
                root_templates.extend(direct_pnart)
            else:
                sub_pnarts = sorted(entry.glob("*/*.pnart"), key=lambda x: x.stem.lower())
                folders[entry.name] = sub_pnarts

        self.tpl_list.blockSignals(True)
        try:
            for tree in (self.tpl_list, self.gen_tpl_list):
                for fname, pnarts in folders.items():
                    f_item = QTreeWidgetItem(tree, [f"📁 {fname}"])
                    f_item.setData(0, Qt.ItemDataRole.UserRole, ("folder", fname))
                    for p in pnarts:
                        t_item = QTreeWidgetItem(f_item, [p.stem])
                        t_item.setData(0, Qt.ItemDataRole.UserRole, ("template", str(p)))
                    f_item.setExpanded(True)
                for p in root_templates:
                    t_item = QTreeWidgetItem(tree, [p.stem])
                    t_item.setData(0, Qt.ItemDataRole.UserRole, ("template", str(p)))
        finally:
            self.tpl_list.blockSignals(False)

        keep = self._current_pnart_path if (self._current_pnart_path and self._current_pnart_path.is_file()) else None
        self._select_tree_item_by_path(keep)
        if hasattr(self, "btn_edit_tpl"):
            self._set_template_editable(self.canvas.edit_mode and keep is not None)

    def _on_new_folder(self) -> None:
        name, ok = QInputDialog.getText(
            self,
            tr("art_studio.dlg.new_folder_title", "New Folder"),
            tr("art_studio.dlg.new_folder_prompt", "Folder name:"),
        )
        if not ok or not name.strip():
            return
        (_TEMPLATES_DIR / name.strip()).mkdir(parents=True, exist_ok=True)
        self.refresh_templates_list()

    def _selected_folder_name(self) -> str:
        item = self.tpl_list.currentItem()
        if item is None:
            return ""
        data = item.data(0, Qt.ItemDataRole.UserRole)
        if isinstance(data, tuple):
            if data[0] == "folder":
                return data[1]
            if data[0] == "template" and item.parent() is not None:
                pdata = item.parent().data(0, Qt.ItemDataRole.UserRole)
                if isinstance(pdata, tuple) and pdata[0] == "folder":
                    return pdata[1]
        return ""

    def _move_template_to_folder(self, pnart_path: str, target_folder: str) -> None:
        src_pnart = Path(pnart_path)
        if not src_pnart.is_file():
            return
        src_tpl_dir = src_pnart.parent
        base_dest = (_TEMPLATES_DIR / target_folder) if target_folder else _TEMPLATES_DIR
        base_dest.mkdir(parents=True, exist_ok=True)
        dst_tpl_dir = base_dest / src_tpl_dir.name
        if src_tpl_dir.resolve() == dst_tpl_dir.resolve():
            return
        shutil.move(str(src_tpl_dir), str(dst_tpl_dir))
        moved_pnart = dst_tpl_dir / src_pnart.name
        if moved_pnart.is_file():
            tpl = ArtTemplate.load_json(moved_pnart)
            tpl.save_json(moved_pnart)
        self.refresh_templates_list()

    def _on_tpl_context_menu(self, pos) -> None:
        item = self.tpl_list.itemAt(pos)
        if item is None:
            return
        data = item.data(0, Qt.ItemDataRole.UserRole)
        if not isinstance(data, tuple) or data[0] != "template":
            return
        pnart_path = data[1]
        menu = QMenu(self)
        act_dup = menu.addAction(tr("art_studio.ctx.duplicate", "⧉ Duplicate Template"))
        menu.addSeparator()
        act_root = menu.addAction(tr("art_studio.ctx.move_root", "Move to root"))
        folders = []
        if _TEMPLATES_DIR.is_dir():
            for e in sorted(_TEMPLATES_DIR.iterdir(), key=lambda x: x.name.lower()):
                if e.is_dir() and not list(e.glob("*.pnart")):
                    folders.append(e.name)
        folder_acts = {menu.addAction(tr("art_studio.ctx.move_folder", "Move to 📁 {folder}", folder=f)): f for f in folders}
        chosen = menu.exec(self.tpl_list.viewport().mapToGlobal(pos))
        if chosen == act_dup:
            self._on_duplicate_template()
        elif chosen == act_root:
            self._move_template_to_folder(pnart_path, "")
        elif chosen in folder_acts:
            self._move_template_to_folder(pnart_path, folder_acts[chosen])

    def _mark_dirty(self) -> None:
        self._is_dirty = True
        if self.canvas.edit_mode:
            self.btn_save_tpl.setEnabled(True)

    def _set_template_editable(self, editable: bool) -> None:
        has_tree_sel = self.tpl_list.currentItem() is not None
        has_active_tpl = self._current_pnart_path is not None

        self.canvas.edit_mode = editable
        self.canvas.setAcceptDrops(editable)
        self.grp_add.setEnabled(editable)
        self.grp_tpl.setEnabled(editable)
        self.grp_slots.setEnabled(editable)
        self.btn_import_tpl.setEnabled(editable)
        self.align_bar_widget.setEnabled(editable)
        for w in (
            self.btn_tool_vertex,
            self.btn_tool_bbox,
            self.btn_tool_pan_inner,
            self.btn_tool_wand,
            self.chk_snap,
            self.chk_guides,
            self.btn_undo,
            self.btn_redo,
        ):
            w.setEnabled(editable)
        self.btn_save_tpl.setEnabled(editable and self._is_dirty)
        self.btn_edit_tpl.setEnabled((not editable) and has_tree_sel)
        self.btn_dup_tpl.setEnabled(has_active_tpl)
        self.btn_del_tpl.setEnabled(has_tree_sel or has_active_tpl)
        self.canvas.update()

    def _on_tpl_current_changed(self, current: Optional[QTreeWidgetItem], _previous: Optional[QTreeWidgetItem]) -> None:
        if current is None:
            self._current_pnart_path = None
            self._is_dirty = False
            self.canvas.set_template(ArtTemplate(name="", slots=[]))
            self._sync_ui_from_template()
            self._set_template_editable(False)
            return
        self._on_tpl_item_clicked(current, 0)

    def _on_tpl_item_clicked(self, item: QTreeWidgetItem, _col: int = 0) -> None:
        if item is None:
            return
        data = item.data(0, Qt.ItemDataRole.UserRole)
        if not isinstance(data, tuple):
            return
        if data[0] == "folder":
            self._current_pnart_path = None
            self._is_dirty = False
            self.canvas.set_template(ArtTemplate(name="", slots=[]))
            self._sync_ui_from_template()
            self._set_template_editable(False)
            return
        path = data[1]
        if (
            self.canvas.edit_mode
            and self._current_pnart_path is not None
            and path
            and os.path.isfile(path)
            and Path(path).resolve() == self._current_pnart_path.resolve()
        ):
            self._set_template_editable(True)
            return
        self._on_load_selected_template(item)

    def _on_new_template(self) -> None:
        name, ok = QInputDialog.getText(
            self,
            tr("art_studio.dlg.new_tpl_title", "New Template"),
            tr("art_studio.dlg.new_tpl_prompt", "Template name:"),
        )
        if not ok or not name.strip():
            return
        clean_name = name.strip()
        tpl = ArtTemplate(name=clean_name, canvas_width=1000, canvas_height=1000, template_z_index=10)
        folder = self._selected_folder_name()
        base_dir = (_TEMPLATES_DIR / folder) if folder else _TEMPLATES_DIR
        tpl_dir = base_dir / clean_name
        tpl_dir.mkdir(parents=True, exist_ok=True)
        pnart_path = tpl_dir / f"{clean_name}.pnart"
        tpl.save_json(pnart_path)
        self._current_pnart_path = pnart_path
        self._is_dirty = False
        self.canvas.set_template(tpl)
        self.refresh_templates_list()
        self._sync_ui_from_template()
        self._set_template_editable(True)

    def _on_duplicate_template(self) -> None:
        if self._current_pnart_path is None or not self._current_pnart_path.is_file():
            return
        src_dir = self._current_pnart_path.parent
        default_name = f"{src_dir.name} Copy"
        new_name, ok = QInputDialog.getText(
            self,
            tr("art_studio.dlg.dup_tpl_title", "Duplicate Template"),
            tr("art_studio.dlg.new_tpl_prompt", "Template name:"),
            text=default_name,
        )
        if not ok or not new_name.strip():
            return
        clean = new_name.strip()
        dst_dir = src_dir.parent / clean
        if dst_dir.exists():
            QMessageBox.warning(self, "Art Studio", tr("art_studio.msg.tpl_exists", "A template with that name already exists."))
            return
        shutil.copytree(src_dir, dst_dir)
        old_pnart = dst_dir / self._current_pnart_path.name
        new_pnart = dst_dir / f"{clean}.pnart"
        if old_pnart.is_file() and old_pnart != new_pnart:
            old_pnart.rename(new_pnart)
        tpl = ArtTemplate.load_json(new_pnart)
        tpl.name = clean
        tpl.save_json(new_pnart)
        self._current_pnart_path = new_pnart
        self._is_dirty = False
        self.canvas.set_template(tpl)
        self.refresh_templates_list()
        self._sync_ui_from_template()
        self._set_template_editable(True)

    def _on_import_template_png(self) -> None:
        if not self.canvas.edit_mode:
            return
        path, _ = QFileDialog.getOpenFileName(
            self,
            tr("art_studio.dlg.import_tpl_img", "Import Template Image"),
            "",
            "Images (*.png *.webp *.jpg *.jpeg)",
        )
        if path:
            self._load_template_image(path)

    def _load_template_image(self, path: str) -> None:
        if not self.canvas.edit_mode or not os.path.isfile(path):
            return
        self.canvas.push_undo()
        sz = QImageReader(path).size()
        w, h = (sz.width(), sz.height()) if sz.isValid() else (1000, 1000)
        tpl = self.canvas.template
        if not tpl.name.strip():
            tpl.name = Path(path).stem
        tpl.canvas_width = w
        tpl.canvas_height = h
        tpl.template_image_path = path
        tpl.template_visible = True
        self.canvas.invalidate_render_cache()
        self.canvas.fit_to_view()
        self._mark_dirty()
        self._sync_ui_from_template()
        self.canvas.update()

    def _on_edit_selected_template(self) -> None:
        item = self.tpl_list.currentItem()
        if item is None:
            return
        data = item.data(0, Qt.ItemDataRole.UserRole)
        if not isinstance(data, tuple):
            return
        if data[0] == "folder":
            old_name = data[1]
            new_name, ok = QInputDialog.getText(
                self,
                tr("art_studio.dlg.rename_folder", "Rename Folder"),
                tr("art_studio.dlg.new_folder_prompt", "Folder name:"),
                text=old_name,
            )
            if ok and new_name.strip() and new_name.strip() != old_name:
                old_dir = _TEMPLATES_DIR / old_name
                new_dir = _TEMPLATES_DIR / new_name.strip()
                if old_dir.is_dir() and not new_dir.exists():
                    shutil.move(str(old_dir), str(new_dir))
                    self.refresh_templates_list()
            return
        self._on_load_selected_template(item)
        self._set_template_editable(True)

    def _on_save_template(self) -> None:
        name = self.canvas.template.name.strip() or "template"
        if self._current_pnart_path is not None and self._current_pnart_path.is_file():
            old_tpl_dir = self._current_pnart_path.parent
            parent_dir = old_tpl_dir.parent
            new_tpl_dir = parent_dir / name
            if old_tpl_dir.resolve() != new_tpl_dir.resolve():
                if not new_tpl_dir.exists():
                    shutil.move(str(old_tpl_dir), str(new_tpl_dir))
                    old_pnart = new_tpl_dir / self._current_pnart_path.name
                    if old_pnart.is_file():
                        old_pnart.unlink()
                tpl_dir = new_tpl_dir
            else:
                tpl_dir = old_tpl_dir
        else:
            folder = self._selected_folder_name()
            base_dir = (_TEMPLATES_DIR / folder) if folder else _TEMPLATES_DIR
            tpl_dir = base_dir / name
            tpl_dir.mkdir(parents=True, exist_ok=True)

        tpl_dir.mkdir(parents=True, exist_ok=True)

        # Copiar imagen base del template dentro del paquete .pnart para portabilidad total
        src_img = self.canvas.template.template_image_path
        if src_img and os.path.isfile(src_img):
            ext = Path(src_img).suffix or ".png"
            dst_img = tpl_dir / f"template{ext}"
            if Path(src_img).resolve() != dst_img.resolve():
                shutil.copy2(src_img, dst_img)
            self.canvas.template.template_image_path = str(dst_img)

        # Copiar stickers y fuentes personalizadas dentro del paquete .pnart
        for slot in self.canvas.template.slots:
            if slot.shape == "sticker" and slot.sticker_image_path and os.path.isfile(slot.sticker_image_path):
                sext = Path(slot.sticker_image_path).suffix or ".png"
                dst_st = tpl_dir / f"sticker_{slot.id}{sext}"
                if Path(slot.sticker_image_path).resolve() != dst_st.resolve():
                    shutil.copy2(slot.sticker_image_path, dst_st)
                slot.sticker_image_path = str(dst_st)
            if slot.shape == "text" and slot.font_file and os.path.isfile(slot.font_file):
                dst_ff = tpl_dir / Path(slot.font_file).name
                if Path(slot.font_file).resolve() != dst_ff.resolve():
                    shutil.copy2(slot.font_file, dst_ff)
                slot.font_file = str(dst_ff)

        out = self.canvas.template.save_json(tpl_dir / f"{name}.pnart")
        self._current_pnart_path = out
        self._is_dirty = False
        self.refresh_templates_list()
        self._set_template_editable(False)
        QMessageBox.information(
            self,
            "Art Studio",
            tr("art_studio.msg.saved", "Template saved at:\n{path}", path=str(out)),
        )

    def _on_load_selected_template(self, item: QTreeWidgetItem, _col: int = 0) -> None:
        data = item.data(0, Qt.ItemDataRole.UserRole)
        if not isinstance(data, tuple) or data[0] != "template":
            return
        path = data[1]
        if path and os.path.isfile(path):
            try:
                tpl = ArtTemplate.load_json(path)
                self._current_pnart_path = Path(path)
                self._is_dirty = False
                self.canvas.set_template(tpl)
                self._sync_ui_from_template()
                self._set_template_editable(False)
            except Exception as exc:
                QMessageBox.warning(
                    self,
                    "Art Studio",
                    tr("art_studio.msg.load_error", "Could not load template:\n{error}", error=str(exc)),
                )

    def _on_gen_select_template(self, item: QTreeWidgetItem, _col: int = 0) -> None:
        data = item.data(0, Qt.ItemDataRole.UserRole)
        if not isinstance(data, tuple) or data[0] != "template":
            return
        path = data[1]
        if path and os.path.isfile(path):
            try:
                tpl = ArtTemplate.load_json(path)
                for s in tpl.slots:
                    if s.is_media_zone and not s.sub_images and s.sample_image_path and os.path.isfile(s.sample_image_path):
                        s.sub_images.append(
                            SlotSubImage(
                                name=Path(s.sample_image_path).name,
                                image_path=s.sample_image_path,
                                visible=True,
                                opacity=1.0,
                                blend_mode="normal",
                                fit_mode=s.fit_mode,
                                inner_zoom=float(s.inner_zoom),
                                inner_offset_x=float(s.inner_offset_x),
                                inner_offset_y=float(s.inner_offset_y),
                                inner_rotation=float(s.inner_rotation),
                                flip_h=bool(s.flip_h),
                                flip_v=bool(s.flip_v),
                            )
                        )
                self.gen_canvas.set_template(tpl)
                self.chk_gen_autotrim.setChecked(bool(tpl.auto_trim))
                self._sync_gen_inspector()
            except Exception as exc:
                QMessageBox.warning(
                    self,
                    "Art Studio",
                    tr("art_studio.msg.load_error", "Could not load template:\n{error}", error=str(exc)),
                )

    def _on_delete_template(self) -> None:
        item = self.tpl_list.currentItem()
        if not item:
            return
        data = item.data(0, Qt.ItemDataRole.UserRole)
        if not isinstance(data, tuple):
            return
        if data[0] == "folder":
            fdir = _TEMPLATES_DIR / data[1]
            if fdir.is_dir():
                if self._current_pnart_path is not None and fdir.resolve() in self._current_pnart_path.resolve().parents:
                    self._current_pnart_path = None
                shutil.rmtree(fdir, ignore_errors=True)
            self._is_dirty = False
            if self._current_pnart_path is None:
                self.canvas.set_template(ArtTemplate(name="", slots=[]))
            self.refresh_templates_list()
            self._sync_ui_from_template()
            self._set_template_editable(False)
            return
        path = data[1]
        if path and os.path.isfile(path):
            p = Path(path)
            if self._current_pnart_path is not None and p.resolve() == self._current_pnart_path.resolve():
                self._current_pnart_path = None
            if p.parent != _TEMPLATES_DIR:
                shutil.rmtree(p.parent, ignore_errors=True)
            else:
                os.remove(path)
            self._is_dirty = False
            if self._current_pnart_path is None:
                self.canvas.set_template(ArtTemplate(name="", slots=[]))
            self.refresh_templates_list()
            self._sync_ui_from_template()
            self._set_template_editable(False)

    # ------------------------------------------------------------------
    # Creación y Edición de Capas (Vector, Disco, Sticker, Texto)
    # ------------------------------------------------------------------
    def _next_top_z(self) -> int:
        tpl = self.canvas.template
        vals = [int(tpl.template_z_index)] + [int(s.z_index) for s in tpl.slots]
        return max(vals, default=0) + 10

    def _add_slot(self, shape: str) -> None:
        cw, ch = float(self.canvas.template.canvas_width), float(self.canvas.template.canvas_height)
        idx = sum(1 for s in self.canvas.template.slots if s.shape == shape) + 1

        if shape == "sticker":
            path, _ = QFileDialog.getOpenFileName(
                self,
                tr("art_studio.dlg.pick_sticker", "Select Overlay / Sticker Image"),
                "",
                "Images (*.png *.webp *.jpg *.jpeg *.bmp)",
            )
            if not path:
                return
            self.canvas.push_undo()
            sz = QImageReader(path).size()
            iw, ih = (float(sz.width()), float(sz.height())) if sz.isValid() else (cw * 0.4, ch * 0.4)
            scale = min(1.0, (cw * 0.85) / max(1.0, iw), (ch * 0.85) / max(1.0, ih))
            dw, dh = iw * scale, ih * scale
            x0, y0 = round((cw - dw) * 0.5, 1), round((ch - dh) * 0.5, 1)
            slot = ArtSlot(
                name=Path(path).stem or f"Sticker {idx}",
                shape="sticker",
                points=[[x0, y0], [round(x0 + dw, 1), y0], [round(x0 + dw, 1), round(y0 + dh, 1)], [x0, round(y0 + dh, 1)]],
                fit_mode="stretch",
                sticker_image_path=path,
                z_index=self._next_top_z(),
            )
        elif shape == "text":
            self.canvas.push_undo()
            tw, th = cw * 0.72, max(80.0, ch * 0.14)
            x0, y0 = round((cw - tw) * 0.5, 1), round(ch * 0.80 - th * 0.5, 1)
            slot = ArtSlot(
                name=f"{tr('art_studio.shape.text', 'Text')} {idx}",
                shape="text",
                points=[[x0, y0], [round(x0 + tw, 1), y0], [round(x0 + tw, 1), round(y0 + th, 1)], [x0, round(y0 + th, 1)]],
                text_content="{title}",
                font_size=max(24, int(round(min(cw, ch) * 0.065))),
                z_index=self._next_top_z(),
            )
        elif shape == "disc":
            self.canvas.push_undo()
            slot = ArtSlot(
                name=f"{tr('art_studio.shape.disc', 'Disc')} {idx}",
                shape="disc",
                points=[[round(cw / 2.0, 1), round(ch / 2.0, 1)]],
                outer_radius=round(min(cw, ch) * 0.42, 1),
                inner_radius=round(min(cw, ch) * 0.08, 1),
                z_index=max(0, self.canvas.template.template_z_index - 5),
            )
        else:
            self.canvas.push_undo()
            slot = ArtSlot(
                name=f"{tr('art_studio.shape.vector', 'Vector')} {idx}",
                shape="vector",
                points=[
                    [round(cw * 0.2, 1), round(ch * 0.2, 1)],
                    [round(cw * 0.8, 1), round(ch * 0.2, 1)],
                    [round(cw * 0.8, 1), round(ch * 0.8, 1)],
                    [round(cw * 0.2, 1), round(ch * 0.8, 1)],
                ],
                corner_radius=0.0,
                corner_radii=[0.0, 0.0, 0.0, 0.0],
                uniform_corners=True,
                z_index=max(0, self.canvas.template.template_z_index - 5),
            )

        self.canvas.template.slots.append(slot)
        self.canvas.selected_slot_id = slot.id
        self.canvas.selected_corner_indices.clear()
        self.canvas.invalidate_render_cache(slot.id)
        self._mark_dirty()
        self._sync_ui_from_template()
        self.canvas.update()

    def _duplicate_slot_by_id(self, sid: str) -> None:
        s = self.canvas._find_slot(sid)
        if s is None:
            return
        self.canvas.push_undo()
        clone = s.clone_with_new_id(offset_px=20.0)
        clone.z_index = s.z_index + 5
        self.canvas.template.slots.append(clone)
        self.canvas.selected_slot_id = clone.id
        self.canvas.selected_corner_indices.clear()
        self._mark_dirty()
        self._sync_ui_from_template()
        self.canvas.update()

    def _toggle_template_visibility(self, visible: bool) -> None:
        self.canvas.template.template_visible = bool(visible)
        self._mark_dirty()
        self._sync_ui_from_template()
        self.canvas.update()

    def _toggle_slot_visibility(self, sid: str, visible: bool) -> None:
        s = self.canvas._find_slot(sid)
        if s is not None:
            s.visible = bool(visible)
            self._mark_dirty()
            self._sync_ui_from_template()
            self.canvas.update()

    def _delete_template_image(self) -> None:
        self.canvas.push_undo()
        self.canvas.template.template_image_path = ""
        self.canvas.invalidate_render_cache()
        self._mark_dirty()
        self._sync_ui_from_template()
        self.canvas.update()

    def _clear_slot_sample_image(self, sid: str) -> None:
        s = self.canvas._find_slot(sid)
        if s is not None:
            self.canvas.push_undo()
            s.sample_image_path = ""
            self.canvas.invalidate_render_cache(sid)
            self._mark_dirty()
            self._sync_ui_from_template()
            self.canvas.update()

    def _delete_slot_by_id(self, sid: str) -> None:
        self.canvas.push_undo()
        self.canvas.template.slots = [s for s in self.canvas.template.slots if s.id != sid]
        self.canvas.invalidate_render_cache(sid)
        self.canvas.selected_slot_id = self.canvas.template.slots[0].id if self.canvas.template.slots else None
        self.canvas.selected_corner_indices.clear()
        self._mark_dirty()
        self._sync_ui_from_template()
        self.canvas.update()

    def _toggle_slot_lock(self, sid: str, locked: bool) -> None:
        s = self.canvas._find_slot(sid)
        if s is not None:
            s.locked = bool(locked)
            self._mark_dirty()
            self._sync_ui_from_template()
            self.canvas.update()

    def _on_load_slot_image(self, target_canvas: ArtStudioCanvas) -> None:
        slot = target_canvas._find_slot(target_canvas.selected_slot_id)
        if slot is None or slot.shape == "text":
            return
        path, _ = QFileDialog.getOpenFileName(
            self,
            tr("art_studio.dlg.pick_zone_img", "Select Image for Layer"),
            "",
            "Images (*.png *.jpg *.jpeg *.webp *.bmp)",
        )
        if path:
            if target_canvas is self.canvas:
                target_canvas.push_undo()
                if slot.shape == "sticker":
                    slot.sticker_image_path = path
                else:
                    slot.sample_image_path = path
                self._mark_dirty()
                self._sync_ui_from_template()
            else:
                if slot.is_media_zone:
                    target_canvas.add_sub_image_to_slot(slot, path)
                else:
                    target_canvas.slot_image_overrides[slot.id] = path
                self._sync_gen_inspector()
            target_canvas.invalidate_render_cache(slot.id)
            target_canvas.update()

    def _on_canvas_slot_selected(self, slot_id: str) -> None:
        self._sync_ui_from_template()

    def _on_canvas_slot_modified(self, _slot_id: str) -> None:
        self._mark_dirty()
        self._sync_slot_inspector()

    def _on_canvas_corners_selected(self) -> None:
        self._sync_slot_inspector()

    def _on_image_dropped_on_slot(self, slot_id: str, path: str) -> None:
        self._mark_dirty()
        self._sync_ui_from_template()

    def _layered_items(self) -> list[tuple[str, str]]:
        tpl = self.canvas.template
        items: list[tuple[int, str, str]] = []
        if tpl.template_image_path:
            items.append((int(tpl.template_z_index), "template", "__template__"))
        for s in tpl.slots:
            items.append((int(s.z_index), "slot", s.id))
        items.sort(key=lambda x: x[0], reverse=True)
        return [(kind, ident) for _, kind, ident in items]

    def _move_layer(self, direction: int) -> None:
        row = self.slot_list.currentRow()
        layers = self._layered_items()
        new_row = row + direction
        if row < 0 or new_row < 0 or new_row >= len(layers):
            return
        self.canvas.push_undo()
        layers[row], layers[new_row] = layers[new_row], layers[row]
        tpl = self.canvas.template
        total = len(layers)
        for idx, (kind, ident) in enumerate(layers):
            z_val = (total - idx) * 10
            if kind == "template":
                tpl.template_z_index = z_val
            else:
                s = self.canvas._find_slot(ident)
                if s is not None:
                    s.z_index = z_val
        self._mark_dirty()
        self._sync_ui_from_template()
        self.slot_list.setCurrentRow(new_row)
        self.canvas.update()

    def _on_gen_slot_row_changed(self, row: int) -> None:
        media_slots = [s for s in self.gen_canvas.template.slots if s.is_media_zone]
        if self._syncing_ui or row < 0 or row >= len(media_slots):
            return
        self.gen_canvas.selected_slot_id = media_slots[row].id
        self._sync_gen_inspector()
        self.gen_canvas.update()

    def _on_slot_row_changed(self, row: int) -> None:
        if self._syncing_ui or row < 0:
            return
        item = self.slot_list.item(row)
        if item is None:
            return
        kind, ident = item.data(Qt.ItemDataRole.UserRole) or ("", "")
        if kind == "slot":
            if self.canvas.selected_slot_id != ident:
                self.canvas.selected_slot_id = ident
                self.canvas.selected_corner_indices.clear()
        self._sync_slot_inspector()
        self.canvas.update()

    # ------------------------------------------------------------------
    # Sincronización del Inspector de Crear Template
    # ------------------------------------------------------------------
    def _sync_ui_from_template(self) -> None:
        self._syncing_ui = True
        try:
            tpl = self.canvas.template
            self.ed_tpl_name.setText(tpl.name)
            self.sp_canvas_w.setValue(max(32, int(tpl.canvas_width)))
            self.sp_canvas_h.setValue(max(32, int(tpl.canvas_height)))
            self.cb_canvas_preset.setCurrentIndex(0)
            for idx_p in range(1, self.cb_canvas_preset.count()):
                pdata = self.cb_canvas_preset.itemData(idx_p)
                if pdata == (int(tpl.canvas_width), int(tpl.canvas_height)):
                    self.cb_canvas_preset.setCurrentIndex(idx_p)
                    break

            if tpl.background_color and QColor(tpl.background_color).isValid():
                self.btn_bg_color.setText(tpl.background_color.upper())
                self.btn_bg_color.setStyleSheet(_color_btn_style(tpl.background_color))
            else:
                self.btn_bg_color.setText(tr("art_studio.bg_transparent", "Transparent"))
                self.btn_bg_color.setStyleSheet("")

            self.chk_auto_trim.setChecked(bool(tpl.auto_trim))
            self.cb_tpl_blend.setCurrentText(tpl.template_blend_mode)
            self.sp_tpl_opacity.setValue(float(tpl.template_opacity))

            self.slot_list.clear()
            sel_row = -1
            shape_icons = {"vector": "📐", "disc": "💿", "sticker": "🖼️", "text": "🔤"}
            for i, (kind, ident) in enumerate(self._layered_items()):
                if kind == "template":
                    it = QListWidgetItem()
                    it.setData(Qt.ItemDataRole.UserRole, ("template", "__template__"))
                    self.slot_list.addItem(it)
                    row_w = QWidget()
                    row_w.setMinimumHeight(30)
                    row_l = QHBoxLayout(row_w)
                    row_l.setContentsMargins(4, 2, 4, 2)
                    row_l.setSpacing(3)

                    btn_vis_t = QPushButton("👁" if tpl.template_visible else "🚫")
                    btn_vis_t.setCheckable(True)
                    btn_vis_t.setChecked(tpl.template_visible)
                    btn_vis_t.setFixedSize(26, 24)
                    btn_vis_t.setStyleSheet("padding: 0px; font-size: 12px;")
                    btn_vis_t.toggled.connect(self._toggle_template_visibility)
                    row_l.addWidget(btn_vis_t)

                    row_l.addWidget(QLabel("🖼️ Template PNG"), 1)
                    btn_del_tpl = QPushButton("🗑")
                    btn_del_tpl.setFixedSize(26, 24)
                    btn_del_tpl.setStyleSheet("padding: 0px; font-size: 12px;")
                    btn_del_tpl.clicked.connect(self._delete_template_image)
                    row_l.addWidget(btn_del_tpl)
                    it.setSizeHint(QSize(0, 32))
                    self.slot_list.setItemWidget(it, row_w)
                else:
                    s = self.canvas._find_slot(ident)
                    if s is None:
                        continue
                    it = QListWidgetItem()
                    it.setData(Qt.ItemDataRole.UserRole, ("slot", s.id))
                    self.slot_list.addItem(it)
                    row_w = QWidget()
                    row_w.setMinimumHeight(30)
                    row_l = QHBoxLayout(row_w)
                    row_l.setContentsMargins(4, 2, 4, 2)
                    row_l.setSpacing(3)

                    btn_vis = QPushButton("👁" if s.visible else "🚫")
                    btn_vis.setCheckable(True)
                    btn_vis.setChecked(s.visible)
                    btn_vis.setFixedSize(26, 24)
                    btn_vis.setStyleSheet("padding: 0px; font-size: 12px;")
                    btn_vis.toggled.connect(lambda chk, sid=s.id: self._toggle_slot_visibility(sid, chk))
                    row_l.addWidget(btn_vis)

                    ic = shape_icons.get(s.shape, "📐")
                    lbl = QLabel(f"{ic} {s.name}")
                    if not s.visible:
                        lbl.setStyleSheet("color: #64748b;")
                    row_l.addWidget(lbl, 1)

                    if s.is_media_zone and s.sample_image_path:
                        btn_clear_img = QPushButton("🖼✕")
                        btn_clear_img.setFixedSize(28, 24)
                        btn_clear_img.setStyleSheet("padding: 0px; font-size: 10px;")
                        btn_clear_img.setToolTip(Path(s.sample_image_path).name)
                        btn_clear_img.clicked.connect(lambda _=False, sid=s.id: self._clear_slot_sample_image(sid))
                        row_l.addWidget(btn_clear_img)

                    btn_dup = QPushButton("⧉")
                    btn_dup.setFixedSize(25, 24)
                    btn_dup.setStyleSheet("padding: 0px; font-size: 12px;")
                    btn_dup.setToolTip(tr("art_studio.dup_layer_tip", "Duplicate layer"))
                    btn_dup.clicked.connect(lambda _=False, sid=s.id: self._duplicate_slot_by_id(sid))

                    btn_lock = QPushButton("🔒" if s.locked else "🔓")
                    btn_lock.setCheckable(True)
                    btn_lock.setChecked(s.locked)
                    btn_lock.setFixedSize(25, 24)
                    btn_lock.setStyleSheet("padding: 0px; font-size: 12px;")
                    btn_lock.toggled.connect(lambda chk, sid=s.id: self._toggle_slot_lock(sid, chk))

                    btn_del = QPushButton("🗑")
                    btn_del.setFixedSize(25, 24)
                    btn_del.setStyleSheet("padding: 0px; font-size: 12px;")
                    btn_del.clicked.connect(lambda _=False, sid=s.id: self._delete_slot_by_id(sid))

                    row_l.addWidget(btn_dup)
                    row_l.addWidget(btn_lock)
                    row_l.addWidget(btn_del)
                    it.setSizeHint(QSize(0, 32))
                    self.slot_list.setItemWidget(it, row_w)
                    if s.id == self.canvas.selected_slot_id:
                        sel_row = i
            if sel_row >= 0:
                self.slot_list.setCurrentRow(sel_row)
            self._sync_slot_inspector()
        finally:
            self._syncing_ui = False

    def _rebuild_corner_chips(self, slot: Optional[ArtSlot]) -> None:
        while self.corner_chips_grid.count():
            item = self.corner_chips_grid.takeAt(0)
            w = item.widget()
            if w is not None:
                w.deleteLater()

        if slot is None or slot.shape == "disc":
            return

        radii = slot.ensure_corner_radii()
        n = len(slot.points)
        valid_sel = {i for i in self.canvas.selected_corner_indices if 0 <= i < n}
        self.canvas.selected_corner_indices = valid_sel

        cols = 3
        for idx in range(n):
            r_val = radii[idx]
            btn = QPushButton(f"E{idx + 1}: {r_val:.0f}px")
            btn.setCheckable(True)
            btn.setChecked(idx in valid_sel)
            btn.setMinimumHeight(26)
            btn.setStyleSheet(
                "QPushButton { padding: 2px 6px; font-size: 11px; border-radius: 4px; } "
                "QPushButton:checked { background-color: #ca8a04; color: #0f172a; font-weight: bold; border: 1px solid #facc15; }"
            )
            btn.toggled.connect(lambda chk, c_idx=idx: self._on_corner_chip_toggled(c_idx, chk))
            self.corner_chips_grid.addWidget(btn, idx // cols, idx % cols)

        if valid_sel:
            sel_txt = ", ".join(str(i + 1) for i in sorted(valid_sel))
            self.lbl_corner_target.setText(tr("art_studio.editing_corners", "Editing corner(s): {corners}", corners=sel_txt))
        else:
            self.lbl_corner_target.setText(tr("art_studio.no_corner_sel", "No corner selected (pick below or click on canvas):"))

    def _sync_slot_inspector(self) -> None:
        self._syncing_ui = True
        try:
            slot = self.canvas._find_slot(self.canvas.selected_slot_id)
            enabled = slot is not None
            self.prop_tabs.setEnabled(enabled)
            if slot is None:
                self.ed_slot_name.setText("")
                self.disc_props_widget.setVisible(False)
                self.text_props_widget.setVisible(False)
                self.vec_props_widget.setVisible(False)
                self.inner_frame_group.setVisible(False)
                return

            is_disc = slot.shape == "disc"
            is_text = slot.shape == "text"
            is_vec_or_quad = not is_disc

            self.ed_slot_name.setText(slot.name)
            self.cb_slot_blend.setCurrentText(slot.blend_mode)
            self.sp_slot_opacity.setValue(slot.opacity)
            self.chk_tpl_alpha.setChecked(slot.use_template_alpha_mask)

            b_idx = self.cb_slot_binding.findData(slot.media_binding or "")
            self.cb_slot_binding.setCurrentIndex(max(0, b_idx))
            self.cb_slot_binding.setEnabled(slot.is_media_zone)

            # Reencuadre interno
            self.inner_frame_group.setVisible(not is_text)
            if not is_text:
                self.cb_slot_fit.setCurrentText(slot.fit_mode)
                self.sp_slot_zoom.setValue(slot.inner_zoom)
                self.sp_slot_off_x.setValue(slot.inner_offset_x)
                self.sp_slot_off_y.setValue(slot.inner_offset_y)
                self.sp_slot_irot.setValue(slot.inner_rotation)
                self.btn_load_sample_img.setText(
                    tr("art_studio.btn_change_sticker", "🖼️ Change Overlay Image...")
                    if slot.shape == "sticker"
                    else tr("art_studio.btn_sample_img", "🖼️ Sample Image...")
                )

            # Disco
            self.disc_props_widget.setVisible(is_disc)
            if is_disc and slot.points:
                self.sp_disc_cx.setValue(float(slot.points[0][0]))
                self.sp_disc_cy.setValue(float(slot.points[0][1]))
                self.sp_disc_rout.setValue(float(slot.outer_radius))
                self.sp_disc_rin.setValue(float(slot.inner_radius))

            # Texto
            self.text_props_widget.setVisible(is_text)
            if is_text:
                self.ed_text_content.setText(slot.text_content)
                fam = load_custom_font_family(slot.font_file) or slot.font_family
                if fam:
                    self.cb_font_family.setCurrentText(fam)
                self.sp_font_size.setValue(int(slot.font_size))
                self.chk_font_bold.setChecked(bool(slot.font_bold))
                self.chk_font_italic.setChecked(bool(slot.font_italic))
                al_idx = self.cb_text_align.findData(slot.text_align or "center")
                self.cb_text_align.setCurrentIndex(max(0, al_idx))

                for btn_c, col_val in (
                    (self.btn_text_color, slot.text_color),
                    (self.btn_text_color2, slot.text_color2),
                    (self.btn_text_outline_color, slot.text_outline_color),
                ):
                    btn_c.setText(col_val.upper())
                    btn_c.setStyleSheet(_color_btn_style(col_val))
                self.chk_text_grad.setChecked(bool(slot.text_gradient_enabled))
                self.btn_text_color2.setEnabled(bool(slot.text_gradient_enabled))
                self.sp_text_outline_w.setValue(float(slot.text_outline_width))

            # Esquinas y Redondeo (Vector / Sticker / Texto)
            self.vec_props_widget.setVisible(is_vec_or_quad)
            if is_vec_or_quad:
                sel_corners = sorted(i for i in self.canvas.selected_corner_indices if 0 <= i < len(slot.points))
                has_v_sel = bool(sel_corners)
                self.sp_vertex_x.setEnabled(has_v_sel)
                self.sp_vertex_y.setEnabled(has_v_sel)
                if has_v_sel:
                    v0 = slot.points[sel_corners[0]]
                    self.sp_vertex_x.setValue(float(v0[0]))
                    self.sp_vertex_y.setValue(float(v0[1]))
                elif slot.points:
                    self.sp_vertex_x.setValue(float(slot.points[0][0]))
                    self.sp_vertex_y.setValue(float(slot.points[0][1]))

                can_round = slot.shape in ("vector", "sticker")
                self.sp_vertex_count.setEnabled(slot.shape == "vector")
                self.sp_vertex_count.setValue(max(3, len(slot.points)))
                self.chk_uniform_corners.setVisible(can_round)
                self.sp_corner_radius.setEnabled(can_round)

                radii = slot.ensure_corner_radii()
                self.chk_uniform_corners.setChecked(slot.uniform_corners)
                self.corner_sel_widget.setVisible(can_round and (not slot.uniform_corners))
                self._rebuild_corner_chips(slot if can_round else None)
                if slot.uniform_corners:
                    self.sp_corner_radius.setValue(radii[0] if radii else slot.corner_radius)
                else:
                    self.sp_corner_radius.setEnabled(can_round and bool(sel_corners))
                    self.sp_corner_radius.setValue(radii[sel_corners[0]] if sel_corners else 0.0)

            # Sub-pestaña 2: Estilos y Ajustes de Color
            self.chk_shadow.setChecked(bool(slot.shadow_enabled))
            self.btn_shadow_color.setText(slot.shadow_color.upper())
            self.btn_shadow_color.setStyleSheet(_color_btn_style(slot.shadow_color))
            self.sp_shadow_opacity.setValue(float(slot.shadow_opacity))
            self.sp_shadow_ox.setValue(float(slot.shadow_offset_x))
            self.sp_shadow_oy.setValue(float(slot.shadow_offset_y))
            self.sp_shadow_blur.setValue(float(slot.shadow_blur))

            self.chk_stroke.setChecked(bool(slot.stroke_enabled))
            self.btn_stroke_color.setText(slot.stroke_color.upper())
            self.btn_stroke_color.setStyleSheet(_color_btn_style(slot.stroke_color))
            self.sp_stroke_width.setValue(float(slot.stroke_width))
            self.sp_stroke_opacity.setValue(float(slot.stroke_opacity))

            self.chk_glow.setChecked(bool(slot.glow_enabled))
            self.btn_glow_color.setText(slot.glow_color.upper())
            self.btn_glow_color.setStyleSheet(_color_btn_style(slot.glow_color))
            self.sl_glow_blur.set_value(float(slot.glow_blur))
            self.sl_glow_choke.set_value(float(slot.glow_choke))
            self.sl_glow_opacity.set_value(float(slot.glow_opacity))

            self.chk_inner_glow.setChecked(bool(slot.inner_glow_enabled))
            self.btn_inner_glow_color.setText(slot.inner_glow_color.upper())
            self.btn_inner_glow_color.setStyleSheet(_color_btn_style(slot.inner_glow_color))
            self.sl_inner_glow_blur.set_value(float(slot.inner_glow_blur))
            self.sl_inner_glow_choke.set_value(float(slot.inner_glow_choke))
            self.sl_inner_glow_opacity.set_value(float(slot.inner_glow_opacity))
            self.cb_inner_glow_blend.setCurrentText(slot.inner_glow_blend_mode or "normal")

            self.grp_color_adj.setEnabled(not is_text)
            self.sp_adj_bright.setValue(float(slot.adj_brightness))
            self.sp_adj_contrast.setValue(float(slot.adj_contrast))
            self.sp_adj_sat.setValue(float(slot.adj_saturation))
            self.sp_adj_blur.setValue(float(slot.adj_blur))
        finally:
            self._syncing_ui = False

    # ------------------------------------------------------------------
    # Handlers de Propiedades (Lienzo, Geometría, Texto, Estilos y Color)
    # ------------------------------------------------------------------
    def _on_canvas_preset_chosen(self, idx: int) -> None:
        if self._syncing_ui or idx <= 0:
            return
        data = self.cb_canvas_preset.itemData(idx)
        if isinstance(data, tuple) and len(data) == 2:
            self._resize_canvas_to(int(data[0]), int(data[1]))

    def _on_canvas_size_edited(self) -> None:
        if self._syncing_ui:
            return
        self._resize_canvas_to(self.sp_canvas_w.value(), self.sp_canvas_h.value())

    def _resize_canvas_to(self, new_w: int, new_h: int) -> None:
        tpl = self.canvas.template
        old_w, old_h = max(1, int(tpl.canvas_width)), max(1, int(tpl.canvas_height))
        if new_w == old_w and new_h == old_h:
            return
        self.canvas.push_undo()
        sx, sy = new_w / float(old_w), new_h / float(old_h)
        s_avg = (sx + sy) * 0.5
        tpl.canvas_width = new_w
        tpl.canvas_height = new_h
        for s in tpl.slots:
            s.points = [[round(p[0] * sx, 1), round(p[1] * sy, 1)] for p in s.points]
            if s.shape == "disc":
                s.outer_radius = round(s.outer_radius * s_avg, 1)
                s.inner_radius = round(s.inner_radius * s_avg, 1)
        self.canvas.invalidate_render_cache()
        self.canvas.fit_to_view()
        self._mark_dirty()
        self._sync_ui_from_template()

    def _on_pick_canvas_bg_color(self) -> None:
        tpl = self.canvas.template
        init = QColor(tpl.background_color) if (tpl.background_color and QColor(tpl.background_color).isValid()) else QColor("#0F172A")
        chosen = QColorDialog.getColor(init, self, tr("art_studio.dlg.pick_bg", "Canvas Background Color"))
        if chosen.isValid():
            self.canvas.push_undo()
            tpl.background_color = chosen.name().upper()
            self._mark_dirty()
            self._sync_ui_from_template()
            self.canvas.update()

    def _on_clear_canvas_bg_color(self) -> None:
        if self.canvas.template.background_color:
            self.canvas.push_undo()
            self.canvas.template.background_color = ""
            self._mark_dirty()
            self._sync_ui_from_template()
            self.canvas.update()

    def _apply_tpl_props(self) -> None:
        if self._syncing_ui:
            return
        tpl = self.canvas.template
        tpl.name = self.ed_tpl_name.text().strip() or tpl.name
        tpl.template_blend_mode = self.cb_tpl_blend.currentText()
        tpl.template_opacity = float(self.sp_tpl_opacity.value())
        tpl.auto_trim = self.chk_auto_trim.isChecked()
        self._mark_dirty()
        self.canvas.update()

    def _apply_slot_props(self) -> None:
        if self._syncing_ui:
            return
        slot = self.canvas._find_slot(self.canvas.selected_slot_id)
        if slot is None:
            return
        new_name = self.ed_slot_name.text().strip() or slot.name
        name_changed = new_name != slot.name
        slot.name = new_name
        slot.blend_mode = self.cb_slot_blend.currentText()
        slot.opacity = float(self.sp_slot_opacity.value())
        slot.use_template_alpha_mask = self.chk_tpl_alpha.isChecked()
        if slot.is_media_zone:
            slot.media_binding = str(self.cb_slot_binding.currentData() or "")
        self.canvas.invalidate_render_cache(slot.id)
        if name_changed:
            self._sync_ui_from_template()
        self._mark_dirty()
        self.canvas.update()

    def _apply_slot_inner_framing(self) -> None:
        if self._syncing_ui:
            return
        slot = self.canvas._find_slot(self.canvas.selected_slot_id)
        if slot is None:
            return
        slot.fit_mode = self.cb_slot_fit.currentText()
        slot.inner_zoom = float(self.sp_slot_zoom.value())
        slot.inner_offset_x = float(self.sp_slot_off_x.value())
        slot.inner_offset_y = float(self.sp_slot_off_y.value())
        slot.inner_rotation = float(self.sp_slot_irot.value())
        self.canvas.invalidate_render_cache(slot.id)
        self._mark_dirty()
        self.canvas.update()

    def _on_reset_slot_inner_framing(self) -> None:
        slot = self.canvas._find_slot(self.canvas.selected_slot_id)
        if slot is None:
            return
        self.canvas.push_undo()
        slot.inner_zoom = 1.0
        slot.inner_offset_x = 0.0
        slot.inner_offset_y = 0.0
        slot.inner_rotation = 0.0
        self.canvas.invalidate_render_cache(slot.id)
        self._mark_dirty()
        self._sync_slot_inspector()
        self.canvas.update()

    def _on_disc_geom_changed(self) -> None:
        if self._syncing_ui:
            return
        slot = self.canvas._find_slot(self.canvas.selected_slot_id)
        if slot is None or slot.shape != "disc":
            return
        slot.points = [[round(self.sp_disc_cx.value(), 1), round(self.sp_disc_cy.value(), 1)]]
        slot.outer_radius = max(10.0, round(self.sp_disc_rout.value(), 1))
        slot.inner_radius = max(0.0, min(slot.outer_radius - 2.0, round(self.sp_disc_rin.value(), 1)))
        self.canvas.invalidate_render_cache(slot.id)
        self._mark_dirty()
        self.canvas.update()

    def _on_selected_vertex_xy_edited(self) -> None:
        if self._syncing_ui:
            return
        slot = self.canvas._find_slot(self.canvas.selected_slot_id)
        if slot is None or slot.shape == "disc":
            return
        targets = sorted(i for i in self.canvas.selected_corner_indices if 0 <= i < len(slot.points))
        if not targets:
            return
        idx0 = targets[0]
        slot.points[idx0] = [round(self.sp_vertex_x.value(), 1), round(self.sp_vertex_y.value(), 1)]
        self.canvas.invalidate_render_cache(slot.id)
        self._mark_dirty()
        self.canvas.update()

    def _on_insert_text_var(self, idx: int) -> None:
        if idx <= 0:
            return
        tok = str(self.cb_text_vars.itemData(idx) or "")
        self.cb_text_vars.setCurrentIndex(0)
        if tok:
            self.ed_text_content.setFocus()
            self.ed_text_content.insert(tok)

    def _on_pick_custom_font(self) -> None:
        slot = self.canvas._find_slot(self.canvas.selected_slot_id)
        if slot is None or slot.shape != "text":
            return
        start_dir = "Layouts/gtc-common/fonts" if os.path.isdir("Layouts/gtc-common/fonts") else ""
        path, _ = QFileDialog.getOpenFileName(
            self,
            tr("art_studio.dlg.pick_font", "Select Font (.ttf / .otf)"),
            start_dir,
            "Fonts (*.ttf *.otf)",
        )
        if path:
            fam = load_custom_font_family(path)
            if fam:
                self.canvas.push_undo()
                slot.font_file = path
                slot.font_family = fam
                self.canvas.invalidate_render_cache(slot.id)
                self._mark_dirty()
                self._sync_slot_inspector()
                self.canvas.update()

    def _on_text_props_changed(self) -> None:
        if self._syncing_ui:
            return
        slot = self.canvas._find_slot(self.canvas.selected_slot_id)
        if slot is None or slot.shape != "text":
            return
        slot.text_content = self.ed_text_content.text()
        chosen_fam = self.cb_font_family.currentText()
        if chosen_fam and chosen_fam != load_custom_font_family(slot.font_file):
            slot.font_file = ""
        slot.font_family = chosen_fam or "Segoe UI"
        slot.font_size = int(self.sp_font_size.value())
        slot.font_bold = self.chk_font_bold.isChecked()
        slot.font_italic = self.chk_font_italic.isChecked()
        slot.text_align = str(self.cb_text_align.currentData() or "center")
        slot.text_gradient_enabled = self.chk_text_grad.isChecked()
        self.btn_text_color2.setEnabled(slot.text_gradient_enabled)
        slot.text_outline_width = float(self.sp_text_outline_w.value())
        self.canvas.invalidate_render_cache(slot.id)
        self._mark_dirty()
        self.canvas.update()

    def _pick_slot_color(self, attr_name: str, btn: QPushButton) -> None:
        slot = self.canvas._find_slot(self.canvas.selected_slot_id)
        if slot is None:
            return
        cur_hex = str(getattr(slot, attr_name, "#FFFFFF") or "#FFFFFF")
        chosen = QColorDialog.getColor(QColor(cur_hex), self, tr("art_studio.dlg.pick_color", "Select Color"))
        if chosen.isValid():
            self.canvas.push_undo()
            hex_up = chosen.name().upper()
            setattr(slot, attr_name, hex_up)
            btn.setText(hex_up)
            btn.setStyleSheet(_color_btn_style(hex_up))
            self.canvas.invalidate_render_cache(slot.id)
            self._mark_dirty()
            self.canvas.update()

    def _on_fx_props_changed(self) -> None:
        if self._syncing_ui:
            return
        slot = self.canvas._find_slot(self.canvas.selected_slot_id)
        if slot is None:
            return
        slot.shadow_enabled = self.chk_shadow.isChecked()
        slot.shadow_opacity = float(self.sp_shadow_opacity.value())
        slot.shadow_offset_x = float(self.sp_shadow_ox.value())
        slot.shadow_offset_y = float(self.sp_shadow_oy.value())
        slot.shadow_blur = float(self.sp_shadow_blur.value())

        slot.stroke_enabled = self.chk_stroke.isChecked()
        slot.stroke_width = float(self.sp_stroke_width.value())
        slot.stroke_opacity = float(self.sp_stroke_opacity.value())

        slot.glow_enabled = self.chk_glow.isChecked()
        slot.glow_blur = float(self.sl_glow_blur.value())
        slot.glow_choke = float(self.sl_glow_choke.value())
        slot.glow_opacity = float(self.sl_glow_opacity.value())

        slot.inner_glow_enabled = self.chk_inner_glow.isChecked()
        slot.inner_glow_blur = float(self.sl_inner_glow_blur.value())
        slot.inner_glow_choke = float(self.sl_inner_glow_choke.value())
        slot.inner_glow_opacity = float(self.sl_inner_glow_opacity.value())
        slot.inner_glow_blend_mode = self.cb_inner_glow_blend.currentText()

        slot.adj_brightness = float(self.sp_adj_bright.value())
        slot.adj_contrast = float(self.sp_adj_contrast.value())
        slot.adj_saturation = float(self.sp_adj_sat.value())
        slot.adj_blur = float(self.sp_adj_blur.value())

        self.canvas.invalidate_render_cache(slot.id)
        self._mark_dirty()
        self.canvas.update()

    def _on_reset_color_adjustments(self) -> None:
        slot = self.canvas._find_slot(self.canvas.selected_slot_id)
        if slot is None:
            return
        self.canvas.push_undo()
        slot.adj_brightness = 0.0
        slot.adj_contrast = 0.0
        slot.adj_saturation = 0.0
        slot.adj_blur = 0.0
        self.canvas.invalidate_render_cache(slot.id)
        self._mark_dirty()
        self._sync_slot_inspector()
        self.canvas.update()

    def _on_corner_chip_toggled(self, corner_idx: int, checked: bool) -> None:
        if self._syncing_ui:
            return
        if checked:
            self.canvas.selected_corner_indices.add(corner_idx)
        else:
            self.canvas.selected_corner_indices.discard(corner_idx)
        self._sync_slot_inspector()
        self.canvas.update()

    def _on_select_all_corners(self) -> None:
        slot = self.canvas._find_slot(self.canvas.selected_slot_id)
        if slot is None or slot.shape == "disc":
            return
        self.canvas.selected_corner_indices = set(range(len(slot.points)))
        self._sync_slot_inspector()
        self.canvas.update()

    def _on_select_no_corners(self) -> None:
        self.canvas.selected_corner_indices.clear()
        self._sync_slot_inspector()
        self.canvas.update()

    def _on_vertex_count_changed(self, count: int) -> None:
        if self._syncing_ui:
            return
        slot = self.canvas._find_slot(self.canvas.selected_slot_id)
        if slot is None or slot.shape != "vector" or count == len(slot.points):
            return
        self.canvas.push_undo()
        slot.set_vertex_count(count)
        self.canvas.selected_corner_indices = {i for i in self.canvas.selected_corner_indices if i < len(slot.points)}
        self.canvas.invalidate_render_cache(slot.id)
        self._mark_dirty()
        self._sync_slot_inspector()
        self.canvas.update()

    def _on_uniform_corners_toggled(self, uniform: bool) -> None:
        if self._syncing_ui:
            return
        slot = self.canvas._find_slot(self.canvas.selected_slot_id)
        if slot is None or slot.shape == "disc":
            return
        self.canvas.push_undo()
        slot.uniform_corners = bool(uniform)
        radii = slot.ensure_corner_radii()
        if uniform:
            val = float(self.sp_corner_radius.value())
            slot.corner_radius = val
            slot.corner_radii = [val] * len(slot.points)
            self.canvas.selected_corner_indices.clear()
        else:
            self.canvas.selected_corner_indices.clear()
            slot.corner_radii = list(radii)
        self.canvas.invalidate_render_cache(slot.id)
        self._mark_dirty()
        self._sync_slot_inspector()
        self.canvas.update()

    def _on_corner_radius_changed(self, value: float) -> None:
        if self._syncing_ui:
            return
        slot = self.canvas._find_slot(self.canvas.selected_slot_id)
        if slot is None or slot.shape == "disc":
            return
        val = max(0.0, float(value))
        slot.ensure_corner_radii()
        if slot.uniform_corners:
            slot.corner_radius = val
            slot.corner_radii = [val] * len(slot.points)
        else:
            targets = {i for i in self.canvas.selected_corner_indices if 0 <= i < len(slot.points)}
            if not targets:
                return
            for i in targets:
                slot.corner_radii[i] = val
            for idx in range(self.corner_chips_grid.count()):
                item = self.corner_chips_grid.itemAt(idx)
                w = item.widget() if item else None
                if isinstance(w, QPushButton) and idx < len(slot.corner_radii):
                    w.setText(f"E{idx + 1}: {slot.corner_radii[idx]:.0f}px")
        self.canvas.invalidate_render_cache(slot.id)
        self._mark_dirty()
        self.canvas.update()

    # ------------------------------------------------------------------
    # Generar Media: Pila Multi-Imagen por Vector y Exportación
    # ------------------------------------------------------------------
    def _on_gen_add_sub_images(self) -> None:
        slot = self.gen_canvas._find_slot(self.gen_canvas.selected_slot_id)
        if slot is None or not slot.is_media_zone:
            return
        paths, _ = QFileDialog.getOpenFileNames(
            self,
            tr("art_studio.gen.dlg_add_subimg", "Select Image(s) to Add into Vector"),
            "",
            "Images (*.png *.jpg *.jpeg *.webp *.bmp)",
        )
        if not paths:
            return
        for p in paths:
            if p and os.path.isfile(p):
                self.gen_canvas.add_sub_image_to_slot(slot, p)
        self.gen_canvas.invalidate_render_cache(slot.id)
        self._sync_gen_inspector()
        self.gen_canvas.update()

    def _on_gen_replace_sub_image(self) -> None:
        slot = self.gen_canvas._find_slot(self.gen_canvas.selected_slot_id)
        if slot is None or not slot.is_media_zone:
            return
        active_sub = self.gen_canvas.get_active_sub_image(slot)
        if active_sub is None:
            self._on_gen_add_sub_images()
            return
        path, _ = QFileDialog.getOpenFileName(
            self,
            tr("art_studio.dlg.pick_zone_img", "Select Image for Layer"),
            "",
            "Images (*.png *.jpg *.jpeg *.webp *.bmp)",
        )
        if not path or not os.path.isfile(path):
            return
        active_sub.image_path = path
        active_sub.name = Path(path).name
        self.gen_canvas.invalidate_render_cache(slot.id)
        self._sync_gen_inspector()
        self.gen_canvas.update()

    def _on_gen_subimg_row_changed(self, row: int) -> None:
        if self._syncing_ui or row < 0:
            return
        slot = self.gen_canvas._find_slot(self.gen_canvas.selected_slot_id)
        if slot is None or not slot.is_media_zone:
            return
        it = self.gen_subimg_list.item(row)
        if it is None:
            return
        sub_id = str(it.data(Qt.ItemDataRole.UserRole) or "")
        if sub_id:
            self.gen_canvas.set_active_sub_image(slot.id, sub_id)
            self._sync_gen_subimg_controls()

    def _toggle_gen_sub_image_visibility(self, sub_id: str, visible: bool) -> None:
        slot = self.gen_canvas._find_slot(self.gen_canvas.selected_slot_id)
        if slot is None:
            return
        for sub in slot.sub_images:
            if sub.id == sub_id:
                sub.visible = bool(visible)
                break
        self.gen_canvas.invalidate_render_cache(slot.id)
        self._sync_gen_inspector()
        self.gen_canvas.update()

    def _delete_gen_sub_image(self, sub_id: str) -> None:
        slot = self.gen_canvas._find_slot(self.gen_canvas.selected_slot_id)
        if slot is None:
            return
        slot.sub_images = [s for s in slot.sub_images if s.id != sub_id]
        if slot.sub_images:
            if self.gen_canvas.selected_sub_image_by_slot.get(slot.id) == sub_id:
                self.gen_canvas.selected_sub_image_by_slot[slot.id] = slot.sub_images[-1].id
        else:
            self.gen_canvas.selected_sub_image_by_slot.pop(slot.id, None)
        self.gen_canvas.invalidate_render_cache(slot.id)
        self._sync_gen_inspector()
        self.gen_canvas.update()

    def _move_gen_sub_image(self, direction: int) -> None:
        """Reordena la sub-imagen activa en la lista visual (`-1` = subir/encima, `+1` = bajar/debajo)."""
        slot = self.gen_canvas._find_slot(self.gen_canvas.selected_slot_id)
        if slot is None or len(slot.sub_images) < 2:
            return
        active_sub = self.gen_canvas.get_active_sub_image(slot)
        if active_sub is None:
            return
        try:
            idx = next(i for i, s in enumerate(slot.sub_images) if s.id == active_sub.id)
        except StopIteration:
            return
        # En slot.sub_images: mayor índice = más arriba/encima; en la lista visual: fila 0 = encima
        new_idx = idx - direction
        if new_idx < 0 or new_idx >= len(slot.sub_images):
            return
        slot.sub_images[idx], slot.sub_images[new_idx] = slot.sub_images[new_idx], slot.sub_images[idx]
        self.gen_canvas.set_active_sub_image(slot.id, active_sub.id)
        self.gen_canvas.invalidate_render_cache(slot.id)
        self._sync_gen_inspector()
        self.gen_canvas.update()

    def _sync_gen_inspector(self) -> None:
        self._syncing_ui = True
        try:
            self.gen_slot_list.clear()
            media_slots = [s for s in self.gen_canvas.template.slots if s.is_media_zone]
            if self.gen_canvas.selected_slot_id not in {s.id for s in media_slots}:
                self.gen_canvas.selected_slot_id = media_slots[0].id if media_slots else None

            sel_row = -1
            for i, s in enumerate(media_slots):
                cnt = len(s.sub_images)
                badge = f" [{cnt}]" if cnt > 0 else ""
                self.gen_slot_list.addItem(f"{s.name} ({shape_display_name(s.shape)}){badge}")
                if s.id == self.gen_canvas.selected_slot_id:
                    sel_row = i
            if sel_row >= 0:
                self.gen_slot_list.setCurrentRow(sel_row)

            slot = self.gen_canvas._find_slot(self.gen_canvas.selected_slot_id)
            self.gen_subimg_list.clear()
            if slot is not None and slot.is_media_zone:
                active_sub = self.gen_canvas.get_active_sub_image(slot)
                active_sub_id = active_sub.id if active_sub is not None else ""
                sel_sub_row = -1
                # Mostrar de encima (último en sub_images) hacia abajo (primero en sub_images)
                visual_subs = list(reversed(slot.sub_images))
                total_subs = len(visual_subs)
                for row_idx, sub in enumerate(visual_subs):
                    order_num = total_subs - row_idx
                    it = QListWidgetItem()
                    it.setData(Qt.ItemDataRole.UserRole, sub.id)
                    it.setToolTip(sub.image_path)
                    self.gen_subimg_list.addItem(it)

                    row_w = QWidget()
                    row_w.setMinimumHeight(28)
                    row_l = QHBoxLayout(row_w)
                    row_l.setContentsMargins(4, 2, 4, 2)
                    row_l.setSpacing(4)

                    btn_vis = QPushButton("👁" if sub.visible else "🚫")
                    btn_vis.setCheckable(True)
                    btn_vis.setChecked(sub.visible)
                    btn_vis.setFixedSize(24, 22)
                    btn_vis.setStyleSheet("padding: 0px; font-size: 11px;")
                    btn_vis.toggled.connect(lambda checked, sid=sub.id: self._toggle_gen_sub_image_visibility(sid, checked))
                    row_l.addWidget(btn_vis)

                    disp_name = sub.name or Path(sub.image_path).name or f"Img {order_num}"
                    lbl_name = QLabel(f"#{order_num} · {disp_name}")
                    lbl_name.setStyleSheet("font-size: 11px;" + ("" if sub.visible else " color: #64748b;"))
                    lbl_name.setSizePolicy(QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Preferred)
                    lbl_name.setToolTip(sub.image_path)
                    row_l.addWidget(lbl_name, 1)

                    btn_del = QPushButton("🗑")
                    btn_del.setFixedSize(24, 22)
                    btn_del.setStyleSheet("padding: 0px; font-size: 11px;")
                    btn_del.setToolTip(tr("art_studio.gen.tip_del_subimg", "Remove this image from zone"))
                    btn_del.clicked.connect(lambda _=False, sid=sub.id: self._delete_gen_sub_image(sid))
                    row_l.addWidget(btn_del)

                    it.setSizeHint(QSize(0, 30))
                    self.gen_subimg_list.setItemWidget(it, row_w)
                    if sub.id == active_sub_id:
                        sel_sub_row = row_idx

                if sel_sub_row >= 0:
                    self.gen_subimg_list.setCurrentRow(sel_sub_row)
        finally:
            self._syncing_ui = False

        self._sync_gen_subimg_controls()

    def _sync_gen_subimg_controls(self) -> None:
        self._syncing_ui = True
        try:
            slot = self.gen_canvas._find_slot(self.gen_canvas.selected_slot_id)
            has_zone = slot is not None and slot.is_media_zone
            active_sub = self.gen_canvas.get_active_sub_image(slot) if has_zone else None
            has_sub = active_sub is not None
            sub_count = len(slot.sub_images) if (has_zone and slot is not None) else 0

            self.btn_gen_add_img.setEnabled(has_zone)
            self.btn_gen_replace_img.setEnabled(has_sub)
            can_reorder = has_sub and sub_count >= 2
            if can_reorder and slot is not None and active_sub is not None:
                sub_idx = next((i for i, s in enumerate(slot.sub_images) if s.id == active_sub.id), -1)
                self.btn_gen_sub_up.setEnabled(sub_idx >= 0 and sub_idx < sub_count - 1)
                self.btn_gen_sub_down.setEnabled(sub_idx > 0)
            else:
                self.btn_gen_sub_up.setEnabled(False)
                self.btn_gen_sub_down.setEnabled(False)

            for w in (
                self.cb_gen_fit,
                self.cb_gen_blend,
                self.sp_gen_opacity,
                self.sp_gen_zoom,
                self.sp_gen_off_x,
                self.sp_gen_off_y,
                self.sp_gen_irot,
                self.btn_gen_fliph,
                self.btn_gen_flipv,
                self.btn_gen_center,
                self.chk_gen_iglow,
                self.btn_gen_iglow_color,
                self.sl_gen_iglow_blur,
                self.sl_gen_iglow_choke,
                self.sl_gen_iglow_opacity,
                self.cb_gen_iglow_blend,
                self.chk_gen_oglow,
                self.btn_gen_oglow_color,
                self.sl_gen_oglow_blur,
                self.sl_gen_oglow_choke,
                self.sl_gen_oglow_opacity,
            ):
                w.setEnabled(has_sub)

            if not has_sub or active_sub is None:
                return

            self.cb_gen_fit.setCurrentText(active_sub.fit_mode)
            self.cb_gen_blend.setCurrentText(active_sub.blend_mode)
            self.sp_gen_opacity.setValue(float(active_sub.opacity))
            self.sp_gen_zoom.setValue(float(active_sub.inner_zoom))
            self.sp_gen_off_x.setValue(float(active_sub.inner_offset_x))
            self.sp_gen_off_y.setValue(float(active_sub.inner_offset_y))
            self.sp_gen_irot.setValue(float(active_sub.inner_rotation))
            self.btn_gen_fliph.setChecked(bool(active_sub.flip_h))
            self.btn_gen_flipv.setChecked(bool(active_sub.flip_v))

            self.chk_gen_iglow.setChecked(bool(active_sub.inner_glow_enabled))
            self.btn_gen_iglow_color.setText(active_sub.inner_glow_color.upper())
            self.btn_gen_iglow_color.setStyleSheet(_color_btn_style(active_sub.inner_glow_color))
            self.sl_gen_iglow_blur.set_value(float(active_sub.inner_glow_blur))
            self.sl_gen_iglow_choke.set_value(float(active_sub.inner_glow_choke))
            self.sl_gen_iglow_opacity.set_value(float(active_sub.inner_glow_opacity))
            self.cb_gen_iglow_blend.setCurrentText(active_sub.inner_glow_blend_mode or "normal")

            self.chk_gen_oglow.setChecked(bool(active_sub.glow_enabled))
            self.btn_gen_oglow_color.setText(active_sub.glow_color.upper())
            self.btn_gen_oglow_color.setStyleSheet(_color_btn_style(active_sub.glow_color))
            self.sl_gen_oglow_blur.set_value(float(active_sub.glow_blur))
            self.sl_gen_oglow_choke.set_value(float(active_sub.glow_choke))
            self.sl_gen_oglow_opacity.set_value(float(active_sub.glow_opacity))
        finally:
            self._syncing_ui = False

    def _pick_gen_subimg_color(self, attr_name: str, btn: QPushButton) -> None:
        slot = self.gen_canvas._find_slot(self.gen_canvas.selected_slot_id)
        if slot is None:
            return
        active_sub = self.gen_canvas.get_active_sub_image(slot)
        if active_sub is None:
            return
        fallback = "#000000" if attr_name == "inner_glow_color" else "#38BDF8"
        cur_hex = str(getattr(active_sub, attr_name, fallback) or fallback)
        chosen = QColorDialog.getColor(QColor(cur_hex), self, tr("art_studio.dlg.pick_color", "Select Color"))
        if chosen.isValid():
            hex_up = chosen.name().upper()
            setattr(active_sub, attr_name, hex_up)
            btn.setText(hex_up)
            btn.setStyleSheet(_color_btn_style(hex_up))
            self.gen_canvas.invalidate_render_cache(slot.id)
            self.gen_canvas.update()

    def _apply_gen_props(self) -> None:
        if self._syncing_ui:
            return
        slot = self.gen_canvas._find_slot(self.gen_canvas.selected_slot_id)
        if slot is None:
            return
        active_sub = self.gen_canvas.get_active_sub_image(slot)
        if active_sub is None:
            return
        active_sub.fit_mode = self.cb_gen_fit.currentText()
        active_sub.blend_mode = self.cb_gen_blend.currentText()
        active_sub.opacity = float(self.sp_gen_opacity.value())
        active_sub.inner_zoom = float(self.sp_gen_zoom.value())
        active_sub.inner_offset_x = float(self.sp_gen_off_x.value())
        active_sub.inner_offset_y = float(self.sp_gen_off_y.value())
        active_sub.inner_rotation = float(self.sp_gen_irot.value())
        active_sub.flip_h = bool(self.btn_gen_fliph.isChecked())
        active_sub.flip_v = bool(self.btn_gen_flipv.isChecked())

        active_sub.inner_glow_enabled = self.chk_gen_iglow.isChecked()
        active_sub.inner_glow_blur = float(self.sl_gen_iglow_blur.value())
        active_sub.inner_glow_choke = float(self.sl_gen_iglow_choke.value())
        active_sub.inner_glow_opacity = float(self.sl_gen_iglow_opacity.value())
        active_sub.inner_glow_blend_mode = self.cb_gen_iglow_blend.currentText()

        active_sub.glow_enabled = self.chk_gen_oglow.isChecked()
        active_sub.glow_blur = float(self.sl_gen_oglow_blur.value())
        active_sub.glow_choke = float(self.sl_gen_oglow_choke.value())
        active_sub.glow_opacity = float(self.sl_gen_oglow_opacity.value())

        self.gen_canvas.invalidate_render_cache(slot.id)
        self.gen_canvas.update()

    def _on_reset_gen_framing(self) -> None:
        slot = self.gen_canvas._find_slot(self.gen_canvas.selected_slot_id)
        if slot is None:
            return
        active_sub = self.gen_canvas.get_active_sub_image(slot)
        if active_sub is None:
            return
        active_sub.inner_zoom = 1.0
        active_sub.inner_offset_x = 0.0
        active_sub.inner_offset_y = 0.0
        active_sub.inner_rotation = 0.0
        active_sub.flip_h = False
        active_sub.flip_v = False
        self.gen_canvas.invalidate_render_cache(slot.id)
        self._sync_gen_subimg_controls()
        self.gen_canvas.update()

    def _on_export_single(self) -> None:
        ext_sel = str(self.cb_gen_format.currentData() or ".png")
        ss = int(self.cb_gen_ss.currentData() or 2)
        do_trim = self.chk_gen_autotrim.isChecked()

        default_stem = self.gen_canvas.template.name or "art"

        out_path, _ = QFileDialog.getSaveFileName(
            self,
            tr("art_studio.gen.dlg_export_single", "Export Artwork"),
            f"{default_stem}{ext_sel}",
            "PNG (*.png);;WebP (*.webp);;JPEG (*.jpg)",
        )
        if not out_path:
            return
        result = render_template(
            self.gen_canvas.template,
            self.gen_canvas.slot_image_overrides,
            supersample=ss,
            apply_auto_trim=do_trim,
        )
        ext = Path(out_path).suffix.lower()
        fmt = "JPEG" if ext in (".jpg", ".jpeg") else ("WEBP" if ext == ".webp" else "PNG")
        result.save(out_path, fmt, 92 if fmt in ("JPEG", "WEBP") else -1)
        clear_media_cache()
        QMessageBox.information(
            self,
            "Art Studio",
            tr("art_studio.msg.exported_single", "Artwork exported:\n{path}", path=out_path),
        )

    def _on_batch_generate(self) -> None:
        tpl = self.gen_canvas.template
        media_slots = [s for s in tpl.slots if s.is_media_zone]
        active_slot_id = self.gen_canvas.selected_slot_id or (media_slots[0].id if media_slots else "")
        if not active_slot_id:
            QMessageBox.warning(self, "Art Studio", tr("art_studio.msg.select_tpl_first", "Select a template and zone first."))
            return

        ext = str(self.cb_gen_format.currentData() or ".png")
        ss = int(self.cb_gen_ss.currentData() or 2)
        tpl.auto_trim = self.chk_gen_autotrim.isChecked()

        src_dir = QFileDialog.getExistingDirectory(
            self,
            tr("art_studio.gen.dlg_pick_src_dir", "Folder with source images (e.g. 2D boxart or snaps)"),
        )
        if not src_dir:
            return
        valid_exts = {".png", ".jpg", ".jpeg", ".webp", ".bmp"}
        batch_items = [
            (p.stem, str(p))
            for p in sorted(Path(src_dir).iterdir())
            if p.is_file() and p.suffix.lower() in valid_exts
        ]
        if not batch_items:
            QMessageBox.information(self, "Art Studio", tr("art_studio.msg.no_imgs_in_folder", "No images found in the selected folder."))
            return

        out_dir = QFileDialog.getExistingDirectory(
            self,
            tr("art_studio.gen.dlg_pick_out_dir", "Output folder for generated artworks"),
        )
        if not out_dir:
            return

        dlg = QProgressDialog(
            tr("art_studio.gen.progress_label", "Generating batch artworks..."),
            tr("common.cancel", "Cancel"),
            0,
            len(batch_items),
            self,
        )
        dlg.setWindowModality(Qt.WindowModality.WindowModal)
        dlg.show()

        active_slot = self.gen_canvas._find_slot(active_slot_id)
        active_sub = self.gen_canvas.get_active_sub_image(active_slot) if active_slot is not None else None
        active_sub_id = active_sub.id if active_sub is not None else ""

        self._batch_worker = _BatchWorker(
            tpl,
            batch_items,
            active_slot_id,
            out_dir,
            ext,
            supersample=ss,
            sub_image_id=active_sub_id,
        )
        self._batch_worker.progress.connect(lambda i, t, name: (dlg.setValue(i), dlg.setLabelText(f"{i}/{t}: {name}")))
        dlg.canceled.connect(self._batch_worker.cancel_event.set)

        def _done(ok_cnt: int, err_cnt: int) -> None:
            dlg.close()
            clear_media_cache()
            QMessageBox.information(
                self,
                tr("art_studio.msg.batch_done_title", "Art Studio — Batch Completed"),
                tr(
                    "art_studio.msg.batch_done_body",
                    "Generated: {ok}\nFailed: {err}\nFolder: {folder}",
                    ok=ok_cnt,
                    err=err_cnt,
                    folder=out_dir,
                ),
            )

        self._batch_worker.finished_batch.connect(_done)
        self._batch_worker.start()
