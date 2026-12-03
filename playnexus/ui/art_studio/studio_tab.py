"""Pestaña principal de PlayNexus Art Studio.

Integra librería de templates (.pnart), canvas WYSIWYG, inspector de capas/zonas,
exportación individual y generador en lote para listas de PlayNexus.
"""

from __future__ import annotations

import os
import threading
from pathlib import Path
from typing import Optional

from PySide6.QtCore import Qt, QThread, Signal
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
    QSpinBox,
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
    """Interfaz completa de PlayNexus Art Studio."""

    def __init__(self, db=None, parent: Optional[QWidget] = None):
        super().__init__(parent)
        self.db = db
        self._syncing_ui = False
        self._batch_worker: Optional[_BatchWorker] = None

        self._build_ui()
        self.refresh_templates_list()

    def _build_ui(self) -> None:
        root = QHBoxLayout(self)
        root.setContentsMargins(8, 8, 8, 8)
        root.setSpacing(8)

        splitter = QSplitter(Qt.Orientation.Horizontal, self)
        root.addWidget(splitter)

        # --- Panel Izquierdo: Templates y Herramientas ---
        left = QWidget()
        left_lay = QVBoxLayout(left)
        left_lay.setContentsMargins(4, 4, 4, 4)
        left_lay.setSpacing(6)

        left_lay.addWidget(QLabel("<b>Templates (.pnart)</b>"))
        self.tpl_list = QListWidget()
        self.tpl_list.itemDoubleClicked.connect(self._on_load_selected_template)
        left_lay.addWidget(self.tpl_list, 1)

        btn_new_tpl = QPushButton("Nuevo desde PNG...")
        btn_new_tpl.clicked.connect(self._on_new_from_png)
        left_lay.addWidget(btn_new_tpl)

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

        # --- Centro: Toolbar + Canvas ---
        center = QWidget()
        center_lay = QVBoxLayout(center)
        center_lay.setContentsMargins(0, 0, 0, 0)
        center_lay.setSpacing(6)

        tb = QHBoxLayout()
        btn_z_out = QPushButton("Zoom -")
        btn_z_out.clicked.connect(lambda: self.canvas.set_zoom(self.canvas._zoom / 1.2))
        btn_fit = QPushButton("Ajustar")
        btn_fit.clicked.connect(self.canvas_fit)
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
        self.canvas.slot_selected.connect(self._on_canvas_slot_selected)
        self.canvas.image_dropped_on_slot.connect(self._on_image_dropped_on_slot)
        self.canvas.template_image_dropped.connect(self._load_template_image)
        center_lay.addWidget(self.canvas, 1)

        # --- Panel Derecho: Inspector + Exportación ---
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
        self.sp_tpl_z = QSpinBox()
        self.sp_tpl_z.setRange(-100, 100)
        self.sp_tpl_z.setValue(10)
        self.sp_tpl_z.valueChanged.connect(self._apply_tpl_props)
        self.cb_tpl_blend = QComboBox()
        self.cb_tpl_blend.addItems(list(VALID_BLEND_MODES))
        self.cb_tpl_blend.currentTextChanged.connect(self._apply_tpl_props)
        form_tpl.addRow("Nombre:", self.ed_tpl_name)
        form_tpl.addRow("Tipo salida:", self.cb_target_media)
        form_tpl.addRow("Z-Index:", self.sp_tpl_z)
        form_tpl.addRow("Fusión:", self.cb_tpl_blend)
        right_lay.addWidget(grp_tpl)

        grp_slots = QGroupBox("Zonas / Capas")
        slots_lay = QVBoxLayout(grp_slots)
        self.slot_list = QListWidget()
        self.slot_list.setMaximumHeight(110)
        self.slot_list.currentRowChanged.connect(self._on_slot_row_changed)
        slots_lay.addWidget(self.slot_list)

        form_slot = QFormLayout()
        self.cb_fit = QComboBox()
        self.cb_fit.addItems(list(VALID_FIT_MODES))
        self.cb_fit.currentTextChanged.connect(self._apply_slot_props)
        self.sp_zoom = QDoubleSpinBox()
        self.sp_zoom.setRange(0.1, 5.0)
        self.sp_zoom.setSingleStep(0.05)
        self.sp_zoom.setValue(1.0)
        self.sp_zoom.valueChanged.connect(self._apply_slot_props)
        self.sp_slot_z = QSpinBox()
        self.sp_slot_z.setRange(-100, 100)
        self.sp_slot_z.valueChanged.connect(self._apply_slot_props)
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

        form_slot.addRow("Ajuste:", self.cb_fit)
        form_slot.addRow("Zoom int.:", self.sp_zoom)
        form_slot.addRow("Z-Index:", self.sp_slot_z)
        form_slot.addRow("Fusión:", self.cb_slot_blend)
        form_slot.addRow("Opacidad:", self.sp_slot_opacity)
        form_slot.addRow("", self.chk_tpl_alpha)
        slots_lay.addLayout(form_slot)

        row_slot_btns = QHBoxLayout()
        btn_load_img = QPushButton("Cargar Imagen...")
        btn_load_img.clicked.connect(self._on_load_slot_image)
        btn_del_slot = QPushButton("Quitar Zona")
        btn_del_slot.clicked.connect(self._on_delete_slot)
        row_slot_btns.addWidget(btn_load_img)
        row_slot_btns.addWidget(btn_del_slot)
        slots_lay.addLayout(row_slot_btns)
        right_lay.addWidget(grp_slots, 1)

        btn_export = QPushButton("Exportar Imagen...")
        btn_export.clicked.connect(self._on_export_single)
        btn_batch = QPushButton("Generar en Lote para Lista...")
        btn_batch.clicked.connect(self._on_batch_generate)
        right_lay.addWidget(btn_export)
        right_lay.addWidget(btn_batch)

        splitter.addWidget(left)
        splitter.addWidget(center)
        splitter.addWidget(right)
        splitter.setSizes([220, 680, 280])

        self._sync_ui_from_template()

    def canvas_fit(self) -> None:
        self.canvas.fit_to_view()

    def _on_toggle_guides(self, checked: bool) -> None:
        self.canvas.show_guides = checked
        self.canvas.update()

    # ------------------------------------------------------------------
    # Templates
    # ------------------------------------------------------------------
    def refresh_templates_list(self) -> None:
        self.tpl_list.clear()
        if not _TEMPLATES_DIR.is_dir():
            return
        for p in sorted(_TEMPLATES_DIR.glob("*.pnart")):
            item = QListWidgetItem(p.stem)
            item.setData(Qt.ItemDataRole.UserRole, str(p))
            self.tpl_list.addItem(item)

    def _on_new_from_png(self) -> None:
        path, _ = QFileDialog.getOpenFileName(
            self, "Seleccionar imagen de Template", "", "Imágenes (*.png *.webp *.jpg *.jpeg)"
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
        _TEMPLATES_DIR.mkdir(parents=True, exist_ok=True)
        out = self.canvas.template.save_json(_TEMPLATES_DIR / f"{name}.pnart")
        self.refresh_templates_list()
        QMessageBox.information(self, "Art Studio", f"Template guardado en:\n{out}")

    def _on_load_selected_template(self, item: QListWidgetItem) -> None:
        path = item.data(Qt.ItemDataRole.UserRole)
        if path and os.path.isfile(path):
            tpl = ArtTemplate.load_json(path)
            self.canvas.set_template(tpl)
            self._sync_ui_from_template()

    def _on_delete_template(self) -> None:
        item = self.tpl_list.currentItem()
        if not item:
            return
        path = item.data(Qt.ItemDataRole.UserRole)
        if path and os.path.isfile(path):
            os.remove(path)
            self.refresh_templates_list()

    # ------------------------------------------------------------------
    # Slots & Inspector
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

    def _on_delete_slot(self) -> None:
        sid = self.canvas.selected_slot_id
        if not sid:
            return
        self.canvas.push_undo()
        self.canvas.template.slots = [s for s in self.canvas.template.slots if s.id != sid]
        self.canvas.selected_slot_id = self.canvas.template.slots[0].id if self.canvas.template.slots else None
        self._sync_ui_from_template()
        self.canvas.update()

    def _on_load_slot_image(self) -> None:
        slot = self.canvas._find_slot(self.canvas.selected_slot_id)
        if slot is None:
            return
        path, _ = QFileDialog.getOpenFileName(
            self, "Seleccionar imagen para la zona", "", "Imágenes (*.png *.jpg *.jpeg *.webp *.bmp)"
        )
        if path:
            self.canvas.push_undo()
            slot.sample_image_path = path
            self.canvas.update()

    def _on_canvas_slot_selected(self, slot_id: str) -> None:
        self._sync_ui_from_template()

    def _on_image_dropped_on_slot(self, slot_id: str, path: str) -> None:
        self._sync_ui_from_template()

    def _on_slot_row_changed(self, row: int) -> None:
        if self._syncing_ui or row < 0 or row >= len(self.canvas.template.slots):
            return
        self.canvas.selected_slot_id = self.canvas.template.slots[row].id
        self._sync_slot_inspector()
        self.canvas.update()

    def _sync_ui_from_template(self) -> None:
        self._syncing_ui = True
        try:
            tpl = self.canvas.template
            self.ed_tpl_name.setText(tpl.name)
            self.cb_target_media.setCurrentText(tpl.target_media_type)
            self.sp_tpl_z.setValue(tpl.template_z_index)
            self.cb_tpl_blend.setCurrentText(tpl.template_blend_mode)

            self.slot_list.clear()
            sel_row = -1
            for i, s in enumerate(tpl.slots):
                self.slot_list.addItem(f"{s.name} ({s.shape})")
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
            for w in (self.cb_fit, self.sp_zoom, self.sp_slot_z, self.cb_slot_blend, self.sp_slot_opacity, self.chk_tpl_alpha):
                w.setEnabled(enabled)
            if slot is None:
                return
            self.cb_fit.setCurrentText(slot.fit_mode)
            self.sp_zoom.setValue(slot.inner_zoom)
            self.sp_slot_z.setValue(slot.z_index)
            self.cb_slot_blend.setCurrentText(slot.blend_mode)
            self.sp_slot_opacity.setValue(slot.opacity)
            self.chk_tpl_alpha.setChecked(slot.use_template_alpha_mask)
        finally:
            self._syncing_ui = False

    def _apply_tpl_props(self) -> None:
        if self._syncing_ui:
            return
        tpl = self.canvas.template
        tpl.name = self.ed_tpl_name.text().strip() or tpl.name
        tpl.target_media_type = self.cb_target_media.currentText()
        tpl.template_z_index = self.sp_tpl_z.value()
        tpl.template_blend_mode = self.cb_tpl_blend.currentText()
        self.canvas.update()

    def _apply_slot_props(self) -> None:
        if self._syncing_ui:
            return
        slot = self.canvas._find_slot(self.canvas.selected_slot_id)
        if slot is None:
            return
        slot.fit_mode = self.cb_fit.currentText()
        slot.inner_zoom = self.sp_zoom.value()
        slot.z_index = self.sp_slot_z.value()
        slot.blend_mode = self.cb_slot_blend.currentText()
        slot.opacity = self.sp_slot_opacity.value()
        slot.use_template_alpha_mask = self.chk_tpl_alpha.isChecked()
        self.canvas.update()

    # ------------------------------------------------------------------
    # Exportación individual y en lote
    # ------------------------------------------------------------------
    def _on_export_single(self) -> None:
        out_path, _ = QFileDialog.getSaveFileName(
            self, "Exportar Arte", f"{self.canvas.template.name}.png", "PNG (*.png);;WebP (*.webp);;JPEG (*.jpg)"
        )
        if not out_path:
            return
        result = render_template(self.canvas.template, {}, supersample=2)
        ext = Path(out_path).suffix.lower()
        fmt = "JPEG" if ext in (".jpg", ".jpeg") else ("WEBP" if ext == ".webp" else "PNG")
        result.save(out_path, fmt, 92 if fmt in ("JPEG", "WEBP") else -1)
        QMessageBox.information(self, "Art Studio", f"Arte exportado:\n{out_path}")

    def _on_batch_generate(self) -> None:
        slot = self.canvas._find_slot(self.canvas.selected_slot_id)
        if slot is None:
            QMessageBox.warning(self, "Art Studio", "Seleccioná primero la zona donde se aplicará la imagen de cada juego.")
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

        self._batch_worker = _BatchWorker(self.canvas.template, items, slot.id, out_dir, ext)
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
