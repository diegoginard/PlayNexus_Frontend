"""Diálogo de instalación bajo demanda de FFmpeg para PlayNexus."""

from __future__ import annotations

import threading
from pathlib import Path
from typing import Optional

from PySide6.QtCore import Qt, QThread, Signal
from PySide6.QtWidgets import (
    QDialog,
    QHBoxLayout,
    QLabel,
    QMessageBox,
    QProgressBar,
    QPushButton,
    QVBoxLayout,
    QWidget,
)

from playnexus.services.ffmpeg_installer import (
    FFMPEG_SIZE_LABEL,
    FFMPEG_URL,
    FFMPEG_VERSION,
    download_ffmpeg,
    find_ffmpeg,
    get_local_ffmpeg_path,
)
from playnexus.i18n import tr


class _FFmpegDownloadWorker(QThread):
    progress = Signal(int, int)
    succeeded = Signal(str)
    failed = Signal(str)

    def __init__(self, dest_path: Path):
        super().__init__()
        self.dest_path = dest_path
        self.cancel_event = threading.Event()

    def run(self) -> None:
        try:
            out = download_ffmpeg(
                dest_path=self.dest_path,
                progress_cb=lambda dl, tot: self.progress.emit(dl, tot),
                cancel_event=self.cancel_event,
            )
            self.succeeded.emit(str(out))
        except InterruptedError:
            self.failed.emit("CANCELLED")
        except Exception as exc:
            self.failed.emit(str(exc))


class FFmpegInstallDialog(QDialog):
    """Diálogo estilo instalador bajo demanda para descargar FFmpeg."""

    def __init__(self, parent: Optional[QWidget] = None):
        super().__init__(parent)
        self.setWindowTitle(tr("ffmpeg.dlg.title", "Instalar FFmpeg"))
        self.setMinimumSize(540, 310)
        self.installed_path: Optional[Path] = None
        self._worker: Optional[_FFmpegDownloadWorker] = None

        dest_dir = str(get_local_ffmpeg_path().parent)

        lay = QVBoxLayout(self)
        lay.setContentsMargins(20, 18, 20, 18)
        lay.setSpacing(12)

        lbl_head = QLabel(tr("ffmpeg.dlg.heading", "FFmpeg es necesario para procesar video y audio"))
        lbl_head.setStyleSheet("font-size: 16px; font-weight: 700;")
        lay.addWidget(lbl_head)

        lbl_body = QLabel(
            tr(
                "ffmpeg.dlg.body",
                "PlayNexus puede descargar FFmpeg {version} ({size}) desde GitHub. "
                "El archivo se verifica antes de usarse y se guardará en:\n{dest}",
                version=FFMPEG_VERSION,
                size=FFMPEG_SIZE_LABEL,
                dest=dest_dir,
            )
        )
        lbl_body.setWordWrap(True)
        lay.addWidget(lbl_body)

        lbl_url = QLabel(FFMPEG_URL)
        lbl_url.setStyleSheet("color: #94a3b8; font-size: 11px;")
        lbl_url.setTextInteractionFlags(Qt.TextInteractionFlag.TextSelectableByMouse)
        lay.addWidget(lbl_url)

        lbl_license = QLabel(
            tr(
                "ffmpeg.dlg.license",
                "FFmpeg es software libre bajo licencia LGPL/GPL. PlayNexus no lo incluye en el "
                "instalador para mantener el paquete liviano; se descarga directo desde la release oficial.",
            )
        )
        lbl_license.setWordWrap(True)
        lbl_license.setStyleSheet("color: #94a3b8; font-size: 11px;")
        lay.addWidget(lbl_license)

        self.progress_bar = QProgressBar()
        self.progress_bar.setVisible(False)
        self.progress_bar.setRange(0, 100)
        lay.addWidget(self.progress_bar)

        self.lbl_status = QLabel("")
        self.lbl_status.setVisible(False)
        self.lbl_status.setStyleSheet("color: #38bdf8; font-size: 12px;")
        lay.addWidget(self.lbl_status)

        btn_row = QHBoxLayout()
        btn_row.addStretch(1)
        self.btn_cancel = QPushButton(tr("common.cancel", "Cancelar"))
        self.btn_cancel.clicked.connect(self._on_cancel)
        self.btn_download = QPushButton(tr("ffmpeg.dlg.btn_download", "Descargar FFmpeg"))
        self.btn_download.setDefault(True)
        self.btn_download.setStyleSheet(
            "QPushButton { background-color: #38bdf8; color: #0f172a; font-weight: 700; padding: 7px 16px; border-radius: 6px; }"
            "QPushButton:hover { background-color: #7dd3fc; }"
        )
        self.btn_download.clicked.connect(self._on_start_download)
        btn_row.addWidget(self.btn_cancel)
        btn_row.addWidget(self.btn_download)
        lay.addLayout(btn_row)

    def _on_start_download(self) -> None:
        self.btn_download.setEnabled(False)
        self.progress_bar.setVisible(True)
        self.progress_bar.setValue(0)
        self.lbl_status.setVisible(True)
        self.lbl_status.setText(tr("ffmpeg.dlg.downloading", "Conectando con GitHub..."))

        self._worker = _FFmpegDownloadWorker(get_local_ffmpeg_path())
        self._worker.progress.connect(self._on_progress)
        self._worker.succeeded.connect(self._on_succeeded)
        self._worker.failed.connect(self._on_failed)
        self._worker.start()

    def _on_progress(self, downloaded: int, total: int) -> None:
        dl_mb = downloaded / (1024.0 * 1024.0)
        if total > 0:
            tot_mb = total / (1024.0 * 1024.0)
            pct = int(min(100, (downloaded * 100) // total))
            self.progress_bar.setRange(0, 100)
            self.progress_bar.setValue(pct)
            self.lbl_status.setText(f"{dl_mb:.1f} / {tot_mb:.1f} MiB ({pct}%)")
        else:
            self.progress_bar.setRange(0, 0)
            self.lbl_status.setText(f"{dl_mb:.1f} MiB...")

    def _on_succeeded(self, path_str: str) -> None:
        self.installed_path = Path(path_str)
        self.accept()

    def _on_failed(self, err: str) -> None:
        self.btn_download.setEnabled(True)
        self.progress_bar.setVisible(False)
        self.lbl_status.setVisible(False)
        if err == "CANCELLED":
            self.reject()
            return
        QMessageBox.warning(
            self,
            tr("ffmpeg.dlg.title", "Instalar FFmpeg"),
            tr("ffmpeg.dlg.error", "No se pudo descargar FFmpeg:\n{error}", error=err),
        )

    def _on_cancel(self) -> None:
        if self._worker and self._worker.isRunning():
            self._worker.cancel_event.set()
            self.btn_cancel.setEnabled(False)
            self.lbl_status.setText(tr("ffmpeg.dlg.cancelling", "Cancelando..."))
        else:
            self.reject()


def ensure_ffmpeg_installed(parent: Optional[QWidget] = None) -> Optional[Path]:
    """Devuelve la ruta a FFmpeg o abre el diálogo para descargarlo bajo demanda."""
    existing = find_ffmpeg()
    if existing is not None:
        return existing
    dlg = FFmpegInstallDialog(parent)
    if dlg.exec() == QDialog.DialogCode.Accepted:
        return dlg.installed_path
    return None
