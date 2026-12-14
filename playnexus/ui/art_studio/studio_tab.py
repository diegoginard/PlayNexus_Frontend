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
    QCheckBox,
    QComboBox,
    QDoubleSpinBox,
    QFileDialog,
    QFormLayout,
    QGroupBox,
    QHBoxLayout,
    QInputDialog,
    QLabel,
    QLineEdit,
    QListWidget,
    QListWidgetItem,
    QMessageBox,
    QProgressDialog,
    QPushButton,
    QSplitter,
    QTabWidget,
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
)
from playnexus.ui.art_studio.canvas import ArtStudioCanvas


_TEMPLATES_DIR = Path("art_studio_templates")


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
        self._batch_worker: Optional[_BatchWorker] = None

        self._build_ui()
        self.refresh_templates_list()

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
        hdr_tpl.addWidget(QLabel("<b>Templates (.pnart)</b>"), 1)
        btn_new_tpl = QPushButton("+ Nuevo Template")
        btn_new_tpl.clicked.connect(self._on_new_template)
        hdr_tpl.addWidget(btn_new_tpl)
        left_lay.addLayout(hdr_tpl)

        self.tpl_list = QListWidget()
        self.tpl_list.itemDoubleClicked.connect(self._on_load_selected_template)
        left_lay.addWidget(self.tpl_list, 1)

        btn_import_tpl = QPushButton("Importar Imagen de Template...")
        btn_import_tpl.clicked.connect(self._on_import_template_png)
        left_lay.addWidget(btn_import_tpl)

        row_tpl = QHBoxLayout()
        btn_save_tpl = QPushButton("Guardar")
        btn_save_tpl.clicked.connect(self._on_save_template)
        btn_del_tpl = QPushButton("Eliminar")
        btn_del_tpl.clicked.connect(self._on_delete_template)
        row_tpl.addWidget(btn_save_tpl)
        row_tpl.addWidget(btn_del_tpl)
        left_lay.addLayout(row_tpl)

        grp_add = QGroupBox("Agregar Zona")
        add_lay = QVBoxLayout(grp_add)
        btn_add_quad = QPushButton("+ Quad (4 esquinas)")
        btn_add_quad.clicked.connect(lambda: self._add_slot("quad"))
        btn_add_disc = QPushButton("+ Disco / CD")
        btn_add_disc.clicked.connect(lambda: self._add_slot("disc"))
        btn_add_rr = QPushButton("+ Rect. Redondeado")
        btn_add_rr.clicked.connect(lambda: self._add_slot("rounded_rect"))
        add_lay.addWidget(btn_add_quad)
        add_lay.addWidget(btn_add_disc)
        add_lay.addWidget(btn_add_rr)
        left_lay.addWidget(grp_add)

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
        btn_undo = QPushButton("Deshacer")
        btn_undo.clicked.connect(lambda: self.canvas.undo())
        btn_redo = QPushButton("Rehacer")
        btn_redo.clicked.connect(lambda: self.canvas.redo())

        for w in (btn_z_out, btn_fit, btn_z_in, self.chk_guides, btn_undo, btn_redo):
            tb.addWidget(w)
        tb.addStretch(1)
        center_lay.addLayout(tb)

        self.canvas = ArtStudioCanvas()
        self.canvas.edit_mode = True
        self.canvas.slot_selected.connect(self._on_canvas_slot_selected)
        self.canvas.image_dropped_on_slot.connect(self._on_image_dropped_on_slot)
        self.canvas.template_image_dropped.connect(self._load_template_image)
        center_lay.addWidget(self.canvas, 1)

        # Derecha: Propiedades + Capas estilo Photoshop
        right = QWidget()
        right_lay = QVBoxLayout(right)
        right_lay.setContentsMargins(4, 4, 4, 4)
        right_lay.setSpacing(8)

        grp_tpl = QGroupBox("Template")
        form_tpl = QFormLayout(grp_tpl)
        self.ed_tpl_name = QLineEdit()
        self.ed_tpl_name.editingFinished.connect(self._apply_tpl_props)
        self.cb_target_media = QComboBox()
        self.cb_target_media.addItems(["boxart", "cartart", "discart", "flyer"])
        self.cb_target_media.currentTextChanged.connect(self._apply_tpl_props)
        self.cb_tpl_blend = QComboBox()
        self.cb_tpl_blend.addItems(list(VALID_BLEND_MODES))
        self.cb_tpl_blend.currentTextChanged.connect(self._apply_tpl_props)
        form_tpl.addRow("Nombre:", self.ed_tpl_name)
        form_tpl.addRow("Tipo salida:", self.cb_target_media)
        form_tpl.addRow("Fusión:", self.cb_tpl_blend)
        right_lay.addWidget(grp_tpl)

        grp_slots = QGroupBox("Capas (Arriba = Delante)")
        slots_lay = QVBoxLayout(grp_slots)
        self.slot_list = QListWidget()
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

        row_slot_btns = QHBoxLayout()
        btn_load_img = QPushButton("Imagen de Prueba...")
        btn_load_img.clicked.connect(lambda: self._on_load_slot_image(self.canvas))
        row_slot_btns.addWidget(btn_load_img)
        slots_lay.addLayout(row_slot_btns)
        right_lay.addWidget(grp_slots, 1)

        splitter.addWidget(left)
        splitter.addWidget(center)
        splitter.addWidget(right)
        splitter.setSizes([220, 680, 280])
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
        self.gen_tpl_list = QListWidget()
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

    def _on_toggle_guides(self, checked: bool) -> None:
        self.canvas.show_guides = checked
        self.canvas.update()

    # ------------------------------------------------------------------
    # Templates
    # ------------------------------------------------------------------
    def refresh_templates_list(self) -> None:
        self.tpl_list.clear()
        self.gen_tpl_list.clear()
        if not _TEMPLATES_DIR.is_dir():
            return
        found = list(_TEMPLATES_DIR.glob("*.pnart")) + list(_TEMPLATES_DIR.glob("*/*.pnart"))
        for p in sorted(found, key=lambda x: x.stem.lower()):
            for lst in (self.tpl_list, self.gen_tpl_list):
                item = QListWidgetItem(p.stem)
                item.setData(Qt.ItemDataRole.UserRole, str(p))
                lst.addItem(item)

    def _on_new_template(self) -> None:
        name, ok = QInputDialog.getText(self, "Nuevo Template", "Nombre del template:")
        if not ok or not name.strip():
            return
        clean_name = name.strip()
        tpl = ArtTemplate(name=clean_name, canvas_width=1000, canvas_height=1000, template_z_index=10)
        tpl_dir = _TEMPLATES_DIR / clean_name
        tpl_dir.mkdir(parents=True, exist_ok=True)
        tpl.save_json(tpl_dir / f"{clean_name}.pnart")
        self.canvas.set_template(tpl)
        self.refresh_templates_list()
        for i in range(self.tpl_list.count()):
            if self.tpl_list.item(i).text() == clean_name:
                self.tpl_list.setCurrentRow(i)
                break
        self._sync_ui_from_template()

    def _on_import_template_png(self) -> None:
        path, _ = QFileDialog.getOpenFileName(
            self, "Importar imagen de Template", "", "Imágenes (*.png *.webp *.jpg *.jpeg)"
        )
        if path:
            self._load_template_image(path)

    def _load_template_image(self, path: str) -> None:
        if not os.path.isfile(path):
            return
        sz = QImageReader(path).size()
        w, h = (sz.width(), sz.height()) if sz.isValid() else (1000, 1000)
        tpl = ArtTemplate(
            name=Path(path).stem,
            canvas_width=w,
            canvas_height=h,
            template_image_path=path,
            template_z_index=10,
            slots=[
                ArtSlot(
                    name="Portada",
                    shape="quad",
                    points=[
                        [round(w * 0.15, 1), round(h * 0.12, 1)],
                        [round(w * 0.85, 1), round(h * 0.12, 1)],
                        [round(w * 0.85, 1), round(h * 0.88, 1)],
                        [round(w * 0.15, 1), round(h * 0.88, 1)],
                    ],
                    z_index=0,
                )
            ],
        )
        self.canvas.set_template(tpl)
        self._sync_ui_from_template()

    def _on_save_template(self) -> None:
        name = self.canvas.template.name.strip() or "template"
        tpl_dir = _TEMPLATES_DIR / name
        tpl_dir.mkdir(parents=True, exist_ok=True)
        src_img = self.canvas.template.template_image_path
        if src_img and os.path.isfile(src_img):
            ext = Path(src_img).suffix or ".png"
            dst_img = tpl_dir / f"template{ext}"
            if Path(src_img).resolve() != dst_img.resolve():
                shutil.copy2(src_img, dst_img)
            self.canvas.template.template_image_path = str(dst_img)
        out = self.canvas.template.save_json(tpl_dir / f"{name}.pnart")
        self.refresh_templates_list()
        QMessageBox.information(self, "Art Studio", f"Template guardado en:\n{out}")

    def _on_load_selected_template(self, item: QListWidgetItem) -> None:
        path = item.data(Qt.ItemDataRole.UserRole)
        if path and os.path.isfile(path):
            try:
                tpl = ArtTemplate.load_json(path)
                self.canvas.set_template(tpl)
                self._sync_ui_from_template()
            except Exception as exc:
                QMessageBox.warning(self, "Art Studio", f"No se pudo cargar el template:\n{exc}")

    def _on_gen_select_template(self, item: QListWidgetItem) -> None:
        path = item.data(Qt.ItemDataRole.UserRole)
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
        path = item.data(Qt.ItemDataRole.UserRole)
        if path and os.path.isfile(path):
            p = Path(path)
            if p.parent != _TEMPLATES_DIR and p.parent.parent == _TEMPLATES_DIR:
                shutil.rmtree(p.parent, ignore_errors=True)
            else:
                os.remove(path)
            self.refresh_templates_list()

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
        elif shape == "rounded_rect":
            slot = ArtSlot(
                name=f"Etiqueta {idx}",
                shape="rounded_rect",
                points=[[round(cw * 0.2, 1), round(ch * 0.2, 1)], [round(cw * 0.8, 1), round(ch * 0.8, 1)]],
                corner_radius=24.0,
            )
        else:
            slot = ArtSlot(
                name=f"Quad {idx}",
                shape="quad",
                points=[
                    [round(cw * 0.2, 1), round(ch * 0.2, 1)],
                    [round(cw * 0.8, 1), round(ch * 0.2, 1)],
                    [round(cw * 0.8, 1), round(ch * 0.8, 1)],
                    [round(cw * 0.2, 1), round(ch * 0.8, 1)],
                ],
            )
        self.canvas.template.slots.append(slot)
        self.canvas.selected_slot_id = slot.id
        self._sync_ui_from_template()
        self.canvas.update()

    def _delete_template_image(self) -> None:
        self.canvas.push_undo()
        self.canvas.template.template_image_path = ""
        self._sync_ui_from_template()
        self.canvas.update()

    def _clear_slot_sample_image(self, sid: str) -> None:
        s = self.canvas._find_slot(sid)
        if s is not None:
            self.canvas.push_undo()
            s.sample_image_path = ""
            self._sync_ui_from_template()
            self.canvas.update()

    def _delete_slot_by_id(self, sid: str) -> None:
        self.canvas.push_undo()
        self.canvas.template.slots = [s for s in self.canvas.template.slots if s.id != sid]
        self.canvas.selected_slot_id = self.canvas.template.slots[0].id if self.canvas.template.slots else None
        self._sync_ui_from_template()
        self.canvas.update()

    def _toggle_slot_lock(self, sid: str, locked: bool) -> None:
        s = self.canvas._find_slot(sid)
        if s is not None:
            s.locked = bool(locked)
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
            target_canvas.update()

    def _on_canvas_slot_selected(self, slot_id: str) -> None:
        self._sync_ui_from_template()

    def _on_image_dropped_on_slot(self, slot_id: str, path: str) -> None:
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
            self.canvas.selected_slot_id = ident
        self._sync_slot_inspector()
        self.canvas.update()

    def _sync_ui_from_template(self) -> None:
        self._syncing_ui = True
        try:
            tpl = self.canvas.template
            self.ed_tpl_name.setText(tpl.name)
            self.cb_target_media.setCurrentText(tpl.target_media_type)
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
                    lbl = QLabel(f"{s.name} ({s.shape})")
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

    def _sync_slot_inspector(self) -> None:
        self._syncing_ui = True
        try:
            slot = self.canvas._find_slot(self.canvas.selected_slot_id)
            enabled = slot is not None
            for w in (self.ed_slot_name, self.cb_slot_blend, self.sp_slot_opacity, self.chk_tpl_alpha):
                w.setEnabled(enabled)
            if slot is None:
                self.ed_slot_name.setText("")
                return
            self.ed_slot_name.setText(slot.name)
            self.cb_slot_blend.setCurrentText(slot.blend_mode)
            self.sp_slot_opacity.setValue(slot.opacity)
            self.chk_tpl_alpha.setChecked(slot.use_template_alpha_mask)
        finally:
            self._syncing_ui = False

    def _sync_gen_inspector(self) -> None:
        self._syncing_ui = True
        try:
            self.gen_slot_list.clear()
            sel_row = -1
            for i, s in enumerate(self.gen_canvas.template.slots):
                self.gen_slot_list.addItem(f"{s.name} ({s.shape})")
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
        tpl.name = self.ed_tpl_name.text().strip() or tpl.name
        tpl.target_media_type = self.cb_target_media.currentText()
        tpl.template_blend_mode = self.cb_tpl_blend.currentText()
        self.canvas.update()

    def _apply_slot_props(self) -> None:
        if self._syncing_ui:
            return
        slot = self.canvas._find_slot(self.canvas.selected_slot_id)
        if slot is None:
            return
        new_name = self.ed_slot_name.text().strip()
        if new_name and new_name != slot.name:
            slot.name = new_name
            self._sync_ui_from_template()
        slot.blend_mode = self.cb_slot_blend.currentText()
        slot.opacity = self.sp_slot_opacity.value()
        slot.use_template_alpha_mask = self.chk_tpl_alpha.isChecked()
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
