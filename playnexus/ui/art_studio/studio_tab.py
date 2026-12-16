"""Pestaña principal de PlayNexus Art Studio.

Organizada en 2 pestañas independientes:
1. Crear Template: diseño de zonas, pila de capas estilo Photoshop y guardado (.pnart).
2. Generar Media: selección de template guardado, carga/reencuadre de imagen y exportación 1x1 o en lote.
"""

from __future__ import annotations

import os
import shutil
import threading
from pathlib import Path
from typing import Optional

from PySide6.QtCore import QSize, Qt, QThread, Signal
from PySide6.QtGui import QImageReader
from PySide6.QtWidgets import (
    QAbstractItemView,
    QCheckBox,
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
    QLineEdit,
    QListWidget,
    QListWidgetItem,
    QMenu,
    QMessageBox,
    QProgressDialog,
    QPushButton,
    QScrollArea,
    QSpinBox,
    QSplitter,
    QTabWidget,
    QTreeWidget,
    QTreeWidgetItem,
    QVBoxLayout,
    QWidget,
)

from playnexus.services.art_studio import (
    ArtSlot,
    ArtTemplate,
    VALID_BLEND_MODES,
    VALID_FIT_MODES,
    batch_render_template,
    render_template,
    shape_display_name,
)
from playnexus.ui.art_studio.canvas import ArtStudioCanvas


_TEMPLATES_DIR = Path("art_studio_templates")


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
        items: list[tuple[str, str]],
        slot_id: str,
        output_dir: str,
        output_ext: str = ".png",
    ):
        super().__init__()
        self.template = template
        self.items = items
        self.slot_id = slot_id
        self.output_dir = output_dir
        self.output_ext = output_ext
        self.cancel_event = threading.Event()

    def run(self) -> None:
        ok, err, _ = batch_render_template(
            self.template,
            self.items,
            slot_id=self.slot_id,
            output_dir=self.output_dir,
            output_ext=self.output_ext,
            supersample=2,
            progress_cb=lambda idx, total, stem: self.progress.emit(idx, total, stem),
            cancel_event=self.cancel_event,
        )
        self.finished_batch.emit(ok, err)


class ArtStudioWidget(QWidget):
    """Interfaz completa de PlayNexus Art Studio con 2 pestañas."""

    def __init__(self, db=None, parent: Optional[QWidget] = None):
        super().__init__(parent)
        self.db = db
        self._syncing_ui = False
        self._is_dirty = False
        self._batch_worker: Optional[_BatchWorker] = None
        self._current_pnart_path: Optional[Path] = None

        self._build_ui()
        self.canvas.set_template(ArtTemplate(name="", slots=[]))
        self.refresh_templates_list()
        self.tpl_list.blockSignals(True)
        self.tpl_list.clearSelection()
        self.tpl_list.setCurrentItem(None)
        self.tpl_list.blockSignals(False)
        self._sync_ui_from_template()
        self._set_template_editable(False)

    def _build_ui(self) -> None:
        root = QVBoxLayout(self)
        root.setContentsMargins(6, 6, 6, 6)
        root.setSpacing(6)

        self.studio_tabs = QTabWidget(self)
        root.addWidget(self.studio_tabs, 1)

        self.studio_tabs.addTab(self._build_create_tab(), "🛠️ Crear Template")
        self.studio_tabs.addTab(self._build_generate_tab(), "🎨 Generar Media")

        self._sync_ui_from_template()

    # ------------------------------------------------------------------
    # Pestaña 1: Crear Template
    # ------------------------------------------------------------------
    def _build_create_tab(self) -> QWidget:
        tab = QWidget()
        lay = QHBoxLayout(tab)
        lay.setContentsMargins(4, 4, 4, 4)

        splitter = QSplitter(Qt.Orientation.Horizontal, tab)
        lay.addWidget(splitter)

        # Izquierda: Templates + Agregar Zona
        left = QWidget()
        left_lay = QVBoxLayout(left)
        left_lay.setContentsMargins(4, 4, 4, 4)
        left_lay.setSpacing(6)

        hdr_tpl = QHBoxLayout()
        hdr_tpl.addWidget(QLabel("<b>Templates</b>"), 1)
        btn_new_folder = QPushButton("📁+")
        btn_new_folder.setFixedSize(32, 26)
        btn_new_folder.setStyleSheet("padding: 0px;")
        btn_new_folder.setToolTip("Nueva Carpeta")
        btn_new_folder.clicked.connect(self._on_new_folder)
        btn_new_tpl = QPushButton("+ Nuevo")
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

        row_tpl = QHBoxLayout()
        self.btn_edit_tpl = QPushButton("✏️ Editar")
        self.btn_edit_tpl.clicked.connect(self._on_edit_selected_template)
        self.btn_save_tpl = QPushButton("💾 Guardar")
        self.btn_save_tpl.clicked.connect(self._on_save_template)
        self.btn_del_tpl = QPushButton("🗑 Eliminar")
        self.btn_del_tpl.clicked.connect(self._on_delete_template)
        row_tpl.addWidget(self.btn_edit_tpl)
        row_tpl.addWidget(self.btn_save_tpl)
        row_tpl.addWidget(self.btn_del_tpl)
        left_lay.addLayout(row_tpl)

        self.btn_import_tpl = QPushButton("🖼️ Importar Imagen de Template...")
        self.btn_import_tpl.clicked.connect(self._on_import_template_png)
        left_lay.addWidget(self.btn_import_tpl)

        self.grp_add = QGroupBox("Agregar Zona")
        add_lay = QVBoxLayout(self.grp_add)
        btn_add_vec = QPushButton("+ Vector")
        btn_add_vec.setToolTip(
            "Agrega una forma vectorial (4 esquinas por defecto; podés elegir la cantidad de esquinas y su redondeo)"
        )
        btn_add_vec.clicked.connect(lambda: self._add_slot("vector"))
        btn_add_disc = QPushButton("+ Disco / CD")
        btn_add_disc.clicked.connect(lambda: self._add_slot("disc"))
        add_lay.addWidget(btn_add_vec)
        add_lay.addWidget(btn_add_disc)
        left_lay.addWidget(self.grp_add)

        # Centro: Toolbar limpia + Canvas de edición
        center = QWidget()
        center_lay = QVBoxLayout(center)
        center_lay.setContentsMargins(0, 0, 0, 0)
        center_lay.setSpacing(6)

        tb = QHBoxLayout()
        btn_z_out = QPushButton("Zoom -")
        btn_z_out.clicked.connect(lambda: self.canvas.set_zoom(self.canvas._zoom / 1.2))
        btn_fit = QPushButton("Ajustar")
        btn_fit.clicked.connect(lambda: self.canvas.fit_to_view())
        btn_z_in = QPushButton("Zoom +")
        btn_z_in.clicked.connect(lambda: self.canvas.set_zoom(self.canvas._zoom * 1.2))
        self.chk_guides = QCheckBox("Ver Guías")
        self.chk_guides.setChecked(True)
        self.chk_guides.toggled.connect(self._on_toggle_guides)
        self.btn_undo = QPushButton("Deshacer")
        self.btn_undo.clicked.connect(self._on_undo)
        self.btn_redo = QPushButton("Rehacer")
        self.btn_redo.clicked.connect(self._on_redo)

        for w in (btn_z_out, btn_fit, btn_z_in, self.chk_guides, self.btn_undo, self.btn_redo):
            tb.addWidget(w)
        tb.addStretch(1)
        center_lay.addLayout(tb)

        self.canvas = ArtStudioCanvas()
        self.canvas.edit_mode = True
        self.canvas.slot_selected.connect(self._on_canvas_slot_selected)
        self.canvas.slot_modified.connect(self._on_canvas_slot_modified)
        self.canvas.corners_selected.connect(self._on_canvas_corners_selected)
        self.canvas.image_dropped_on_slot.connect(self._on_image_dropped_on_slot)
        self.canvas.template_image_dropped.connect(self._load_template_image)
        center_lay.addWidget(self.canvas, 1)

        # Derecha: Propiedades + Capas estilo Photoshop (dentro de QScrollArea para no apiñar controles)
        right_scroll = QScrollArea()
        right_scroll.setWidgetResizable(True)
        right_scroll.setFrameShape(QFrame.Shape.NoFrame)
        right_scroll.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        right_scroll.setMinimumWidth(300)

        right = QWidget()
        right_lay = QVBoxLayout(right)
        right_lay.setContentsMargins(4, 4, 8, 8)
        right_lay.setSpacing(8)

        self.grp_tpl = QGroupBox("Template")
        form_tpl = QFormLayout(self.grp_tpl)
        self.ed_tpl_name = QLineEdit()
        self.ed_tpl_name.editingFinished.connect(self._apply_tpl_props)
        self.cb_tpl_blend = QComboBox()
        self.cb_tpl_blend.addItems(list(VALID_BLEND_MODES))
        self.cb_tpl_blend.currentTextChanged.connect(self._apply_tpl_props)
        form_tpl.addRow("Nombre:", self.ed_tpl_name)
        form_tpl.addRow("Fusión:", self.cb_tpl_blend)
        right_lay.addWidget(self.grp_tpl)

        self.grp_slots = QGroupBox("Capas (Arriba = Delante)")
        slots_lay = QVBoxLayout(self.grp_slots)
        self.slot_list = QListWidget()
        self.slot_list.setMinimumHeight(110)
        self.slot_list.setMaximumHeight(150)
        self.slot_list.setStyleSheet(
            "QListWidget::item { padding: 1px; border: none; } "
            "QListWidget::item:selected { background: rgba(56, 189, 248, 45); border: none; border-radius: 4px; }"
        )
        self.slot_list.currentRowChanged.connect(self._on_slot_row_changed)
        slots_lay.addWidget(self.slot_list)

        row_layer_order = QHBoxLayout()
        btn_layer_up = QPushButton("⬆ Subir Capa")
        btn_layer_up.clicked.connect(lambda: self._move_layer(-1))
        btn_layer_down = QPushButton("⬇ Bajar Capa")
        btn_layer_down.clicked.connect(lambda: self._move_layer(1))
        row_layer_order.addWidget(btn_layer_up)
        row_layer_order.addWidget(btn_layer_down)
        slots_lay.addLayout(row_layer_order)

        form_slot = QFormLayout()
        self.ed_slot_name = QLineEdit()
        self.ed_slot_name.editingFinished.connect(self._apply_slot_props)
        self.cb_slot_blend = QComboBox()
        self.cb_slot_blend.addItems(list(VALID_BLEND_MODES))
        self.cb_slot_blend.currentTextChanged.connect(self._apply_slot_props)
        self.sp_slot_opacity = QDoubleSpinBox()
        self.sp_slot_opacity.setRange(0.0, 1.0)
        self.sp_slot_opacity.setSingleStep(0.05)
        self.sp_slot_opacity.setValue(1.0)
        self.sp_slot_opacity.valueChanged.connect(self._apply_slot_props)
        self.chk_tpl_alpha = QCheckBox("Recortar con alfa del template")
        self.chk_tpl_alpha.toggled.connect(self._apply_slot_props)

        form_slot.addRow("Nombre zona:", self.ed_slot_name)
        form_slot.addRow("Fusión:", self.cb_slot_blend)
        form_slot.addRow("Opacidad:", self.sp_slot_opacity)
        form_slot.addRow("", self.chk_tpl_alpha)
        slots_lay.addLayout(form_slot)

        # Controles exclusivos de Vector: cantidad de esquinas y redondeo común / por esquina
        self.vec_props_widget = QGroupBox("Esquinas y Redondeo (Vector)")
        vec_lay = QVBoxLayout(self.vec_props_widget)
        vec_lay.setContentsMargins(8, 6, 8, 8)
        vec_lay.setSpacing(6)

        form_vec_top = QFormLayout()
        form_vec_top.setContentsMargins(0, 0, 0, 0)
        self.sp_vertex_count = QSpinBox()
        self.sp_vertex_count.setRange(3, 64)
        self.sp_vertex_count.setValue(4)
        self.sp_vertex_count.setToolTip(
            "Cantidad de esquinas del vector (también: doble clic en un borde para sumar o clic derecho en una esquina para quitar)"
        )
        self.sp_vertex_count.valueChanged.connect(self._on_vertex_count_changed)
        form_vec_top.addRow("Esquinas:", self.sp_vertex_count)

        self.sp_corner_radius = QDoubleSpinBox()
        self.sp_corner_radius.setRange(0.0, 1000.0)
        self.sp_corner_radius.setSingleStep(2.0)
        self.sp_corner_radius.setDecimals(1)
        self.sp_corner_radius.setSuffix(" px")
        self.sp_corner_radius.setToolTip("Nivel de redondeo en píxeles (0 = esquina recta)")
        self.sp_corner_radius.valueChanged.connect(self._on_corner_radius_changed)
        form_vec_top.addRow("Redondeo:", self.sp_corner_radius)
        vec_lay.addLayout(form_vec_top)

        self.chk_uniform_corners = QCheckBox("Valor común en todas las esquinas")
        self.chk_uniform_corners.setChecked(True)
        self.chk_uniform_corners.toggled.connect(self._on_uniform_corners_toggled)
        vec_lay.addWidget(self.chk_uniform_corners)

        self.corner_sel_widget = QWidget()
        csel_lay = QVBoxLayout(self.corner_sel_widget)
        csel_lay.setContentsMargins(0, 4, 0, 2)
        csel_lay.setSpacing(6)

        self.lbl_corner_target = QLabel("Esquinas a redondear:")
        self.lbl_corner_target.setWordWrap(True)
        self.lbl_corner_target.setStyleSheet("font-size: 11px; color: #94a3b8;")
        csel_lay.addWidget(self.lbl_corner_target)

        csel_btns = QHBoxLayout()
        csel_btns.setSpacing(6)
        btn_sel_all = QPushButton("Seleccionar todas")
        btn_sel_all.setMinimumHeight(26)
        btn_sel_all.setStyleSheet("padding: 2px 8px; font-size: 11px;")
        btn_sel_all.clicked.connect(self._on_select_all_corners)
        btn_sel_none = QPushButton("Limpiar")
        btn_sel_none.setMinimumHeight(26)
        btn_sel_none.setStyleSheet("padding: 2px 8px; font-size: 11px;")
        btn_sel_none.clicked.connect(self._on_select_no_corners)
        csel_btns.addWidget(btn_sel_all, 1)
        csel_btns.addWidget(btn_sel_none, 1)
        csel_lay.addLayout(csel_btns)

        self.corner_chips_host = QWidget()
        self.corner_chips_grid = QGridLayout(self.corner_chips_host)
        self.corner_chips_grid.setContentsMargins(0, 2, 0, 2)
        self.corner_chips_grid.setSpacing(6)
        csel_lay.addWidget(self.corner_chips_host)

        vec_lay.addWidget(self.corner_sel_widget)
        slots_lay.addWidget(self.vec_props_widget)

        row_slot_btns = QHBoxLayout()
        btn_load_img = QPushButton("Imagen de Prueba...")
        btn_load_img.setMinimumHeight(28)
        btn_load_img.clicked.connect(lambda: self._on_load_slot_image(self.canvas))
        row_slot_btns.addWidget(btn_load_img)
        slots_lay.addLayout(row_slot_btns)
        right_lay.addWidget(self.grp_slots)
        right_lay.addStretch(1)

        right_scroll.setWidget(right)

        splitter.addWidget(left)
        splitter.addWidget(center)
        splitter.addWidget(right_scroll)
        splitter.setSizes([220, 650, 320])
        return tab

    # ------------------------------------------------------------------
    # Pestaña 2: Generar Media
    # ------------------------------------------------------------------
    def _build_generate_tab(self) -> QWidget:
        tab = QWidget()
        lay = QHBoxLayout(tab)
        lay.setContentsMargins(4, 4, 4, 4)

        splitter = QSplitter(Qt.Orientation.Horizontal, tab)
        lay.addWidget(splitter)

        # Izquierda: Selector de Templates guardados
        left = QWidget()
        left_lay = QVBoxLayout(left)
        left_lay.setContentsMargins(4, 4, 4, 4)
        left_lay.setSpacing(6)
        left_lay.addWidget(QLabel("<b>Elegir Template</b>"))
        self.gen_tpl_list = _TemplateTreeWidget(allow_drag=False)
        self.gen_tpl_list.itemClicked.connect(self._on_gen_select_template)
        left_lay.addWidget(self.gen_tpl_list, 1)

        # Centro: Canvas bloqueado (solo preview + drop de imágenes)
        center = QWidget()
        center_lay = QVBoxLayout(center)
        center_lay.setContentsMargins(0, 0, 0, 0)
        center_lay.setSpacing(6)

        tb = QHBoxLayout()
        btn_z_out = QPushButton("Zoom -")
        btn_z_out.clicked.connect(lambda: self.gen_canvas.set_zoom(self.gen_canvas._zoom / 1.2))
        btn_fit = QPushButton("Ajustar")
        btn_fit.clicked.connect(lambda: self.gen_canvas.fit_to_view())
        btn_z_in = QPushButton("Zoom +")
        btn_z_in.clicked.connect(lambda: self.gen_canvas.set_zoom(self.gen_canvas._zoom * 1.2))
        lbl_hint = QLabel("Arrastrá una imagen sobre la zona o usá 'Cargar Imagen...'")
        lbl_hint.setStyleSheet("color: #94a3b8;")
        for w in (btn_z_out, btn_fit, btn_z_in, lbl_hint):
            tb.addWidget(w)
        tb.addStretch(1)
        center_lay.addLayout(tb)

        self.gen_canvas = ArtStudioCanvas()
        self.gen_canvas.edit_mode = False
        self.gen_canvas.slot_selected.connect(lambda _: self._sync_gen_inspector())
        self.gen_canvas.image_dropped_on_slot.connect(lambda *_: self._sync_gen_inspector())
        center_lay.addWidget(self.gen_canvas, 1)

        # Derecha: Reencuadre + Exportar / Batch
        right = QWidget()
        right_lay = QVBoxLayout(right)
        right_lay.setContentsMargins(4, 4, 4, 4)
        right_lay.setSpacing(8)

        grp_gen_slots = QGroupBox("Capas / Zonas del Template")
        gen_slots_lay = QVBoxLayout(grp_gen_slots)
        self.gen_slot_list = QListWidget()
        self.gen_slot_list.setMaximumHeight(130)
        self.gen_slot_list.currentRowChanged.connect(self._on_gen_slot_row_changed)
        gen_slots_lay.addWidget(self.gen_slot_list)
        right_lay.addWidget(grp_gen_slots)

        grp_fit = QGroupBox("Reencuadre de Imagen")
        form_fit = QFormLayout(grp_fit)
        self.cb_gen_fit = QComboBox()
        self.cb_gen_fit.addItems(list(VALID_FIT_MODES))
        self.cb_gen_fit.currentTextChanged.connect(self._apply_gen_props)
        self.sp_gen_zoom = QDoubleSpinBox()
        self.sp_gen_zoom.setRange(0.1, 5.0)
        self.sp_gen_zoom.setSingleStep(0.05)
        self.sp_gen_zoom.setValue(1.0)
        self.sp_gen_zoom.valueChanged.connect(self._apply_gen_props)
        form_fit.addRow("Ajuste:", self.cb_gen_fit)
        form_fit.addRow("Zoom interno:", self.sp_gen_zoom)
        right_lay.addWidget(grp_fit)

        btn_load = QPushButton("Cargar Imagen...")
        btn_load.clicked.connect(lambda: self._on_load_slot_image(self.gen_canvas))
        right_lay.addWidget(btn_load)

        right_lay.addStretch(1)

        btn_export = QPushButton("Exportar Imagen...")
        btn_export.clicked.connect(self._on_export_single)
        btn_batch = QPushButton("Generar en Lote para Lista...")
        btn_batch.clicked.connect(self._on_batch_generate)
        right_lay.addWidget(btn_export)
        right_lay.addWidget(btn_batch)

        splitter.addWidget(left)
        splitter.addWidget(center)
        splitter.addWidget(right)
        splitter.setSizes([220, 680, 260])
        return tab

    def _on_undo(self) -> None:
        if self.canvas.edit_mode and self.canvas.undo():
            self._mark_dirty()
            self._sync_ui_from_template()

    def _on_redo(self) -> None:
        if self.canvas.edit_mode and self.canvas.redo():
            self._mark_dirty()
            self._sync_ui_from_template()

    def _on_toggle_guides(self, checked: bool) -> None:
        self.canvas.show_guides = checked
        self.canvas.update()

    # ------------------------------------------------------------------
    # Templates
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

        # Detectar carpetas de agrupación (subdirectorios que NO contienen directamente un .pnart)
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
        name, ok = QInputDialog.getText(self, "Nueva Carpeta", "Nombre de la carpeta:")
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
            if tpl.template_image_path:
                img_name = Path(tpl.template_image_path).name
                cand = dst_tpl_dir / img_name
                if cand.is_file():
                    tpl.template_image_path = str(cand)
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
        act_root = menu.addAction("Mover a raíz")
        folders = []
        if _TEMPLATES_DIR.is_dir():
            for e in sorted(_TEMPLATES_DIR.iterdir(), key=lambda x: x.name.lower()):
                if e.is_dir() and not list(e.glob("*.pnart")):
                    folders.append(e.name)
        folder_acts = {menu.addAction(f"Mover a 📁 {f}"): f for f in folders}
        chosen = menu.exec(self.tpl_list.viewport().mapToGlobal(pos))
        if chosen == act_root:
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
        self.chk_guides.setEnabled(editable)
        self.btn_undo.setEnabled(editable)
        self.btn_redo.setEnabled(editable)
        self.btn_save_tpl.setEnabled(editable and self._is_dirty)
        self.btn_edit_tpl.setEnabled((not editable) and has_tree_sel)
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
        # Es un template: si ya es el mismo que se está editando activamente, no salir de edición por un clic accidental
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
        name, ok = QInputDialog.getText(self, "Nuevo Template", "Nombre del template:")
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

    def _on_import_template_png(self) -> None:
        if not self.canvas.edit_mode:
            return
        path, _ = QFileDialog.getOpenFileName(
            self, "Importar imagen de Template", "", "Imágenes (*.png *.webp *.jpg *.jpeg)"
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
            new_name, ok = QInputDialog.getText(self, "Renombrar Carpeta", "Nuevo nombre:", text=old_name)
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
                    tpl_dir = new_tpl_dir
            else:
                tpl_dir = old_tpl_dir
        else:
            folder = self._selected_folder_name()
            base_dir = (_TEMPLATES_DIR / folder) if folder else _TEMPLATES_DIR
            tpl_dir = base_dir / name
            tpl_dir.mkdir(parents=True, exist_ok=True)

        src_img = self.canvas.template.template_image_path
        if src_img and os.path.isfile(src_img):
            ext = Path(src_img).suffix or ".png"
            dst_img = tpl_dir / f"template{ext}"
            if Path(src_img).resolve() != dst_img.resolve():
                shutil.copy2(src_img, dst_img)
            self.canvas.template.template_image_path = str(dst_img)
        out = self.canvas.template.save_json(tpl_dir / f"{name}.pnart")
        self._current_pnart_path = out
        self._is_dirty = False
        self.refresh_templates_list()
        self._set_template_editable(False)
        QMessageBox.information(self, "Art Studio", f"Template guardado en:\n{out}")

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
                QMessageBox.warning(self, "Art Studio", f"No se pudo cargar el template:\n{exc}")

    def _on_gen_select_template(self, item: QTreeWidgetItem, _col: int = 0) -> None:
        data = item.data(0, Qt.ItemDataRole.UserRole)
        if not isinstance(data, tuple) or data[0] != "template":
            return
        path = data[1]
        if path and os.path.isfile(path):
            try:
                tpl = ArtTemplate.load_json(path)
                self.gen_canvas.set_template(tpl)
                self._sync_gen_inspector()
            except Exception as exc:
                QMessageBox.warning(self, "Art Studio", f"No se pudo cargar el template:\n{exc}")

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
    # Slots & Capas estilo Photoshop
    # ------------------------------------------------------------------
    def _add_slot(self, shape: str) -> None:
        self.canvas.push_undo()
        cw, ch = self.canvas.template.canvas_width, self.canvas.template.canvas_height
        idx = len(self.canvas.template.slots) + 1
        if shape == "disc":
            slot = ArtSlot(
                name=f"Disco {idx}",
                shape="disc",
                points=[[round(cw / 2.0, 1), round(ch / 2.0, 1)]],
                outer_radius=round(min(cw, ch) * 0.42, 1),
                inner_radius=round(min(cw, ch) * 0.08, 1),
            )
        else:
            slot = ArtSlot(
                name=f"Vector {idx}",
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
            )
        self.canvas.template.slots.append(slot)
        self.canvas.selected_slot_id = slot.id
        self.canvas.selected_corner_indices.clear()
        self._mark_dirty()
        self._sync_ui_from_template()
        self.canvas.update()

    def _delete_template_image(self) -> None:
        self.canvas.push_undo()
        self.canvas.template.template_image_path = ""
        self._mark_dirty()
        self._sync_ui_from_template()
        self.canvas.update()

    def _clear_slot_sample_image(self, sid: str) -> None:
        s = self.canvas._find_slot(sid)
        if s is not None:
            self.canvas.push_undo()
            s.sample_image_path = ""
            self._mark_dirty()
            self._sync_ui_from_template()
            self.canvas.update()

    def _delete_slot_by_id(self, sid: str) -> None:
        self.canvas.push_undo()
        self.canvas.template.slots = [s for s in self.canvas.template.slots if s.id != sid]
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
        if slot is None:
            return
        path, _ = QFileDialog.getOpenFileName(
            self, "Seleccionar imagen para la zona", "", "Imágenes (*.png *.jpg *.jpeg *.webp *.bmp)"
        )
        if path:
            target_canvas.push_undo()
            slot.sample_image_path = path
            if target_canvas is self.canvas:
                self._mark_dirty()
                self._sync_ui_from_template()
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
        items: list[tuple[int, str, str]] = [
            (int(tpl.template_z_index), "template", "__template__")
        ]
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
        if self._syncing_ui or row < 0 or row >= len(self.gen_canvas.template.slots):
            return
        self.gen_canvas.selected_slot_id = self.gen_canvas.template.slots[row].id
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

    def _sync_ui_from_template(self) -> None:
        self._syncing_ui = True
        try:
            tpl = self.canvas.template
            self.ed_tpl_name.setText(tpl.name)
            self.cb_tpl_blend.setCurrentText(tpl.template_blend_mode)

            self.slot_list.clear()
            sel_row = -1
            for i, (kind, ident) in enumerate(self._layered_items()):
                if kind == "template":
                    if not tpl.template_image_path:
                        continue
                    it = QListWidgetItem()
                    it.setData(Qt.ItemDataRole.UserRole, ("template", "__template__"))
                    self.slot_list.addItem(it)
                    row_w = QWidget()
                    row_w.setMinimumHeight(30)
                    row_l = QHBoxLayout(row_w)
                    row_l.setContentsMargins(6, 2, 4, 2)
                    row_l.setSpacing(4)
                    row_l.addWidget(QLabel("🖼️ Template PNG"), 1)
                    btn_del_tpl = QPushButton("🗑")
                    btn_del_tpl.setFixedSize(26, 24)
                    btn_del_tpl.setStyleSheet("padding: 0px; font-size: 13px;")
                    btn_del_tpl.setToolTip("Quitar imagen del template")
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
                    row_l.setContentsMargins(6, 2, 4, 2)
                    row_l.setSpacing(4)
                    lbl = QLabel(f"{s.name} ({shape_display_name(s.shape)})")
                    btn_lock = QPushButton("🔒" if s.locked else "🔓")
                    btn_lock.setCheckable(True)
                    btn_lock.setChecked(s.locked)
                    btn_lock.setFixedSize(26, 24)
                    btn_lock.setStyleSheet("padding: 0px; font-size: 13px;")
                    btn_lock.setToolTip("Bloquear / desbloquear esquinas")
                    btn_lock.toggled.connect(lambda chk, sid=s.id: self._toggle_slot_lock(sid, chk))
                    btn_del = QPushButton("🗑")
                    btn_del.setFixedSize(26, 24)
                    btn_del.setStyleSheet("padding: 0px; font-size: 13px;")
                    btn_del.setToolTip("Eliminar capa")
                    btn_del.clicked.connect(lambda _=False, sid=s.id: self._delete_slot_by_id(sid))
                    row_l.addWidget(lbl, 1)
                    if s.sample_image_path:
                        btn_clear_img = QPushButton("🖼✕")
                        btn_clear_img.setFixedSize(30, 24)
                        btn_clear_img.setStyleSheet("padding: 0px; font-size: 11px;")
                        btn_clear_img.setToolTip(f"Quitar imagen de prueba ({Path(s.sample_image_path).name})")
                        btn_clear_img.clicked.connect(lambda _=False, sid=s.id: self._clear_slot_sample_image(sid))
                        row_l.addWidget(btn_clear_img)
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
            btn.setMinimumHeight(28)
            btn.setToolTip(
                f"Esquina {idx + 1} — Redondeo actual: {r_val:.1f} px (también seleccionable con Clic / Ctrl+Clic en el lienzo)"
            )
            btn.setStyleSheet(
                "QPushButton { padding: 2px 6px; font-size: 11px; border-radius: 4px; } "
                "QPushButton:checked { background-color: #ca8a04; color: #0f172a; font-weight: bold; border: 1px solid #facc15; }"
            )
            btn.toggled.connect(lambda chk, c_idx=idx: self._on_corner_chip_toggled(c_idx, chk))
            self.corner_chips_grid.addWidget(btn, idx // cols, idx % cols)

        if valid_sel:
            sel_txt = ", ".join(str(i + 1) for i in sorted(valid_sel))
            self.lbl_corner_target.setText(f"Editando esquina(s): {sel_txt}")
        else:
            self.lbl_corner_target.setText("Ninguna seleccionada (elegí abajo o en el lienzo):")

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
        if slot is None or slot.shape == "disc" or count == len(slot.points):
            return
        self.canvas.push_undo()
        slot.set_vertex_count(count)
        self.canvas.selected_corner_indices = {i for i in self.canvas.selected_corner_indices if i < len(slot.points)}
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
            # Actualizar etiquetas de los chips sin reconstruir el foco del spinbox
            for idx in range(self.corner_chips_grid.count()):
                item = self.corner_chips_grid.itemAt(idx)
                w = item.widget() if item else None
                if isinstance(w, QPushButton) and idx < len(slot.corner_radii):
                    w.setText(f"E{idx + 1}: {slot.corner_radii[idx]:.0f}px")
        self._mark_dirty()
        self.canvas.update()

    def _sync_slot_inspector(self) -> None:
        self._syncing_ui = True
        try:
            slot = self.canvas._find_slot(self.canvas.selected_slot_id)
            enabled = slot is not None
            for w in (self.ed_slot_name, self.cb_slot_blend, self.sp_slot_opacity, self.chk_tpl_alpha):
                w.setEnabled(enabled)
            is_vec = slot is not None and slot.shape != "disc"
            self.vec_props_widget.setVisible(slot is None or is_vec)
            self.vec_props_widget.setEnabled(is_vec)
            if slot is None:
                self.ed_slot_name.setText("")
                self.corner_sel_widget.setVisible(False)
                return
            self.ed_slot_name.setText(slot.name)
            self.cb_slot_blend.setCurrentText(slot.blend_mode)
            self.sp_slot_opacity.setValue(slot.opacity)
            self.chk_tpl_alpha.setChecked(slot.use_template_alpha_mask)

            if is_vec:
                radii = slot.ensure_corner_radii()
                self.sp_vertex_count.setValue(max(3, len(slot.points)))
                self.chk_uniform_corners.setChecked(slot.uniform_corners)
                self.corner_sel_widget.setVisible(not slot.uniform_corners)
                self._rebuild_corner_chips(slot)
                if slot.uniform_corners:
                    self.sp_corner_radius.setEnabled(True)
                    self.sp_corner_radius.setValue(radii[0] if radii else slot.corner_radius)
                else:
                    sel = sorted(i for i in self.canvas.selected_corner_indices if 0 <= i < len(radii))
                    self.sp_corner_radius.setEnabled(bool(sel))
                    if sel:
                        self.sp_corner_radius.setValue(radii[sel[0]])
                    else:
                        self.sp_corner_radius.setValue(0.0)
        finally:
            self._syncing_ui = False

    def _sync_gen_inspector(self) -> None:
        self._syncing_ui = True
        try:
            self.gen_slot_list.clear()
            sel_row = -1
            for i, s in enumerate(self.gen_canvas.template.slots):
                self.gen_slot_list.addItem(f"{s.name} ({shape_display_name(s.shape)})")
                if s.id == self.gen_canvas.selected_slot_id:
                    sel_row = i
            if sel_row >= 0:
                self.gen_slot_list.setCurrentRow(sel_row)

            slot = self.gen_canvas._find_slot(self.gen_canvas.selected_slot_id)
            enabled = slot is not None
            self.cb_gen_fit.setEnabled(enabled)
            self.sp_gen_zoom.setEnabled(enabled)
            if slot is None:
                return
            self.cb_gen_fit.setCurrentText(slot.fit_mode)
            self.sp_gen_zoom.setValue(slot.inner_zoom)
        finally:
            self._syncing_ui = False

    def _apply_tpl_props(self) -> None:
        if self._syncing_ui:
            return
        tpl = self.canvas.template
        new_name = self.ed_tpl_name.text().strip() or tpl.name
        new_blend = self.cb_tpl_blend.currentText()
        if new_name == tpl.name and new_blend == tpl.template_blend_mode:
            return
        tpl.name = new_name
        tpl.template_blend_mode = new_blend
        self._mark_dirty()
        self.canvas.update()

    def _apply_slot_props(self) -> None:
        if self._syncing_ui:
            return
        slot = self.canvas._find_slot(self.canvas.selected_slot_id)
        if slot is None:
            return
        new_name = self.ed_slot_name.text().strip() or slot.name
        new_blend = self.cb_slot_blend.currentText()
        new_opacity = self.sp_slot_opacity.value()
        new_alpha = self.chk_tpl_alpha.isChecked()
        if (
            new_name == slot.name
            and new_blend == slot.blend_mode
            and abs(new_opacity - slot.opacity) < 1e-6
            and new_alpha == slot.use_template_alpha_mask
        ):
            return
        if new_name != slot.name:
            slot.name = new_name
            self._sync_ui_from_template()
        slot.blend_mode = new_blend
        slot.opacity = new_opacity
        slot.use_template_alpha_mask = new_alpha
        self._mark_dirty()
        self.canvas.update()

    def _apply_gen_props(self) -> None:
        if self._syncing_ui:
            return
        slot = self.gen_canvas._find_slot(self.gen_canvas.selected_slot_id)
        if slot is None:
            return
        slot.fit_mode = self.cb_gen_fit.currentText()
        slot.inner_zoom = self.sp_gen_zoom.value()
        self.gen_canvas.update()

    # ------------------------------------------------------------------
    # Exportación individual y en lote (desde Pestaña Generar Media)
    # ------------------------------------------------------------------
    def _on_export_single(self) -> None:
        out_path, _ = QFileDialog.getSaveFileName(
            self, "Exportar Arte", f"{self.gen_canvas.template.name}.png", "PNG (*.png);;WebP (*.webp);;JPEG (*.jpg)"
        )
        if not out_path:
            return
        result = render_template(self.gen_canvas.template, {}, supersample=2)
        ext = Path(out_path).suffix.lower()
        fmt = "JPEG" if ext in (".jpg", ".jpeg") else ("WEBP" if ext == ".webp" else "PNG")
        result.save(out_path, fmt, 92 if fmt in ("JPEG", "WEBP") else -1)
        QMessageBox.information(self, "Art Studio", f"Arte exportado:\n{out_path}")

    def _on_batch_generate(self) -> None:
        slot = self.gen_canvas._find_slot(self.gen_canvas.selected_slot_id)
        if slot is None:
            QMessageBox.warning(self, "Art Studio", "Seleccioná primero un template y su zona.")
            return
        src_dir = QFileDialog.getExistingDirectory(self, "Carpeta con imágenes fuente (ej. boxart 2D o flyers)")
        if not src_dir:
            return
        out_dir = QFileDialog.getExistingDirectory(self, "Carpeta de salida para los artes generados")
        if not out_dir:
            return
        ext, ok = QInputDialog.getItem(self, "Formato de salida", "Formato:", [".png", ".webp", ".jpg"], 0, False)
        if not ok:
            return

        valid_exts = {".png", ".jpg", ".jpeg", ".webp", ".bmp"}
        items = [
            (p.stem, str(p))
            for p in sorted(Path(src_dir).iterdir())
            if p.is_file() and p.suffix.lower() in valid_exts
        ]
        if not items:
            QMessageBox.information(self, "Art Studio", "No se encontraron imágenes en la carpeta seleccionada.")
            return

        dlg = QProgressDialog("Generando artes en lote...", "Cancelar", 0, len(items), self)
        dlg.setWindowModality(Qt.WindowModality.WindowModal)
        dlg.show()

        self._batch_worker = _BatchWorker(self.gen_canvas.template, items, slot.id, out_dir, ext)
        self._batch_worker.progress.connect(lambda i, t, name: (dlg.setValue(i), dlg.setLabelText(f"{i}/{t}: {name}")))
        dlg.canceled.connect(self._batch_worker.cancel_event.set)

        def _done(ok_cnt: int, err_cnt: int) -> None:
            dlg.close()
            QMessageBox.information(
                self,
                "Art Studio — Lote completado",
                f"Generados: {ok_cnt}\nFallidos: {err_cnt}\nCarpeta: {out_dir}",
            )

        self._batch_worker.finished_batch.connect(_done)
        self._batch_worker.start()
