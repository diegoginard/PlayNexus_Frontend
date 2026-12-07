"""Eventos normalizados y bus de eventos para RetroAchievements Runtime."""

from __future__ import annotations

import threading
from dataclasses import dataclass
from typing import Callable


@dataclass(frozen=True)
class RASessionStarted:
    game_id: int
    ra_game_id: int
    emulator_name: str
    hardcore: bool = False


@dataclass(frozen=True)
class RAUnlockDetected:
    game_id: int
    ra_game_id: int
    achievement_id: int
    title: str
    description: str
    points: int
    badge_url: str
    hardcore: bool
    unlocked_at: str


@dataclass(frozen=True)
class RASessionEnded:
    game_id: int
    ra_game_id: int
    unlocked_count: int


@dataclass(frozen=True)
class RASyncError:
    game_id: int
    ra_game_id: int
    message: str


class RAEventBus:
    """Bus thread-safe para distribuir eventos de RetroAchievements Runtime."""

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._listeners: list[Callable[[object], None]] = []

    def subscribe(self, callback: Callable[[object], None]) -> None:
        with self._lock:
            if callback not in self._listeners:
                self._listeners.append(callback)

    def unsubscribe(self, callback: Callable[[object], None]) -> None:
        with self._lock:
            if callback in self._listeners:
                self._listeners.remove(callback)

    def emit(self, event: object) -> None:
        with self._lock:
            listeners = list(self._listeners)
        for cb in listeners:
            try:
                cb(event)
            except Exception:
                pass


RA_EVENT_BUS = RAEventBus()
