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
    """Adaptador para RetroArch (rcheevos nativo).

    No altera retroarch.cfg; compara el progreso en servidor contra la línea
    base inicial de la sesión para detectar desbloqueos reales (Hardcore/Normal).
    """

    emulator_key = "retroarch"

    def __init__(self) -> None:
        self._active = False
        self._ra_game_id: int = 0
        self._username: str = ""
        self._api_key: str = ""
        self._baseline_ready = False
        self._known_unlocked: set[int] = set()

    def configure_session(self, ra_game_id: int, username: str, api_key: str) -> None:
        self._ra_game_id = int(ra_game_id or 0)
        self._username = str(username or "").strip()
        self._api_key = str(api_key or "").strip()
        self._baseline_ready = False
        self._known_unlocked.clear()

    def prepare_launch(
        self,
        cmd: list[str],
        env: Optional[dict[str, str]],
        game: dict,
        ra_username: str,
    ) -> tuple[list[str], Optional[dict[str, str]]]:
        self._active = True
        self._username = self._username or ra_username
        return list(cmd), env

    def poll_unlocks(self) -> list[RAUnlockEvent]:
        if not self._active or self._ra_game_id <= 0 or not self._username or not self._api_key:
            return []

        from playnexus.services.retroachievements import RAConfig, RetroAchievementsClient

        client = RetroAchievementsClient(None, config=RAConfig(username=self._username, api_key=self._api_key))
        info = client.fetch_game_info_and_user_progress(self._ra_game_id)
        achievements = (info or {}).get("Achievements") or {}
        if not isinstance(achievements, dict):
            return []

        if not self._baseline_ready:
            for aid_str, ach in achievements.items():
                if not isinstance(ach, dict):
                    continue
                if ach.get("DateEarned") or ach.get("DateEarnedHardcore"):
                    try:
                        self._known_unlocked.add(int(aid_str))
                    except (TypeError, ValueError):
                        pass
            self._baseline_ready = True
            return []

        events: list[RAUnlockEvent] = []
        for aid_str, ach in achievements.items():
            if not isinstance(ach, dict):
                continue
            date_hc = str(ach.get("DateEarnedHardcore") or "").strip()
            date_norm = str(ach.get("DateEarned") or "").strip()
            if not (date_hc or date_norm):
                continue
            try:
                aid = int(aid_str)
            except (TypeError, ValueError):
                continue
            if aid in self._known_unlocked:
                continue

            self._known_unlocked.add(aid)
            badge_name = str(ach.get("BadgeName") or "").strip()
            badge_url = f"https://media.retroachievements.org/Badge/{badge_name}.png" if badge_name else ""
            events.append(
                RAUnlockEvent(
                    achievement_id=aid,
                    title=str(ach.get("Title") or ""),
                    description=str(ach.get("Description") or ""),
                    points=int(ach.get("Points") or 0),
                    badge_url=badge_url,
                    hardcore=bool(date_hc),
                    unlocked_at=date_hc or date_norm,
                )
            )
        return events

    def stop(self) -> None:
        self._active = False


def get_adapter_for_emulator(emulator_name: str = "", exe_path: str = "") -> Optional[RAEmulatorAdapter]:
    """Devuelve el adaptador correspondiente si el emulador soporta runtime RA."""
    key = detect_emulator_key(emulator_name, exe_path)
    if key == "retroarch":
        return RetroArchAdapter()
    return None
