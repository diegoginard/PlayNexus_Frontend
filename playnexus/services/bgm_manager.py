"""
Gestor jerárquico de Música de Fondo (BGM) estilo consola moderna (BigBox / ES-DE).

Jerarquía de resolución automática al confirmar juego o cambiar de lista:
1. Música por Juego: `<music_path>/<rom_name>.(mp3|ogg|flac|wav|m4a)` (o `<title>.*`).
2. Música por Lista / Sistema:
   - Si `music_path` apunta a un archivo de audio: bucle continuo en todo el sistema.
   - Si `music_path` apunta a una carpeta con pistas generales (`bgm.*`, `theme.*`, `system.*`
     o lista de reproducción en la carpeta): reproducción continua/aleatoria sin reiniciarse
     al desplazarse entre juegos del mismo sistema.
3. Música Ambiental del Layout: `Layouts/<Layout>/sounds/bgm/` o `sounds/bgm.*` si existe.
4. Música Ambiental Global: ruta configurada en `audio_bgm_global_path` o carpeta `sounds/bgm/`.

Incluye crossfade/rampa suave de volumen, Auto-Ducking configurable cuando suena
un Video Snap con audio, y pausa automática al iniciar un emulador o salvapantallas.
"""
from __future__ import annotations

import os
import random
from pathlib import Path
from typing import Any

from PySide6.QtCore import QObject, QTimer, QUrl
from PySide6.QtMultimedia import QAudioOutput, QMediaPlayer

from playnexus.db import APP_DIR

AUDIO_EXTS: tuple[str, ...] = (".mp3", ".ogg", ".flac", ".wav", ".m4a", ".aac", ".opus")
_SYSTEM_RESERVED_STEMS: frozenset[str] = frozenset({"bgm", "theme", "system", "menu", "ambient", "default"})


def get_default_global_bgm_dir() -> Path:
    d = APP_DIR / "sounds" / "bgm"
    d.mkdir(parents=True, exist_ok=True)
    return d


def _list_audio_files(folder: Path) -> list[str]:
    if not folder.is_dir():
        return []
    out: list[str] = []
    try:
        for entry in sorted(folder.iterdir(), key=lambda p: p.name.lower()):
            if entry.is_file() and entry.suffix.lower() in AUDIO_EXTS:
                out.append(str(entry))
    except OSError:
        pass
    return out


def _find_matching_audio_in_dir(folder: Path, stems: list[str]) -> str:
    if not folder.is_dir() or not stems:
        return ""
    wanted = [s.strip().lower() for s in stems if s and s.strip()]
    if not wanted:
        return ""
    try:
        by_stem: dict[str, str] = {}
        for entry in folder.iterdir():
            if entry.is_file() and entry.suffix.lower() in AUDIO_EXTS:
                st = entry.stem.lower()
                if st not in by_stem:
                    by_stem[st] = str(entry)
        for w in wanted:
            if w in by_stem:
                return by_stem[w]
    except OSError:
        pass
    return ""


class BgmManager(QObject):
    """Controlador singleton de música de fondo con rampa suave y auto-ducking."""

    def __init__(self, parent: QObject | None = None):
        super().__init__(parent)
        self._player: QMediaPlayer | None = None
        self._audio: QAudioOutput | None = None

        self._db = None
        self._muted: bool = False
        self._emulator_running: bool = False
        self._paused_external: bool = False
        self._video_audio_active: bool = False

        self._active_scope_key: tuple[str, str] | None = None
        self._playlist: list[str] = []
        self._playlist_idx: int = 0
        self._current_track: str = ""

        self._current_vol: float = 0.0
        self._target_vol: float = 0.0
        self._fade_timer = QTimer(self)
        self._fade_timer.setInterval(35)
        self._fade_timer.timeout.connect(self._on_fade_tick)

    def _ensure_player(self) -> None:
        if self._player is not None:
            return
        self._audio = QAudioOutput(self)
        self._audio.setVolume(0.0)
        self._player = QMediaPlayer(self)
        self._player.setAudioOutput(self._audio)
        self._player.mediaStatusChanged.connect(self._on_media_status_changed)

    # ------------------------------------------------------------------
    # Lectura de Preferencias
    # ------------------------------------------------------------------
    def _is_enabled(self) -> bool:
        if self._db is None:
            return True
        try:
            return str(self._db.get_setting("audio_bgm_enabled", "true")).strip().lower() in ("true", "1", "yes")
        except Exception:
            return True

    def _base_volume(self) -> float:
        if self._db is None:
            return 0.45
        try:
            v = int(float(self._db.get_setting("audio_bgm_volume", "45") or 45))
            return max(0.0, min(1.0, v / 100.0))
        except Exception:
            return 0.45

    def _duck_factor(self) -> float:
        if self._db is None:
            return 0.22
        try:
            en = str(self._db.get_setting("audio_bgm_ducking", "true")).strip().lower() in ("true", "1", "yes")
            if not en:
                return 1.0
            pct = int(float(self._db.get_setting("audio_bgm_duck_percent", "22") or 22))
            return max(0.0, min(1.0, pct / 100.0))
        except Exception:
            return 0.22

    def _compute_target_volume(self) -> float:
        if (
            not self._is_enabled()
            or self._muted
            or self._emulator_running
            or self._paused_external
            or not self._current_track
        ):
            return 0.0
        vol = self._base_volume()
        if self._video_audio_active:
            vol *= self._duck_factor()
        return max(0.0, min(1.0, vol))

    def _refresh_volume_target(self, instant: bool = False) -> None:
        self._target_vol = self._compute_target_volume()
        if instant:
            self._current_vol = self._target_vol
            if self._audio is not None:
                try:
                    self._audio.setMuted(self._current_vol <= 0.001)
                    self._audio.setVolume(self._current_vol)
                except Exception:
                    pass
            return
        if not self._fade_timer.isActive():
            self._fade_timer.start()

    def _on_fade_tick(self) -> None:
        diff = self._target_vol - self._current_vol
        if abs(diff) <= 0.012:
            self._current_vol = self._target_vol
            self._fade_timer.stop()
        else:
            step = 0.045 if diff < 0 else 0.030
            self._current_vol += max(-step, min(step, diff * 0.28))

        if self._audio is not None:
            try:
                self._audio.setMuted(self._current_vol <= 0.001)
                self._audio.setVolume(max(0.0, min(1.0, self._current_vol)))
            except Exception:
                pass

        if self._current_vol <= 0.001 and self._target_vol <= 0.001:
            if (self._emulator_running or self._paused_external or not self._is_enabled()) and self._player is not None:
                try:
                    if self._player.playbackState() == QMediaPlayer.PlaybackState.PlayingState:
                        self._player.pause()
                except Exception:
                    pass

    # ------------------------------------------------------------------
    # Resolución Jerárquica de Pistas BGM
    # ------------------------------------------------------------------
    def _resolve_scope_and_tracks(
        self,
        list_row: dict | None,
        game: dict | None,
        layout_dir: Path | str | None = None,
        known_rom_stems: set[str] | None = None,
    ) -> tuple[tuple[str, str] | None, list[str]]:
        # 1 & 2. Ruta BGM de la lista (o lista origen en colecciones combinadas)
        music_paths: list[str] = []
        if game and self._db is not None and game.get("origin_list_id"):
            try:
                orig = self._db.get_list(int(game["origin_list_id"]))
                if orig and orig.get("music_path"):
                    music_paths.append(str(orig["music_path"]).strip())
            except Exception:
                pass
        if list_row and list_row.get("music_path"):
            mp = str(list_row["music_path"]).strip()
            if mp and mp not in music_paths:
                music_paths.append(mp)

        game_stems: list[str] = []
        if game:
            for k in ("rom_name", "title", "name", "platform"):
                v = str(game.get(k) or "").strip()
                if v and v not in game_stems:
                    game_stems.append(v)

        # Prioridad 1: Pista específica del juego/ítem seleccionado
        for raw_mp in music_paths:
            p = Path(raw_mp)
            if p.is_dir() and game_stems:
                hit = _find_matching_audio_in_dir(p, game_stems)
                if hit:
                    norm_hit = os.path.normcase(os.path.abspath(hit))
                    return ("game", norm_hit), [hit]

        # Prioridad 2: Pista o playlist del sistema / lista
        for raw_mp in music_paths:
            p = Path(raw_mp)
            if p.is_file() and p.suffix.lower() in AUDIO_EXTS:
                norm_f = os.path.normcase(os.path.abspath(str(p)))
                return ("list_file", norm_f), [str(p)]
            if p.is_dir():
                norm_d = os.path.normcase(os.path.abspath(str(p)))
                # Subcarpeta explícita playlist/ o bgm/
                for sub_name in ("bgm", "playlist"):
                    sub_tracks = _list_audio_files(p / sub_name)
                    if sub_tracks:
                        return ("list_dir", f"{norm_d}/{sub_name}"), sub_tracks
                # Archivos reservados de sistema (bgm.mp3, theme.ogg, system.mp3...)
                sys_hit = _find_matching_audio_in_dir(p, list(_SYSTEM_RESERVED_STEMS))
                if sys_hit:
                    return ("list_sys", os.path.normcase(os.path.abspath(sys_hit))), [sys_hit]
                all_tracks = _list_audio_files(p)
                if all_tracks:
                    if known_rom_stems:
                        general = [t for t in all_tracks if Path(t).stem.lower() not in known_rom_stems]
                        if general:
                            return ("list_dir", norm_d), general
                    else:
                        return ("list_dir", norm_d), all_tracks

        # Prioridad 3: BGM local del Layout si existe `Layouts/<Theme>/sounds/bgm/` o `bgm.<ext>`
        if layout_dir:
            ld = Path(layout_dir)
            if ld.is_dir():
                sdir = ld / "sounds"
                if sdir.is_dir():
                    l_sub = _list_audio_files(sdir / "bgm")
                    if l_sub:
                        return ("layout_dir", os.path.normcase(os.path.abspath(str(sdir / "bgm")))), l_sub
                    l_hit = _find_matching_audio_in_dir(sdir, ["bgm", "ambient"])
                    if l_hit:
                        return ("layout_file", os.path.normcase(os.path.abspath(l_hit))), [l_hit]

        # Prioridad 4: BGM Ambiental Global
        global_raw = ""
        if self._db is not None:
            try:
                global_raw = str(self._db.get_setting("audio_bgm_global_path", "") or "").strip()
            except Exception:
                global_raw = ""
        candidates = [Path(global_raw)] if global_raw else []
        def_bgm_dir = APP_DIR / "sounds" / "bgm"
        if def_bgm_dir.is_dir():
            candidates.append(def_bgm_dir)
        for gp in candidates:
            if gp.is_file() and gp.suffix.lower() in AUDIO_EXTS:
                return ("global_file", os.path.normcase(os.path.abspath(str(gp)))), [str(gp)]
            if gp.is_dir():
                g_tracks = _list_audio_files(gp)
                if g_tracks:
                    return ("global_dir", os.path.normcase(os.path.abspath(str(gp)))), g_tracks

        return None, []

    def update_context(
        self,
        db=None,
        list_row: dict | None = None,
        game: dict | None = None,
        layout_dir: Path | str | None = None,
        muted: bool | None = None,
        known_rom_stems: set[str] | None = None,
    ) -> None:
        """Actualiza la pista/playlist BGM según la lista y el juego confirmados."""
        if db is not None:
            self._db = db
        if muted is not None:
            self._muted = bool(muted)

        if not self._is_enabled():
            self.stop()
            return

        scope, tracks = self._resolve_scope_and_tracks(
            list_row=list_row,
            game=game,
            layout_dir=layout_dir,
            known_rom_stems=known_rom_stems,
        )
        if not scope or not tracks:
            self._active_scope_key = None
            self._playlist = []
            self._current_track = ""
            self._refresh_volume_target()
            if self._player is not None:
                try:
                    self._player.stop()
                except Exception:
                    pass
            return

        # Si seguimos en la misma playlist de sistema/global, NO reiniciar la canción en curso
        if scope == self._active_scope_key and self._current_track and os.path.isfile(self._current_track):
            self._ensure_player()
            if (
                not self._emulator_running
                and not self._paused_external
                and not self._muted
                and self._player is not None
                and self._player.playbackState() != QMediaPlayer.PlaybackState.PlayingState
            ):
                try:
                    self._player.play()
                except Exception:
                    pass
            self._refresh_volume_target()
            return

        self._active_scope_key = scope
        self._playlist = list(tracks)
        if len(self._playlist) > 1:
            random.shuffle(self._playlist)
        self._playlist_idx = 0
        self._start_track(self._playlist[0], loop_single=(len(self._playlist) == 1))

    def _start_track(self, track_path: str, loop_single: bool) -> None:
        if not track_path or not os.path.isfile(track_path):
            return
        self._ensure_player()
        self._current_track = track_path
        if self._player is None:
            return
        try:
            self._player.setLoops(
                QMediaPlayer.Loops.Infinite if loop_single else QMediaPlayer.Loops.Once
            )
            self._player.setSource(QUrl.fromLocalFile(track_path))
            self._current_vol = min(self._current_vol, 0.08)
            if self._audio is not None:
                self._audio.setVolume(self._current_vol)
            if not self._emulator_running and not self._paused_external and not self._muted:
                self._player.play()
            self._refresh_volume_target()
        except Exception:
            pass

    def _on_media_status_changed(self, status) -> None:
        if status == QMediaPlayer.MediaStatus.EndOfMedia and len(self._playlist) > 1:
            self._playlist_idx = (self._playlist_idx + 1) % len(self._playlist)
            self._start_track(self._playlist[self._playlist_idx], loop_single=False)

    # ------------------------------------------------------------------
    # Control de Estado (Auto-Ducking, Mute, Emulador, Ventana)
    # ------------------------------------------------------------------
    def set_video_snap_audio_active(self, active: bool) -> None:
        new_val = bool(active)
        if self._video_audio_active != new_val:
            self._video_audio_active = new_val
            self._refresh_volume_target()

    def set_muted(self, muted: bool) -> None:
        self._muted = bool(muted)
        if not self._muted and self._current_track and not self._emulator_running and not self._paused_external:
            self._ensure_player()
            if self._player is not None and self._player.playbackState() != QMediaPlayer.PlaybackState.PlayingState:
                try:
                    self._player.play()
                except Exception:
                    pass
        self._refresh_volume_target()

    def set_emulator_running(self, running: bool) -> None:
        self._emulator_running = bool(running)
        if self._emulator_running:
            self._refresh_volume_target(instant=True)
            if self._player is not None:
                try:
                    self._player.pause()
                except Exception:
                    pass
        else:
            if self._current_track and not self._paused_external and not self._muted and self._is_enabled():
                self._ensure_player()
                if self._player is not None and self._player.playbackState() != QMediaPlayer.PlaybackState.PlayingState:
                    try:
                        self._player.play()
                    except Exception:
                        pass
            self._refresh_volume_target()

    def pause(self) -> None:
        self._paused_external = True
        self._refresh_volume_target(instant=True)
        if self._player is not None:
            try:
                self._player.pause()
            except Exception:
                pass

    def resume(self) -> None:
        self._paused_external = False
        if self._current_track and not self._emulator_running and not self._muted and self._is_enabled():
            self._ensure_player()
            if self._player is not None and self._player.playbackState() != QMediaPlayer.PlaybackState.PlayingState:
                try:
                    self._player.play()
                except Exception:
                    pass
        self._refresh_volume_target()

    def stop(self) -> None:
        self._active_scope_key = None
        self._playlist = []
        self._current_track = ""
        self._video_audio_active = False
        self._refresh_volume_target(instant=True)
        if self._player is not None:
            try:
                self._player.stop()
                self._player.setSource(QUrl())
            except Exception:
                pass

    def reload_settings(self, db=None) -> None:
        if db is not None:
            self._db = db
        if not self._is_enabled():
            self.stop()
        else:
            self._refresh_volume_target()


_BGM_MANAGER: BgmManager | None = None


def get_bgm_manager() -> BgmManager:
    global _BGM_MANAGER
    if _BGM_MANAGER is None:
        _BGM_MANAGER = BgmManager()
    return _BGM_MANAGER
