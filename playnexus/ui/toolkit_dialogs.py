"""
Diálogos del Pro Toolkit de Rom Manager:
  - Optimizador y Conversor de Imágenes (PNG / WebP / JPEG + normalización proporcional)
  - Normalizador de Videos Preview (ffmpeg opcional + selector portable)
  - Auditor 1G1R / Duplicados no destructivo
"""
from __future__ import annotations

from pathlib import Path
import threading

from PySide6.QtCore import QLocale, Qt, QThread, Signal
from PySide6.QtWidgets import (
    QCheckBox,
    QComboBox,
    QDialog,
    QDoubleSpinBox,
    QFileDialog,
    QFormLayout,
    QFrame,
    QGroupBox,
    QHBoxLayout,
    QLabel,
    QLineEdit,
    QMessageBox,
    QProgressBar,
    QPushButton,
    QSpinBox,
    QTabWidget,
    QTableWidget,
    QVBoxLayout,
    QWidget,
)

from playnexus.i18n import tr
from playnexus.services.library import parse_rom_folders
from playnexus.services.rom_toolkit import (
    DEFAULT_1G1R_REGION_ORDER,
    DiscCompressionCandidate,
    DuplicateGroup,
    analyze_1g1r_duplicates,
    compress_disc_image,
    create_filtered_1g1r_list,
    detect_toolkit_capabilities,
    move_duplicate_roms_to_folder,
    normalize_video_file,
    optimize_images_folder,
    remove_duplicates_from_list,
    save_chdman_path,
    save_dolphintool_path,
    save_ffmpeg_path,
    scan_disc_compression_candidates,
    scan_video_candidates,
    tag_1g1r_duplicates,
)
from playnexus.ui.table_utils import (
    SortableTableWidgetItem,
    configure_details_table,
    find_table_row_by_user_data,
    paused_table_sorting,
)


class _FlexibleMBSpinBox(QDoubleSpinBox):
    """QDoubleSpinBox que acepta tanto punto como coma decimal sin tratar '.' como separador de miles."""

    def __init__(self, parent=None):
        super().__init__(parent)
        c_loc = QLocale.c()
        c_loc.setNumberOptions(QLocale.NumberOption.OmitGroupSeparator)
        self.setLocale(c_loc)

    def validate(self, text: str, pos: int):
        return super().validate(text.replace(",", "."), pos)

    def valueFromText(self, text: str) -> float:
        return super().valueFromText(text.replace(",", "."))


class _ImageOptimizeWorker(QThread):
    progress = Signal(int, int, str, object)
    finished_summary = Signal(dict)

    def __init__(
        self,
        folder: str,
        target_format: str,
        quality: int,
        source_filter: str,
        enable_resize: bool,
        max_width: int,
        max_height: int,
        delete_original: bool,
        create_backup: bool,
        recursive: bool,
        dry_run: bool,
        parent=None,
    ):
        super().__init__(parent)
        self.folder = folder
        self.target_format = target_format
        self.quality = quality
        self.source_filter = source_filter
        self.enable_resize = enable_resize
        self.max_width = max_width
        self.max_height = max_height
        self.delete_original = delete_original
        self.create_backup = create_backup
        self.recursive = recursive
        self.dry_run = dry_run
        self._cancel = threading.Event()

    def request_cancel(self):
        self._cancel.set()

    def run(self):
        summary = optimize_images_folder(
            self.folder,
            target_format=self.target_format,
            quality=self.quality,
            source_filter=self.source_filter,
            enable_resize=self.enable_resize,
            max_width=self.max_width,
            max_height=self.max_height,
            delete_original=self.delete_original,
            create_backup=self.create_backup,
            recursive=self.recursive,
            dry_run=self.dry_run,
            progress_callback=lambda d, t, name, res: self.progress.emit(d, t, name, res),
            cancel_check=self._cancel.is_set,
        )
        self.finished_summary.emit(summary)


class _VideoScanWorker(QThread):
    progress = Signal(int, int, str)
    finished_scan = Signal(list, dict, float, int)

    def __init__(
        self,
        folder: str,
        max_size_mb: float,
        max_height: int,
        ffprobe_path: str,
        deep_probe_mp4: bool,
        recursive: bool,
        parent=None,
    ):
        super().__init__(parent)
        self.folder = folder
        self.max_size_mb = max_size_mb
        self.max_height = max_height
        self.ffprobe_path = ffprobe_path
        self.deep_probe_mp4 = deep_probe_mp4
        self.recursive = recursive
        self._cancel = threading.Event()

    def request_cancel(self):
        self._cancel.set()

    def run(self):
        stats: dict = {}
        cands = scan_video_candidates(
            self.folder,
            max_size_mb=self.max_size_mb,
            max_height=self.max_height,
            ffprobe_path=self.ffprobe_path,
            deep_probe_mp4=self.deep_probe_mp4,
            recursive=self.recursive,
            progress_callback=lambda d, t, name: self.progress.emit(d, t, name),
            cancel_check=self._cancel.is_set,
            stats_out=stats,
        )
        self.finished_scan.emit(cands, stats, self.max_size_mb, self.max_height)


class _VideoNormalizeWorker(QThread):
    item_done = Signal(int, int, dict)
    finished_all = Signal(dict)

    def __init__(
        self,
        files: list[str],
        ffmpeg_path: str,
        target_height: int,
        crf: int,
        preset: str,
        strip_audio: bool,
        create_backup: bool,
        parent=None,
    ):
        super().__init__(parent)
        self.files = list(files)
        self.ffmpeg_path = ffmpeg_path
        self.target_height = target_height
        self.crf = crf
        self.preset = preset
        self.strip_audio = strip_audio
        self.create_backup = create_backup
        self._cancel = threading.Event()

    def request_cancel(self):
        self._cancel.set()

    def run(self):
        total = len(self.files)
        normalized = 0
        errors = 0
        cancelled = False
        bytes_saved = 0

        for idx, fpath in enumerate(self.files, start=1):
            if self._cancel.is_set():
                cancelled = True
                break
            res = normalize_video_file(
                fpath,
                ffmpeg_path=self.ffmpeg_path,
                target_height=self.target_height,
                crf=self.crf,
                preset=self.preset,
                strip_audio=self.strip_audio,
                create_backup=self.create_backup,
                cancel_check=self._cancel.is_set,
            )
            st = res.get("status")
            if st == "normalized":
                normalized += 1
                bytes_saved += max(0, int(res.get("bytes_before", 0)) - int(res.get("bytes_after", 0)))
            elif st == "cancelled":
                cancelled = True
                self.item_done.emit(idx, total, res)
                break
            else:
                errors += 1
            self.item_done.emit(idx, total, res)

        self.finished_all.emit(
            {
                "total": total,
                "normalized": normalized,
                "errors": errors,
                "cancelled": cancelled,
                "bytes_saved": bytes_saved,
            }
        )


class _DiscCompressWorker(QThread):
    item_started = Signal(int, int, str)
    item_done = Signal(int, int, dict)
    finished_all = Signal(dict)

    def __init__(
        self,
        candidates: list[DiscCompressionCandidate],
        profile: str,
        chdman_path: str,
        dolphintool_path: str,
        after_action: str,
        update_db: bool,
        db,
        parent=None,
    ):
        super().__init__(parent)
        self.candidates = list(candidates)
        self.profile = profile
        self.chdman_path = chdman_path
        self.dolphintool_path = dolphintool_path
        self.after_action = after_action
        self.update_db = update_db
        self.db = db
        self._cancel = threading.Event()

    def request_cancel(self):
        self._cancel.set()

    def run(self):
        total = len(self.candidates)
        compressed = 0
        errors = 0
        cancelled = False
        bytes_saved = 0
        db_updated_total = 0

        for idx, cand in enumerate(self.candidates, start=1):
            if self._cancel.is_set():
                cancelled = True
                break
            self.item_started.emit(idx, total, cand.filename)
            res = compress_disc_image(
                cand,
                profile=self.profile,
                chdman_path=self.chdman_path,
                dolphintool_path=self.dolphintool_path,
                after_action=self.after_action,
                update_db=self.update_db,
                db=self.db,
                cancel_check=self._cancel.is_set,
            )
            st = res.get("status")
            if st == "compressed":
                compressed += 1
                bytes_saved += int(res.get("bytes_before", 0)) - int(res.get("bytes_after", 0))
                db_updated_total += int(res.get("db_updated", 0))
            elif st == "cancelled":
                cancelled = True
                self.item_done.emit(idx, total, res)
                break
            else:
                errors += 1
            self.item_done.emit(idx, total, res)

        self.finished_all.emit(
            {
                "total": total,
                "compressed": compressed,
                "errors": errors,
                "cancelled": cancelled,
                "bytes_saved": bytes_saved,
                "db_updated": db_updated_total,
            }
        )


class RomToolkitDialog(QDialog):
    """Ventana modal unificada de Pro Toolkit para optimización de media y auditoría 1G1R."""

    media_mutated = Signal()
    library_mutated = Signal()

    def __init__(self, db, list_row: dict, games: list[dict], parent=None):
        super().__init__(parent)
        self.db = db
        self.list_row = dict(list_row or {})
        self.games = [dict(g) for g in (games or [])]
        self._img_opt_worker: _ImageOptimizeWorker | None = None
        self._video_scan_worker: _VideoScanWorker | None = None
        self._video_worker: _VideoNormalizeWorker | None = None
        self._disc_worker: _DiscCompressWorker | None = None
        self._disc_candidates: list[DiscCompressionCandidate] = []
        self._video_row_by_path: dict[str, int] = {}
        self._dup_analysis: dict = {}

        list_name = self.list_row.get("name") or tr("toolkit_dlg.default_list_name", "List")
        self.setWindowTitle(tr("toolkit_dlg.window_title", "Rom Manager Pro Toolkit — {name}", name=list_name))
        self.resize(1020, 740)
        self.setMinimumSize(860, 620)

        self._build_ui()
        self._refresh_capabilities_banner()

    def _stop_all_workers(self):
        for w in (self._img_opt_worker, self._video_scan_worker, self._video_worker, self._disc_worker):
            if w and w.isRunning():
                w.request_cancel()
                w.wait(2000)

    def done(self, result: int):
        self._stop_all_workers()
        super().done(result)

    def closeEvent(self, event):
        self._stop_all_workers()
        super().closeEvent(event)

    def _build_ui(self):
        root = QVBoxLayout(self)
        root.setContentsMargins(12, 12, 12, 12)
        root.setSpacing(10)

        # Banner de estado de capacidades opcionales
        self.cap_frame = QFrame()
        self.cap_frame.setStyleSheet(
            "QFrame { background-color: #161b29; border: 1px solid #2e3852; border-radius: 8px; }"
        )
        cap_lay = QHBoxLayout(self.cap_frame)
        cap_lay.setContentsMargins(12, 8, 12, 8)
        cap_lay.setSpacing(10)

        self.cap_lbl = QLabel()
        self.cap_lbl.setWordWrap(True)
        self.cap_lbl.setStyleSheet("color: #e2e8f0; border: none; font-size: 9pt;")
        cap_lay.addWidget(self.cap_lbl, 1)

        self.btn_pick_ffmpeg = QPushButton(tr("toolkit_dlg.btn_pick_ffmpeg", "📁 Locate ffmpeg.exe…"))
        self.btn_pick_ffmpeg.setToolTip(tr("toolkit_dlg.tip_pick_ffmpeg", "Select portable ffmpeg binary (optional)"))
        self.btn_pick_ffmpeg.clicked.connect(self._pick_ffmpeg_executable)
        cap_lay.addWidget(self.btn_pick_ffmpeg)

        self.btn_download_ffmpeg = QPushButton(tr("settings.ffmpeg.btn_install", "Descargar / Reinstalar FFmpeg"))
        self.btn_download_ffmpeg.clicked.connect(self._on_download_ffmpeg)
        cap_lay.addWidget(self.btn_download_ffmpeg)

        root.addWidget(self.cap_frame)

        # Pestañas
        self.tabs = QTabWidget()
        self.tabs.addTab(self._build_optimize_images_tab(), tr("toolkit_dlg.tab_optimize_img", "🖼 Optimize Images"))
        self.tabs.addTab(self._build_video_tab(), tr("toolkit_dlg.tab_video", "🎞 Normalize Videos (ffmpeg)"))
        self.tabs.addTab(self._build_1g1r_tab(), tr("toolkit_dlg.tab_1g1r", "🧬 1G1R / Duplicates Auditor"))
        self.tabs.addTab(self._build_disc_compressor_tab(), tr("toolkit_dlg.tab_disc_comp", "💿 CHD / RVZ Compressor"))
        root.addWidget(self.tabs, 1)

        # Pie
        footer = QHBoxLayout()
        footer.addStretch()
        self.btn_close = QPushButton(tr("toolkit_dlg.btn_close", "Close"))
        self.btn_close.clicked.connect(self.accept)
        footer.addWidget(self.btn_close)
        root.addLayout(footer)

    def _refresh_capabilities_banner(self):
        caps = detect_toolkit_capabilities(self.db)
        self._caps = caps
        pil_badge = (
            tr("toolkit_dlg.cap_pillow_active", "Pillow: ✅ Active")
            if caps["pillow_available"]
            else tr("toolkit_dlg.cap_pillow_qt", "Pillow: ⚡ Native Qt Engine (RGBA8888)")
        )
        ff_badge = (
            tr("toolkit_dlg.cap_ffmpeg_ready", "ffmpeg: ✅ Ready ({name})", name=Path(caps["ffmpeg_path"]).name)
            if caps["ffmpeg_available"]
            else tr("toolkit_dlg.cap_ffmpeg_missing", "ffmpeg: ⚠ Not detected")
        )
        pdf_badge = (
            tr("toolkit_dlg.cap_qtpdf_active", "QtPdf: ✅ Active")
            if caps["qtpdf_available"]
            else tr("toolkit_dlg.cap_qtpdf_fallback", "QtPdf: ⚠ External viewer fallback")
        )
        chd_badge = (
            tr("toolkit_dlg.cap_chdman_ready", "chdman: ✅ Ready")
            if caps.get("chdman_available")
            else tr("toolkit_dlg.cap_chdman_missing", "chdman: ⚠ Not configured")
        )
        rvz_badge = (
            tr("toolkit_dlg.cap_dolphintool_ready", "DolphinTool: ✅ Ready")
            if caps.get("dolphintool_available")
            else tr("toolkit_dlg.cap_dolphintool_missing", "DolphinTool: ⚠ Not configured")
        )

        lines = [
            tr(
                "toolkit_dlg.cap_header",
                "<b>Toolkit Capabilities:</b> &nbsp; {pil} &nbsp;·&nbsp; {ff} &nbsp;·&nbsp; {pdf}",
                pil=pil_badge,
                ff=ff_badge,
                pdf=pdf_badge,
            ) + f" &nbsp;·&nbsp; {chd_badge} &nbsp;·&nbsp; {rvz_badge}"
        ]
        if not caps["ffmpeg_available"]:
            lines.append(
                tr(
                    "toolkit_dlg.cap_ffmpeg_hint",
                    "<span style='color:#fbbf24;'>To normalize videos, place <code>ffmpeg.exe</code> in "
                    "<code>tools/ffmpeg/</code> or select it using 'Locate ffmpeg.exe…'.</span>",
                )
            )
        self.cap_lbl.setText("<br>".join(lines))

        if hasattr(self, "btn_video_normalize"):
            self.btn_video_normalize.setEnabled(bool(caps["ffmpeg_available"]) and self.video_table.rowCount() > 0)
        if hasattr(self, "video_ffmpeg_notice"):
            self.video_ffmpeg_notice.setVisible(not caps["ffmpeg_available"])
        if hasattr(self, "_sync_disc_tool_controls"):
            self._sync_disc_tool_controls()

    def _pick_ffmpeg_executable(self):
        path, _ = QFileDialog.getOpenFileName(
            self,
            tr("toolkit_dlg.pick_ffmpeg_title", "Select ffmpeg executable"),
            "",
            tr("toolkit_dlg.pick_ffmpeg_filter", "ffmpeg executable (ffmpeg.exe ffmpeg);;All files (*.*)"),
        )
        if not path:
            return
        saved = save_ffmpeg_path(self.db, path)
        self._refresh_capabilities_banner()
        if detect_toolkit_capabilities(self.db)["ffmpeg_available"]:
            QMessageBox.information(
                self,
                tr("toolkit_dlg.ffmpeg_ok_title", "ffmpeg Configured"),
                tr("toolkit_dlg.ffmpeg_ok_msg", "Successfully linked:\n{path}", path=saved),
            )
        else:
            QMessageBox.warning(
                self,
                tr("toolkit_dlg.ffmpeg_bad_title", "Invalid Path"),
                tr("toolkit_dlg.ffmpeg_bad_msg", "No valid ffmpeg executable found at:\n{path}", path=saved),
            )

    # ------------------------------------------------------------------
    # TAB 1: OPTIMIZAR Y CONVERTIR IMÁGENES
    # ------------------------------------------------------------------
    def _on_download_ffmpeg(self) -> None:
        from playnexus.ui.ffmpeg_dialog import FFmpegInstallDialog
        dlg = FFmpegInstallDialog(self)
        if dlg.exec() and hasattr(self, "_refresh_capabilities"):
            self._refresh_capabilities()

    def _build_optimize_images_tab(self) -> QWidget:
        w = QWidget()
        lay = QVBoxLayout(w)
        lay.setSpacing(10)

        cfg_group = QGroupBox(tr("toolkit_dlg.opt_cfg_group", "Folder, Format Conversion and Size Normalization"))
        form = QFormLayout(cfg_group)
        form.setSpacing(8)

        folder_row = QHBoxLayout()
        self.opt_folder_combo = QComboBox()
        self.opt_folder_combo.setEditable(True)
        image_slots = [
            ("wheel_path", tr("toolkit_dlg.slot_wheels", "Wheels / Logos")),
            ("boxart_path", "Boxart"),
            ("cartart_path", tr("toolkit_dlg.slot_cartart", "Cartart / Disc")),
            ("marquee_path", "Marquee"),
            ("flyer_path", "Flyer"),
            ("cabinet_path", "Cabinet"),
            ("bezel_path", "Bezel"),
            ("bezel_hud_path", "Bezel-Hud"),
            ("snap_path", "Snap"),
            ("title_path", "Title"),
            ("fanart_path", "Fanart"),
        ]
        for key, label in image_slots:
            val = str(self.list_row.get(key) or "").strip()
            if val and Path(val).is_dir():
                self.opt_folder_combo.addItem(f"{label}: {val}", val)
        if self.opt_folder_combo.count() == 0:
            self.opt_folder_combo.setEditText("")
        btn_opt_browse = QPushButton(tr("toolkit_dlg.btn_browse", "Browse…"))
        btn_opt_browse.clicked.connect(self._browse_opt_folder)
        folder_row.addWidget(self.opt_folder_combo, 1)
        folder_row.addWidget(btn_opt_browse)
        form.addRow(tr("toolkit_dlg.opt_folder_label", "Image Folder:"), folder_row)

        fmt_row = QHBoxLayout()
        self.opt_format_combo = QComboBox()
        self.opt_format_combo.addItem(
            tr("toolkit_dlg.opt_fmt_webp_lossless", "WebP (Lossless — recommended with transparency)"), "webp_lossless"
        )
        self.opt_format_combo.addItem(
            tr("toolkit_dlg.opt_fmt_webp_lossy", "WebP (Lossy — smaller file size)"), "webp_lossy"
        )
        self.opt_format_combo.addItem(
            tr("toolkit_dlg.opt_fmt_jpeg", "JPEG (No transparency — black background)"), "jpeg"
        )
        self.opt_format_combo.addItem(
            tr("toolkit_dlg.opt_fmt_keep", "Keep original format (resize only)"), "keep"
        )
        self.opt_format_combo.currentIndexChanged.connect(self._sync_opt_controls_state)

        self.opt_filter_combo = QComboBox()
        self.opt_filter_combo.addItem(tr("toolkit_dlg.opt_filter_all", "All images"), "all")
        self.opt_filter_combo.addItem(tr("toolkit_dlg.opt_filter_diff", "Only different formats"), "diff_format")
        self.opt_filter_combo.addItem(tr("toolkit_dlg.opt_filter_oversized", "Only if exceeding max size"), "oversized_only")
        self.opt_filter_combo.addItem(tr("toolkit_dlg.opt_filter_png", "PNG files only"), "png_only")

        self.opt_quality_lbl = QLabel(tr("toolkit_dlg.opt_quality_label", "Quality:"))
        self.opt_quality_spin = QSpinBox()
        self.opt_quality_spin.setRange(1, 100)
        self.opt_quality_spin.setValue(90)
        self.opt_quality_spin.setSuffix("%")

        fmt_row.addWidget(self.opt_format_combo, 2)
        fmt_row.addSpacing(8)
        fmt_row.addWidget(QLabel(tr("toolkit_dlg.opt_apply_to_label", "Apply to:")))
        fmt_row.addWidget(self.opt_filter_combo, 1)
        fmt_row.addSpacing(8)
        fmt_row.addWidget(self.opt_quality_lbl)
        fmt_row.addWidget(self.opt_quality_spin)
        form.addRow(tr("toolkit_dlg.opt_format_label", "Target Format:"), fmt_row)

        resize_row = QHBoxLayout()
        self.opt_resize_cb = QCheckBox(
            tr("toolkit_dlg.opt_resize_cb", "Limit max size (keep aspect ratio)")
        )
        self.opt_resize_cb.toggled.connect(self._sync_opt_controls_state)

        self.opt_preset_combo = QComboBox()
        self.opt_preset_combo.addItem(tr("toolkit_dlg.opt_preset_custom", "Custom"), None)
        self.opt_preset_combo.addItem(tr("toolkit_dlg.opt_preset_wheels", "Wheels / Logos (600 × 300)"), (600, 300))
        self.opt_preset_combo.addItem(tr("toolkit_dlg.opt_preset_boxart", "Boxart / Cartart (800 × 800)"), (800, 800))
        self.opt_preset_combo.addItem(tr("toolkit_dlg.opt_preset_fullhd", "Full HD / Bezels (1920 × 1080)"), (1920, 1080))
        self.opt_preset_combo.currentIndexChanged.connect(self._on_opt_preset_changed)

        self.opt_max_w_spin = QSpinBox()
        self.opt_max_w_spin.setRange(0, 8000)
        self.opt_max_w_spin.setValue(600)
        self.opt_max_w_spin.setSpecialValueText(tr("toolkit_dlg.opt_no_limit", "No limit"))
        self.opt_max_w_spin.setSuffix(" px")

        self.opt_max_h_spin = QSpinBox()
        self.opt_max_h_spin.setRange(0, 8000)
        self.opt_max_h_spin.setValue(300)
        self.opt_max_h_spin.setSpecialValueText(tr("toolkit_dlg.opt_no_limit", "No limit"))
        self.opt_max_h_spin.setSuffix(" px")

        resize_row.addWidget(self.opt_resize_cb)
        resize_row.addSpacing(8)
        resize_row.addWidget(self.opt_preset_combo)
        resize_row.addSpacing(8)
        resize_row.addWidget(QLabel(tr("toolkit_dlg.opt_max_w_label", "Max W:")))
        resize_row.addWidget(self.opt_max_w_spin)
        resize_row.addWidget(QLabel(tr("toolkit_dlg.opt_max_h_label", "Max H:")))
        resize_row.addWidget(self.opt_max_h_spin)
        resize_row.addStretch()
        form.addRow(tr("toolkit_dlg.opt_resize_label", "Dimensions:"), resize_row)

        opts_row = QHBoxLayout()
        self.opt_recursive_cb = QCheckBox(tr("toolkit_dlg.include_subfolders", "Include subfolders"))
        self.opt_backup_cb = QCheckBox(tr("toolkit_dlg.opt_backup_cb", "Keep backup (.bak)"))
        self.opt_backup_cb.setChecked(True)
        self.opt_delete_orig_cb = QCheckBox(
            tr("toolkit_dlg.opt_delete_orig_cb", "Delete original file when format changes")
        )
        self.opt_delete_orig_cb.setChecked(True)

        opts_row.addWidget(self.opt_recursive_cb)
        opts_row.addSpacing(12)
        opts_row.addWidget(self.opt_backup_cb)
        opts_row.addSpacing(12)
        opts_row.addWidget(self.opt_delete_orig_cb)
        opts_row.addStretch()
        form.addRow(tr("toolkit_dlg.options_label", "Options:"), opts_row)

        lay.addWidget(cfg_group)
        self._sync_opt_controls_state()

        actions_row = QHBoxLayout()
        self.btn_opt_dry = QPushButton(tr("toolkit_dlg.btn_opt_dry", "🔍 Preview (Dry Run)"))
        self.btn_opt_dry.clicked.connect(lambda: self._start_optimize_images(dry_run=True))
        self.btn_opt_run = QPushButton(tr("toolkit_dlg.btn_opt_run", "⚡ Optimize Images"))
        self.btn_opt_run.setStyleSheet("font-weight: 700;")
        self.btn_opt_run.clicked.connect(lambda: self._start_optimize_images(dry_run=False))
        self.btn_opt_cancel = QPushButton(tr("toolkit_dlg.btn_cancel", "⏹ Cancel"))
        self.btn_opt_cancel.setEnabled(False)
        self.btn_opt_cancel.clicked.connect(self._cancel_optimize_images)

        actions_row.addWidget(self.btn_opt_dry)
        actions_row.addWidget(self.btn_opt_run)
        actions_row.addWidget(self.btn_opt_cancel)
        actions_row.addStretch()
        lay.addLayout(actions_row)

        self.opt_progress = QProgressBar()
        self.opt_progress.setVisible(False)
        lay.addWidget(self.opt_progress)

        self.opt_summary_lbl = QLabel(
            tr(
                "toolkit_dlg.opt_ready_summary",
                "Select a folder and choose format conversion (PNG → WebP / JPEG) or max resolution limits.",
            )
        )
        self.opt_summary_lbl.setStyleSheet("color: #93c5fd; font-weight: 600;")
        lay.addWidget(self.opt_summary_lbl)

        self.opt_table = QTableWidget(0, 4)
        self.opt_table.setHorizontalHeaderLabels(
            [
                tr("toolkit_dlg.col_file", "File"),
                tr("toolkit_dlg.col_status", "Status"),
                tr("toolkit_dlg.col_resolution", "Resolution"),
                tr("toolkit_dlg.col_detail", "Detail"),
            ]
        )
        configure_details_table(
            self.opt_table,
            col_widths=(260, 130, 170, 280),
        )
        lay.addWidget(self.opt_table, 1)

        return w

    def _sync_opt_controls_state(self):
        fmt = self.opt_format_combo.currentData()
        needs_quality = fmt in ("webp_lossy", "jpeg")
        self.opt_quality_lbl.setEnabled(needs_quality)
        self.opt_quality_spin.setEnabled(needs_quality)
        self.opt_delete_orig_cb.setEnabled(fmt != "keep")

        diff_idx = self.opt_filter_combo.findData("diff_format")
        if diff_idx >= 0:
            model = self.opt_filter_combo.model()
            if hasattr(model, "item"):
                it = model.item(diff_idx)
                if it is not None:
                    it.setEnabled(fmt != "keep")
            if fmt == "keep" and self.opt_filter_combo.currentData() == "diff_format":
                self.opt_filter_combo.setCurrentIndex(0)

        resize_on = self.opt_resize_cb.isChecked()
        self.opt_preset_combo.setEnabled(True)
        self.opt_max_w_spin.setEnabled(resize_on)
        self.opt_max_h_spin.setEnabled(resize_on)

        over_idx = self.opt_filter_combo.findData("oversized_only")
        if over_idx >= 0:
            model = self.opt_filter_combo.model()
            if hasattr(model, "item"):
                it = model.item(over_idx)
                if it is not None:
                    it.setEnabled(resize_on)
            if not resize_on and self.opt_filter_combo.currentData() == "oversized_only":
                self.opt_filter_combo.setCurrentIndex(0)

    def _on_opt_preset_changed(self):
        preset = self.opt_preset_combo.currentData()
        if isinstance(preset, tuple) and len(preset) == 2:
            self.opt_resize_cb.setChecked(True)
            self.opt_max_w_spin.setValue(int(preset[0]))
            self.opt_max_h_spin.setValue(int(preset[1]))
            self._sync_opt_controls_state()

    def _current_opt_folder(self) -> str:
        idx = self.opt_folder_combo.currentIndex()
        data = self.opt_folder_combo.itemData(idx)
        txt = self.opt_folder_combo.currentText().strip()
        if data and txt == self.opt_folder_combo.itemText(idx):
            return str(data)
        return txt

    def _browse_opt_folder(self):
        d = QFileDialog.getExistingDirectory(
            self,
            tr("toolkit_dlg.browse_opt_title", "Select Image Folder"),
            self._current_opt_folder(),
        )
        if d:
            self.opt_folder_combo.setEditText(d)

    def _start_optimize_images(self, dry_run: bool):
        folder = self._current_opt_folder()
        if not folder or not Path(folder).is_dir():
            QMessageBox.warning(
                self,
                tr("toolkit_dlg.invalid_folder_title", "Invalid Folder"),
                tr("toolkit_dlg.opt_invalid_folder_msg", "Select an existing image folder."),
            )
            return
        if self._img_opt_worker and self._img_opt_worker.isRunning():
            return

        target_format = self.opt_format_combo.currentData()
        enable_resize = self.opt_resize_cb.isChecked()
        if target_format == "keep" and not enable_resize:
            QMessageBox.information(
                self,
                tr("toolkit_dlg.opt_nothing_title", "Nothing to Optimize"),
                tr(
                    "toolkit_dlg.opt_nothing_msg",
                    "Choose a target format to convert to or enable max size normalization.",
                ),
            )
            return

        self.opt_table.setSortingEnabled(False)
        self.opt_table.setRowCount(0)
        self.opt_progress.setValue(0)
        self.opt_progress.setVisible(True)
        self.btn_opt_dry.setEnabled(False)
        self.btn_opt_run.setEnabled(False)
        self.btn_opt_cancel.setEnabled(True)

        self._img_opt_worker = _ImageOptimizeWorker(
            folder=folder,
            target_format=target_format,
            quality=self.opt_quality_spin.value(),
            source_filter=self.opt_filter_combo.currentData(),
            enable_resize=enable_resize,
            max_width=self.opt_max_w_spin.value(),
            max_height=self.opt_max_h_spin.value(),
            delete_original=self.opt_delete_orig_cb.isChecked(),
            create_backup=self.opt_backup_cb.isChecked(),
            recursive=self.opt_recursive_cb.isChecked(),
            dry_run=dry_run,
            parent=self,
        )
        self._img_opt_worker.progress.connect(self._on_img_opt_progress)
        self._img_opt_worker.finished_summary.connect(lambda s: self._on_img_opt_finished(s, dry_run))
        self._img_opt_worker.start()

    def _cancel_optimize_images(self):
        if self._img_opt_worker and self._img_opt_worker.isRunning():
            self._img_opt_worker.request_cancel()

    def _on_img_opt_progress(self, done: int, total: int, fname: str, res):
        self.opt_progress.setMaximum(max(1, total))
        self.opt_progress.setValue(done)
        if res.status in ("optimized", "error"):
            with paused_table_sorting(self.opt_table, disable_updates=False):
                r = self.opt_table.rowCount()
                self.opt_table.insertRow(r)
                self.opt_table.setItem(r, 0, SortableTableWidgetItem(fname))
                if res.status == "optimized":
                    resized = res.orig_size != res.new_size
                    converted = bool(res.new_ext and res.orig_ext and res.new_ext != res.orig_ext)
                    if resized and converted:
                        st_lbl = tr("toolkit_dlg.opt_status_both", "Resized + {ext}", ext=res.new_ext.lstrip(".").upper())
                    elif converted:
                        st_lbl = tr("toolkit_dlg.opt_status_converted", "→ {ext}", ext=res.new_ext.lstrip(".").upper())
                    else:
                        st_lbl = tr("toolkit_dlg.opt_status_resized", "Resized")
                else:
                    st_lbl = tr("toolkit_dlg.status_error", "Error")
                self.opt_table.setItem(r, 1, SortableTableWidgetItem(st_lbl))
                res_txt = f"{res.orig_size[0]}x{res.orig_size[1]} → {res.new_size[0]}x{res.new_size[1]}"
                area_key = int(res.orig_size[0]) * int(res.orig_size[1])
                self.opt_table.setItem(r, 2, SortableTableWidgetItem(res_txt, sort_key=area_key))
                detail_txt = res.message
                if res.status == "optimized" and res.bytes_after > 0 and res.bytes_before > 0:
                    diff_kb = (res.bytes_before - res.bytes_after) / 1024.0
                    sign = "-" if diff_kb >= 0 else "+"
                    detail_txt = f"{res.message} ({sign}{abs(diff_kb):.1f} KB)"
                self.opt_table.setItem(r, 3, SortableTableWidgetItem(detail_txt))

    def _on_img_opt_finished(self, summary: dict, dry_run: bool):
        self.opt_table.setSortingEnabled(True)
        self.btn_opt_dry.setEnabled(True)
        self.btn_opt_run.setEnabled(True)
        self.btn_opt_cancel.setEnabled(False)
        mode_lbl = (
            tr("toolkit_dlg.opt_mode_dry_done", "Preview")
            if dry_run
            else tr("toolkit_dlg.opt_mode_real_done", "Optimization completed")
        )
        saved_bytes = int(summary.get("saved_bytes", 0))
        extra = tr("toolkit_dlg.cancelled_suffix", " (cancelled)") if summary.get("cancelled") else ""
        if dry_run:
            saved_txt = ""
        else:
            kb_saved = saved_bytes / 1024.0
            saved_txt = (
                tr("toolkit_dlg.opt_saved_mb", " · {mb:.2f} MB saved", mb=kb_saved / 1024.0)
                if abs(kb_saved) >= 1024.0
                else tr("toolkit_dlg.opt_saved_kb", " · {kb:.1f} KB saved", kb=kb_saved)
            )
        self.opt_summary_lbl.setText(
            tr(
                "toolkit_dlg.opt_finished_summary",
                "{mode}{extra}: {processed} checked · {optimized} optimized · "
                "{skipped} unchanged · {errors} errors{saved}",
                mode=mode_lbl,
                extra=extra,
                processed=summary.get("processed", 0),
                optimized=summary.get("optimized", 0),
                skipped=summary.get("skipped", 0),
                errors=summary.get("errors", 0),
                saved=saved_txt,
            )
        )
        if not dry_run and summary.get("optimized", 0) > 0:
            self.media_mutated.emit()

    # ------------------------------------------------------------------
    # TAB 2: NORMALIZADOR DE VIDEOS PREVIEW (ffmpeg)
    # ------------------------------------------------------------------
    def _build_video_tab(self) -> QWidget:
        w = QWidget()
        lay = QVBoxLayout(w)
        lay.setSpacing(10)

        self.video_ffmpeg_notice = QLabel(
            tr(
                "toolkit_dlg.video_ffmpeg_notice",
                "⚠ <b>ffmpeg not detected:</b> You can still scan the folder's videos, "
                "but you need to specify <code>ffmpeg.exe</code> (top button 'Locate ffmpeg.exe…') "
                "to transcode to H.264/AAC MP4.",
            )
        )
        self.video_ffmpeg_notice.setWordWrap(True)
        self.video_ffmpeg_notice.setStyleSheet(
            "background-color: #2c2112; color: #fde68a; border: 1px solid #b45309; border-radius: 6px; padding: 8px;"
        )
        lay.addWidget(self.video_ffmpeg_notice)

        cfg = QGroupBox(tr("toolkit_dlg.video_cfg_group", "Folder and MP4 Normalization Profile (+faststart)"))
        form = QFormLayout(cfg)

        list_name = str(self.list_row.get("name") or tr("toolkit_dlg.no_list", "No list")).strip()
        default_vdir = str(self.list_row.get("video_path") or "").strip()
        self.video_list_lbl = QLabel(tr("toolkit_dlg.video_active_list", "<b>Active list:</b> {name}", name=list_name))
        self.video_list_lbl.setStyleSheet("color: #cbd5e1; font-size: 9pt;")
        form.addRow(tr("toolkit_dlg.video_source_label", "Source:"), self.video_list_lbl)

        vfolder_row = QHBoxLayout()
        self.video_folder_edit = QLineEdit(default_vdir)
        self.video_folder_edit.setToolTip(
            default_vdir or tr("toolkit_dlg.video_folder_tip", "Path of the videos folder to analyze")
        )
        self.video_folder_edit.textChanged.connect(lambda t: self.video_folder_edit.setToolTip(t.strip()))
        btn_vbrowse = QPushButton(tr("toolkit_dlg.btn_browse", "Browse…"))
        btn_vbrowse.clicked.connect(self._browse_video_folder)
        vfolder_row.addWidget(self.video_folder_edit, 1)
        vfolder_row.addWidget(btn_vbrowse)
        form.addRow(tr("toolkit_dlg.video_folder_label", "Videos Folder:"), vfolder_row)

        vopts_row = QHBoxLayout()
        self.video_res_combo = QComboBox()
        self.video_res_combo.addItem(tr("toolkit_dlg.video_res_480", "480p (Lightweight Arcade)"), 480)
        self.video_res_combo.addItem(tr("toolkit_dlg.video_res_720", "720p (High Quality)"), 720)

        self.video_max_mb_spin = _FlexibleMBSpinBox()
        self.video_max_mb_spin.setDecimals(1)
        self.video_max_mb_spin.setSingleStep(1.0)
        self.video_max_mb_spin.setRange(1.0, 500.0)
        self.video_max_mb_spin.setValue(15.0)
        self.video_max_mb_spin.setSuffix(" MB")

        self.video_crf_spin = QSpinBox()
        self.video_crf_spin.setRange(18, 30)
        self.video_crf_spin.setValue(24)

        self.video_strip_audio_cb = QCheckBox(tr("toolkit_dlg.video_strip_audio_cb", "Strip audio (-an)"))
        self.video_backup_cb = QCheckBox(tr("toolkit_dlg.video_backup_cb", "Backup (.bak)"))
        self.video_backup_cb.setChecked(True)

        vopts_row.addWidget(QLabel(tr("toolkit_dlg.video_max_label", "Max:")))
        vopts_row.addWidget(self.video_res_combo)
        vopts_row.addWidget(QLabel(tr("toolkit_dlg.video_reencode_label", "Re-encode if >")))
        vopts_row.addWidget(self.video_max_mb_spin)
        vopts_row.addWidget(QLabel("CRF:"))
        vopts_row.addWidget(self.video_crf_spin)
        vopts_row.addWidget(self.video_strip_audio_cb)
        vopts_row.addWidget(self.video_backup_cb)
        form.addRow(tr("toolkit_dlg.video_profile_label", "H.264 Profile:"), vopts_row)

        vscan_opts_row = QHBoxLayout()
        self.video_recursive_cb = QCheckBox(tr("toolkit_dlg.include_subfolders", "Include subfolders"))
        self.video_deep_probe_cb = QCheckBox(
            tr("toolkit_dlg.video_deep_probe_cb", "Analyze resolution/codec on all .mp4 files (ffprobe)")
        )
        self.video_deep_probe_cb.setToolTip(
            tr(
                "toolkit_dlg.video_deep_probe_tip",
                "Inspects with ffprobe even .mp4 files under the size limit (useful to detect 720p/1080p or non-H.264 codecs).",
            )
        )
        vscan_opts_row.addWidget(self.video_recursive_cb)
        vscan_opts_row.addSpacing(12)
        vscan_opts_row.addWidget(self.video_deep_probe_cb)
        vscan_opts_row.addStretch()
        form.addRow(tr("toolkit_dlg.video_scan_scope_label", "Scan scope:"), vscan_opts_row)
        lay.addWidget(cfg)

        vact = QHBoxLayout()
        self.btn_video_scan = QPushButton(tr("toolkit_dlg.btn_video_scan", "🔍 Scan Videos"))
        self.btn_video_scan.clicked.connect(self._scan_videos)
        self.btn_video_normalize = QPushButton(tr("toolkit_dlg.btn_video_normalize", "🎞 Normalize List with ffmpeg"))
        self.btn_video_normalize.setEnabled(False)
        self.btn_video_normalize.clicked.connect(self._start_video_normalize)
        self.btn_video_cancel = QPushButton(tr("toolkit_dlg.btn_cancel", "⏹ Cancel"))
        self.btn_video_cancel.setEnabled(False)
        self.btn_video_cancel.clicked.connect(self._cancel_video_action)

        vact.addWidget(self.btn_video_scan)
        vact.addWidget(self.btn_video_normalize)
        vact.addWidget(self.btn_video_cancel)
        vact.addStretch()
        lay.addLayout(vact)

        self.video_progress = QProgressBar()
        self.video_progress.setVisible(False)
        lay.addWidget(self.video_progress)

        self.video_summary_lbl = QLabel(
            tr(
                "toolkit_dlg.video_ready_summary",
                "Scan the videos folder to detect legacy formats or oversized files.",
            )
        )
        self.video_summary_lbl.setStyleSheet("color: #93c5fd; font-weight: 600;")
        lay.addWidget(self.video_summary_lbl)

        self.video_table = QTableWidget(0, 4)
        self.video_table.setHorizontalHeaderLabels(
            [
                tr("toolkit_dlg.col_file", "File"),
                tr("toolkit_dlg.col_size", "Size"),
                tr("toolkit_dlg.col_reason", "Reason"),
                tr("toolkit_dlg.col_status", "Status"),
            ]
        )
        configure_details_table(
            self.video_table,
            col_widths=(290, 95, 320, 140),
        )
        lay.addWidget(self.video_table, 1)

        return w

    def _browse_video_folder(self):
        d = QFileDialog.getExistingDirectory(
            self,
            tr("toolkit_dlg.browse_video_title", "Select Videos Folder"),
            self.video_folder_edit.text().strip(),
        )
        if d:
            self.video_folder_edit.setText(d)

    def _scan_videos(self):
        folder = self.video_folder_edit.text().strip()
        if not folder or not Path(folder).is_dir():
            QMessageBox.warning(
                self,
                tr("toolkit_dlg.invalid_folder_title", "Invalid Folder"),
                tr("toolkit_dlg.video_invalid_folder_msg", "Specify a valid videos folder."),
            )
            return
        if (self._video_scan_worker and self._video_scan_worker.isRunning()) or (
            self._video_worker and self._video_worker.isRunning()
        ):
            return

        self.video_max_mb_spin.interpretText()
        self.video_crf_spin.interpretText()
        max_mb = float(self.video_max_mb_spin.value())
        max_h = int(self.video_res_combo.currentData() or 480)
        caps = detect_toolkit_capabilities(self.db)

        self.video_table.setRowCount(0)
        self._video_row_by_path.clear()
        self.video_progress.setMaximum(0)
        self.video_progress.setValue(0)
        self.video_progress.setVisible(True)
        self.btn_video_scan.setEnabled(False)
        self.btn_video_normalize.setEnabled(False)
        self.btn_video_cancel.setEnabled(True)
        self.video_summary_lbl.setText(
            tr(
                "toolkit_dlg.video_scanning_start",
                "Scanning {folder} (>{max_mb:g} MB / max {max_h}p)…",
                folder=folder,
                max_mb=max_mb,
                max_h=max_h,
            )
        )

        self._video_scan_worker = _VideoScanWorker(
            folder=folder,
            max_size_mb=max_mb,
            max_height=max_h,
            ffprobe_path=caps.get("ffprobe_path", ""),
            deep_probe_mp4=self.video_deep_probe_cb.isChecked(),
            recursive=self.video_recursive_cb.isChecked(),
            parent=self,
        )
        self._video_scan_worker.progress.connect(self._on_video_scan_progress)
        self._video_scan_worker.finished_scan.connect(self._on_video_scan_finished)
        self._video_scan_worker.start()

    def _on_video_scan_progress(self, done: int, total: int, fname: str):
        self.video_progress.setMaximum(max(1, total))
        self.video_progress.setValue(done)
        self.video_summary_lbl.setText(
            tr("toolkit_dlg.video_scanning_progress", "Scanning videos ({done}/{total}): {fname}", done=done, total=total, fname=fname)
        )

    def _on_video_scan_finished(self, cands: list, stats: dict, max_mb: float, max_h: int):
        self.btn_video_scan.setEnabled(True)
        self.btn_video_cancel.setEnabled(False)
        self.video_progress.setVisible(False)

        with paused_table_sorting(self.video_table, reenable=True):
            self.video_table.setRowCount(len(cands))
            self._video_row_by_path.clear()
            for r, cand in enumerate(cands):
                item_name = SortableTableWidgetItem(cand.filename)
                item_name.setData(Qt.UserRole, cand.file_path)
                self.video_table.setItem(r, 0, item_name)
                mb = cand.size_bytes / (1024.0 * 1024.0)
                self.video_table.setItem(r, 1, SortableTableWidgetItem(f"{mb:.2f} MB", sort_key=int(cand.size_bytes)))
                self.video_table.setItem(r, 2, SortableTableWidgetItem(" · ".join(cand.reasons)))
                self.video_table.setItem(r, 3, SortableTableWidgetItem(tr("toolkit_dlg.video_status_pending", "Pending")))
                self._video_row_by_path[cand.file_path] = r

        caps = detect_toolkit_capabilities(self.db)
        scanned_n = int(stats.get("scanned_files", len(cands)))
        probed_n = int(stats.get("probed_files", 0))
        extra = tr("toolkit_dlg.cancelled_suffix", " (cancelled)") if stats.get("cancelled") else ""
        probe_txt = f" · ffprobe: {probed_n}" if probed_n else ""
        self.video_summary_lbl.setText(
            tr(
                "toolkit_dlg.video_scan_done",
                "Scan finished{extra}: {scanned} video(s) checked{probe} · "
                "{cands} candidate(s) (filter: > {max_mb:g} MB or > {max_h}p / non-MP4)",
                extra=extra,
                scanned=scanned_n,
                probe=probe_txt,
                cands=len(cands),
                max_mb=max_mb,
                max_h=max_h,
            )
        )
        self.btn_video_normalize.setEnabled(bool(caps["ffmpeg_available"]) and len(cands) > 0)

    def _start_video_normalize(self):
        caps = detect_toolkit_capabilities(self.db)
        if not caps["ffmpeg_available"]:
            QMessageBox.warning(
                self,
                tr("toolkit_dlg.ffmpeg_missing_title", "Missing ffmpeg"),
                tr("toolkit_dlg.ffmpeg_missing_msg", "Configure the ffmpeg.exe path first."),
            )
            return
        if (self._video_worker and self._video_worker.isRunning()) or (
            self._video_scan_worker and self._video_scan_worker.isRunning()
        ):
            return

        files: list[str] = []
        for r in range(self.video_table.rowCount()):
            st_item = self.video_table.item(r, 3)
            if st_item and st_item.text().startswith("✅"):
                continue
            p = self.video_table.item(r, 0).data(Qt.UserRole)
            if p:
                files.append(str(p))
        if not files:
            QMessageBox.information(
                self,
                tr("toolkit_dlg.no_pending_videos_title", "No Pending Videos"),
                tr(
                    "toolkit_dlg.no_pending_videos_msg",
                    "All videos in the list have already been normalized. Scan again if you want to recheck.",
                ),
            )
            return

        self.video_crf_spin.interpretText()
        self.video_table.setSortingEnabled(False)
        self.video_progress.setMaximum(len(files))
        self.video_progress.setValue(0)
        self.video_progress.setVisible(True)
        self.btn_video_scan.setEnabled(False)
        self.btn_video_normalize.setEnabled(False)
        self.btn_video_cancel.setEnabled(True)

        self._video_worker = _VideoNormalizeWorker(
            files=files,
            ffmpeg_path=caps["ffmpeg_path"],
            target_height=int(self.video_res_combo.currentData() or 480),
            crf=self.video_crf_spin.value(),
            preset="veryfast",
            strip_audio=self.video_strip_audio_cb.isChecked(),
            create_backup=self.video_backup_cb.isChecked(),
            parent=self,
        )
        self._video_worker.item_done.connect(self._on_video_item_done)
        self._video_worker.finished_all.connect(self._on_video_finished)
        self._video_worker.start()

    def _cancel_video_action(self):
        if self._video_scan_worker and self._video_scan_worker.isRunning():
            self._video_scan_worker.request_cancel()
        if self._video_worker and self._video_worker.isRunning():
            self._video_worker.request_cancel()

    def _on_video_item_done(self, idx: int, total: int, res: dict):
        self.video_progress.setValue(idx)
        src = str(res.get("src") or "")
        row = find_table_row_by_user_data(self.video_table, src, col=0)
        if row < 0:
            row = self._video_row_by_path.get(src, idx - 1)
        if 0 <= row < self.video_table.rowCount():
            st = res.get("status", "error")
            lbl = (
                tr("toolkit_dlg.video_status_normalized", "✅ Normalized")
                if st == "normalized"
                else (
                    tr("toolkit_dlg.video_status_cancelled", "⏹ Cancelled")
                    if st == "cancelled"
                    else f"❌ {res.get('message', tr('toolkit_dlg.status_error', 'Error'))}"
                )
            )
            self.video_table.setItem(row, 3, SortableTableWidgetItem(lbl))

    def _on_video_finished(self, summary: dict):
        self.video_table.setSortingEnabled(True)
        self.btn_video_scan.setEnabled(True)
        caps = detect_toolkit_capabilities(self.db)
        has_pending = any(
            not (self.video_table.item(r, 3) and self.video_table.item(r, 3).text().startswith("✅"))
            for r in range(self.video_table.rowCount())
        )
        self.btn_video_normalize.setEnabled(bool(caps["ffmpeg_available"]) and has_pending)
        self.btn_video_cancel.setEnabled(False)
        saved_mb = summary.get("bytes_saved", 0) / (1024.0 * 1024.0)
        extra = tr("toolkit_dlg.cancelled_suffix", " (cancelled)") if summary.get("cancelled") else ""
        self.video_summary_lbl.setText(
            tr(
                "toolkit_dlg.video_norm_done",
                "Normalization finished{extra}: {normalized}/{total} converted · "
                "{errors} errors · {saved_mb:.1f} MB saved",
                extra=extra,
                normalized=summary.get("normalized", 0),
                total=summary.get("total", 0),
                errors=summary.get("errors", 0),
                saved_mb=saved_mb,
            )
        )
        if summary.get("normalized", 0) > 0:
            self.media_mutated.emit()

    # ------------------------------------------------------------------
    # TAB 3: AUDITOR 1G1R / DUPLICADOS
    # ------------------------------------------------------------------
    def _build_1g1r_tab(self) -> QWidget:
        w = QWidget()
        lay = QVBoxLayout(w)
        lay.setSpacing(10)

        cfg = QGroupBox(
            tr(
                "toolkit_dlg.g1r_cfg_group",
                "1G1R Rules (1 Game 1 ROM) — Region Priority and Multi-Disc Protection",
            )
        )
        form = QFormLayout(cfg)

        reg_row = QHBoxLayout()
        self.region_order_edit = QLineEdit(", ".join(DEFAULT_1G1R_REGION_ORDER))
        self.region_order_edit.setToolTip(
            tr("toolkit_dlg.region_order_tip", "Comma-separated priority order (highest to lowest preference)")
        )
        btn_us = QPushButton(tr("toolkit_dlg.preset_usa", "USA Preset"))
        btn_us.clicked.connect(lambda: self.region_order_edit.setText(", ".join(DEFAULT_1G1R_REGION_ORDER)))
        btn_eu = QPushButton(tr("toolkit_dlg.preset_eu", "Europe/ESP Preset"))
        btn_eu.clicked.connect(
            lambda: self.region_order_edit.setText("Spain, Europe, World, USA, Japan, Korea, Asia, Brazil, France, Germany, Italy, Unknown")
        )
        btn_jp = QPushButton(tr("toolkit_dlg.preset_jp", "Japan Preset"))
        btn_jp.clicked.connect(
            lambda: self.region_order_edit.setText("Japan, World, USA, Europe, Spain, Korea, Asia, Brazil, France, Germany, Italy, Unknown")
        )
        reg_row.addWidget(self.region_order_edit, 1)
        reg_row.addWidget(btn_us)
        reg_row.addWidget(btn_eu)
        reg_row.addWidget(btn_jp)
        form.addRow(tr("toolkit_dlg.region_priority_label", "Region priority:"), reg_row)

        opts_1g1r = QHBoxLayout()
        self.dup_cloneof_cb = QCheckBox(
            tr("toolkit_dlg.dup_cloneof_cb", "Group MAME / XML clones (cloneof field)")
        )
        self.dup_cloneof_cb.setChecked(True)
        self.btn_dup_analyze = QPushButton(tr("toolkit_dlg.btn_dup_analyze", "🧬 Analyze 1G1R Duplicates"))
        self.btn_dup_analyze.setStyleSheet("font-weight: 700;")
        self.btn_dup_analyze.clicked.connect(self._run_1g1r_analysis)
        opts_1g1r.addWidget(self.dup_cloneof_cb)
        opts_1g1r.addStretch()
        opts_1g1r.addWidget(self.btn_dup_analyze)
        form.addRow("", opts_1g1r)

        lay.addWidget(cfg)

        self.dup_summary_lbl = QLabel(
            tr(
                "toolkit_dlg.dup_ready_summary",
                "Games loaded in list: {count}. Multi-disc games (Disc 1 / Disc 2) are never merged.",
                count=len(self.games),
            )
        )
        self.dup_summary_lbl.setStyleSheet("color: #93c5fd; font-weight: 600;")
        lay.addWidget(self.dup_summary_lbl)

        self.dup_table = QTableWidget(0, 4)
        self.dup_table.setHorizontalHeaderLabels(
            [
                tr("toolkit_dlg.col_dup_group", "Group / Game"),
                tr("toolkit_dlg.col_dup_winner", "Winner (1G1R)"),
                tr("toolkit_dlg.col_dup_item", "Duplicate to manage"),
                tr("toolkit_dlg.col_dup_reason", "Action / Reason"),
            ]
        )
        configure_details_table(
            self.dup_table,
            col_widths=(200, 260, 260, 200),
        )
        lay.addWidget(self.dup_table, 1)

        act_bar = QHBoxLayout()
        self.btn_dup_tag = QPushButton(tr("toolkit_dlg.btn_dup_tag", "🏷 Tag as 'duplicate'"))
        self.btn_dup_tag.setToolTip(
            tr("toolkit_dlg.tip_dup_tag", "Adds the 'duplicate' tag to duplicates without deleting or moving ROMs")
        )
        self.btn_dup_tag.clicked.connect(lambda: self._apply_dup_tag(create_filtered=False))

        self.btn_dup_filter_list = QPushButton(
            tr("toolkit_dlg.btn_dup_filter_list", "⚡ Tag + Create Filtered 1G1R List")
        )
        self.btn_dup_filter_list.setToolTip(
            tr("toolkit_dlg.tip_dup_filter_list", "Tags duplicates and creates a filtered list hiding them")
        )
        self.btn_dup_filter_list.clicked.connect(lambda: self._apply_dup_tag(create_filtered=True))

        self.btn_dup_remove = QPushButton(
            tr("toolkit_dlg.btn_dup_remove", "🧹 Remove from this List (keeps ROM)")
        )
        self.btn_dup_remove.clicked.connect(self._remove_dups_from_list)

        self.btn_dup_move = QPushButton(tr("toolkit_dlg.btn_dup_move", "📦 Move ROMs to _duplicates/…"))
        self.btn_dup_move.clicked.connect(self._move_dups_to_folder)

        for b in (self.btn_dup_tag, self.btn_dup_filter_list, self.btn_dup_remove, self.btn_dup_move):
            b.setEnabled(False)
            act_bar.addWidget(b)
        lay.addLayout(act_bar)

        return w

    def _parse_region_order(self) -> list[str]:
        parts = [p.strip() for p in self.region_order_edit.text().split(",") if p.strip()]
        return parts or list(DEFAULT_1G1R_REGION_ORDER)

    def _run_1g1r_analysis(self):
        self._dup_analysis = analyze_1g1r_duplicates(
            self.games,
            region_order=self._parse_region_order(),
            group_by_cloneof=self.dup_cloneof_cb.isChecked(),
        )
        groups: list[DuplicateGroup] = self._dup_analysis.get("duplicate_groups") or []
        with paused_table_sorting(self.dup_table, reenable=True):
            self.dup_table.setRowCount(0)

            for gr in groups:
                winner_name = f"🏆 {gr.winner.get('title') or Path(str(gr.winner.get('rom_path') or '')).name} [{gr.winner_region}]"
                for dup in gr.duplicates:
                    r = self.dup_table.rowCount()
                    self.dup_table.insertRow(r)
                    self.dup_table.setItem(r, 0, SortableTableWidgetItem(gr.group_label))
                    self.dup_table.setItem(r, 1, SortableTableWidgetItem(winner_name))
                    dup_file = Path(str(dup.get("rom_path") or "")).name or str(dup.get("title") or "")
                    item_dup = SortableTableWidgetItem(f"{dup.get('title') or dup_file} ({dup_file})")
                    item_dup.setData(Qt.UserRole, dup)
                    self.dup_table.setItem(r, 2, item_dup)
                    why = (
                        tr("toolkit_dlg.dup_why_clone", "Clone of {parent}", parent=dup.get("cloneof"))
                        if dup.get("cloneof")
                        else tr("toolkit_dlg.dup_why_region", "Lower region/revision priority")
                    )
                    self.dup_table.setItem(r, 3, SortableTableWidgetItem(why))

        has_dups = bool(groups)
        for b in (self.btn_dup_tag, self.btn_dup_filter_list, self.btn_dup_remove, self.btn_dup_move):
            b.setEnabled(has_dups)

        self.dup_summary_lbl.setText(
            tr(
                "toolkit_dlg.dup_analysis_summary",
                "Total analyzed: {total} · Groups with duplicates: {groups} · "
                "Duplicates detected: {dups} · Clean 1G1R collection: {unique}",
                total=self._dup_analysis.get("total_games", 0),
                groups=self._dup_analysis.get("total_groups", 0),
                dups=self._dup_analysis.get("total_duplicates", 0),
                unique=self._dup_analysis.get("unique_1g1r_count", 0),
            )
        )

    def _collect_duplicate_game_dicts(self) -> list[dict]:
        dups: list[dict] = []
        for gr in self._dup_analysis.get("duplicate_groups") or []:
            dups.extend(gr.duplicates)
        return dups

    def _apply_dup_tag(self, create_filtered: bool):
        groups = self._dup_analysis.get("duplicate_groups") or []
        if not groups:
            return
        res = tag_1g1r_duplicates(self.db, groups, tag_name="duplicate")
        msg = tr("toolkit_dlg.dup_tagged_msg", "Tagged {count} duplicate game(s) with 'duplicate'.", count=res["tagged"])
        if create_filtered and self.list_row.get("id"):
            try:
                new_lid = create_filtered_1g1r_list(self.db, int(self.list_row["id"]), tag_name="duplicate")
                new_row = self.db.get_list(new_lid)
                msg += "\n" + tr(
                    "toolkit_dlg.dup_filtered_created",
                    "Created filtered 1G1R list: '{name}'.",
                    name=(new_row["name"] if new_row else new_lid),
                )
            except Exception as exc:
                QMessageBox.warning(
                    self,
                    tr("toolkit_dlg.dup_create_list_err_title", "Error Creating 1G1R List"),
                    str(exc),
                )
        self.library_mutated.emit()
        QMessageBox.information(self, tr("toolkit_dlg.dup_audit_title", "1G1R Audit"), msg)

    def _remove_dups_from_list(self):
        dups = self._collect_duplicate_game_dicts()
        if not dups:
            return
        ans = QMessageBox.question(
            self,
            tr("toolkit_dlg.dup_remove_confirm_title", "Remove duplicates from list"),
            tr(
                "toolkit_dlg.dup_remove_confirm_msg",
                "Remove {count} duplicate game(s) from list '{name}'?\n\n"
                "ROM files on disk will NOT be moved or deleted.",
                count=len(dups),
                name=self.list_row.get("name"),
            ),
            QMessageBox.Yes | QMessageBox.No,
            QMessageBox.No,
        )
        if ans != QMessageBox.Yes:
            return
        removed = remove_duplicates_from_list(self.db, dups)
        dup_ids = {int(d["id"]) for d in dups}
        self.games = [g for g in self.games if int(g["id"]) not in dup_ids]
        self._run_1g1r_analysis()
        self.library_mutated.emit()
        QMessageBox.information(
            self,
            tr("toolkit_dlg.dup_removed_title", "Duplicates Removed"),
            tr("toolkit_dlg.dup_removed_msg", "Removed {count} entry/entries from the list.", count=removed),
        )

    def _move_dups_to_folder(self):
        dups = self._collect_duplicate_game_dicts()
        if not dups:
            return
        ans = QMessageBox.question(
            self,
            tr("toolkit_dlg.dup_move_confirm_title", "Move duplicate ROMs to _duplicates/"),
            tr(
                "toolkit_dlg.dup_move_confirm_msg",
                "Physically move the {count} duplicate ROM file(s) to the '_duplicates/' subfolder\n"
                "next to their original folder and remove them from this list?\n\n"
                "No files will be permanently deleted.",
                count=len(dups),
            ),
            QMessageBox.Yes | QMessageBox.No,
            QMessageBox.No,
        )
        if ans != QMessageBox.Yes:
            return
        res = move_duplicate_roms_to_folder(self.db, dups, dest_folder=None, remove_from_list=True)
        dup_ids = {int(d["id"]) for d in dups}
        self.games = [g for g in self.games if int(g["id"]) not in dup_ids]
        self._run_1g1r_analysis()
        self.library_mutated.emit()
        err_note = (
            tr("toolkit_dlg.dup_move_errors_note", "\nErrors: {count}", count=len(res["errors"]))
            if res["errors"]
            else ""
        )
        QMessageBox.information(
            self,
            tr("toolkit_dlg.dup_moved_title", "ROMs Moved to _duplicates/"),
            tr(
                "toolkit_dlg.dup_moved_msg",
                "Files moved: {moved}\nSkipped: {skipped}\nRemoved from list: {removed}{err_note}",
                moved=res["moved"],
                skipped=res["skipped"],
                removed=res["removed_from_list"],
                err_note=err_note,
            ),
        )

    # ------------------------------------------------------------------
    # TAB 4: COMPRESOR MASIVO ISO / CUE / GDI → CHD & RVZ
    # ------------------------------------------------------------------
    def _build_disc_compressor_tab(self) -> QWidget:
        w = QWidget()
        lay = QVBoxLayout(w)
        lay.setSpacing(10)

        tools_grp = QGroupBox(tr("toolkit_dlg.disc_tools_group", "Compression Binaries (chdman / DolphinTool)"))
        tools_lay = QHBoxLayout(tools_grp)
        tools_lay.setSpacing(10)

        self.lbl_disc_tools_status = QLabel("")
        self.lbl_disc_tools_status.setWordWrap(True)
        self.lbl_disc_tools_status.setStyleSheet("color: #cbd5e1; font-size: 9pt;")
        tools_lay.addWidget(self.lbl_disc_tools_status, 1)

        btn_pick_chdman = QPushButton(tr("toolkit_dlg.btn_pick_chdman", "📁 Locate chdman.exe…"))
        btn_pick_chdman.clicked.connect(self._pick_chdman_executable)
        tools_lay.addWidget(btn_pick_chdman)

        btn_pick_dolphin = QPushButton(tr("toolkit_dlg.btn_pick_dolphintool", "📁 Locate DolphinTool.exe…"))
        btn_pick_dolphin.clicked.connect(self._pick_dolphintool_executable)
        tools_lay.addWidget(btn_pick_dolphin)
        lay.addWidget(tools_grp)

        cfg_grp = QGroupBox(tr("toolkit_dlg.disc_cfg_group", "Source Folder, Compression Format & Library Sync"))
        form = QFormLayout(cfg_grp)
        form.setSpacing(8)

        src_row = QHBoxLayout()
        self.disc_folder_combo = QComboBox()
        self.disc_folder_combo.setEditable(True)
        rom_dirs = parse_rom_folders(self.list_row.get("roms_path") or "")
        for rd in rom_dirs:
            if Path(rd).is_dir():
                self.disc_folder_combo.addItem(rd, rd)
        if self.disc_folder_combo.count() == 0:
            self.disc_folder_combo.setEditText("")
        btn_disc_browse = QPushButton(tr("toolkit_dlg.btn_browse", "Browse…"))
        btn_disc_browse.clicked.connect(self._browse_disc_folder)
        src_row.addWidget(self.disc_folder_combo, 1)
        src_row.addWidget(btn_disc_browse)
        form.addRow(tr("toolkit_dlg.disc_folder_lbl", "ROMs / Discs Folder:"), src_row)

        prof_row = QHBoxLayout()
        self.disc_profile_combo = QComboBox()
        self.disc_profile_combo.addItem(
            tr("toolkit_dlg.disc_prof_chd_auto", "CHD Auto (CD/GD .cue/.gdi + DVD .iso > 850 MB — chdman)"),
            "chd_auto",
        )
        self.disc_profile_combo.addItem(
            tr("toolkit_dlg.disc_prof_chd_cd", "CHD CD-ROM / GD-ROM (PS1, Saturn, Sega CD, Dreamcast, PCE — createcd)"),
            "chd_cd",
        )
        self.disc_profile_combo.addItem(
            tr("toolkit_dlg.disc_prof_chd_dvd", "CHD DVD-ROM (PS2, PSP, Xbox — createdvd)"),
            "chd_dvd",
        )
        self.disc_profile_combo.addItem(
            tr("toolkit_dlg.disc_prof_rvz", "RVZ Lossless Zstandard (GameCube & Wii — DolphinTool)"),
            "rvz",
        )
        self.disc_profile_combo.currentIndexChanged.connect(self._sync_disc_tool_controls)

        self.disc_after_combo = QComboBox()
        self.disc_after_combo.addItem(
            tr("toolkit_dlg.disc_after_backup", "Move original .cue/.bin/.iso to _orig_discs/ (Safe)"),
            "move_backup",
        )
        self.disc_after_combo.addItem(
            tr("toolkit_dlg.disc_after_keep", "Keep original files alongside .chd / .rvz"),
            "keep",
        )
        self.disc_after_combo.addItem(
            tr("toolkit_dlg.disc_after_delete", "Delete original files after verifying output"),
            "delete",
        )
        prof_row.addWidget(self.disc_profile_combo, 3)
        prof_row.addSpacing(8)
        prof_row.addWidget(QLabel(tr("toolkit_dlg.disc_after_lbl", "Originals:")))
        prof_row.addWidget(self.disc_after_combo, 2)
        form.addRow(tr("toolkit_dlg.disc_format_lbl", "Format:"), prof_row)

        opts_row = QHBoxLayout()
        self.disc_recursive_cb = QCheckBox(tr("toolkit_dlg.include_subfolders", "Include subfolders"))
        self.disc_recursive_cb.setChecked(True)
        self.disc_skip_existing_cb = QCheckBox(tr("toolkit_dlg.disc_skip_existing", "Skip discs that already have .chd / .rvz"))
        self.disc_skip_existing_cb.setChecked(True)
        self.disc_update_db_cb = QCheckBox(
            tr("toolkit_dlg.disc_update_db", "Automatically update ROM paths & extensions in PlayNexus lists")
        )
        self.disc_update_db_cb.setChecked(True)
        self.disc_update_db_cb.setStyleSheet("font-weight: 600; color: #a5b4fc;")
        opts_row.addWidget(self.disc_recursive_cb)
        opts_row.addSpacing(12)
        opts_row.addWidget(self.disc_skip_existing_cb)
        opts_row.addSpacing(12)
        opts_row.addWidget(self.disc_update_db_cb)
        opts_row.addStretch()
        form.addRow(tr("toolkit_dlg.options_label", "Options:"), opts_row)

        lay.addWidget(cfg_grp)

        act_row = QHBoxLayout()
        self.btn_disc_scan = QPushButton(tr("toolkit_dlg.btn_disc_scan", "🔍 Scan Disc Images"))
        self.btn_disc_scan.clicked.connect(self._scan_disc_candidates)

        self.btn_disc_run = QPushButton(tr("toolkit_dlg.btn_disc_run", "💿 Compress All Listed Discs"))
        self.btn_disc_run.setStyleSheet("font-weight: 700;")
        self.btn_disc_run.setEnabled(False)
        self.btn_disc_run.clicked.connect(self._start_disc_compression)

        self.btn_disc_cancel = QPushButton(tr("toolkit_dlg.btn_cancel", "⏹ Cancel"))
        self.btn_disc_cancel.setEnabled(False)
        self.btn_disc_cancel.clicked.connect(self._cancel_disc_compression)

        act_row.addWidget(self.btn_disc_scan)
        act_row.addWidget(self.btn_disc_run)
        act_row.addWidget(self.btn_disc_cancel)
        act_row.addStretch()
        lay.addLayout(act_row)

        self.disc_progress = QProgressBar()
        self.disc_progress.setVisible(False)
        lay.addWidget(self.disc_progress)

        self.disc_summary_lbl = QLabel(
            tr(
                "toolkit_dlg.disc_ready_summary",
                "Scan a ROM folder to find uncompressed .cue/.bin, .gdi, .iso, .gcm or .wbfs disc images.",
            )
        )
        self.disc_summary_lbl.setStyleSheet("color: #93c5fd; font-weight: 600;")
        lay.addWidget(self.disc_summary_lbl)

        self.disc_table = QTableWidget(0, 5)
        self.disc_table.setHorizontalHeaderLabels(
            [
                tr("toolkit_dlg.col_file", "File"),
                tr("toolkit_dlg.disc_col_tracks", "Tracks / Type"),
                tr("toolkit_dlg.disc_col_orig_size", "Original Size"),
                tr("toolkit_dlg.disc_col_linked", "PlayNexus Link"),
                tr("toolkit_dlg.col_status", "Status"),
            ]
        )
        configure_details_table(self.disc_table, col_widths=(300, 140, 130, 150, 220))
        lay.addWidget(self.disc_table, 1)

        return w

    def _sync_disc_tool_controls(self):
        caps = getattr(self, "_caps", None) or detect_toolkit_capabilities(self.db)
        chd_p = caps.get("chdman_path") or ""
        dol_p = caps.get("dolphintool_path") or ""
        chd_txt = (
            f"<b>chdman:</b> <span style='color:#4ade80;'>✅ {Path(chd_p).name}</span>"
            if chd_p
            else f"<b>chdman:</b> <span style='color:#fbbf24;'>⚠ {tr('toolkit_dlg.not_found_short', 'Not found (place in tools/chdman/ or MAME folder)')}</span>"
        )
        dol_txt = (
            f"<b>DolphinTool:</b> <span style='color:#4ade80;'>✅ {Path(dol_p).name}</span>"
            if dol_p
            else f"<b>DolphinTool:</b> <span style='color:#fbbf24;'>⚠ {tr('toolkit_dlg.dolphin_not_found_short', 'Not found (place in tools/dolphin/ or Dolphin folder)')}</span>"
        )
        if hasattr(self, "lbl_disc_tools_status"):
            self.lbl_disc_tools_status.setText(f"{chd_txt} &nbsp;&nbsp;·&nbsp;&nbsp; {dol_txt}")

        if hasattr(self, "btn_disc_run") and hasattr(self, "disc_profile_combo"):
            is_rvz = self.disc_profile_combo.currentData() == "rvz"
            tool_ok = bool(dol_p) if is_rvz else bool(chd_p)
            running = bool(self._disc_worker and self._disc_worker.isRunning())
            self.btn_disc_run.setEnabled(tool_ok and bool(self._disc_candidates) and not running)

    def _pick_chdman_executable(self):
        path, _ = QFileDialog.getOpenFileName(
            self,
            tr("toolkit_dlg.pick_chdman_title", "Select chdman executable"),
            "",
            "chdman (chdman.exe chdman);;All files (*.*)",
        )
        if path:
            save_chdman_path(self.db, path)
            self._refresh_capabilities_banner()

    def _pick_dolphintool_executable(self):
        path, _ = QFileDialog.getOpenFileName(
            self,
            tr("toolkit_dlg.pick_dolphintool_title", "Select DolphinTool executable"),
            "",
            "DolphinTool (DolphinTool.exe dolphin-tool);;All files (*.*)",
        )
        if path:
            save_dolphintool_path(self.db, path)
            self._refresh_capabilities_banner()

    def _browse_disc_folder(self):
        cur = self.disc_folder_combo.currentText().strip()
        d = QFileDialog.getExistingDirectory(self, tr("toolkit_dlg.browse_disc_title", "Select Disc ROMs Folder"), cur)
        if d:
            self.disc_folder_combo.setEditText(d)

    def _scan_disc_candidates(self):
        folder = self.disc_folder_combo.currentText().strip()
        if not folder or not Path(folder).is_dir():
            QMessageBox.warning(
                self,
                tr("toolkit_dlg.invalid_folder_title", "Invalid Folder"),
                tr("toolkit_dlg.disc_invalid_folder_msg", "Select an existing ROMs / Discs folder to scan."),
            )
            return

        prof = str(self.disc_profile_combo.currentData() or "chd_auto")
        self._disc_candidates = scan_disc_compression_candidates(
            folder,
            profile=prof,
            recursive=self.disc_recursive_cb.isChecked(),
            skip_existing_output=self.disc_skip_existing_cb.isChecked(),
            db=self.db,
        )

        total_bytes = 0
        linked_total = 0
        with paused_table_sorting(self.disc_table, reenable=True):
            self.disc_table.setRowCount(0)
            for cand in self._disc_candidates:
                r = self.disc_table.rowCount()
                self.disc_table.insertRow(r)
                total_bytes += cand.total_bytes
                if cand.linked_game_ids:
                    linked_total += 1

                it_file = SortableTableWidgetItem(cand.filename)
                it_file.setData(Qt.UserRole, cand.source_path)
                it_file.setToolTip(cand.source_path)
                self.disc_table.setItem(r, 0, it_file)

                n_comp = len(cand.companion_files)
                t_desc = f"{cand.ext.upper()} + {n_comp} tracks" if n_comp else cand.ext.upper()
                self.disc_table.setItem(r, 1, SortableTableWidgetItem(t_desc))

                mb = cand.total_bytes / (1024.0 * 1024.0)
                self.disc_table.setItem(r, 2, SortableTableWidgetItem(f"{mb:.1f} MB", sort_key=cand.total_bytes))

                link_lbl = (
                    tr("toolkit_dlg.disc_linked_yes", "🔗 Linked ({n})", n=len(cand.linked_game_ids))
                    if cand.linked_game_ids
                    else tr("toolkit_dlg.disc_linked_no", "— Unregistered")
                )
                self.disc_table.setItem(r, 3, SortableTableWidgetItem(link_lbl))
                self.disc_table.setItem(r, 4, SortableTableWidgetItem(tr("toolkit_dlg.disc_status_ready", "Ready")))

        gb = total_bytes / (1024.0 * 1024.0 * 1024.0)
        self.disc_summary_lbl.setText(
            tr(
                "toolkit_dlg.disc_scan_summary",
                "Found {count} disc image(s) ({gb:.2f} GB total) · {linked} linked in PlayNexus lists.",
                count=len(self._disc_candidates),
                gb=gb,
                linked=linked_total,
            )
        )
        self._sync_disc_tool_controls()

    def _start_disc_compression(self):
        if not self._disc_candidates or (self._disc_worker and self._disc_worker.isRunning()):
            return
        caps = detect_toolkit_capabilities(self.db)
        prof = str(self.disc_profile_combo.currentData() or "chd_auto")
        if prof == "rvz" and not caps.get("dolphintool_available"):
            QMessageBox.warning(
                self,
                "DolphinTool",
                tr("toolkit_dlg.err_need_dolphintool", "Locate DolphinTool.exe first to compress GameCube/Wii images to .rvz."),
            )
            return
        if prof != "rvz" and not caps.get("chdman_available"):
            QMessageBox.warning(
                self,
                "chdman",
                tr("toolkit_dlg.err_need_chdman", "Locate chdman.exe first to compress CD/DVD/GD images to .chd."),
            )
            return

        after_act = str(self.disc_after_combo.currentData() or "move_backup")
        if after_act == "delete":
            ans = QMessageBox.question(
                self,
                tr("toolkit_dlg.disc_confirm_del_title", "Confirm Original Deletion"),
                tr(
                    "toolkit_dlg.disc_confirm_del_msg",
                    "Original disc files (.cue/.bin/.iso) will be permanently deleted after each .chd/.rvz is verified.\n\nContinue?",
                ),
                QMessageBox.Yes | QMessageBox.No,
                QMessageBox.No,
            )
            if ans != QMessageBox.Yes:
                return

        self.disc_progress.setMaximum(max(1, len(self._disc_candidates)))
        self.disc_progress.setValue(0)
        self.disc_progress.setVisible(True)
        self.btn_disc_scan.setEnabled(False)
        self.btn_disc_run.setEnabled(False)
        self.btn_disc_cancel.setEnabled(True)

        self._disc_worker = _DiscCompressWorker(
            candidates=self._disc_candidates,
            profile=prof,
            chdman_path=caps.get("chdman_path") or "",
            dolphintool_path=caps.get("dolphintool_path") or "",
            after_action=after_act,
            update_db=self.disc_update_db_cb.isChecked(),
            db=self.db,
            parent=self,
        )
        self._disc_worker.item_started.connect(self._on_disc_item_started)
        self._disc_worker.item_done.connect(self._on_disc_item_done)
        self._disc_worker.finished_all.connect(self._on_disc_finished_all)
        self._disc_worker.start()

    def _cancel_disc_compression(self):
        if self._disc_worker and self._disc_worker.isRunning():
            self._disc_worker.request_cancel()

    def _on_disc_item_started(self, idx: int, total: int, fname: str):
        self.disc_summary_lbl.setText(
            tr("toolkit_dlg.disc_progress_item", "⏳ Compressing ({idx}/{total}): {name}…", idx=idx, total=total, name=fname)
        )

    def _on_disc_item_done(self, idx: int, total: int, res: dict):
        self.disc_progress.setValue(idx)
        src = str(res.get("source_path") or "")
        row = find_table_row_by_user_data(self.disc_table, 0, src)
        if row < 0:
            return
        st = res.get("status")
        with paused_table_sorting(self.disc_table, disable_updates=False):
            if st == "compressed":
                b0 = int(res.get("bytes_before", 0))
                b1 = int(res.get("bytes_after", 0))
                saved_mb = (b0 - b1) / (1024.0 * 1024.0)
                pct = ((b0 - b1) * 100.0 / b0) if b0 > 0 else 0.0
                lbl = f"✅ {Path(str(res.get('output_path') or '')).suffix.upper()} (-{saved_mb:.1f} MB / -{pct:.0f}%)"
            elif st == "cancelled":
                lbl = tr("toolkit_dlg.disc_status_cancelled", "⏹ Cancelled")
            else:
                lbl = f"❌ {res.get('message', 'Error')}"
            self.disc_table.setItem(row, 4, SortableTableWidgetItem(lbl))

    def _on_disc_finished_all(self, summary: dict):
        self.btn_disc_scan.setEnabled(True)
        self.btn_disc_cancel.setEnabled(False)
        saved_mb = int(summary.get("bytes_saved", 0)) / (1024.0 * 1024.0)
        extra = tr("toolkit_dlg.cancelled_suffix", " (cancelled)") if summary.get("cancelled") else ""
        self.disc_summary_lbl.setText(
            tr(
                "toolkit_dlg.disc_finished_summary",
                "Compression finished{extra}: {ok}/{total} compressed · {saved:.1f} MB saved · "
                "{db_upd} PlayNexus game entry/entries updated · {err} error(s).",
                extra=extra,
                ok=summary.get("compressed", 0),
                total=summary.get("total", 0),
                saved=saved_mb,
                db_upd=summary.get("db_updated", 0),
                err=summary.get("errors", 0),
            )
        )
        self._sync_disc_tool_controls()
        if summary.get("compressed", 0) > 0 or summary.get("db_updated", 0) > 0:
            self.library_mutated.emit()
