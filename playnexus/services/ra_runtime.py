"""RetroAchievements Runtime Service para PlayNexus.

Gestiona el ciclo de vida de una sesión de logros durante la ejecución
de un emulador compatible, evitando duplicados y sincronizando al finalizar.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Callable, Optional

from playnexus.services.ra_compatibility import RACompatibilityReport, evaluate_ra_compatibility
from playnexus.services.ra_emulator_adapter import RAEmulatorAdapter, RAUnlockEvent, get_adapter_for_emulator
from playnexus.services.retroachievements import RetroAchievementsClient, load_ra_config


@dataclass
class RARuntimeSession:
    db: object
    game: dict
    emulator_name: str = ""
    exe_path: str = ""
    ra_game_id: int = 0
    adapter: Optional[RAEmulatorAdapter] = None
    compatibility: Optional[RACompatibilityReport] = None
    active: bool = False
    unlocked_ids: set[int] = field(default_factory=set)
    pending_sync: list[RAUnlockEvent] = field(default_factory=list)
    on_unlock: Optional[Callable[[RAUnlockEvent], None]] = None

    def start(self, cmd: list[str], env: Optional[dict[str, str]] = None) -> tuple[list[str], Optional[dict[str, str]]]:
        """Evalúa compatibilidad e inicializa la sesión si corresponde."""
        self.compatibility = evaluate_ra_compatibility(
            ra_game_id=self.ra_game_id,
            has_catalog=self.ra_game_id > 0,
            emulator_name=self.emulator_name,
            exe_path=self.exe_path,
        )
        if not self.compatibility.runtime_compatible:
            return list(cmd), env

        cfg = load_ra_config(self.db)
        if not cfg.is_configured:
            return list(cmd), env

        self.adapter = get_adapter_for_emulator(self.emulator_name, self.exe_path)
        if self.adapter is None:
            return list(cmd), env

        self.active = True
        return self.adapter.prepare_launch(cmd, env, self.game, cfg.username)

    def poll(self) -> list[RAUnlockEvent]:
        """Recoge nuevos desbloqueos sin duplicar IDs."""
        if not self.active or self.adapter is None:
            return []
        new_events: list[RAUnlockEvent] = []
        for ev in self.adapter.poll_unlocks():
            if ev.achievement_id in self.unlocked_ids:
                continue
            self.unlocked_ids.add(ev.achievement_id)
            self.pending_sync.append(ev)
            new_events.append(ev)
            if self.on_unlock:
                self.on_unlock(ev)
        return new_events

    def end(self) -> None:
        """Finaliza la sesión y sincroniza el progreso real con RetroAchievements."""
        if self.adapter is not None:
            try:
                self.adapter.stop()
            except Exception:
                pass
        was_active = self.active
        self.active = False

        if not was_active or self.ra_game_id <= 0:
            return

        try:
            cfg = load_ra_config(self.db)
            if cfg.is_configured:
                client = RetroAchievementsClient()
                client.sync_game_progress(self.db, self.game.get("id"), self.ra_game_id, cfg=cfg)
                self.pending_sync.clear()
        except Exception:
            pass
