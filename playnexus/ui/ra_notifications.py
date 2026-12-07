"""Notificaciones HUD para desbloqueos de RetroAchievements en PlayNexus.

Muestra toasts TOPMOST sin robar foco al emulador activo, con cola de eventos,
animación de entrada/salida, insignia, puntos y modalidad (Hardcore / Normal).
"""

from __future__ import annotations

import threading
import urllib.request
from collections import deque
from dataclasses import dataclass
from typing import Optional

from PySide6.QtCore import QEasingCurve, QObject, QPropertyAnimation, QRect, Qt, QTimer, Signal
from PySide6.QtGui import QGuiApplication, QPixmap
from PySide6.QtWidgets import QHBoxLayout, QLabel, QVBoxLayout, QWidget

from playnexus.services.ra_events import RA_EVENT_BUS, RAUnlockDetected


@dataclass
class RANotificationConfig:
    enabled: bool = True
    position: str = "top_right"  # top_right | top_left | bottom_right | bottom_left
    duration_ms: int = 4500
    play_sound: bool = True


class RANotificationToast(QWidget):
    """Ventana HUD flotante que no roba foco al emulador."""

    def __init__(self, event: RAUnlockDetected, config: RANotificationConfig, parent: Optional[QWidget] = None):
        super().__init__(parent)
        self.setWindowFlags(
            Qt.WindowType.FramelessWindowHint
            | Qt.WindowType.WindowStaysOnTopHint
            | Qt.WindowType.Tool
            | Qt.WindowType.WindowDoesNotAcceptFocus
        )
        self.setAttribute(Qt.WidgetAttribute.WA_TranslucentBackground, True)
        self.setAttribute(Qt.WidgetAttribute.WA_ShowWithoutActivating, True)
        self.setFixedWidth(360)

        card = QWidget(self)
        card.setObjectName("ra_toast_card")
        border_col = "#facc15" if event.hardcore else "#38bdf8"
        card.setStyleSheet(
            f"#ra_toast_card {{ background-color: rgba(15, 23, 42, 238); "
            f"border: 2px solid {border_col}; border-radius: 10px; }}"
        )

        root = QVBoxLayout(self)
        root.setContentsMargins(0, 0, 0, 0)
        root.addWidget(card)

        lay = QHBoxLayout(card)
        lay.setContentsMargins(12, 10, 12, 10)
        lay.setSpacing(10)

        self.lbl_badge = QLabel("🏆")
        self.lbl_badge.setFixedSize(48, 48)
        self.lbl_badge.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self.lbl_badge.setStyleSheet("font-size: 26px; background: rgba(30, 41, 59, 180); border-radius: 6px;")
        lay.addWidget(self.lbl_badge)

        text_col = QVBoxLayout()
        text_col.setSpacing(2)

        mode_txt = "HARDCORE" if event.hardcore else "NORMAL"
        lbl_top = QLabel(f"<b>{event.title}</b>  ·  +{event.points} pts  [{mode_txt}]")
        lbl_top.setStyleSheet(f"color: {border_col}; font-size: 12px;")
        lbl_top.setWordWrap(True)
        text_col.addWidget(lbl_top)

        if event.description:
            lbl_desc = QLabel(event.description)
            lbl_desc.setStyleSheet("color: #e2e8f0; font-size: 11px;")
            lbl_desc.setWordWrap(True)
            text_col.addWidget(lbl_desc)

        lay.addLayout(text_col, 1)

        self._place_on_screen(config.position)
        self._fade_anim = QPropertyAnimation(self, b"windowOpacity", self)
        self._fade_anim.setDuration(220)
        self._fade_anim.setEasingCurve(QEasingCurve.Type.OutCubic)

        if event.badge_url:
            self._load_badge_async(event.badge_url)

    def _place_on_screen(self, position: str) -> None:
        self.adjustSize()
        screen = QGuiApplication.primaryScreen()
        geo: QRect = screen.availableGeometry() if screen else QRect(0, 0, 1920, 1080)
        margin = 20
        w, h = self.width(), self.sizeHint().height()
        if position == "top_left":
            x, y = geo.left() + margin, geo.top() + margin
        elif position == "bottom_left":
            x, y = geo.left() + margin, geo.bottom() - h - margin
        elif position == "bottom_right":
            x, y = geo.right() - w - margin, geo.bottom() - h - margin
        else:  # top_right
            x, y = geo.right() - w - margin, geo.top() + margin
        self.move(x, y)

    def _load_badge_async(self, url: str) -> None:
        def _fetch():
            try:
                req = urllib.request.Request(url, headers={"User-Agent": "PlayNexus-Frontend"})
                with urllib.request.urlopen(req, timeout=5) as resp:
                    data = resp.read()
                pm = QPixmap()
                if pm.loadFromData(data):
                    QTimer.singleShot(0, lambda: self.lbl_badge.setPixmap(
                        pm.scaled(44, 44, Qt.AspectRatioMode.KeepAspectRatio, Qt.TransformationMode.SmoothTransformation)
                    ))
            except Exception:
                pass
        threading.Thread(target=_fetch, daemon=True).start()

    def show_animated(self) -> None:
        self.setWindowOpacity(0.0)
        self.show()
        self._fade_anim.stop()
        self._fade_anim.setStartValue(0.0)
        self._fade_anim.setEndValue(1.0)
        self._fade_anim.start()


class RANotificationManager(QObject):
    """Gestor global con cola de eventos para notificaciones RetroAchievements."""

    _event_received = Signal(object)
    _instance: Optional["RANotificationManager"] = None

    @classmethod
    def instance(cls) -> "RANotificationManager":
        if cls._instance is None:
            cls._instance = cls()
        return cls._instance

    def __init__(self, parent: Optional[QObject] = None):
        super().__init__(parent)
        self.config = RANotificationConfig()
        self._queue: deque[RAUnlockDetected] = deque()
        self._active_toast: Optional[RANotificationToast] = None
        self._event_received.connect(self._enqueue_on_main_thread)
        RA_EVENT_BUS.subscribe(self._on_bus_event)

    def _on_bus_event(self, event: object) -> None:
        if isinstance(event, RAUnlockDetected):
            self._event_received.emit(event)

    def _enqueue_on_main_thread(self, event: RAUnlockDetected) -> None:
        if not self.config.enabled:
            return
        self._queue.append(event)
        if self._active_toast is None:
            self._show_next()

    def _show_next(self) -> None:
        if not self._queue:
            self._active_toast = None
            return
        ev = self._queue.popleft()
        toast = RANotificationToast(ev, self.config)
        self._active_toast = toast
        toast.show_animated()
        QTimer.singleShot(max(1200, int(self.config.duration_ms)), self._close_current)

    def _close_current(self) -> None:
        if self._active_toast is not None:
            self._active_toast.close()
            self._active_toast.deleteLater()
            self._active_toast = None
        self._show_next()
