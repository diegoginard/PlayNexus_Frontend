"""RetroAchievements Runtime Service para PlayNexus.

Gestiona el ciclo de vida de una sesión de logros durante la ejecución
de un emulador compatible, evitando duplicados y sincronizando al finalizar.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Callable, Optional

from playnexus.services.ra_compatibility import RACompatibilityReport, evaluate_ra_compatibility
from playnexus.services.ra_emulator_adapter import RAEmulatorAdapter, RAUnlockEvent, get_adapter_for_emulator
from playnexus.services.ra_events import (
    RA_EVENT_BUS,
    RASessionEnded,
    RASessionStarted,
    RASyncError,
    RAUnlockDetected,
)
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

        if self.db is not None and hasattr(self.db, "get_setting"):
            if str(self.db.get_setting("ra_enabled", "1") or "1") == "0":
                return list(cmd), env

        cfg = load_ra_config(self.db)
        if not cfg.is_configured:
            return list(cmd), env

        self.adapter = get_adapter_for_emulator(self.emulator_name, self.exe_path)
        if self.adapter is None:
            return list(cmd), env

        if hasattr(self.adapter, "configure_session"):
            self.adapter.configure_session(self.ra_game_id, cfg.username, cfg.api_key)

        self.active = True
        out_cmd, out_env = self.adapter.prepare_launch(cmd, env, self.game, cfg.username)
        RA_EVENT_BUS.emit(
            RASessionStarted(
                game_id=int(self.game.get("id") or 0),
                ra_game_id=int(self.ra_game_id),
                emulator_name=self.emulator_name,
            )
        )
        return out_cmd, out_env

    def poll(self) -> list[RAUnlockEvent]:
        """Recoge nuevos desbloqueos sin duplicar IDs y emite eventos normalizados."""
        if not self.active or self.adapter is None:
            return []
        new_events: list[RAUnlockEvent] = []
        gid = int(self.game.get("id") or 0)
        try:
            polled = self.adapter.poll_unlocks()
        except Exception as exc:
            RA_EVENT_BUS.emit(RASyncError(game_id=gid, ra_game_id=int(self.ra_game_id), message=str(exc)))
            return []

        for ev in polled:
            if ev.achievement_id in self.unlocked_ids:
                continue
            self.unlocked_ids.add(ev.achievement_id)
            self.pending_sync.append(ev)
            new_events.append(ev)
            RA_EVENT_BUS.emit(
                RAUnlockDetected(
                    game_id=gid,
                    ra_game_id=int(self.ra_game_id),
                    achievement_id=ev.achievement_id,
                    title=ev.title,
                    description=ev.description,
                    points=ev.points,
                    badge_url=ev.badge_url,
                    hardcore=ev.hardcore,
                    unlocked_at=ev.unlocked_at,
                )
            )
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

        gid = int(self.game.get("id") or 0)
        try:
            cfg = load_ra_config(self.db)
            if cfg.is_configured:
                client = RetroAchievementsClient(self.db, config=cfg)
                client.sync_game_progress(gid, self.ra_game_id)
                self.pending_sync.clear()
        except Exception as exc:
            RA_EVENT_BUS.emit(RASyncError(game_id=gid, ra_game_id=int(self.ra_game_id), message=str(exc)))
        finally:
            RA_EVENT_BUS.emit(
                RASessionEnded(
                    game_id=gid,
                    ra_game_id=int(self.ra_game_id),
                    unlocked_count=len(self.unlocked_ids),
                )
            )
