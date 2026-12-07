"""Adaptadores de integración por emulador para RetroAchievements Runtime."""

from __future__ import annotations

from abc import ABC, abstractmethod
from dataclasses import dataclass
from typing import Optional

from playnexus.services.ra_compatibility import detect_emulator_key


@dataclass
class RAUnlockEvent:
    achievement_id: int
    title: str = ""
    description: str = ""
    points: int = 0
    badge_url: str = ""
    hardcore: bool = False
    unlocked_at: str = ""


class RAEmulatorAdapter(ABC):
    """Contrato común para adaptadores de emuladores compatibles con RA."""

    emulator_key: str = "base"

    @abstractmethod
    def prepare_launch(
        self,
        cmd: list[str],
        env: Optional[dict[str, str]],
        game: dict,
        ra_username: str,
    ) -> tuple[list[str], Optional[dict[str, str]]]:
        """Prepara argumentos o entorno sin alterar la configuración del usuario."""

    @abstractmethod
    def poll_unlocks(self) -> list[RAUnlockEvent]:
        """Consulta desbloqueos detectados durante la ejecución."""

    @abstractmethod
    def stop(self) -> None:
        """Libera recursos del adaptador al cerrar el emulador."""


class RetroArchAdapter(RAEmulatorAdapter):
    """Adaptador para RetroArch (rcheevos nativo)."""

    emulator_key = "retroarch"

    def __init__(self) -> None:
        self._active = False

    def prepare_launch(
        self,
        cmd: list[str],
        env: Optional[dict[str, str]],
        game: dict,
        ra_username: str,
    ) -> tuple[list[str], Optional[dict[str, str]]]:
        self._active = True
        return list(cmd), env

    def poll_unlocks(self) -> list[RAUnlockEvent]:
        return []

    def stop(self) -> None:
        self._active = False


def get_adapter_for_emulator(emulator_name: str = "", exe_path: str = "") -> Optional[RAEmulatorAdapter]:
    """Devuelve el adaptador correspondiente si el emulador soporta runtime RA."""
    key = detect_emulator_key(emulator_name, exe_path)
    if key == "retroarch":
        return RetroArchAdapter()
    return None
