"""
Diálogo visual de Partidas Guardadas (Saves), Savestates (con miniatura .state.png)
y Copias de Seguridad Locales / Nube para PlayNexus.
"""
from __future__ import annotations

from datetime import datetime
from pathlib import Path
import os

from PySide6.QtCore import Qt, QUrl
from PySide6.QtGui import QDesktopServices, QFont, QPixmap
from PySide6.QtWidgets import (
    QDialog,
    QFileDialog,
    QFrame,
    QGroupBox,
    QHBoxLayout,
    QLabel,
    QMessageBox,
    QPushButton,
    QTableWidget,
    QVBoxLayout,
)

from playnexus.i18n import tr
from playnexus.services.launcher import resolve_emulator
from playnexus.services.save_manager import (
    SaveEntry,
    create_save_backup_snapshot,
    find_game_saves_and_states,
    get_save_backup_root,
    list_save_backups,
    restore_save_backup,
)
from playnexus.ui.table_utils import (
    SortableTableWidgetItem,
    configure_details_table,
    paused_table_sorting,
)


def _fmt_size(num_bytes: int) -> str:
    if num_bytes < 1024:
        return f"{num_bytes} B"
    kb = num_bytes / 1024.0
    if kb < 1024.0:
        return f"{kb:.1f} KB"
    return f"{kb / 1024.0:.2f} MB"


class GameSavesDialog(QDialog):
    """Ventana modal para inspeccionar Saves, Savestates (con captura) y respaldos en la nube/local."""

    def __init__(self, db, game: dict, parent=None):
        super().__init__(parent)
        self.db = db
        self.game = dict(game or {})
        self.emulator, _ = resolve_emulator(db, self.game) if (db and self.game) else (None, "")
        self._active_entries: list[SaveEntry] = []
        self._backups: list[dict] = []
        self._saves_dirs: list[str] = []
        self._states_dirs: list[str] = []

        g_title = self.game.get("title") or self.game.get("rom_name") or tr("saves_dlg.game_fallback", "Game")
        self.setWindowTitle(tr("saves_dlg.window_title", "💾 Saves, Savestates & Cloud Backups — {title}", title=g_title))
        self.resize(900, 640)
        self.setMinimumSize(760, 520)
        self.setStyleSheet(
            """
            QDialog { background-color: #131620; color: #e6e9f2; }
            QGroupBox {
                border: 1px solid #2a3143;
                border-radius: 8px;
                margin-top: 10px;
                padding-top: 14px;
                font-weight: bold;
                color: #e2e8f0;
            }
            QGroupBox::title { subcontrol-origin: margin; left: 12px; padding: 0 6px; }
            QPushButton {
                background-color: #242938;
                color: #e2e8f0;
                border: 1px solid #384158;
                border-radius: 6px;
                padding: 6px 12px;
                font-weight: 600;
            }
            QPushButton:hover:!disabled { background-color: #32394e; border-color: #5d48d9; }
            QPushButton#primary { background-color: #5d48d9; color: #ffffff; border-color: #7c66f5; }
            QPushButton#primary:hover:!disabled { background-color: #6d58e8; }
            QPushButton:disabled, QPushButton#primary:disabled {
                background-color: #1a1d28;
                color: #586174;
                border-color: #252a38;
            }
            """
        )

        self._build_ui()
        self.refresh_all()

    def _build_ui(self):
        root = QVBoxLayout(self)
        root.setContentsMargins(14, 14, 14, 14)
        root.setSpacing(10)

        # Cabecera informativa
        hdr = QFrame()
        hdr.setStyleSheet("QFrame { background-color: #1b1f2e; border: 1px solid #2e364d; border-radius: 8px; }")
        hdr_lay = QHBoxLayout(hdr)
        hdr_lay.setContentsMargins(14, 10, 14, 10)

        info_col = QVBoxLayout()
        g_title = self.game.get("title") or self.game.get("rom_name") or ""
        lbl_t = QLabel(f"💾  {g_title}")
        lbl_t.setFont(QFont("Segoe UI", 13, QFont.Bold))
        lbl_t.setStyleSheet("color: #ffffff; border: none;")
        info_col.addWidget(lbl_t)

        emu_name = (self.emulator or {}).get("name") or tr("mw.details.no_emu", "No emulator assigned")
        rom_code = self.game.get("rom_name") or Path(str(self.game.get("rom_path") or "")).stem
        self.lbl_sub = QLabel(
            tr("saves_dlg.header_sub", "ROM: <b>{rom}</b> &nbsp;·&nbsp; Emulator: <b>{emu}</b>", rom=rom_code, emu=emu_name)
        )
        self.lbl_sub.setStyleSheet("color: #9aa5b8; border: none; font-size: 9.5pt;")
        info_col.addWidget(self.lbl_sub)
        hdr_lay.addLayout(info_col, 1)

        self.btn_open_saves_dir = QPushButton(tr("saves_dlg.btn_open_saves_dir", "📂 Saves Folder"))
        self.btn_open_saves_dir.clicked.connect(self._open_saves_folder)
        hdr_lay.addWidget(self.btn_open_saves_dir)

        self.btn_open_states_dir = QPushButton(tr("saves_dlg.btn_open_states_dir", "📂 States Folder"))
        self.btn_open_states_dir.clicked.connect(self._open_states_folder)
        hdr_lay.addWidget(self.btn_open_states_dir)

        btn_refresh = QPushButton("🔄")
        btn_refresh.setFixedWidth(36)
        btn_refresh.setToolTip(tr("saves_dlg.btn_refresh_tip", "Rescan saves and backups"))
        btn_refresh.clicked.connect(self.refresh_all)
        hdr_lay.addWidget(btn_refresh)
        root.addWidget(hdr)

        # Sección 1: Saves y Savestates activos + Vista previa de miniatura
        active_grp = QGroupBox(tr("saves_dlg.active_group", "Active Saves & Savestates on Disk"))
        active_lay = QHBoxLayout(active_grp)
        active_lay.setSpacing(12)

        self.active_table = QTableWidget(0, 4)
        self.active_table.setHorizontalHeaderLabels([
            tr("saves_dlg.col_type", "Type"),
            tr("saves_dlg.col_slot_file", "Slot / File"),
            tr("saves_dlg.col_modified", "Last Modified"),
            tr("saves_dlg.col_size", "Size"),
        ])
        configure_details_table(self.active_table, col_widths=(120, 240, 160, 95))
        self.active_table.itemSelectionChanged.connect(self._on_active_selection_changed)
        active_lay.addWidget(self.active_table, 1)

        # Tarjeta derecha: Miniatura de Savestate
        thumb_card = QFrame()
        thumb_card.setFixedWidth(248)
        thumb_card.setStyleSheet("QFrame { background-color: #161925; border: 1px solid #2a3143; border-radius: 8px; }")
        tc_lay = QVBoxLayout(thumb_card)
        tc_lay.setContentsMargins(8, 8, 8, 8)
        tc_lay.setSpacing(6)

        self.lbl_thumb = QLabel(tr("saves_dlg.no_preview", "Select a savestate\nto view screenshot"))
        self.lbl_thumb.setAlignment(Qt.AlignCenter)
        self.lbl_thumb.setFixedSize(230, 164)
        self.lbl_thumb.setWordWrap(True)
        self.lbl_thumb.setStyleSheet("background-color: #0d0f17; color: #64748b; border-radius: 6px; font-size: 9pt;")
        tc_lay.addWidget(self.lbl_thumb)

        self.lbl_thumb_caption = QLabel("—")
        self.lbl_thumb_caption.setAlignment(Qt.AlignCenter)
        self.lbl_thumb_caption.setWordWrap(True)
        self.lbl_thumb_caption.setStyleSheet("color: #94a3b8; font-size: 8.5pt; border: none;")
        tc_lay.addWidget(self.lbl_thumb_caption)
        active_lay.addWidget(thumb_card)
        root.addWidget(active_grp, 1)

        # Sección 2: Copias de Seguridad Versionadas (Local / Nube)
        bk_grp = QGroupBox(tr("saves_dlg.backups_group", "☁️ Versioned Save Backups (Local / Cloud Sync)"))
        bk_lay = QVBoxLayout(bk_grp)
        bk_lay.setSpacing(8)

        self.lbl_backup_root = QLabel("")
        self.lbl_backup_root.setStyleSheet("color: #a5b4fc; font-size: 8.5pt;")
        self.lbl_backup_root.setWordWrap(True)
        bk_lay.addWidget(self.lbl_backup_root)

        self.backups_table = QTableWidget(0, 4)
        self.backups_table.setHorizontalHeaderLabels([
            tr("saves_dlg.col_bk_date", "Snapshot Date"),
            tr("saves_dlg.col_bk_origin", "Trigger"),
            tr("saves_dlg.col_bk_contents", "Contents"),
            tr("saves_dlg.col_size", "Size"),
        ])
        configure_details_table(self.backups_table, col_widths=(190, 140, 290, 100))
        self.backups_table.itemSelectionChanged.connect(self._sync_backup_buttons)
        bk_lay.addWidget(self.backups_table, 1)

        bk_btns = QHBoxLayout()
        self.btn_create_bk = QPushButton(tr("saves_dlg.btn_create_bk", "➕ Back Up Now"))
        self.btn_create_bk.setObjectName("primary")
        self.btn_create_bk.clicked.connect(self._create_manual_backup)
        bk_btns.addWidget(self.btn_create_bk)

        self.btn_restore_bk = QPushButton(tr("saves_dlg.btn_restore_bk", "⏪ Restore Selected"))
        self.btn_restore_bk.setEnabled(False)
        self.btn_restore_bk.clicked.connect(self._restore_selected_backup)
        bk_btns.addWidget(self.btn_restore_bk)

        self.btn_delete_bk = QPushButton(tr("saves_dlg.btn_delete_bk", "🗑 Delete Snapshot"))
        self.btn_delete_bk.setEnabled(False)
        self.btn_delete_bk.clicked.connect(self._delete_selected_backup)
        bk_btns.addWidget(self.btn_delete_bk)

        bk_btns.addStretch()

        btn_cloud_dir = QPushButton(tr("saves_dlg.btn_set_cloud_dir", "☁️ Set Cloud / Backup Folder…"))
        btn_cloud_dir.clicked.connect(self._pick_cloud_backup_folder)
        bk_btns.addWidget(btn_cloud_dir)

        btn_close = QPushButton(tr("toolkit_dlg.btn_close", "Close"))
        btn_close.clicked.connect(self.accept)
        bk_btns.addWidget(btn_close)

        bk_lay.addLayout(bk_btns)
        root.addWidget(bk_grp, 1)

    def refresh_all(self):
        info = find_game_saves_and_states(self.db, self.game, emulator=self.emulator)
        self._saves_dirs = info.get("saves_dirs") or []
        self._states_dirs = info.get("states_dirs") or []
        self.btn_open_saves_dir.setEnabled(bool(self._saves_dirs))
        self.btn_open_states_dir.setEnabled(bool(self._states_dirs))

        self._active_entries = list(info["saves"]) + list(info["states"])
        with paused_table_sorting(self.active_table, reenable=True):
            self.active_table.setRowCount(0)
            for ent in self._active_entries:
                r = self.active_table.rowCount()
                self.active_table.insertRow(r)
                t_lbl = (
                    tr("saves_dlg.type_save", "💾 Save")
                    if ent.kind == "save"
                    else tr("saves_dlg.type_state", "⚡ Savestate")
                )
                it_t = SortableTableWidgetItem(t_lbl)
                it_t.setData(Qt.UserRole, ent)
                self.active_table.setItem(r, 0, it_t)

                slot_txt = f"[{ent.slot_label}]  {ent.filename}"
                it_f = SortableTableWidgetItem(slot_txt)
                it_f.setToolTip(ent.path)
                self.active_table.setItem(r, 1, it_f)

                dt_txt = datetime.fromtimestamp(ent.mtime).strftime("%Y-%m-%d %H:%M:%S")
                self.active_table.setItem(r, 2, SortableTableWidgetItem(dt_txt, sort_key=ent.mtime))
                self.active_table.setItem(r, 3, SortableTableWidgetItem(_fmt_size(ent.size_bytes), sort_key=ent.size_bytes))

        self.btn_create_bk.setEnabled(bool(self._active_entries))
        if self.active_table.rowCount() > 0:
            self.active_table.selectRow(0)
        else:
            self._on_active_selection_changed()

        bk_root = get_save_backup_root(self.db)
        self.lbl_backup_root.setText(
            tr("saves_dlg.backup_folder_lbl", "Active backup / cloud sync folder: <b>{path}</b>", path=str(bk_root))
        )

        self._backups = list_save_backups(self.db, self.game)
        with paused_table_sorting(self.backups_table, reenable=True):
            self.backups_table.setRowCount(0)
            for snap in self._backups:
                r = self.backups_table.rowCount()
                self.backups_table.insertRow(r)
                it_d = SortableTableWidgetItem(snap["created_at"])
                it_d.setData(Qt.UserRole, snap)
                it_d.setToolTip(snap["zip_path"])
                self.backups_table.setItem(r, 0, it_d)

                orig_lbl = (
                    tr("saves_dlg.origin_auto", "🤖 Auto (Emulator Exit)")
                    if snap["reason"] == "auto"
                    else tr("saves_dlg.origin_manual", "👤 Manual")
                )
                self.backups_table.setItem(r, 1, SortableTableWidgetItem(orig_lbl))

                cnt_lbl = tr(
                    "saves_dlg.contents_fmt",
                    "{saves} save(s) · {states} savestate(s)",
                    saves=snap["saves_count"],
                    states=snap["states_count"],
                )
                self.backups_table.setItem(r, 2, SortableTableWidgetItem(cnt_lbl))
                self.backups_table.setItem(r, 3, SortableTableWidgetItem(_fmt_size(snap["zip_bytes"]), sort_key=snap["zip_bytes"]))

        if self.backups_table.rowCount() > 0:
            self.backups_table.selectRow(0)
        self._sync_backup_buttons()

    def _on_active_selection_changed(self):
        rows = self.active_table.selectionModel().selectedRows()
        if not rows:
            self.lbl_thumb.setPixmap(QPixmap())
            self.lbl_thumb.setText(tr("saves_dlg.no_saves_detected", "No saves or savestates detected yet"))
            self.lbl_thumb_caption.setText("—")
            return
        it = self.active_table.item(rows[0].row(), 0)
        ent: SaveEntry | None = it.data(Qt.UserRole) if it else None
        if ent is None:
            return
        self.lbl_thumb_caption.setText(f"{ent.slot_label} · {ent.filename}")
        if ent.thumbnail_path and os.path.isfile(ent.thumbnail_path):
            pm = QPixmap(ent.thumbnail_path)
            if not pm.isNull():
                scaled = pm.scaled(self.lbl_thumb.size(), Qt.KeepAspectRatio, Qt.SmoothTransformation)
                self.lbl_thumb.setText("")
                self.lbl_thumb.setPixmap(scaled)
                return
        self.lbl_thumb.setPixmap(QPixmap())
        self.lbl_thumb.setText(
            tr("saves_dlg.no_state_shot", "No screenshot (.png)\nfor this slot")
            if ent.kind == "state"
            else tr("saves_dlg.battery_save_badge", "💾 Battery / Memory Card\nSave File")
        )

    def _selected_backup(self) -> dict | None:
        rows = self.backups_table.selectionModel().selectedRows()
        if not rows:
            return None
        it = self.backups_table.item(rows[0].row(), 0)
        return it.data(Qt.UserRole) if it else None

    def _sync_backup_buttons(self):
        has_sel = self._selected_backup() is not None
        self.btn_restore_bk.setEnabled(has_sel)
        self.btn_delete_bk.setEnabled(has_sel)

    def _create_manual_backup(self):
        res = create_save_backup_snapshot(self.db, self.game, emulator=self.emulator, reason="manual")
        if not res.get("ok"):
            QMessageBox.information(
                self,
                tr("saves_dlg.no_saves_title", "No Saves Found"),
                tr("saves_dlg.no_saves_msg", "No save files or savestates were found on disk for this game yet."),
            )
            return
        self.refresh_all()
        QMessageBox.information(
            self,
            tr("saves_dlg.bk_created_title", "Backup Created"),
            tr(
                "saves_dlg.bk_created_msg",
                "Snapshot saved ({count} file(s)):\n{path}",
                count=res.get("file_count", 0),
                path=res.get("zip_path", ""),
            ),
        )

    def _restore_selected_backup(self):
        snap = self._selected_backup()
        if not snap:
            return
        ans = QMessageBox.question(
            self,
            tr("saves_dlg.restore_confirm_title", "Confirm Save Restore"),
            tr(
                "saves_dlg.restore_confirm_msg",
                "Restore snapshot from {date}?\n\nCurrent save files on disk for this game will be overwritten.",
                date=snap["created_at"],
            ),
            QMessageBox.Yes | QMessageBox.No,
            QMessageBox.No,
        )
        if ans != QMessageBox.Yes:
            return
        try:
            fallback = self._saves_dirs[0] if self._saves_dirs else None
            out = restore_save_backup(snap["zip_path"], fallback_dir=fallback)
            self.refresh_all()
            QMessageBox.information(
                self,
                tr("saves_dlg.restore_ok_title", "Saves Restored"),
                tr("saves_dlg.restore_ok_msg", "Successfully restored {count} save/savestate file(s).", count=out["restored_count"]),
            )
        except Exception as exc:
            QMessageBox.critical(self, tr("saves_dlg.restore_err_title", "Restore Error"), str(exc))

    def _delete_selected_backup(self):
        snap = self._selected_backup()
        if not snap:
            return
        ans = QMessageBox.question(
            self,
            tr("common.confirm_delete", "Confirm Deletion"),
            tr("saves_dlg.delete_confirm_msg", "Delete backup snapshot '{name}'?", name=snap["filename"]),
            QMessageBox.Yes | QMessageBox.No,
            QMessageBox.No,
        )
        if ans == QMessageBox.Yes:
            try:
                Path(snap["zip_path"]).unlink(missing_ok=True)
            except OSError:
                pass
            self.refresh_all()

    def _pick_cloud_backup_folder(self):
        cur = str(get_save_backup_root(self.db))
        d = QFileDialog.getExistingDirectory(
            self,
            tr("settings.saves.pick_dir_title", "Select Save Backup / Cloud Sync Folder"),
            cur,
        )
        if d and self.db is not None:
            self.db.set_setting("save_backup_dir", d.replace("\\", "/"))
            self.refresh_all()

    def _open_saves_folder(self):
        if self._saves_dirs and os.path.isdir(self._saves_dirs[0]):
            QDesktopServices.openUrl(QUrl.fromLocalFile(self._saves_dirs[0]))

    def _open_states_folder(self):
        if self._states_dirs and os.path.isdir(self._states_dirs[0]):
            QDesktopServices.openUrl(QUrl.fromLocalFile(self._states_dirs[0]))
