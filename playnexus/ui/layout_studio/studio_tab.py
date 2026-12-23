from __future__ import annotations

import os
import ast
import re
import types
import shutil
import datetime
from pathlib import Path
from typing import Any

from PySide6.QtCore import Qt, QTimer, QRect, Signal
from PySide6.QtGui import QKeySequence, QPixmap, QShortcut
from PySide6.QtWidgets import (
    QApplication, QWidget, QVBoxLayout, QHBoxLayout, QLabel, QComboBox, QPushButton,
    QSplitter, QTabWidget, QMessageBox, QInputDialog, QDialog,
    QDialogButtonBox, QFormLayout, QLineEdit, QListWidget, QListWidgetItem,
    QSlider, QFrame, QSizePolicy, QFileDialog, QCheckBox
)

from playnexus.i18n import tr
from playnexus.services.library import discover_dynamic_columns_from_games
from playnexus.services.themes import get_layouts_root, get_all_theme_layouts
from playnexus.services.hyperspin_theme import (
    HyperSpinLayerSpec,
    HyperSpinThemeSpec,
    PN_BASE_H,
    PN_BASE_W,
    clear_hyperspin_theme_cache,
    create_default_hyperspin_theme,
    decode_swf_image,
    load_hyperspin_theme_folder,
    parse_hyperspin_xml,
    resolve_hyperspin_theme,
    serialize_hyperspin_xml,
)
from playnexus.ui.layout_studio.models import LayoutProject, LayoutElement
from playnexus.ui.layout_studio.templates import (
    TEMPLATES_LIBRARY, generate_layout_code, create_arcade_cabinet_template,
    setup_new_layout_files
)
from playnexus.ui.layout_studio.canvas import LayoutCanvasWidget
from playnexus.ui.layout_studio.inspector import LayoutInspectorWidget
from playnexus.ui.layout_studio.code_editor import LayoutCodeEditorWidget
from playnexus.ui.layout_studio.runtime_hook import (
    install_studio_overrides, update_studio_overrides, update_studio_effects,
    extract_elements_from_theme_instance,
    sync_quiet_studio_instance,
    measure_native_layer_bbox,
)
from playnexus.ui.shaders import normalize_shader_preset, normalize_shader_target
from playnexus.ui.particles import normalize_particle_preset


class NewLayoutDialog(QDialog):
    """Diálogo modal para crear un nuevo layout desde una plantilla o en blanco."""
    def __init__(self, parent=None):
        super().__init__(parent)
        self.setWindowTitle(tr("studio.new_dialog.title", "New Layout - PlayNexus Studio"))
        self.resize(480, 360)
        self.selected_template = "Arcade Cabinet (Clásico)"
        self.layout_name = tr("studio.new_dialog.default_name", "My New Layout")

        self._init_ui()

    def _init_ui(self):
        layout = QVBoxLayout(self)

        form = QFormLayout()
        self.name_edit = QLineEdit(self.layout_name)
        form.addRow(tr("studio.new_dialog.name_label", "Layout Name:"), self.name_edit)
        layout.addLayout(form)

        layout.addWidget(QLabel(tr("studio.new_dialog.select_template", "Select a Starter Template:")))
        self.tpl_list = QListWidget()
        template_labels = {
            "Arcade Cabinet (Clásico)": tr("studio.template.arcade_cabinet", "Arcade Cabinet (Classic)"),
            "Consola Retro (TV + Cartucho)": tr("studio.template.retro_console", "Retro Console (TV + Cartridge)"),
            "Minimalista Fullscreen": tr("studio.template.minimalist_fullscreen", "Minimalist Fullscreen"),
        }
        for tpl_name in TEMPLATES_LIBRARY.keys():
            display_name = template_labels.get(tpl_name, tpl_name)
            item = QListWidgetItem(f"📐  {display_name}")
            item.setData(Qt.UserRole, tpl_name)
            self.tpl_list.addItem(item)
        self.tpl_list.setCurrentRow(0)
        layout.addWidget(self.tpl_list)

        buttons = QDialogButtonBox(QDialogButtonBox.Ok | QDialogButtonBox.Cancel)
        buttons.accepted.connect(self.accept)
        buttons.rejected.connect(self.reject)
        layout.addWidget(buttons)

    def get_result(self) -> tuple[str, str]:
        name = self.name_edit.text().strip() or tr("studio.models.new_layout", "New Layout")
        item = self.tpl_list.currentItem()
        tpl = item.data(Qt.UserRole) if item else "Arcade Cabinet (Clásico)"
        return name, tpl


class LayoutStudioWidget(QWidget):
    """
    Pestaña principal de Layout Studio en PlayNexus.
    Permite diseñar visualmente, mover y distorsionar elementos,
    editar código Python en tiempo real y probar layouts antes de producción.
    """
    layout_saved = Signal(str)  # layout_name
    def __init__(self, db=None, parent=None):
        super().__init__(parent)
        self.db = db
        self.current_project: LayoutProject | None = None
        self.current_list_row: dict[str, Any] | None = None
        self.current_list_games: list[dict[str, Any]] = []
        self._custom_hs_folder_override: str = ""
        self._timeline_max_steps: int = 500
        self._is_syncing = False
        self._cached_code: str = ""
        self._pending_code_sync: bool = False

        self._init_ui()
        self._load_lists_and_games()
        self.refresh_layouts_list()

    def _init_ui(self):
        main_layout = QVBoxLayout(self)
        main_layout.setContentsMargins(10, 10, 10, 10)
        main_layout.setSpacing(8)

        # -------------------------------------------------------------
        # 1. BARRA SUPERIOR DE HERRAMIENTAS (2 FILAS)
        # -------------------------------------------------------------
        # Fila 1: Gestión de Layouts y Herramienta de Edición
        row1_layout = QHBoxLayout()
        row1_layout.setContentsMargins(0, 0, 0, 2)
        row1_layout.setSpacing(10)

        lbl_select = QLabel(tr("studio.toolbar.active_layout", "🎨 Active Layout:"))
        lbl_select.setStyleSheet("font-weight: bold; color: #cbd5e1;")
        row1_layout.addWidget(lbl_select)

        self.cb_layouts = QComboBox()
        self.cb_layouts.setMinimumWidth(200)
        self.cb_layouts.setMaximumWidth(280)
        self.cb_layouts.setStyleSheet("""
            QComboBox {
                background: #1e293b;
                color: #f8fafc;
                border: 1px solid #475569;
                border-radius: 4px;
                padding: 5px 10px;
            }
        """)
        self.cb_layouts.currentIndexChanged.connect(self._on_layout_combo_changed)
        row1_layout.addWidget(self.cb_layouts)

        self.btn_new = QPushButton(tr("studio.toolbar.new_layout", "➕ New Layout"))
        self.btn_new.setStyleSheet("""
            QPushButton {
                background: #0284c7;
                color: white;
                font-weight: bold;
                padding: 6px 14px;
                border-radius: 4px;
            }
            QPushButton:hover {
                background: #0369a1;
            }
        """)
        self.btn_new.setSizePolicy(QSizePolicy.Minimum, QSizePolicy.Fixed)
        self.btn_new.setMinimumWidth(self.btn_new.sizeHint().width() + 14)
        self.btn_new.clicked.connect(self._on_new_layout)
        row1_layout.addWidget(self.btn_new)

        self.btn_save = QPushButton(tr("studio.toolbar.save_changes", "💾 Save Changes"))
        self.btn_save.setToolTip(
            tr(
                "studio.toolbar.save_changes_tip",
                "Saves changes to theme_layout.py after creating a backup copy in /backups",
            )
        )
        self.btn_save.setStyleSheet("""
            QPushButton {
                background: #16a34a;
                color: white;
                font-weight: bold;
                padding: 6px 14px;
                border-radius: 4px;
            }
            QPushButton:hover {
                background: #15803d;
            }
        """)
        self.btn_save.setSizePolicy(QSizePolicy.Minimum, QSizePolicy.Fixed)
        self.btn_save.setMinimumWidth(self.btn_save.sizeHint().width() + 14)
        self.btn_save.clicked.connect(self._on_save_layout)
        row1_layout.addWidget(self.btn_save)

        self.btn_save_as = QPushButton(tr("studio.toolbar.save_as", "💾 Save As..."))
        self.btn_save_as.setStyleSheet("""
            QPushButton {
                background: #334155;
                color: white;
                font-weight: bold;
                padding: 6px 14px;
                border-radius: 4px;
            }
            QPushButton:hover {
                background: #475569;
            }
            QPushButton:disabled {
                background: #1e293b;
                color: #64748b;
                border: 1px solid #334155;
            }
        """)
        self.btn_save_as.setSizePolicy(QSizePolicy.Minimum, QSizePolicy.Fixed)
        self.btn_save_as.setMinimumWidth(self.btn_save_as.sizeHint().width() + 14)
        self.btn_save_as.clicked.connect(self._on_save_as_layout)
        row1_layout.addWidget(self.btn_save_as)

        self.btn_reset = QPushButton(tr("studio.toolbar.reset_changes", "🔄 Reset Changes"))
        self.btn_reset.setToolTip(
            tr(
                "studio.toolbar.reset_changes_tip",
                "Discards modifications and restores all layout elements to their original position, size, and shape",
            )
        )
        self.btn_reset.setStyleSheet("""
            QPushButton {
                background: #be123c;
                color: white;
                font-weight: bold;
                padding: 6px 14px;
                border-radius: 4px;
            }
            QPushButton:hover {
                background: #e11d48;
            }
        """)
        self.btn_reset.setSizePolicy(QSizePolicy.Minimum, QSizePolicy.Fixed)
        self.btn_reset.setMinimumWidth(self.btn_reset.sizeHint().width() + 14)
        self.btn_reset.clicked.connect(self._on_reset_layout)
        row1_layout.addWidget(self.btn_reset)

        row1_layout.addStretch()

        self.btn_skew_mode = QPushButton(tr("studio.toolbar.skew_mode", "🔮 4-Point Warp"))
        self.btn_skew_mode.setCheckable(True)
        self.btn_skew_mode.setStyleSheet("""
            QPushButton {
                background: #334155;
                color: #e2e8f0;
                font-weight: bold;
                padding: 6px 14px;
                border-radius: 4px;
            }
            QPushButton:hover {
                background: #475569;
            }
            QPushButton:checked {
                background: #d97706;
                color: #ffffff;
            }
        """)
        self.btn_skew_mode.setSizePolicy(QSizePolicy.Minimum, QSizePolicy.Fixed)
        self.btn_skew_mode.setMinimumWidth(self.btn_skew_mode.sizeHint().width() + 14)
        self.btn_skew_mode.toggled.connect(self._on_skew_mode_toggled)
        row1_layout.addWidget(self.btn_skew_mode)

        main_layout.addLayout(row1_layout)

        # Fila 2: Contexto de Datos (Izquierda) y Prueba en Sandbox con Modo/Resolución (Derecha)
        row2_layout = QHBoxLayout()
        row2_layout.setContentsMargins(0, 2, 0, 2)
        row2_layout.setSpacing(10)

        lbl_list = QLabel(tr("studio.toolbar.list_label", "📁 List:"))
        lbl_list.setStyleSheet("font-weight: bold; color: #cbd5e1;")
        row2_layout.addWidget(lbl_list)

        self.cb_lists = QComboBox()
        self.cb_lists.setMinimumWidth(170)
        self.cb_lists.setMaximumWidth(240)
        self.cb_lists.setStyleSheet("""
            QComboBox {
                background: #1e293b;
                color: #f8fafc;
                border: 1px solid #475569;
                border-radius: 4px;
                padding: 5px 8px;
            }
        """)
        self.cb_lists.currentIndexChanged.connect(self._on_list_combo_changed)
        row2_layout.addWidget(self.cb_lists)

        lbl_game = QLabel(tr("studio.toolbar.game_label", "🎮 Game:"))
        lbl_game.setStyleSheet("font-weight: bold; color: #cbd5e1;")
        row2_layout.addWidget(lbl_game)

        self.cb_sample_games = QComboBox()
        self.cb_sample_games.setMinimumWidth(220)
        self.cb_sample_games.setMaximumWidth(320)
        self.cb_sample_games.setEditable(True)
        self.cb_sample_games.setInsertPolicy(QComboBox.NoInsert)
        self.cb_sample_games.setStyleSheet("""
            QComboBox {
                background: #1e293b;
                color: #f8fafc;
                border: 1px solid #475569;
                border-radius: 4px;
                padding: 5px 8px;
            }
        """)
        self.cb_sample_games.currentIndexChanged.connect(self._on_sample_game_changed)
        row2_layout.addWidget(self.cb_sample_games)

        self.lbl_games_count = QLabel("")
        self.lbl_games_count.setStyleSheet("color: #38bdf8; font-size: 8.5pt; font-weight: bold;")
        row2_layout.addWidget(self.lbl_games_count)

        row2_layout.addStretch()

        self.cb_sandbox_mode = QComboBox()
        self.cb_sandbox_mode.setToolTip(
            tr("studio.sandbox.mode_tip", "Display mode when testing in Sandbox (Windowed or Fullscreen)")
        )
        self.cb_sandbox_mode.setMinimumWidth(155)
        self.cb_sandbox_mode.setStyleSheet("""
            QComboBox {
                background: #1e293b;
                color: #f8fafc;
                border: 1px solid #475569;
                border-radius: 4px;
                padding: 5px 10px;
                font-weight: bold;
            }
        """)
        self.cb_sandbox_mode.addItem(tr("studio.sandbox.mode.windowed", "🪟 Windowed Mode"), "windowed")
        self.cb_sandbox_mode.addItem(tr("studio.sandbox.mode.fullscreen", "🖥 Fullscreen"), "fullscreen")
        self.cb_sandbox_mode.addItem(tr("studio.sandbox.mode.borderless", "🔲 Borderless Window"), "borderless")
        self.cb_sandbox_mode.currentIndexChanged.connect(self._on_sandbox_display_changed)
        row2_layout.addWidget(self.cb_sandbox_mode)

        self.cb_sandbox_res = QComboBox()
        self.cb_sandbox_res.setToolTip(tr("studio.sandbox.res_tip", "Resolution used when running the Sandbox test"))
        self.cb_sandbox_res.setMinimumWidth(180)
        self.cb_sandbox_res.setStyleSheet("""
            QComboBox {
                background: #1e293b;
                color: #f8fafc;
                border: 1px solid #475569;
                border-radius: 4px;
                padding: 5px 10px;
            }
        """)
        sandbox_resolutions = [
            (tr("studio.sandbox.res.1280x720", "1280 x 720 (HD 16:9)"), "1280x720"),
            (tr("studio.sandbox.res.1920x1080", "1920 x 1080 (Full HD 16:9)"), "1920x1080"),
            (tr("studio.sandbox.res.1600x900", "1600 x 900 (HD+ 16:9)"), "1600x900"),
            (tr("studio.sandbox.res.1366x768", "1366 x 768 (Laptop 16:9)"), "1366x768"),
            (tr("studio.sandbox.res.2560x1440", "2560 x 1440 (2K QHD 16:9)"), "2560x1440"),
            (tr("studio.sandbox.res.3840x2160", "3840 x 2160 (4K UHD 16:9)"), "3840x2160"),
            (tr("studio.sandbox.res.1920x1200", "1920 x 1200 (16:10)"), "1920x1200"),
            (tr("studio.sandbox.res.1280x800", "1280 x 800 (16:10)"), "1280x800"),
            (tr("studio.sandbox.res.1280x1024", "1280 x 1024 (5:4)"), "1280x1024"),
            (tr("studio.sandbox.res.1024x768", "1024 x 768 (4:3 CRT/Arcade)"), "1024x768"),
            (tr("studio.sandbox.res.800x600", "800 x 600 (4:3 SVGA)"), "800x600"),
            (tr("studio.sandbox.res.640x480", "640 x 480 (4:3 VGA)"), "640x480"),
            (tr("studio.sandbox.res.system", "Monitor Native"), "system"),
        ]
        for label, val in sandbox_resolutions:
            self.cb_sandbox_res.addItem(label, val)
        self.cb_sandbox_res.currentIndexChanged.connect(self._on_sandbox_display_changed)
        row2_layout.addWidget(self.cb_sandbox_res)

        self.btn_test = QPushButton(tr("studio.sandbox.test_btn", "▶ Test in Sandbox"))
        self.btn_test.setToolTip(
            tr(
                "studio.sandbox.test_btn_tip",
                "Opens an interactive preview with your current layout edits (Esc to close, F11 to toggle fullscreen)",
            )
        )
        self.btn_test.setStyleSheet("""
            QPushButton {
                background: qlineargradient(x1:0, y1:0, x2:0, y2:1, stop:0 #8b5cf6, stop:1 #6d28d9);
                color: white;
                font-weight: bold;
                padding: 6px 16px;
                border-radius: 4px;
            }
            QPushButton:hover {
                background: #7c3aed;
            }
        """)
        self.btn_test.setSizePolicy(QSizePolicy.Minimum, QSizePolicy.Fixed)
        self.btn_test.setMinimumWidth(self.btn_test.sizeHint().width() + 16)
        self.btn_test.clicked.connect(self._on_test_layout)
        row2_layout.addWidget(self.btn_test)

        main_layout.addLayout(row2_layout)

        # Fila 3 contextual: Barra exclusiva de edición de Themes HyperSpin (visible solo con layout HyperSpin)
        self.hs_toolbar_frame = QFrame()
        self.hs_toolbar_frame.setVisible(False)
        self.hs_toolbar_frame.setStyleSheet("""
            QFrame {
                background: #0f172a;
                border: 1px solid #1e3a8a;
                border-radius: 6px;
                padding: 3px 8px;
            }
        """)
        hs_bar = QHBoxLayout(self.hs_toolbar_frame)
        hs_bar.setContentsMargins(6, 3, 6, 3)
        hs_bar.setSpacing(10)

        lbl_hs_badge = QLabel(tr("studio.hs.toolbar_badge", "🎯 HyperSpin Theme:"))
        lbl_hs_badge.setStyleSheet("color: #38bdf8; font-weight: bold; border: none;")
        hs_bar.addWidget(lbl_hs_badge)

        self.lbl_hs_active_path = QLabel("")
        self.lbl_hs_active_path.setStyleSheet("color: #e2e8f0; font-family: monospace; font-size: 8.5pt; border: none;")
        hs_bar.addWidget(self.lbl_hs_active_path, 1)

        self.btn_hs_create_xml = QPushButton(tr("studio.hs.btn_create_theme", "➕ Create Theme.xml"))
        self.btn_hs_create_xml.setVisible(False)
        self.btn_hs_create_xml.setStyleSheet(
            "background: #0284c7; color: #ffffff; font-weight: bold; padding: 4px 10px; border-radius: 4px;"
        )
        self.btn_hs_create_xml.clicked.connect(self._on_create_hyperspin_theme_for_current)
        hs_bar.addWidget(self.btn_hs_create_xml)

        self.btn_hs_open_folder = QPushButton(tr("studio.hs.btn_open_folder", "📂 Open Theme Folder…"))
        self.btn_hs_open_folder.setToolTip(
            tr("studio.hs.btn_open_folder_tip", "Open any HyperSpin theme folder directly to edit its Theme.xml")
        )
        self.btn_hs_open_folder.setStyleSheet(
            "background: #1e293b; color: #f8fafc; border: 1px solid #334155; font-weight: bold; padding: 4px 10px; border-radius: 4px;"
        )
        self.btn_hs_open_folder.clicked.connect(self._on_open_custom_hyperspin_folder)
        hs_bar.addWidget(self.btn_hs_open_folder)

        self.chk_hs_wheel_guide = QCheckBox(tr("studio.hs.chk_wheel_guide", "👁 Wheel & Pointer Guide"))
        self.chk_hs_wheel_guide.setChecked(True)
        self.chk_hs_wheel_guide.setStyleSheet("color: #cbd5e1; font-weight: bold; border: none;")
        self.chk_hs_wheel_guide.toggled.connect(self._on_hs_wheel_guide_toggled)
        hs_bar.addWidget(self.chk_hs_wheel_guide)

        main_layout.addWidget(self.hs_toolbar_frame)

        # -------------------------------------------------------------
        # 2. ÁREA CENTRAL SPLITTER (CANVAS + TIMELINE A LA IZQUIERDA, EDITOR/INSPECTOR A LA DERECHA)
        # -------------------------------------------------------------
        self.splitter = QSplitter(Qt.Horizontal)

        # Contenedor central: Canvas + Barra de Línea Temporal de Animación
        canvas_container = QWidget()
        canvas_layout = QVBoxLayout(canvas_container)
        canvas_layout.setContentsMargins(0, 0, 0, 0)
        canvas_layout.setSpacing(6)

        # Lienzo Interactivo
        self.canvas = LayoutCanvasWidget(self)
        self.canvas.element_selected.connect(self._on_canvas_element_selected)
        self.canvas.element_dragging.connect(self._on_canvas_element_dragging)
        self.canvas.element_modified.connect(self._on_canvas_element_modified)
        canvas_layout.addWidget(self.canvas, 1)

        # Barra de Línea Temporal de Animación (Animation Timeline Bar)
        # Oculta por defecto; solo aparece si el elemento seleccionado tiene animación
        self.timeline_bar = QFrame()
        self.timeline_bar.setVisible(False)
        self.timeline_bar.setStyleSheet("""
            QFrame {
                background: #090d16;
                border: 1px solid #1e293b;
                border-radius: 6px;
                padding: 4px 10px;
            }
        """)
        timeline_layout = QHBoxLayout(self.timeline_bar)
        timeline_layout.setContentsMargins(4, 2, 4, 2)
        timeline_layout.setSpacing(8)

        lbl_tl_title = QLabel(tr("studio.timeline.title", "⏱ Animation:"))
        lbl_tl_title.setStyleSheet("font-weight: bold; color: #38bdf8; font-size: 8.5pt;")
        timeline_layout.addWidget(lbl_tl_title)

        self.btn_tl_reset = QPushButton("🔄 0.0s")
        self.btn_tl_reset.setToolTip(tr("studio.timeline.reset_tip", "Reset animation to start (0.0s)"))
        self.btn_tl_reset.setStyleSheet("""
            QPushButton {
                background: #1e293b; color: #94a3b8; border: 1px solid #334155;
                border-radius: 4px; padding: 3px 8px; font-weight: bold; font-size: 8pt;
            }
            QPushButton:hover { background: #334155; color: #f8fafc; }
        """)
        self.btn_tl_reset.clicked.connect(self._on_timeline_reset)
        timeline_layout.addWidget(self.btn_tl_reset)

        self.btn_tl_step_back = QPushButton("⏪ -0.1s")
        self.btn_tl_step_back.setToolTip(tr("studio.timeline.step_back_tip", "Step backward 100 milliseconds"))
        self.btn_tl_step_back.setStyleSheet("""
            QPushButton {
                background: #1e293b; color: #cbd5e1; border: 1px solid #334155;
                border-radius: 4px; padding: 3px 8px; font-size: 8pt;
            }
            QPushButton:hover { background: #334155; color: #38bdf8; }
        """)
        self.btn_tl_step_back.clicked.connect(lambda: self._on_timeline_step(-0.1))
        timeline_layout.addWidget(self.btn_tl_step_back)

        self.btn_tl_play = QPushButton(tr("studio.timeline.play", "▶ Play"))
        self.btn_tl_play.setToolTip(tr("studio.timeline.play_tip", "Play / Pause animation cycle (60 FPS)"))
        self.btn_tl_play.setStyleSheet("""
            QPushButton {
                background: #0284c7; color: #ffffff; border: 1px solid #0ea5e9;
                border-radius: 4px; padding: 3px 12px; font-weight: bold; font-size: 8.5pt;
            }
            QPushButton:hover { background: #0ea5e9; }
        """)
        self.btn_tl_play.clicked.connect(self._toggle_timeline_play)
        timeline_layout.addWidget(self.btn_tl_play)

        self.btn_tl_step_fwd = QPushButton("⏩ +0.1s")
        self.btn_tl_step_fwd.setToolTip(tr("studio.timeline.step_fwd_tip", "Step forward 100 milliseconds"))
        self.btn_tl_step_fwd.setStyleSheet("""
            QPushButton {
                background: #1e293b; color: #cbd5e1; border: 1px solid #334155;
                border-radius: 4px; padding: 3px 8px; font-size: 8pt;
            }
            QPushButton:hover { background: #334155; color: #38bdf8; }
        """)
        self.btn_tl_step_fwd.clicked.connect(lambda: self._on_timeline_step(0.1))
        timeline_layout.addWidget(self.btn_tl_step_fwd)

        # Scrubber Slider (0.0s a 5.0s, resolución de 10ms = 500 pasos)
        self.slider_timeline = QSlider(Qt.Horizontal)
        self.slider_timeline.setRange(0, 500)
        self.slider_timeline.setValue(0)
        self.slider_timeline.setToolTip(
            tr("studio.timeline.slider_tip", "Drag to scrub animation to any moment (0.00s to 5.00s)")
        )
        self.slider_timeline.setStyleSheet("""
            QSlider::groove:horizontal {
                height: 6px;
                background: #1e293b;
                border-radius: 3px;
            }
            QSlider::sub-page:horizontal {
                background: qlineargradient(x1:0, y1:0, x2:1, y2:0, stop:0 #0284c7, stop:1 #38bdf8);
                border-radius: 3px;
            }
            QSlider::handle:horizontal {
                background: #f8fafc;
                border: 2px solid #0ea5e9;
                width: 14px;
                margin-top: -4px;
                margin-bottom: -4px;
                border-radius: 7px;
            }
            QSlider::handle:horizontal:hover {
                background: #38bdf8;
                border: 2px solid #ffffff;
            }
        """)
        self.slider_timeline.valueChanged.connect(self._on_timeline_slider_changed)
        timeline_layout.addWidget(self.slider_timeline, 1)

        self.lbl_timeline_time = QLabel("0.00s / 5.00s")
        self.lbl_timeline_time.setMinimumWidth(85)
        self.lbl_timeline_time.setAlignment(Qt.AlignCenter)
        self.lbl_timeline_time.setStyleSheet("color: #38bdf8; font-family: monospace; font-weight: bold; font-size: 8.5pt;")
        timeline_layout.addWidget(self.lbl_timeline_time)

        canvas_layout.addWidget(self.timeline_bar, 0)
        self.splitter.addWidget(canvas_container)

        # Timer para reproducción continua a 60 FPS
        self._timeline_timer = QTimer(self)
        self._timeline_timer.setInterval(16)
        self._timeline_timer.timeout.connect(self._on_timeline_tick)
        self._timeline_playing = False

        # Pestañas derechas: Inspector y Editor de Código
        self.side_tabs = QTabWidget()
        self.side_tabs.setMinimumWidth(380)
        self.side_tabs.currentChanged.connect(self._on_side_tab_changed)

        self.inspector = LayoutInspectorWidget(self)
        self.inspector.element_selected.connect(self.canvas.select_element)
        self.inspector.element_selected.connect(self._update_timeline_visibility)
        self.inspector.element_modified.connect(self._on_inspector_element_modified)
        self.inspector.element_added.connect(self._on_inspector_element_added)
        self.inspector.element_removed.connect(self._on_inspector_element_removed)
        self.inspector.layer_order_changed.connect(self._on_layer_order_changed)
        self.inspector.layer_visibility_changed.connect(self._on_layer_visibility_changed)
        self.inspector.skew_mode_toggled.connect(self.canvas.set_skew_mode)
        self.inspector.project_effects_changed.connect(self._on_project_effects_changed)
        self.inspector.preview_animation_requested.connect(self._play_full_scene_from_start)
        self.side_tabs.addTab(self.inspector, tr("studio.tabs.inspector", "🎨  Visual Inspector"))

        self.code_editor = LayoutCodeEditorWidget(self)
        self.code_editor.code_applied.connect(self._on_code_hot_reloaded)
        self.side_tabs.addTab(self.code_editor, tr("studio.tabs.code_editor", "💻  Python Code"))

        self.splitter.addWidget(self.side_tabs)
        self.splitter.setSizes([750, 450])

        main_layout.addWidget(self.splitter)

    # -------------------------------------------------------------
    # CONTROL DE LÍNEA TEMPORAL DE ANIMACIÓN
    # -------------------------------------------------------------
    def _compute_timeline_max_seconds(self) -> float:
        if self.current_project and getattr(self.current_project, "is_hyperspin_theme", False):
            max_end = 1.5
            for e in self.current_project.elements:
                if e.hs_tag and e.hs_tag not in ("background", "video_overlay"):
                    end_t = float(e.anim_delay or 0.0) + max(0.05, float(e.anim_duration or 0.8))
                    if end_t > max_end:
                        max_end = end_t
            return min(25.0, max(6.0, round(max_end + 3.0, 1)))
        return 5.0

    def _refresh_timeline_range(self, reset_pos: bool = False):
        max_sec = self._compute_timeline_max_seconds()
        self._timeline_max_steps = max(100, int(round(max_sec * 100)))
        self.slider_timeline.blockSignals(True)
        self.slider_timeline.setRange(0, self._timeline_max_steps)
        if reset_pos or self.slider_timeline.value() > self._timeline_max_steps:
            self.slider_timeline.setValue(0)
        cur_val = self.slider_timeline.value()
        self.slider_timeline.blockSignals(False)
        self.lbl_timeline_time.setText(f"{cur_val / 100.0:.2f}s / {max_sec:.2f}s")

    def _play_full_scene_from_start(self):
        self._refresh_timeline_range(reset_pos=True)
        self.canvas.apply_animation_time(0.0, preview_active=True)
        if not self._timeline_playing:
            self._toggle_timeline_play()

    def _toggle_timeline_play(self):
        """Alterna entre reproducir y pausar la animación del layout a 60 FPS."""
        self._timeline_playing = not self._timeline_playing
        if self._timeline_playing:
            self.btn_tl_play.setText(tr("studio.timeline.pause", "⏸ Pause"))
            self.btn_tl_play.setStyleSheet("""
                QPushButton {
                    background: #f59e0b; color: #000000; border: 1px solid #fbbf24;
                    border-radius: 4px; padding: 3px 12px; font-weight: bold; font-size: 8.5pt;
                }
                QPushButton:hover { background: #fbbf24; }
            """)
            if self.slider_timeline.value() >= self._timeline_max_steps:
                self.slider_timeline.setValue(0)
            self.canvas.apply_animation_time(self.slider_timeline.value() / 100.0, preview_active=True)
            self._timeline_timer.start()
        else:
            self._timeline_timer.stop()
            self.btn_tl_play.setText(tr("studio.timeline.play", "▶ Play"))
            self.btn_tl_play.setStyleSheet("""
                QPushButton {
                    background: #0284c7; color: #ffffff; border: 1px solid #0ea5e9;
                    border-radius: 4px; padding: 3px 12px; font-weight: bold; font-size: 8.5pt;
                }
                QPushButton:hover { background: #0ea5e9; }
            """)

    def _on_timeline_reset(self):
        """Reinicia la línea temporal a 0.0s."""
        self.slider_timeline.setValue(0)

    def _on_timeline_step(self, delta_s: float):
        """Avanza o retrocede la línea temporal en pasos de delta_s segundos."""
        steps = int(delta_s * 100)
        new_val = max(0, min(self._timeline_max_steps, self.slider_timeline.value() + steps))
        self.slider_timeline.setValue(new_val)

    def _on_timeline_tick(self):
        """Tic del temporizador a 60 FPS para avanzar el slider de la línea temporal."""
        val = self.slider_timeline.value()
        if val >= self._timeline_max_steps:
            self.slider_timeline.setValue(0)
        else:
            self.slider_timeline.setValue(min(self._timeline_max_steps, val + 2))

    def _on_timeline_slider_changed(self, value: int):
        """Controlador del cambio en el slider de tiempo."""
        seconds = value / 100.0
        max_sec = self._timeline_max_steps / 100.0
        self.lbl_timeline_time.setText(f"{seconds:.2f}s / {max_sec:.2f}s")
        self.canvas.apply_animation_time(seconds, preview_active=True)

    # -------------------------------------------------------------
    # GESTIÓN DE LISTAS Y JUEGOS DE MUESTRA
    # -------------------------------------------------------------
    def _load_lists_and_games(self):
        """Carga las listas creadas por el usuario en la base de datos y sus juegos."""
        self.cb_lists.blockSignals(True)
        self.cb_lists.clear()

        lists = []
        if self.db:
            try:
                lists = self.db.get_lists(with_counts=True)
            except Exception:
                pass
        self._all_db_lists = [dict(l) for l in lists] if lists else []

        if lists:
            for l in lists:
                ld = dict(l)
                count = ld.get("game_count", 0)
                if ld.get("list_type") == "menu" and self.db:
                    try:
                        count = len(self.db.get_menu_items(ld.get("id")))
                    except Exception:
                        pass
                name = ld.get("name", tr("studio.list.fallback_name", "List"))
                self.cb_lists.addItem(f"📁 {name} ({count})", ld.get("id"))
        else:
            self.cb_lists.addItem(tr("studio.list.default_sample", "📁 Default List (Sample)"), None)

        self.cb_lists.blockSignals(False)

        if self.cb_lists.count() > 0:
            self.cb_lists.setCurrentIndex(0)
            self._on_list_combo_changed(0)

    def _on_list_combo_changed(self, index: int):
        """Actualiza el listado de juegos cuando el usuario cambia de lista."""
        # Limpiar caché de pixmaps y cuadros de video del canvas al cambiar de lista
        self.canvas._pixmap_cache.clear()
        if hasattr(self.canvas, "_video_frame_cache"):
            self.canvas._video_frame_cache.clear()
        self.canvas._video_frame_pix = None

        list_id = self.cb_lists.itemData(index)
        self.current_list_games = []
        self.current_list_row = None
        self._custom_hs_folder_override = ""

        if self.db and list_id:
            try:
                raw_list = self.db.get_list(list_id)
                if raw_list:
                    self.current_list_row = dict(raw_list)
                if self.current_list_row and self.current_list_row.get("list_type") == "menu":
                    rl = self.current_list_row
                    targets = self.db.get_menu_items(list_id)
                    items: list[dict[str, Any]] = []
                    for t in targets:
                        td = dict(t)
                        title = td.get("name", "")
                        platform = td.get("platform") or title
                        items.append({
                            "id": td.get("id"),
                            "target_list_id": td.get("id"),
                            "is_menu_target": True,
                            "title": title,
                            "name": title,
                            "rom_path": "",
                            "list_id": list_id,
                            "platform": platform,
                            "media_path": rl.get("media_path", ""),
                            "boxart_path": rl.get("boxart_path", ""),
                            "flyer_path": rl.get("flyer_path", ""),
                            "wheel_path": rl.get("wheel_path", ""),
                            "video_path": rl.get("video_path", ""),
                            "cartart_path": rl.get("cartart_path", ""),
                            "cabinet_path": rl.get("cabinet_path", ""),
                            "marquee_path": rl.get("marquee_path", ""),
                            "bezel_path": rl.get("bezel_path", ""),
                            "source": "menu",
                        })
                    self.current_list_games = items
                else:
                    self.current_list_games = [dict(g) for g in self.db.get_games(list_id)]
            except Exception:
                pass

        self.cb_sample_games.blockSignals(True)
        self.cb_sample_games.clear()

        if self.current_list_games:
            for g in self.current_list_games:
                title = g.get("title", tr("studio.game.untitled", "Untitled"))
                year = g.get("year", "")
                display = f"{title} ({year})" if year else title
                self.cb_sample_games.addItem(display, g)
            self.lbl_games_count.setText(
                tr("studio.game.available_count", "✓ {count} games available", count=len(self.current_list_games))
            )
        else:
            mock = {
                "id": 9999,
                "title": "Street Fighter II: The World Warrior",
                "year": "1991",
                "manufacturer": "Capcom",
                "genre": "Fighting",
            }
            self.current_list_games = [mock]
            self.cb_sample_games.addItem(tr("studio.game.sample_sf2", "Street Fighter II (Sample)"), mock)
            self.lbl_games_count.setText(tr("studio.game.sample_count", "(1 sample game)"))

        # Configurar búsqueda interactiva / auto-completado
        completer = self.cb_sample_games.completer()
        if completer:
            completer.setFilterMode(Qt.MatchContains)

        self.cb_sample_games.blockSignals(False)

        # Sincronizar la colección de juegos con el lienzo para poblar la ruleta de ruedas
        if hasattr(self.canvas, "set_sample_games_list"):
            self.canvas.set_sample_games_list(self.current_list_games)
        if hasattr(self.inspector, "set_available_custom_vars"):
            self.inspector.set_available_custom_vars(
                discover_dynamic_columns_from_games(self.current_list_games or [])
            )

        if self.cb_sample_games.count() > 0:
            self.cb_sample_games.setCurrentIndex(0)
            self._on_sample_game_changed(0)

    def _is_hyperspin_mode(self) -> bool:
        return self.cb_layouts.currentText().strip().lower() == "hyperspin"

    @staticmethod
    def _measure_hs_asset_size(path: str, raw_bytes: bytes | None) -> tuple[float, float]:
        if path and os.path.isfile(path):
            if path.lower().endswith(".swf"):
                try:
                    qimg = decode_swf_image(Path(path).read_bytes())
                    if qimg is not None and not qimg.isNull():
                        return float(qimg.width()), float(qimg.height())
                except Exception:
                    pass
            else:
                pm = QPixmap(path)
                if not pm.isNull():
                    return float(pm.width()), float(pm.height())
        elif raw_bytes:
            if raw_bytes[:3] in (b"CWS", b"FWS"):
                qimg = decode_swf_image(raw_bytes)
                if qimg is not None and not qimg.isNull():
                    return float(qimg.width()), float(qimg.height())
            else:
                pm = QPixmap()
                if pm.loadFromData(raw_bytes) and not pm.isNull():
                    return float(pm.width()), float(pm.height())
        return 0.0, 0.0

    @staticmethod
    def _active_item_key(game: dict[str, Any] | None) -> str:
        if not game:
            return ""
        return str(
            game.get("rom_name") or game.get("title") or game.get("name") or game.get("platform") or ""
        ).strip()

    def _resolve_current_hs_spec_and_folder(self) -> tuple[HyperSpinThemeSpec | None, str]:
        """Resuelve el HyperSpinThemeSpec del ítem activo (o carpeta abierta manualmente) y su carpeta destino."""
        if self._custom_hs_folder_override and os.path.isdir(self._custom_hs_folder_override):
            spec = load_hyperspin_theme_folder(self._custom_hs_folder_override)
            return spec, self._custom_hs_folder_override

        game = self.cb_sample_games.currentData() or {}
        list_name = str(
            game.get("list_name")
            or game.get("origin_list_name")
            or (self.current_list_row or {}).get("name", "")
        ).strip()
        rom_name = self._active_item_key(game)

        list_bezel = str((self.current_list_row or {}).get("bezel_path") or "").strip()
        game_bezel = str(game.get("bezel_path") or "").strip()
        roots = [list_bezel, game_bezel] if game.get("is_menu_target") else [game_bezel, list_bezel]

        for root in roots:
            if not root or not os.path.isdir(root):
                continue
            spec = resolve_hyperspin_theme(root, list_name=list_name, rom_name=rom_name)
            if spec is not None:
                folder = str(Path(spec.source_path).parent if spec.is_zip else Path(spec.source_path))
                return spec, folder

        # Si no existe Theme.xml todavía, sugerir la ruta donde se crearía
        primary_root = next((r for r in roots if r and os.path.isdir(r)), "")
        if primary_root and rom_name:
            return None, str(Path(primary_root) / rom_name)
        if primary_root:
            return None, primary_root
        return None, ""

    def _build_hyperspin_project(
        self,
        layout_folder: str,
        spec: HyperSpinThemeSpec | None,
        theme_folder: str,
    ) -> LayoutProject:
        proj = LayoutProject(
            name="HyperSpin",
            folder_path=layout_folder,
            is_hyperspin_theme=True,
            hs_theme_folder=theme_folder,
            hs_theme_video_path=(spec.theme_video_path if spec else ""),
            hs_is_zip=bool(spec and spec.is_zip),
            hs_show_wheel_guide=self.chk_hs_wheel_guide.isChecked(),
        )
        if spec is None:
            return proj

        s_sc = float(spec.size_scale or 1.0)
        from_legacy_scale = abs(s_sc - 1.0) > 0.01

        # 1. Background
        if spec.background_path or spec.background_bytes:
            proj.elements.append(
                LayoutElement(
                    id="hs_background",
                    name="Background",
                    type="image",
                    x=0.0,
                    y=0.0,
                    w=float(PN_BASE_W),
                    h=float(PN_BASE_H),
                    z_index=1,
                    locked=True,
                    resource_path=spec.background_path,
                    hs_tag="background",
                    native_w=float(PN_BASE_W),
                    native_h=float(PN_BASE_H),
                )
            )

        # 2. Video (<video>) y Marco Video (Video.png)
        if spec.video is not None:
            v = spec.video
            vw = float(v.w if v.w is not None else 800.0)
            vh = float(v.h if v.h is not None else 600.0)
            z_vid = 15 if v.below else 90
            proj.elements.append(
                LayoutElement(
                    id="hs_video",
                    name="Video (<video>)",
                    type="video",
                    x=round(v.x - vw / 2.0, 1),
                    y=round(v.y - vh / 2.0, 1),
                    w=round(vw, 1),
                    h=round(vh, 1),
                    rotation=float(v.r or 0.0),
                    z_index=z_vid,
                    media_key="video",
                    anim_delay=float(v.delay or 0.0),
                    anim_duration=max(0.05, float(v.time or 0.8)),
                    hs_tag="video",
                    hs_start=v.start or "none",
                    hs_type=v.anim_type or "none",
                    hs_rest=v.rest or "none",
                    hs_below=bool(v.below),
                    hs_overlay_below=bool(v.overlay_below),
                    hs_forceaspect=v.forceaspect or "none",
                    hs_explicit_size=True,
                )
            )

            if spec.video_overlay_path or spec.video_overlay_bytes:
                nw, nh = self._measure_hs_asset_size(spec.video_overlay_path, spec.video_overlay_bytes)
                ow = float(v.overlay_w if v.overlay_w is not None else (nw * s_sc if nw > 0 else vw))
                oh = float(v.overlay_h if v.overlay_h is not None else (nh * s_sc if nh > 0 else vh))
                ocx = v.x + float(v.overlay_offset_x or 0.0)
                ocy = v.y + float(v.overlay_offset_y or 0.0)
                z_ov = (z_vid - 1) if v.overlay_below else (z_vid + 1)
                proj.elements.append(
                    LayoutElement(
                        id="hs_video_overlay",
                        name="Video.png (Bezel)",
                        type="image",
                        x=round(ocx - ow / 2.0, 1),
                        y=round(ocy - oh / 2.0, 1),
                        w=round(ow, 1),
                        h=round(oh, 1),
                        rotation=float(v.r or 0.0),
                        z_index=z_ov,
                        resource_path=spec.video_overlay_path,
                        hs_tag="video_overlay",
                        hs_overlay_below=bool(v.overlay_below),
                        hs_explicit_size=bool(v.overlay_w is not None or v.overlay_h is not None or from_legacy_scale),
                        native_w=nw,
                        native_h=nh,
                    )
                )

        # 3. Artworks (artwork1..artworkN)
        art_keys = sorted(
            spec.artworks.keys(),
            key=lambda k: int(k[7:]) if k.startswith("artwork") and k[7:].isdigit() else 999,
        )
        for key in art_keys:
            a = spec.artworks[key]
            nw, nh = self._measure_hs_asset_size(a.image_path, a.image_bytes)
            aw = float(a.w if a.w is not None else (nw * s_sc if nw > 0 else 400.0))
            ah = float(a.h if a.h is not None else (nh * s_sc if nh > 0 else 400.0))
            num = int(key[7:]) if key[7:].isdigit() else 1
            proj.elements.append(
                LayoutElement(
                    id=f"hs_{key}",
                    name=f"Artwork {num} (<{key}>)",
                    type="image",
                    x=round(a.x - aw / 2.0, 1),
                    y=round(a.y - ah / 2.0, 1),
                    w=round(aw, 1),
                    h=round(ah, 1),
                    rotation=float(a.r or 0.0),
                    z_index=20 + num * 10,
                    resource_path=a.image_path,
                    anim_delay=float(a.delay or 0.0),
                    anim_duration=max(0.05, float(a.time or 0.8)),
                    hs_tag=key,
                    hs_start=a.start or "none",
                    hs_type=a.anim_type or "none",
                    hs_rest=a.rest or "none",
                    hs_explicit_size=bool(a.w is not None or a.h is not None or from_legacy_scale),
                    native_w=nw,
                    native_h=nh,
                )
            )

        return proj

    def _build_hyperspin_spec_from_project(self, proj: LayoutProject) -> HyperSpinThemeSpec:
        spec = HyperSpinThemeSpec(
            source_path=proj.hs_theme_folder,
            is_zip=False,
            base_w=PN_BASE_W,
            base_h=PN_BASE_H,
            size_scale=1.0,
            theme_video_path=proj.hs_theme_video_path,
        )
        bg = proj.get_element("hs_background")
        if bg and bg.visible:
            spec.background_path = bg.resource_path

        vid = proj.get_element("hs_video")
        ov = proj.get_element("hs_video_overlay")
        if ov and ov.visible:
            spec.video_overlay_path = ov.resource_path

        if vid and vid.visible:
            vcx = vid.x + vid.w / 2.0
            vcy = vid.y + vid.h / 2.0
            ov_off_x = 0.0
            ov_off_y = 0.0
            ov_w: float | None = None
            ov_h: float | None = None
            ov_below = bool(vid.hs_overlay_below)
            if ov and ov.visible:
                ocx = ov.x + ov.w / 2.0
                ocy = ov.y + ov.h / 2.0
                ov_off_x = ocx - vcx
                ov_off_y = ocy - vcy
                ov_below = bool(ov.hs_overlay_below)
                if ov.hs_explicit_size:
                    ov_w = ov.w
                    ov_h = ov.h
            spec.video = HyperSpinLayerSpec(
                tag="video",
                x=vcx,
                y=vcy,
                w=vid.w,
                h=vid.h,
                r=vid.rotation,
                below=bool(vid.hs_below),
                overlay_below=ov_below,
                overlay_offset_x=ov_off_x,
                overlay_offset_y=ov_off_y,
                overlay_w=ov_w,
                overlay_h=ov_h,
                forceaspect=vid.hs_forceaspect or "none",
                time=max(0.05, float(vid.anim_duration or 0.8)),
                delay=max(0.0, float(vid.anim_delay or 0.0)),
                anim_type=vid.hs_type or "none",
                start=vid.hs_start or "none",
                rest=vid.hs_rest or "none",
            )

        for elem in proj.elements:
            if elem.hs_tag.startswith("artwork") and elem.visible:
                acx = elem.x + elem.w / 2.0
                acy = elem.y + elem.h / 2.0
                spec.artworks[elem.hs_tag] = HyperSpinLayerSpec(
                    tag=elem.hs_tag,
                    x=acx,
                    y=acy,
                    w=(elem.w if elem.hs_explicit_size else None),
                    h=(elem.h if elem.hs_explicit_size else None),
                    r=elem.rotation,
                    time=max(0.05, float(elem.anim_duration or 0.8)),
                    delay=max(0.0, float(elem.anim_delay or 0.0)),
                    anim_type=elem.hs_type or "none",
                    start=elem.hs_start or "none",
                    rest=elem.hs_rest or "none",
                    image_path=elem.resource_path,
                )

        return spec

    def _refresh_active_hyperspin_theme_ui(self, inst=None):
        """Carga el Theme.xml del sistema/juego activo en el lienzo, Inspector y Editor XML."""
        layout_folder = self.cb_layouts.currentData() or ""
        if inst is None:
            inst = self.canvas.layout_instance
        if inst is not None:
            inst.list_info = self.current_list_row

        spec, theme_folder = self._resolve_current_hs_spec_and_folder()
        project = self._build_hyperspin_project(layout_folder, spec, theme_folder)
        self.current_project = project

        item_title = self._active_item_key(self.cb_sample_games.currentData()) or "Default"
        if spec is not None:
            src_disp = spec.source_path if spec.is_zip else str(Path(spec.source_path) / "Theme.xml")
            self.lbl_hs_active_path.setText(src_disp)
            self.lbl_hs_active_path.setStyleSheet("color: #4ade80; font-family: monospace; font-size: 8.5pt; border: none;")
            self.btn_hs_create_xml.setVisible(False)
            xml_text = serialize_hyperspin_xml(self._build_hyperspin_spec_from_project(project))
        else:
            self.lbl_hs_active_path.setText(
                tr("studio.hs.no_theme_for_item", "⚠ No Theme.xml found for '{item}'", item=item_title)
            )
            self.lbl_hs_active_path.setStyleSheet("color: #fbbf24; font-family: monospace; font-size: 8.5pt; border: none;")
            self.btn_hs_create_xml.setVisible(bool(theme_folder))
            xml_text = '<?xml version="1.0" encoding="UTF-8"?>\n<Theme base_w="1920" base_h="1080">\n</Theme>\n'

        self.code_editor.set_syntax_mode("xml")
        self.side_tabs.setTabText(1, tr("studio.tabs.xml_editor", "📄  Theme.xml"))
        self._cached_code = xml_text
        self._pending_code_sync = False
        self.code_editor.set_code(xml_text)

        self.canvas.set_project(project)
        if inst is not None and self.canvas.layout_instance is not inst:
            self.canvas.set_layout_instance(inst)
        self.inspector.set_project(project)

        selected_game = self.cb_sample_games.currentData()
        if selected_game:
            if self.canvas.layout_instance is not None:
                self.canvas.layout_instance.list_info = self.current_list_row
                sync_quiet_studio_instance(self.canvas.layout_instance, self.current_list_games, selected_game)
            self.canvas.set_sample_game(selected_game)

        self._refresh_timeline_range(reset_pos=True)
        self.timeline_bar.setVisible(spec is not None)
        self.canvas.update()

    def _on_hs_wheel_guide_toggled(self, checked: bool):
        if self.current_project and getattr(self.current_project, "is_hyperspin_theme", False):
            self.current_project.hs_show_wheel_guide = bool(checked)
            self.canvas.update()

    def _on_open_custom_hyperspin_folder(self):
        start_dir = ""
        if self.current_project and self.current_project.hs_theme_folder and os.path.isdir(self.current_project.hs_theme_folder):
            start_dir = self.current_project.hs_theme_folder
        elif self.current_list_row and self.current_list_row.get("bezel_path"):
            start_dir = str(self.current_list_row.get("bezel_path") or "")
        else:
            start_dir = str(get_layouts_root())

        chosen = QFileDialog.getExistingDirectory(
            self,
            tr("studio.hs.open_folder_dialog_title", "Select HyperSpin Theme Folder"),
            start_dir,
        )
        if not chosen:
            return
        self._custom_hs_folder_override = chosen
        if not (Path(chosen) / "Theme.xml").is_file() and not any(
            p.name.lower() == "theme.xml" for p in Path(chosen).iterdir() if p.is_file()
        ):
            res = QMessageBox.question(
                self,
                tr("studio.hs.create_xml_title", "Create Theme.xml"),
                tr(
                    "studio.hs.create_xml_prompt",
                    "No Theme.xml was found in:\n{folder}\n\nDo you want to create a 1920x1080 Theme.xml now?",
                    folder=chosen,
                ),
                QMessageBox.Yes | QMessageBox.No,
                QMessageBox.Yes,
            )
            if res == QMessageBox.Yes:
                create_default_hyperspin_theme(chosen)
        self._refresh_active_hyperspin_theme_ui()

    def _on_create_hyperspin_theme_for_current(self):
        _spec, target_folder = self._resolve_current_hs_spec_and_folder()
        if not target_folder:
            return
        create_default_hyperspin_theme(target_folder)
        self._refresh_active_hyperspin_theme_ui()
        self.layout_saved.emit("HyperSpin")

    def _on_sample_game_changed(self, index: int):
        game = self.cb_sample_games.itemData(index)
        if game:
            self._custom_hs_folder_override = ""
            if self._is_hyperspin_mode():
                self._refresh_active_hyperspin_theme_ui()
                return
            if self.canvas.layout_instance is not None:
                self.canvas.layout_instance.list_info = self.current_list_row
                sync_quiet_studio_instance(self.canvas.layout_instance, self.current_list_games, game)
            self.canvas.set_sample_game(game)
            self.canvas.update()

    def _instantiate_quiet_theme(self, name: str, folder: str, code: str):
        """
        Compila e instancia la clase real ThemeLayout de theme_layout.py en memoria
        con todos sus temporizadores y reproductores detenidos (0% CPU en reposo).
        """
        if not folder or not code:
            return None
        try:
            clean_code = re.sub(
                r"\n*# --- PLAYNEXUS STUDIO OVERRIDES START ---.*?# --- PLAYNEXUS STUDIO OVERRIDES END ---\n?",
                "\n",
                code,
                flags=re.DOTALL,
            )
            py_path = str((Path(folder) / "theme_layout.py").resolve())
            code_obj = compile(clean_code, py_path, "exec")
            mod = types.ModuleType(f"studio_live_{name}")
            mod.__file__ = py_path
            exec(code_obj, mod.__dict__)
            layout_cls = getattr(mod, "ThemeLayout", None)
            if layout_cls is None:
                return None
            inst = layout_cls(name, None)
            inst.list_info = self.current_list_row
            selected_game = self.cb_sample_games.currentData()
            sync_quiet_studio_instance(inst, self.current_list_games, selected_game)
            return inst
        except Exception as err:
            print(f"[LayoutStudio] Error instanciando ThemeLayout de '{name}': {err}")
            return None

    # -------------------------------------------------------------------------
    # CARGA Y GESTIÓN DE LAYOUTS
    # -------------------------------------------------------------------------
    def refresh_layouts_list(self):
        """Recarga la lista de layouts disponibles en la carpeta Layouts/."""
        self.cb_layouts.blockSignals(True)
        self.cb_layouts.clear()

        layouts_root = get_layouts_root()
        themes = get_all_theme_layouts(force_reload=True)

        for name in sorted(themes.keys()):
            self.cb_layouts.addItem(name, themes[name]["folder"])

        self.cb_layouts.blockSignals(False)

        if self.cb_layouts.count() > 0:
            self.cb_layouts.setCurrentIndex(0)
            self._load_selected_layout()

    def _on_layout_combo_changed(self, index: int):
        if index >= 0:
            self._load_selected_layout()

    def _auto_select_list_for_layout(self, layout_name: str):
        """Selecciona automáticamente en cb_lists la lista asociada al layout elegido."""
        db_lists = getattr(self, "_all_db_lists", None)
        if not db_lists or not layout_name:
            return
        cur_list_id = self.cb_lists.currentData()
        norm_layout = re.sub(r"[^a-z0-9]+", "", layout_name.lower())

        # Si la lista actual ya usa este layout y tiene juegos (o ítems de menú), mantenerla
        for l in db_lists:
            is_menu = (l.get("list_type") == "menu")
            has_items = (l.get("game_count", 0) or 0) > 0 or is_menu
            if l.get("id") == cur_list_id and has_items:
                if (l.get("layout") or "").strip().lower() == layout_name.strip().lower():
                    return

        # Buscar la mejor lista que use este layout (priorizando las que tienen juegos/sistemas y flyers/themes)
        candidates = []
        for l in db_lists:
            is_menu = (l.get("list_type") == "menu")
            gcount = int(l.get("game_count", 0) or 0)
            if is_menu and self.db:
                try:
                    gcount = len(self.db.get_menu_items(l.get("id")))
                except Exception:
                    gcount = 1
            if gcount <= 0 and not is_menu:
                continue
            l_layout = (l.get("layout") or "").strip()
            l_name = (l.get("name") or "").strip()
            norm_lname = re.sub(r"[^a-z0-9]+", "", l_name.lower())
            if l_layout.lower() == layout_name.strip().lower() or norm_lname == norm_layout:
                has_extra = 1 if ((l.get("flyer_path") or "").strip() or (l.get("bezel_path") or "").strip()) else 0
                candidates.append((has_extra, gcount, l.get("id")))

        if candidates:
            candidates.sort(reverse=True)
            best_list_id = candidates[0][2]
            idx = self.cb_lists.findData(best_list_id)
            if idx >= 0 and idx != self.cb_lists.currentIndex():
                self.cb_lists.setCurrentIndex(idx)

    def _load_selected_layout(self):
        """Carga el layout seleccionado leyendo directamente su theme_layout.py."""
        folder = self.cb_layouts.currentData()
        name = self.cb_layouts.currentText()
        if not folder or not os.path.isdir(folder):
            return

        # Sincronizar automáticamente la lista de juegos asociada a este layout
        self._auto_select_list_for_layout(name)

        py_file = Path(folder) / "theme_layout.py"
        code_content = ""
        if py_file.is_file():
            try:
                code_content = py_file.read_text(encoding="utf-8")
            except Exception:
                pass

        # Instanciar el ThemeLayout real y extraer sus capas directamente desde paintEvent
        is_hs = (name.strip().lower() == "hyperspin")
        self.hs_toolbar_frame.setVisible(is_hs)
        self.btn_skew_mode.setVisible(not is_hs)
        self.btn_save_as.setEnabled(not is_hs)
        if is_hs and self.btn_skew_mode.isChecked():
            self.btn_skew_mode.setChecked(False)

        inst = self._instantiate_quiet_theme(name, folder, code_content)
        if is_hs:
            self.canvas.set_layout_instance(inst)
            if hasattr(self.canvas, "set_sample_games_list"):
                self.canvas.set_sample_games_list(self.current_list_games)
            self._refresh_active_hyperspin_theme_ui(inst=inst)
            return

        self.code_editor.set_syntax_mode("python")
        self.side_tabs.setTabText(1, tr("studio.tabs.code_editor", "💻  Python Code"))
        project = self._parse_or_create_project(name, folder, code_content, inst=inst)
        self.current_project = project

        self.canvas.set_project(project)
        self.canvas.set_layout_instance(inst)
        self.inspector.set_project(project)
        self._refresh_timeline_range(reset_pos=True)

        active_code = code_content if code_content else generate_layout_code(project)
        self._cached_code = active_code
        self._pending_code_sync = False
        self.code_editor.set_code(active_code)

        # Actualizar los datos de muestra del lienzo
        self._update_live_layout_engine(code_content, existing_inst=inst)

    def _update_live_layout_engine(self, code_override: str | None = None, existing_inst=None):
        """Sincroniza la instancia real de ThemeLayout con la lista y el juego de muestra activos."""
        if not self.current_project:
            return
        already_synced = existing_inst is not None
        if existing_inst is None and code_override and self.current_project.folder_path:
            existing_inst = self._instantiate_quiet_theme(
                self.current_project.name,
                self.current_project.folder_path,
                code_override,
            )
            self.canvas.set_layout_instance(existing_inst)
            already_synced = True

        if hasattr(self.canvas, "set_sample_games_list"):
            self.canvas.set_sample_games_list(self.current_list_games)
        if hasattr(self.inspector, "set_available_custom_vars"):
            self.inspector.set_available_custom_vars(
                discover_dynamic_columns_from_games(self.current_list_games or [])
            )
        selected_game = self.cb_sample_games.currentData()
        if selected_game:
            if self.canvas.layout_instance is not None and not already_synced:
                sync_quiet_studio_instance(self.canvas.layout_instance, self.current_list_games, selected_game)
            self.canvas.set_sample_game(selected_game)
        self.canvas.update()

    def _parse_or_create_project(self, name: str, folder: str, code: str, inst=None) -> LayoutProject:
        """
        Construye el LayoutProject directamente desde la instancia real de ThemeLayout
        y el AST de su paintEvent en theme_layout.py (o desde STUDIO_ELEMENTS si fue guardado).
        """
        proj = LayoutProject(name=name, folder_path=folder)
        if inst is None and folder and code:
            inst = self._instantiate_quiet_theme(name, folder, code)

        # Buscar si el archivo ya contiene STUDIO_ELEMENTS = [...] o ELEMENTS = [...]
        elements_found: list[LayoutElement] = []
        if code and ("STUDIO_ELEMENTS = [" in code or "ELEMENTS = [" in code):
            target_var = "STUDIO_ELEMENTS" if "STUDIO_ELEMENTS = [" in code else "ELEMENTS"
            try:
                tree = ast.parse(code)
                for node in ast.walk(tree):
                    if isinstance(node, ast.Assign):
                        for target in node.targets:
                            if isinstance(target, ast.Name) and target.id == target_var:
                                if isinstance(node.value, ast.List):
                                    for elem_node in node.value.elts:
                                        elem_dict = ast.literal_eval(elem_node)
                                        elem = LayoutElement.from_dict(elem_dict)
                                        if elem.orig_rect is None and inst is not None:
                                            elem.orig_rect = measure_native_layer_bbox(inst, elem.id)
                                        elements_found.append(elem)
            except Exception:
                pass

        if elements_found:
            proj.elements = elements_found
        elif inst is not None:
            proj.elements = extract_elements_from_theme_instance(inst, code)
        else:
            default_proj = create_arcade_cabinet_template(proj.name)
            proj.elements = default_proj.elements
            proj.media_requirements = default_proj.media_requirements

        if inst is not None and hasattr(inst, "MEDIA_REQUIREMENTS"):
            try:
                proj.media_requirements = dict(getattr(inst, "MEDIA_REQUIREMENTS") or {})
            except Exception:
                pass

        # Extraer Shaders GPU y Partículas declarados explícitamente o en STUDIO_EFFECTS
        fx_parsed: dict[str, Any] = {}
        if code:
            try:
                tree_fx = ast.parse(code)
                for node in ast.walk(tree_fx):
                    if isinstance(node, ast.Assign):
                        for tgt in node.targets:
                            if isinstance(tgt, ast.Name):
                                if tgt.id == "STUDIO_EFFECTS" and isinstance(node.value, ast.Dict):
                                    fx_parsed.update(ast.literal_eval(node.value) or {})
                                elif tgt.id == "SHADER_PRESET" and "shader_preset" not in fx_parsed:
                                    fx_parsed["shader_preset"] = ast.literal_eval(node.value)
                                elif tgt.id == "SHADER_TARGET" and "shader_target" not in fx_parsed:
                                    fx_parsed["shader_target"] = ast.literal_eval(node.value)
                                elif tgt.id == "PARTICLE_PRESET" and "particle_preset" not in fx_parsed:
                                    fx_parsed["particle_preset"] = ast.literal_eval(node.value)
            except Exception:
                pass

        if inst is not None:
            if "shader_preset" not in fx_parsed and hasattr(inst, "SHADER_PRESET"):
                fx_parsed["shader_preset"] = getattr(inst, "SHADER_PRESET", None)
            if "shader_target" not in fx_parsed and hasattr(inst, "SHADER_TARGET"):
                fx_parsed["shader_target"] = getattr(inst, "SHADER_TARGET", "tv_rect")
            if "particle_preset" not in fx_parsed and hasattr(inst, "PARTICLE_PRESET"):
                fx_parsed["particle_preset"] = getattr(inst, "PARTICLE_PRESET", None)

        proj.shader_preset = normalize_shader_preset(fx_parsed.get("shader_preset"))
        proj.shader_target = normalize_shader_target(fx_parsed.get("shader_target"))
        proj.particle_preset = normalize_particle_preset(fx_parsed.get("particle_preset"))

        return proj

    # -------------------------------------------------------------------------
    # SINCRONIZACIÓN BIDIRECCIONAL
    # -------------------------------------------------------------------------
    def _on_canvas_element_selected(self, elem_id: str):
        self.inspector.select_element(elem_id)
        self._update_timeline_visibility(elem_id)

    def _update_timeline_visibility(self, elem_id: str):
        """
        Muestra u oculta la barra de tiempo de animación.
        En HyperSpin permanece visible para previsualizar toda la escena multicapa a 60 FPS.
        """
        is_hs = bool(self.current_project and getattr(self.current_project, "is_hyperspin_theme", False))
        elem = self.current_project.get_element(elem_id) if (self.current_project and elem_id) else None
        has_anim = True if (is_hs and bool(self.current_project.elements)) else (elem.has_animation() if elem else False)

        if hasattr(self, "timeline_bar"):
            self.timeline_bar.setVisible(has_anim)
            if getattr(self, "_timeline_playing", False):
                self._toggle_timeline_play()
            self._refresh_timeline_range(reset_pos=True)

        # Al seleccionar el elemento, mostrarlo en su posición de reposo (listo para mover/redimensionar)
        # La animación solo se aplica cuando el usuario mueve la línea de tiempo o pulsa Play
        self.canvas._is_previewing_anim = False
        self.canvas.update()

    def _on_canvas_element_dragging(self, elem_id: str):
        """Maneja el arrastre en tiempo real con latencia 0 ms sin tocar el editor de código."""
        self._apply_element_to_live_instance(elem_id)
        if hasattr(self.inspector, "update_geometry_fields"):
            self.inspector.update_geometry_fields(elem_id)

    def _on_canvas_element_modified(self, elem_id: str):
        self.inspector.select_element(elem_id)
        self._apply_element_to_live_instance(elem_id)
        self._sync_project_to_code()

    def _on_layer_visibility_changed(self, elem_id: str, is_visible: bool):
        """Refresca el lienzo y el Sandbox cuando se activa u oculta el ojo de una capa."""
        self._apply_element_to_live_instance(elem_id)
        self.canvas.update()
        self._sync_project_to_code()

    def _on_side_tab_changed(self, index: int):
        """Si el usuario abre la pestaña de código, vuelca cualquier sincronización pendiente."""
        if index == 1 and getattr(self, "_pending_code_sync", False):
            self._pending_code_sync = False
            self.code_editor.set_code(self._cached_code)

    def _on_inspector_element_modified(self, elem_id: str):
        self._apply_element_to_live_instance(elem_id)
        self.canvas.update()
        self._sync_project_to_code()

    def _apply_element_to_live_instance(self, elem_id: str):
        if not self.current_project:
            return
        if getattr(self.current_project, "is_hyperspin_theme", False):
            self._refresh_timeline_range(reset_pos=False)
            test_widget = getattr(self, "_test_layout_widget", None)
            if test_widget is not None and hasattr(test_widget, "set_studio_theme_override"):
                try:
                    live_spec = self._build_hyperspin_spec_from_project(self.current_project)
                    item_key = "*" if self._custom_hs_folder_override else (self._active_item_key(self.cb_sample_games.currentData()) or "*")
                    test_widget.set_studio_theme_override(live_spec, item_key=item_key)
                except Exception:
                    pass
            self.canvas.update()
            return
        # Si hay una ventana de Sandbox abierta, actualizar sus overrides en tiempo real
        test_widget = getattr(self, "_test_layout_widget", None)
        if test_widget is not None and not getattr(test_widget, "SKIP_AUTO_STUDIO_OVERRIDES", False):
            try:
                update_studio_overrides(test_widget, self.current_project.elements)
                update_studio_effects(
                    test_widget,
                    shader_preset=self.current_project.shader_preset,
                    shader_target=self.current_project.shader_target,
                    particle_preset=self.current_project.particle_preset,
                )
            except Exception:
                pass
        self.canvas.update()

    def _on_inspector_element_added(self, elem_id: str):
        self.canvas.select_element(elem_id)
        self._apply_element_to_live_instance(elem_id)
        self._sync_project_to_code()

    def _on_inspector_element_removed(self, elem_id: str):
        self.canvas.select_element(None)
        self._apply_element_to_live_instance("")
        self._sync_project_to_code()

    def _on_layer_order_changed(self):
        self._apply_element_to_live_instance("")
        self.canvas.update()
        self._sync_project_to_code()

    def _on_skew_mode_toggled(self, checked: bool):
        self.canvas.set_skew_mode(checked)

    def _on_project_effects_changed(self):
        if not self.current_project:
            return
        self.canvas.refresh_project_effects()
        test_widget = getattr(self, "_test_layout_widget", None)
        if test_widget is not None:
            try:
                update_studio_effects(
                    test_widget,
                    shader_preset=self.current_project.shader_preset,
                    shader_target=self.current_project.shader_target,
                    particle_preset=self.current_project.particle_preset,
                )
            except Exception:
                pass
        self._sync_project_to_code()

    def _sync_project_to_code(self):
        """Actualiza el código Python o Theme.xml cuando ocurren cambios visuales."""
        if self._is_syncing or not self.current_project:
            return
        self._is_syncing = True

        if getattr(self.current_project, "is_hyperspin_theme", False):
            new_xml = serialize_hyperspin_xml(self._build_hyperspin_spec_from_project(self.current_project))
            self._cached_code = new_xml
            if self.side_tabs.currentIndex() == 1:
                self.code_editor.set_code(new_xml)
                self._pending_code_sync = False
            else:
                self._pending_code_sync = True
            self._is_syncing = False
            return

        current_code = self._cached_code or self.code_editor.get_code()
        sh_val = normalize_shader_preset(getattr(self.current_project, "shader_preset", "none"))
        tg_val = normalize_shader_target(getattr(self.current_project, "shader_target", "tv_rect"))
        pt_val = normalize_particle_preset(getattr(self.current_project, "particle_preset", "none"))
        sh_lit = None if sh_val == "none" else sh_val
        pt_lit = None if pt_val == "none" else pt_val

        # Si el layout declara constantes explícitas SHADER_PRESET / PARTICLE_PRESET, mantenerlas sincronizadas
        if re.search(r"^[ \t]*SHADER_PRESET\s*=", current_code, flags=re.MULTILINE):
            current_code = re.sub(
                r"^([ \t]*)SHADER_PRESET\s*=.*$",
                rf"\1SHADER_PRESET = {sh_lit!r}",
                current_code,
                count=1,
                flags=re.MULTILINE,
            )
        if re.search(r"^[ \t]*SHADER_TARGET\s*=", current_code, flags=re.MULTILINE):
            current_code = re.sub(
                r"^([ \t]*)SHADER_TARGET\s*=.*$",
                rf"\1SHADER_TARGET = {tg_val!r}",
                current_code,
                count=1,
                flags=re.MULTILINE,
            )
        if re.search(r"^[ \t]*PARTICLE_PRESET\s*=", current_code, flags=re.MULTILINE):
            current_code = re.sub(
                r"^([ \t]*)PARTICLE_PRESET\s*=.*$",
                rf"\1PARTICLE_PRESET = {pt_lit!r}",
                current_code,
                count=1,
                flags=re.MULTILINE,
            )

        # Si el layout usa la lista ELEMENTS = [...] (plantillas generadas por Studio)
        if "ELEMENTS = [" in current_code and "STUDIO_ELEMENTS = [" not in current_code:
            elements_code = []
            for elem in sorted(self.current_project.elements, key=lambda e: e.z_index):
                if not elem.visible:
                    continue
                elements_code.append(f"        {elem.to_dict()!r},")
            new_elements_block = "ELEMENTS = [\n" + "\n".join(elements_code) + "\n    ]"
            new_code = re.sub(r"ELEMENTS\s*=\s*\[.*?\]", new_elements_block, current_code, flags=re.DOTALL)
        else:
            # Layout declarativo: escribir parámetros directamente en class ThemeLayout sin STUDIO_ELEMENTS
            new_code = self._apply_project_to_declarative_theme(current_code, sh_lit, tg_val, pt_lit)

        self._cached_code = new_code
        if self.side_tabs.currentIndex() == 1:
            self.code_editor.set_code(new_code)
            self._pending_code_sync = False
        else:
            self._pending_code_sync = True

        self._is_syncing = False

    @staticmethod
    def _upsert_theme_attr(code: str, attr: str, val_repr: str) -> str:
        """Actualiza o inserta una constante declarativa dentro de `class ThemeLayout`."""
        pat = re.compile(rf"^([ \t]+){re.escape(attr)}\s*=.*$", re.MULTILINE)
        if pat.search(code):
            return pat.sub(rf"\g<1>{attr} = {val_repr}", code, count=1)
        return code.rstrip() + f"\n    {attr} = {val_repr}\n"

    def _apply_project_to_declarative_theme(
        self,
        code: str,
        shader_preset: str | None,
        shader_target: str,
        particle_preset: str | None,
    ) -> str:
        """Hornea las posiciones/tamaños/efectos editados directamente en `class ThemeLayout`."""
        clean = re.sub(
            r"\n*# --- PLAYNEXUS STUDIO OVERRIDES START ---.*?# --- PLAYNEXUS STUDIO OVERRIDES END ---\n?",
            "\n",
            code,
            flags=re.DOTALL,
        ).rstrip() + "\n"

        if not self.current_project:
            return clean

        cls_attrs: dict[str, Any] = {}
        try:
            for node in ast.walk(ast.parse(clean)):
                if isinstance(node, ast.ClassDef) and node.name == "ThemeLayout":
                    for st in node.body:
                        if isinstance(st, ast.Assign):
                            for t in st.targets:
                                if isinstance(t, ast.Name):
                                    try:
                                        cls_attrs[t.id] = ast.literal_eval(st.value)
                                    except Exception:
                                        pass
        except Exception:
            pass

        is_cd = bool(cls_attrs.get("IS_CD", False))
        box_anchor = str(cls_attrs.get("BOXART_ANCHOR", "bottom"))
        old_av_x = float(cls_attrs.get("AVATAR_X", 0.0))
        old_av_y = float(cls_attrs.get("AVATAR_Y", 0.0))
        old_av_s = float(cls_attrs.get("AVATAR_SCALE", 1.0))
        old_con_x = float(cls_attrs.get("CONSOLE_X", 0.0))
        old_con_y = float(cls_attrs.get("CONSOLE_Y", 0.0))
        old_con_s = float(cls_attrs.get("CONSOLE_SCALE", 1.0))

        canon_w, canon_h = 1920.0, 1080.0
        updates: dict[str, Any] = {}
        for elem in self.current_project.elements:
            x, y, w, h = float(elem.x), float(elem.y), float(elem.w), float(elem.h)
            ox, oy, ow, oh = [float(v) for v in (elem.orig_rect or [x, y, w, h])]
            if [round(x, 1), round(y, 1), round(w, 1), round(h, 1)] == [round(ox, 1), round(oy, 1), round(ow, 1), round(oh, 1)]:
                continue

            eid = elem.id
            if eid == "video_snap" and "TV_RECT" in cls_attrs:
                updates["TV_RECT"] = (round(x / canon_w, 4), round(y / canon_h, 4), round(w / canon_w, 4), round(h / canon_h, 4))
            elif eid == "boxart":
                updates["BOXART_X"] = round(x / canon_w, 4)
                updates["BOXART_W"] = round(w / canon_w, 4)
                updates["BOXART_H"] = round(h / canon_h, 4)
                if box_anchor == "bottom":
                    updates["BOXART_BOTTOM_Y"] = round((y + h) / canon_h, 4)
                else:
                    updates["BOXART_Y"] = round(y / canon_h, 4)
            elif eid == "cartart":
                updates["CART_RECT"] = (round(x / canon_w, 4), round(y / canon_h, 4), round(w / canon_w, 4), round(h / canon_h, 4))
                updates["CART_END_X"] = round(x / canon_w, 4)
                updates["CART_END_Y"] = round(y / canon_h, 4)
                if is_cd:
                    updates["DISC_END_Y"] = round(y / canon_h, 4)
            elif eid == "avatar":
                ratio = (w / ow) if ow > 0 else 1.0
                new_s = round(old_av_s * ratio, 4)
                old_dx = old_av_x * canon_w
                old_dy = old_av_y * canon_h
                updates["AVATAR_SCALE"] = new_s
                updates["AVATAR_X"] = round((x - (ox - old_dx) * ratio) / canon_w, 4)
                updates["AVATAR_Y"] = round((y - (oy - old_dy) * ratio) / canon_h, 4)
            elif eid == "console":
                ratio = (w / ow) if ow > 0 else 1.0
                new_s = round(old_con_s * ratio, 4)
                old_cx = old_con_x * canon_w
                old_cy = canon_h * (1.0 - old_con_s) + old_con_y * canon_h
                new_cx = x - (ox - old_cx) * ratio
                new_cy = y - (oy - old_cy) * ratio
                updates["CONSOLE_SCALE"] = new_s
                updates["CONSOLE_X"] = round(new_cx / canon_w, 4)
                updates["CONSOLE_Y"] = round((new_cy - canon_h * (1.0 - new_s)) / canon_h, 4)
            elif eid == "wheel_list":
                updates["WHEEL_OFFSET_X"] = round((x - ox) / canon_w, 4)
                updates["WHEEL_OFFSET_Y"] = round((y - oy) / canon_h, 4)

        if shader_preset is not None or "SHADER_PRESET" in cls_attrs:
            updates["SHADER_PRESET"] = shader_preset
        if shader_target != "tv_rect" or "SHADER_TARGET" in cls_attrs:
            updates["SHADER_TARGET"] = shader_target
        if particle_preset is not None or "PARTICLE_PRESET" in cls_attrs:
            updates["PARTICLE_PRESET"] = particle_preset

        for attr, val in updates.items():
            clean = self._upsert_theme_attr(clean, attr, repr(val))
        return clean

    def _on_code_hot_reloaded(self, code: str):
        """Aplica los cambios del editor de código (Python o Theme.xml) al lienzo en caliente."""
        if not self.current_project:
            return
        if getattr(self.current_project, "is_hyperspin_theme", False):
            try:
                theme_folder = self.current_project.hs_theme_folder
                spec = parse_hyperspin_xml(code, source_path=theme_folder)
                if theme_folder and os.path.isdir(theme_folder):
                    disk_spec = load_hyperspin_theme_folder(theme_folder)
                    if disk_spec is not None:
                        spec.background_path = disk_spec.background_path
                        spec.video_overlay_path = disk_spec.video_overlay_path
                        spec.theme_video_path = disk_spec.theme_video_path
                    from playnexus.services.hyperspin_theme import _find_file_ci
                    tpath = Path(theme_folder)
                    for key in spec.artworks:
                        spec.artworks[key].image_path = _find_file_ci(
                            tpath, (key,), (".png", ".jpg", ".jpeg", ".webp", ".swf")
                        )
                new_proj = self._build_hyperspin_project(
                    self.current_project.folder_path,
                    spec,
                    theme_folder,
                )
                self.current_project = new_proj
                self._cached_code = code
                self._pending_code_sync = False
                self.canvas.set_project(new_proj)
                self.inspector.set_project(new_proj)
                selected_game = self.cb_sample_games.currentData()
                if selected_game:
                    self.canvas.set_sample_game(selected_game)
                self._apply_element_to_live_instance("")
                self._play_full_scene_from_start()
            except Exception as err:
                QMessageBox.warning(
                    self,
                    tr("studio.msg.syntax_error_title", "Syntax Error"),
                    str(err),
                )
            return

        inst = self._instantiate_quiet_theme(
            self.current_project.name,
            self.current_project.folder_path,
            code,
        )
        new_project = self._parse_or_create_project(
            self.current_project.name,
            self.current_project.folder_path,
            code,
            inst=inst,
        )
        self.current_project = new_project
        self.canvas.set_project(new_project)
        self.canvas.set_layout_instance(inst)
        self.inspector.set_project(new_project)
        self._update_live_layout_engine(code, existing_inst=inst)
        QMessageBox.information(
            self,
            tr("studio.msg.hot_reload_title", "Hot Reload"),
            tr("studio.msg.hot_reload_body", "Layout successfully reloaded from code!"),
        )

    # -------------------------------------------------------------------------
    # ACCIONES: NUEVO, GUARDAR, PROBAR
    # -------------------------------------------------------------------------
    def _on_new_layout(self):
        dlg = NewLayoutDialog(self)
        if dlg.exec() != QDialog.Accepted:
            return

        name, tpl_name = dlg.get_result()
        creator = TEMPLATES_LIBRARY.get(tpl_name, create_arcade_cabinet_template)
        new_proj = creator(name)

        layouts_root = get_layouts_root()
        target_dir = layouts_root / name
        target_dir.mkdir(parents=True, exist_ok=True)
        new_proj.folder_path = str(target_dir)

        # Copiar / inicializar archivos esenciales (punteros, fondos, wheels)
        try:
            setup_new_layout_files(target_dir, tpl_name, name)
        except Exception as e:
            print(f"[LayoutStudio] Advertencia al configurar archivos base: {e}")

        # Generar theme_layout.py inicial
        py_file = target_dir / "theme_layout.py"
        code = generate_layout_code(new_proj)
        py_file.write_text(code, encoding="utf-8")

        self.refresh_layouts_list()

        # Seleccionar el recién creado
        idx = self.cb_layouts.findText(name)
        if idx >= 0:
            self.cb_layouts.setCurrentIndex(idx)

        QMessageBox.information(
            self,
            tr("studio.msg.new_created_title", "New Layout Created"),
            tr("studio.msg.new_created_body", "Layout '{name}' was created successfully.", name=name),
        )

    def _on_save_layout(self):
        """Guarda los cambios en theme_layout.py o Theme.xml generando previamente una copia de seguridad en /backups."""
        try:
            if not self.current_project or not self.current_project.folder_path:
                return

            if getattr(self, "_pending_code_sync", False):
                self._pending_code_sync = False
                self.code_editor.set_code(self._cached_code)

            if getattr(self.current_project, "is_hyperspin_theme", False):
                if not self.code_editor._validate_syntax():
                    QMessageBox.warning(
                        self,
                        tr("studio.msg.syntax_error_title", "Syntax Error"),
                        tr("studio.hs.xml_syntax_error_save", "Theme.xml contains XML syntax errors. Fix them before saving."),
                    )
                    return

                hs_folder_str = self.current_project.hs_theme_folder
                if not hs_folder_str:
                    QMessageBox.warning(
                        self,
                        tr("studio.msg.save_error_title", "Error Saving Layout"),
                        tr("studio.hs.no_target_folder", "No target HyperSpin theme folder is active."),
                    )
                    return

                target_dir = Path(hs_folder_str)
                # Si provenía de un .zip, descomprimirlo a su carpeta homónima para edición directa en carpeta
                if self.current_project.hs_is_zip:
                    spec_cur, _ = self._resolve_current_hs_spec_and_folder()
                    if spec_cur and spec_cur.is_zip and os.path.isfile(spec_cur.source_path):
                        import zipfile
                        zfile = Path(spec_cur.source_path)
                        target_dir = zfile.parent / zfile.stem
                        target_dir.mkdir(parents=True, exist_ok=True)
                        with zipfile.ZipFile(zfile, "r") as zf:
                            zf.extractall(target_dir)
                        self.current_project.hs_theme_folder = str(target_dir)
                        self.current_project.hs_is_zip = False

                target_dir.mkdir(parents=True, exist_ok=True)
                existing_xml = next(
                    (p for p in target_dir.iterdir() if p.is_file() and p.name.lower() == "theme.xml"),
                    target_dir / "Theme.xml",
                )
                backup_path: Path | None = None
                if existing_xml.is_file():
                    backup_dir = target_dir / "backups"
                    backup_dir.mkdir(parents=True, exist_ok=True)
                    timestamp = datetime.datetime.now().strftime("%Y%m%d_%H%M%S")
                    backup_file = backup_dir / f"Theme_backup_{timestamp}.xml"
                    try:
                        shutil.copy2(existing_xml, backup_file)
                        backup_path = backup_file
                    except Exception as e:
                        print(f"[LayoutStudio] Error al crear backup XML: {e}")

                xml_code = self.code_editor.get_code()
                existing_xml.write_text(xml_code, encoding="utf-8")
                self._cached_code = xml_code
                clear_hyperspin_theme_cache()
                self.lbl_hs_active_path.setText(str(existing_xml))
                self.lbl_hs_active_path.setStyleSheet("color: #4ade80; font-family: monospace; font-size: 8.5pt; border: none;")
                self.btn_hs_create_xml.setVisible(False)
                self.layout_saved.emit("HyperSpin")

                msg = tr("studio.hs.saved_body", "✓ HyperSpin Theme '{name}' saved successfully (hot-reloaded).", name=target_dir.name)
                if backup_path:
                    msg += "\n\n" + tr(
                        "studio.msg.saved_backup",
                        "📁 Backup created at:\nbackups/{filename}",
                        filename=backup_path.name,
                    )
                QMessageBox.information(self, tr("studio.msg.saved_title", "Layout Saved"), msg)
                return

            # Validar sintaxis antes de guardar
            if not self.code_editor._validate_syntax():
                res = QMessageBox.warning(
                    self,
                    tr("studio.msg.syntax_error_title", "Syntax Error"),
                    tr(
                        "studio.msg.syntax_error_save_body",
                        "The code contains Python syntax errors.\nDo you want to save it anyway?",
                    ),
                    QMessageBox.Yes | QMessageBox.No,
                    QMessageBox.No
                )
                if res != QMessageBox.Yes:
                    return

            target_dir = Path(self.current_project.folder_path)
            target_dir.mkdir(parents=True, exist_ok=True)

            py_file = target_dir / "theme_layout.py"
            backup_path: Path | None = None

            if py_file.is_file():
                # Crear directorio de copias de seguridad
                backup_dir = target_dir / "backups"
                backup_dir.mkdir(parents=True, exist_ok=True)
                timestamp = datetime.datetime.now().strftime("%Y%m%d_%H%M%S")
                backup_file = backup_dir / f"theme_layout_backup_{timestamp}.py"
                try:
                    shutil.copy2(py_file, backup_file)
                    backup_path = backup_file
                except Exception as e:
                    print(f"[LayoutStudio] Error al crear backup: {e}")

            code = self.code_editor.get_code()
            py_file.write_text(code, encoding="utf-8")

            get_all_theme_layouts(force_reload=True)
            proj_name = self.current_project.name
            self.layout_saved.emit(proj_name)

            msg = tr("studio.msg.saved_body", "✓ Changes to '{name}' saved successfully.", name=proj_name)
            if backup_path:
                msg += "\n\n" + tr(
                    "studio.msg.saved_backup",
                    "📁 Backup created at:\nbackups/{filename}",
                    filename=backup_path.name,
                )
            QMessageBox.information(self, tr("studio.msg.saved_title", "Layout Saved"), msg)
        except Exception as e:
            import traceback
            traceback.print_exc()
            QMessageBox.critical(
                self,
                tr("studio.msg.save_error_title", "Error Saving Layout"),
                tr("studio.msg.save_error_body", "An unexpected error occurred while saving:\n{error}", error=e),
            )

    def _on_save_as_layout(self):
        """Guarda una copia del layout con un nuevo nombre."""
        name, ok = QInputDialog.getText(
            self,
            tr("studio.msg.save_as_title", "Save As"),
            tr("studio.msg.save_as_prompt", "New layout name:"),
        )
        if not ok or not name.strip():
            return
        name = name.strip()

        layouts_root = get_layouts_root()
        target_dir = layouts_root / name
        target_dir.mkdir(parents=True, exist_ok=True)

        py_file = target_dir / "theme_layout.py"
        code = self.code_editor.get_code()
        py_file.write_text(code, encoding="utf-8")

        self.refresh_layouts_list()
        idx = self.cb_layouts.findText(name)
        if idx >= 0:
            self.cb_layouts.setCurrentIndex(idx)

        QMessageBox.information(
            self,
            tr("studio.msg.saved_title", "Layout Saved"),
            tr("studio.msg.save_as_body", "A copy was created as '{name}'.", name=name),
        )

    def _on_reset_layout(self):
        """Restablece todos los elementos del layout a su posición, tamaño, forma y visibilidad originales."""
        if not self.current_project or not self.current_project.folder_path:
            return

        if getattr(self.current_project, "is_hyperspin_theme", False):
            clear_hyperspin_theme_cache()
            self._refresh_active_hyperspin_theme_ui()
            self._apply_element_to_live_instance("")
            return

        folder = Path(self.current_project.folder_path)
        name = self.current_project.name
        py_file = folder / "theme_layout.py"
        backup_dir = folder / "backups"

        # Buscar la copia de seguridad original más antigua si existe
        backups = sorted(backup_dir.glob("theme_layout_backup_*.py")) if backup_dir.is_dir() else []

        # Leer código base limpio (desde el primer backup original o limpiando el bloque STUDIO_ELEMENTS)
        base_code = ""
        if backups:
            try:
                base_code = backups[0].read_text(encoding="utf-8")
            except Exception:
                pass

        if not base_code and py_file.is_file():
            try:
                base_code = py_file.read_text(encoding="utf-8")
            except Exception:
                pass

        # Eliminar cualquier bloque de overrides previo para forzar la geometría original de fábrica
        clean_code = re.sub(
            r"\n*# --- PLAYNEXUS STUDIO OVERRIDES START ---.*?# --- PLAYNEXUS STUDIO OVERRIDES END ---\n?",
            "\n",
            base_code,
            flags=re.DOTALL,
        )

        # Reconstruir proyecto con sus valores originales leyendo directamente theme_layout.py
        inst = self._instantiate_quiet_theme(name, str(folder), clean_code)
        reset_proj = self._parse_or_create_project(name, str(folder), clean_code, inst=inst)

        self.current_project = reset_proj
        self._cached_code = clean_code if clean_code else generate_layout_code(reset_proj)
        self._pending_code_sync = False

        # Desactivar modo deformación 4 puntos si estaba activo
        if self.btn_skew_mode.isChecked():
            self.btn_skew_mode.setChecked(False)
        self.canvas.set_skew_mode(False)
        self.canvas._is_previewing_anim = False

        # Actualizar Canvas, Inspector y Editor de Código
        self.canvas.set_project(reset_proj)
        self.canvas.set_layout_instance(inst)
        self.inspector.set_project(reset_proj)
        self.code_editor.set_code(self._cached_code)
        self._update_live_layout_engine(clean_code, existing_inst=inst)
        self._update_timeline_visibility("")

        # Si hay una ventana de Sandbox abierta, sincronizarla en tiempo real con el estado restablecido
        test_widget = getattr(self, "_test_layout_widget", None)
        if test_widget is not None:
            try:
                update_studio_overrides(test_widget, self.current_project.elements)
                update_studio_effects(
                    test_widget,
                    shader_preset=self.current_project.shader_preset,
                    shader_target=self.current_project.shader_target,
                    particle_preset=self.current_project.particle_preset,
                )
            except Exception:
                pass

        self.canvas.update()

    def _get_sandbox_display_config(self) -> tuple[str, int, int, str]:
        """Retorna (mode, target_w, target_h, res_val) seleccionados para el Sandbox."""
        mode = self.cb_sandbox_mode.currentData() or "windowed"
        res_val = self.cb_sandbox_res.currentData() or "1280x720"
        screen = QApplication.primaryScreen()
        scr_geo = screen.geometry() if screen else QRect(0, 0, 1920, 1080)

        target_w, target_h = 1280, 720
        if res_val == "system":
            target_w, target_h = scr_geo.width(), scr_geo.height()
        elif "x" in res_val:
            try:
                parts = res_val.lower().split("x")
                target_w, target_h = int(parts[0].strip()), int(parts[1].strip())
            except Exception:
                target_w, target_h = 1280, 720
        return mode, target_w, target_h, res_val

    def _apply_sandbox_window_geometry(self, test_win, layout_widget):
        """Aplica en vivo el modo de visualización (ventana / sin bordes / pantalla completa) y resolución al Sandbox."""
        if test_win is None or layout_widget is None:
            return
        mode, target_w, target_h, res_val = self._get_sandbox_display_config()
        screen = test_win.screen() or QApplication.primaryScreen()
        scr_geo = screen.geometry() if screen else QRect(0, 0, 1920, 1080)
        avail_geo = screen.availableGeometry() if screen else scr_geo

        mode_label = (
            tr("studio.sandbox.window_mode.fullscreen", "Fullscreen")
            if mode == "fullscreen"
            else tr("studio.sandbox.window_mode.borderless", "Borderless")
            if mode == "borderless"
            else tr("studio.sandbox.window_mode.windowed", "Windowed")
        )
        test_win.setWindowTitle(
            tr(
                "studio.sandbox.window_title",
                "Sandbox Preview: {name} — {w}x{h} ({mode}) [Esc: Exit | F11: Fullscreen]",
                name=self.current_project.name,
                w=target_w,
                h=target_h,
                mode=mode_label,
            )
        )

        container_layout = test_win.centralWidget().layout() if test_win.centralWidget() else None

        if mode == "fullscreen":
            test_win.setWindowFlags(Qt.FramelessWindowHint | Qt.Window)
            test_win.setGeometry(scr_geo)
            if res_val == "system" or (target_w == scr_geo.width() and target_h == scr_geo.height()):
                layout_widget.setMinimumSize(0, 0)
                layout_widget.setMaximumSize(16777215, 16777215)
                if container_layout is not None:
                    container_layout.setAlignment(layout_widget, Qt.Alignment())
            else:
                # Si la resolución elegida supera el tamaño físico del monitor, ajustar manteniendo proporción exacta
                fit_w, fit_h = target_w, target_h
                if fit_w > scr_geo.width() or fit_h > scr_geo.height():
                    scale = min(scr_geo.width() / float(fit_w), scr_geo.height() / float(fit_h))
                    fit_w = max(1, round(fit_w * scale))
                    fit_h = max(1, round(fit_h * scale))
                layout_widget.setFixedSize(fit_w, fit_h)
                if container_layout is not None:
                    container_layout.setAlignment(layout_widget, Qt.AlignCenter)
            test_win.showFullScreen()
        elif mode == "borderless":
            layout_widget.setMinimumSize(0, 0)
            layout_widget.setMaximumSize(16777215, 16777215)
            if container_layout is not None:
                container_layout.setAlignment(layout_widget, Qt.Alignment())
            test_win.setWindowFlags(Qt.FramelessWindowHint | Qt.Window)
            test_win.showNormal()
            cx = scr_geo.x() + (scr_geo.width() - target_w) // 2
            cy = scr_geo.y() + (scr_geo.height() - target_h) // 2
            test_win.setGeometry(cx, cy, target_w, target_h)
            test_win.show()
        else:
            layout_widget.setMinimumSize(0, 0)
            layout_widget.setMaximumSize(16777215, 16777215)
            if container_layout is not None:
                container_layout.setAlignment(layout_widget, Qt.Alignment())
            test_win.setWindowFlags(Qt.Window)
            test_win.showNormal()
            test_win.resize(target_w, target_h)
            cx = avail_geo.x() + max(0, (avail_geo.width() - target_w) // 2)
            cy = avail_geo.y() + max(0, (avail_geo.height() - target_h) // 2)
            try:
                test_win.move(cx, cy)
            except Exception:
                pass
            test_win.show()

        test_win.raise_()
        test_win.activateWindow()
        layout_widget.setFocus()
        layout_widget.update()

    def _on_sandbox_display_changed(self, _index: int = 0):
        """Si la ventana de Sandbox está abierta, actualiza su resolución o modo de pantalla al instante."""
        test_win = getattr(self, "_test_win", None)
        layout_widget = getattr(self, "_test_layout_widget", None)
        if test_win is not None and layout_widget is not None:
            self._apply_sandbox_window_geometry(test_win, layout_widget)

    def _on_test_layout(self):
        """Abre una ventana de prueba interactiva para probar el layout con las modificaciones en vivo."""
        if not self.current_project:
            return
        try:
            from PySide6.QtWidgets import QMainWindow

            # Cerrar ventana de prueba previa si estuviera abierta
            prev_win = getattr(self, "_test_win", None)
            if prev_win is not None:
                try:
                    prev_win.close()
                    prev_win.deleteLater()
                except Exception:
                    pass
                self._test_win = None
                self._test_layout_widget = None

            folder = Path(self.current_project.folder_path) if self.current_project.folder_path else None
            if not folder or not folder.is_dir():
                QMessageBox.warning(
                    self,
                    tr("studio.msg.preview_title", "Preview"),
                    tr("studio.msg.preview_missing_folder", "The layout folder does not exist on disk."),
                )
                return

            # Sincronizar y obtener código limpio para la instancia del Sandbox
            is_hs = getattr(self.current_project, "is_hyperspin_theme", False)
            self._sync_project_to_code()
            if getattr(self, "_pending_code_sync", False):
                self._pending_code_sync = False
                self.code_editor.set_code(self._cached_code)

            if is_hs:
                py_path = folder / "theme_layout.py"
                clean_sandbox_code = py_path.read_text(encoding="utf-8") if py_path.is_file() else ""
            else:
                current_code = self._cached_code or self.code_editor.get_code()
                clean_sandbox_code = re.sub(
                    r"\n*# --- PLAYNEXUS STUDIO OVERRIDES START ---.*?# --- PLAYNEXUS STUDIO OVERRIDES END ---\n?",
                    "\n",
                    current_code,
                    flags=re.DOTALL,
                )

            # Compilación instantánea en memoria RAM sin escritura a disco (evita bloqueos de I/O y antivirus)
            code_obj = compile(clean_sandbox_code, f"<sandbox_{self.current_project.name}>", "exec")
            mod = types.ModuleType("sandbox_preview_module")
            mod.__file__ = str((folder / "theme_layout.py").resolve())
            exec(code_obj, mod.__dict__)
            layout_cls = getattr(mod, "ThemeLayout")

            test_win = QMainWindow(self)
            test_win.setAttribute(Qt.WA_DeleteOnClose, True)
            test_win.setStyleSheet("QMainWindow { background: #000000; }")

            # Suspender temporalmente animaciones del editor para que el sandbox tenga 100% CPU
            if hasattr(self, "_timeline_timer") and self._timeline_timer.isActive():
                self._toggle_timeline_play()

            # Contenedor central con centrado automático cuando se usa resolución fija en pantalla completa
            container = QWidget(test_win)
            container.setStyleSheet("background: #000000;")
            container_layout = QVBoxLayout(container)
            container_layout.setContentsMargins(0, 0, 0, 0)
            container_layout.setSpacing(0)

            layout_widget = layout_cls(self.current_project.name, container)
            layout_widget.list_info = self.current_list_row
            if not getattr(layout_widget, "SKIP_AUTO_STUDIO_OVERRIDES", False):
                install_studio_overrides(
                    layout_widget,
                    self.current_project.elements,
                    shader_preset=self.current_project.shader_preset,
                    shader_target=self.current_project.shader_target,
                    particle_preset=self.current_project.particle_preset,
                )
            elif is_hs and hasattr(layout_widget, "set_studio_theme_override"):
                live_spec = self._build_hyperspin_spec_from_project(self.current_project)
                item_key = "*" if self._custom_hs_folder_override else (self._active_item_key(self.cb_sample_games.currentData()) or "*")
                layout_widget._studio_theme_overrides[item_key.strip().lower()] = live_spec
            self._test_layout_widget = layout_widget
            container_layout.addWidget(layout_widget, 1)

            if hasattr(layout_widget, "back_requested"):
                try:
                    layout_widget.back_requested.connect(test_win.close)
                except Exception:
                    pass

            # Atajos para salir (Esc) y alternar Ventana / Pantalla Completa (F11)
            esc_shortcut = QShortcut(QKeySequence(Qt.Key_Escape), test_win)
            esc_shortcut.activated.connect(test_win.close)

            def _toggle_sandbox_fullscreen():
                cur_mode = self.cb_sandbox_mode.currentData()
                next_mode = "windowed" if cur_mode == "fullscreen" else "fullscreen"
                idx = self.cb_sandbox_mode.findData(next_mode)
                if idx >= 0:
                    self.cb_sandbox_mode.setCurrentIndex(idx)

            f11_shortcut = QShortcut(QKeySequence(Qt.Key_F11), test_win)
            f11_shortcut.activated.connect(_toggle_sandbox_fullscreen)

            # Optimizar catálogo de prueba a una muestra ágil (hasta 40 títulos) con el juego seleccionado en índice 0
            all_games = list(self.current_list_games or [])
            selected_game = self.cb_sample_games.currentData()
            initial_id = selected_game.get("id") if selected_game else None

            if not all_games:
                games = [
                    {"id": 1, "title": "Street Fighter II", "year": "1991", "manufacturer": "Capcom"},
                    {"id": 2, "title": "Mortal Kombat", "year": "1992", "manufacturer": "Midway"},
                    {"id": 3, "title": "Pac-Man", "year": "1980", "manufacturer": "Namco"},
                ]
            else:
                if initial_id is not None:
                    sel_idx = next((i for i, g in enumerate(all_games) if g.get("id") == initial_id), 0)
                    if sel_idx > 0:
                        all_games = all_games[sel_idx:] + all_games[:sel_idx]
                games = all_games[:40]

            test_win.setCentralWidget(container)
            self._test_win = test_win  # Prevenir recolección de basura
            self._apply_sandbox_window_geometry(test_win, layout_widget)

            _orig_test_win_close = test_win.closeEvent

            def _sandbox_close_event(event):
                if getattr(self, "_test_layout_widget", None) is layout_widget:
                    self._test_layout_widget = None
                if getattr(self, "_test_win", None) is test_win:
                    self._test_win = None
                try:
                    if hasattr(layout_widget, "cleanup") and callable(layout_widget.cleanup):
                        layout_widget.cleanup()
                except Exception:
                    pass
                _orig_test_win_close(event)

            test_win.closeEvent = _sandbox_close_event

            layout_widget.set_games(games)
            # Reutilizar logos wheel ya cargados en el Studio para arranque instantáneo
            if self.canvas.layout_instance and hasattr(self.canvas.layout_instance, "_wheel_pixmaps"):
                if hasattr(layout_widget, "_wheel_pixmaps"):
                    layout_widget._wheel_pixmaps.update(self.canvas.layout_instance._wheel_pixmaps)
            layout_widget.update()

            # Limpieza estricta e inmediata de hilos y reproductores al cerrar la ventana de prueba
            def _cleanup():
                if getattr(self, "_test_layout_widget", None) is layout_widget:
                    self._test_layout_widget = None
                if getattr(self, "_test_win", None) is test_win:
                    self._test_win = None
                if layout_widget:
                    try:
                        if hasattr(layout_widget, "stop_media"):
                            layout_widget.stop_media()
                        if hasattr(layout_widget, "_wheel_worker") and layout_widget._wheel_worker:
                            layout_widget._wheel_worker.stop()
                            layout_widget._wheel_worker.wait(300)
                        if hasattr(layout_widget, "cleanup"):
                            layout_widget.cleanup()
                        layout_widget.deleteLater()
                    except Exception as err:
                        print(f"[Sandbox] Error liberando recursos: {err}")

            test_win.destroyed.connect(_cleanup)
            layout_widget.setFocus()
        except Exception as e:
            QMessageBox.critical(
                self,
                tr("studio.msg.preview_error_title", "Error Launching Preview"),
                tr("studio.msg.preview_error_body", "Error loading modified layout:\n{error}", error=e),
            )

    def closeEvent(self, event):
        """Asegura la liberación de los motores y recursos en vivo del layout."""
        if hasattr(self, "_timeline_timer") and self._timeline_timer.isActive():
            self._timeline_timer.stop()
        if hasattr(self, "canvas") and hasattr(self.canvas, "cleanup"):
            self.canvas.cleanup()
        super().closeEvent(event)

