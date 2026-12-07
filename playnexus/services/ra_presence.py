"""Rich Presence para RetroAchievements en PlayNexus.

Muestra el estado real proporcionado por el emulador cuando existe;
si no hay información de Rich Presence, muestra únicamente el nombre
del juego y el estado de sesión sin simular estados ficticios.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Optional


@dataclass
class RARichPresenceState:
    game_title: str
    session_active: bool
    emulator_name: str = ""
    rich_presence_text: str = ""

    def format_status(self) -> str:
        if not self.session_active:
            return f"{self.game_title} — Sesión finalizada"
        if self.rich_presence_text.strip():
            return f"{self.game_title} — {self.rich_presence_text.strip()}"
        emu = f" ({self.emulator_name})" if self.emulator_name else ""
        return f"{self.game_title}{emu} — Jugando"
