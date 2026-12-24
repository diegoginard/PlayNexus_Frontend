"""
Motor de Sound Packs configurables de PlayNexus (Global y por Lista/Sistema).

Características:
- Soporta 6 eventos de interfaz estilo consola moderna:
  `nav` (mover ruleta/lista), `select` (ejecutar/entrar), `back` (volver atrás),
  `letter` (salto alfabético/página), `favorite` (marcar favorito) y `menu` (menú rápido).
- Incluye 4 packs integrados sintetizados autónomamente en PCM 16-bit 44.1 kHz
  sin dependencias externas bajo `sounds/packs/<pack_id>/`:
    * `arcade_classic` — Microswitch arcade + chime clásico de moneda
    * `modern_console` — Ticks suaves armónicos estilo consola actual
    * `retro_16bit`    — Ondas chiptune 16-bit y arpegio 1-UP
    * `cyber_neon`     — Cristal FM sci-fi y barrido sintético
- Descubre automáticamente cualquier carpeta personalizada agregada por el usuario
  en `sounds/packs/<MiPack>/` con archivos `.wav`, `.mp3` u `.ogg`.
"""
from __future__ import annotations

import math
import os
import struct
import wave
from pathlib import Path
from typing import Any

from PySide6.QtCore import QObject, QUrl
from PySide6.QtMultimedia import QAudioOutput, QMediaPlayer, QSoundEffect

from playnexus.db import APP_DIR
from playnexus.i18n import tr

SOUND_EVENTS: tuple[str, ...] = ("nav", "select", "back", "letter", "favorite", "menu")
SOUND_FILE_EXTS: tuple[str, ...] = (".wav", ".mp3", ".ogg")

BUILTIN_PACK_META: dict[str, tuple[str, str]] = {
    "arcade_classic": ("audio.pack.arcade_classic", "🕹️ Arcade Classic"),
    "modern_console": ("audio.pack.modern_console", "🎮 Modern Console"),
    "retro_16bit": ("audio.pack.retro_16bit", "👾 Retro 16-Bit"),
    "cyber_neon": ("audio.pack.cyber_neon", "⚡ Cyber Neon"),
}

_SAMPLE_RATE = 44100
_SYNTH_INITIALIZED = False


def get_sound_packs_dir() -> Path:
    d = APP_DIR / "sounds" / "packs"
    d.mkdir(parents=True, exist_ok=True)
    return d


def _write_pcm16_wav(dest: Path, samples: list[float], sample_rate: int = _SAMPLE_RATE) -> None:
    dest.parent.mkdir(parents=True, exist_ok=True)
    buf = bytearray()
    pack_h = struct.Struct("<h").pack
    for s in samples:
        clamped = max(-1.0, min(1.0, float(s)))
        buf.extend(pack_h(int(clamped * 32767.0)))
    with wave.open(str(dest), "wb") as wf:
        wf.setnchannels(1)
        wf.setsampwidth(2)
        wf.setframerate(sample_rate)
        wf.writeframes(bytes(buf))


def _osc(phase: float, kind: str = "sine") -> float:
    if kind == "square":
        return 0.85 if math.sin(phase) >= 0.0 else -0.85
    if kind == "triangle":
        t = (phase / (2.0 * math.pi)) % 1.0
        return 4.0 * abs(t - 0.5) - 1.0
    if kind == "fm_glass":
        return math.sin(phase + 1.15 * math.sin(phase * 2.01))
    return math.sin(phase)


def _synth_tone_sequence(
    notes: list[tuple[float, float, float, str, float]],
    gain: float = 0.55,
) -> list[float]:
    """
    Genera una secuencia de notas/barridos:
    Cada tupla es `(f_start_hz, f_end_hz, duration_sec, wave_kind, decay_exp)`.
    """
    out: list[float] = []
    sr = float(_SAMPLE_RATE)
    for f0, f1, dur, kind, decay in notes:
        n = max(1, int(sr * dur))
        phase = 0.0
        attack_n = max(1, min(int(sr * 0.004), n // 4))
        for i in range(n):
            t = i / float(n)
            freq = f0 + (f1 - f0) * t
            phase += (2.0 * math.pi * freq) / sr
            atk = min(1.0, i / float(attack_n))
            env = atk * math.exp(-decay * t)
            val = _osc(phase, kind)
            if kind == "harmonic":
                val = 0.68 * math.sin(phase) + 0.22 * math.sin(phase * 2.0) + 0.10 * math.sin(phase * 3.0)
            out.append(val * env * gain)
    return out


def _synth_chord(freqs: list[float], dur: float, kind: str = "harmonic", decay: float = 4.2, gain: float = 0.50) -> list[float]:
    sr = float(_SAMPLE_RATE)
    n = max(1, int(sr * dur))
    attack_n = max(1, min(int(sr * 0.006), n // 5))
    out: list[float] = []
    inv = 1.0 / max(1, len(freqs))
    for i in range(n):
        t = i / float(n)
        sec = i / sr
        atk = min(1.0, i / float(attack_n))
        env = atk * math.exp(-decay * t)
        acc = 0.0
        for f in freqs:
            ph = 2.0 * math.pi * f * sec
            if kind == "harmonic":
                acc += 0.72 * math.sin(ph) + 0.28 * math.sin(ph * 2.0)
            else:
                acc += _osc(ph, kind)
        out.append(acc * inv * env * gain)
    return out


def ensure_builtin_sound_packs() -> None:
    """Sintetiza los 4 packs integrados en disco si aún no existen."""
    global _SYNTH_INITIALIZED
    if _SYNTH_INITIALIZED:
        return
    _SYNTH_INITIALIZED = True
    root = get_sound_packs_dir()

    specs: dict[str, dict[str, list[float]]] = {}

    # 1. Arcade Classic
    p_arc = root / "arcade_classic"
    if not all((p_arc / f"{ev}.wav").is_file() for ev in SOUND_EVENTS):
        specs["arcade_classic"] = {
            "nav": _synth_tone_sequence([(1150.0, 520.0, 0.032, "triangle", 5.5)], gain=0.48),
            "select": _synth_tone_sequence(
                [(987.77, 987.77, 0.065, "square", 2.2), (1318.51, 1318.51, 0.22, "square", 3.4)],
                gain=0.40,
            ),
            "back": _synth_tone_sequence(
                [(620.0, 340.0, 0.11, "triangle", 3.8)],
                gain=0.45,
            ),
            "letter": _synth_tone_sequence(
                [(780.0, 1180.0, 0.055, "triangle", 4.0)],
                gain=0.44,
            ),
            "favorite": _synth_tone_sequence(
                [
                    (523.25, 523.25, 0.055, "triangle", 2.0),
                    (659.25, 659.25, 0.055, "triangle", 2.0),
                    (783.99, 783.99, 0.055, "triangle", 2.0),
                    (1046.50, 1046.50, 0.16, "triangle", 3.2),
                ],
                gain=0.46,
            ),
            "menu": _synth_tone_sequence(
                [(540.0, 540.0, 0.045, "square", 2.8), (810.0, 810.0, 0.09, "square", 3.6)],
                gain=0.38,
            ),
        }

    # 2. Modern Console
    p_mod = root / "modern_console"
    if not all((p_mod / f"{ev}.wav").is_file() for ev in SOUND_EVENTS):
        specs["modern_console"] = {
            "nav": _synth_tone_sequence([(360.0, 210.0, 0.036, "harmonic", 6.2)], gain=0.52),
            "select": _synth_chord([440.0, 554.37, 659.25, 880.0], 0.24, kind="harmonic", decay=4.0, gain=0.56),
            "back": _synth_tone_sequence([(440.0, 293.66, 0.13, "harmonic", 4.5)], gain=0.48),
            "letter": _synth_tone_sequence([(520.0, 680.0, 0.055, "harmonic", 5.0)], gain=0.46),
            "favorite": (
                _synth_chord([587.33, 880.0], 0.08, kind="harmonic", decay=2.8, gain=0.48)
                + _synth_chord([740.0, 1174.66], 0.18, kind="harmonic", decay=3.8, gain=0.52)
            ),
            "menu": _synth_chord([392.0, 587.33, 783.99], 0.15, kind="harmonic", decay=4.4, gain=0.48),
        }

    # 3. Retro 16-Bit
    p_16 = root / "retro_16bit"
    if not all((p_16 / f"{ev}.wav").is_file() for ev in SOUND_EVENTS):
        specs["retro_16bit"] = {
            "nav": _synth_tone_sequence([(880.0, 880.0, 0.026, "square", 5.2)], gain=0.34),
            "select": _synth_tone_sequence(
                [
                    (659.25, 659.25, 0.045, "square", 1.8),
                    (783.99, 783.99, 0.045, "square", 1.8),
                    (1318.51, 1318.51, 0.045, "square", 1.8),
                    (1046.50, 1046.50, 0.045, "square", 1.8),
                    (1174.66, 1174.66, 0.045, "square", 1.8),
                    (1567.98, 1567.98, 0.15, "square", 3.4),
                ],
                gain=0.34,
            ),
            "back": _synth_tone_sequence(
                [(587.33, 587.33, 0.045, "square", 2.2), (392.00, 392.00, 0.10, "square", 3.5)],
                gain=0.34,
            ),
            "letter": _synth_tone_sequence([(1046.50, 1396.91, 0.045, "square", 4.2)], gain=0.33),
            "favorite": _synth_tone_sequence(
                [
                    (659.25, 659.25, 0.05, "triangle", 1.8),
                    (987.77, 987.77, 0.05, "triangle", 1.8),
                    (1318.51, 1318.51, 0.16, "triangle", 3.0),
                ],
                gain=0.48,
            ),
            "menu": _synth_tone_sequence(
                [(659.25, 659.25, 0.04, "square", 2.4), (523.25, 523.25, 0.04, "square", 2.4), (659.25, 659.25, 0.08, "square", 3.2)],
                gain=0.34,
            ),
        }

    # 4. Cyber Neon
    p_cyb = root / "cyber_neon"
    if not all((p_cyb / f"{ev}.wav").is_file() for ev in SOUND_EVENTS):
        specs["cyber_neon"] = {
            "nav": _synth_tone_sequence([(1420.0, 920.0, 0.030, "fm_glass", 6.0)], gain=0.42),
            "select": _synth_chord([523.25, 783.99, 1046.50, 1567.98], 0.22, kind="fm_glass", decay=3.8, gain=0.46),
            "back": _synth_tone_sequence([(840.0, 310.0, 0.12, "fm_glass", 4.4)], gain=0.42),
            "letter": _synth_tone_sequence([(960.0, 1560.0, 0.050, "fm_glass", 5.0)], gain=0.40),
            "favorite": (
                _synth_chord([659.25, 987.77], 0.06, kind="fm_glass", decay=2.6, gain=0.42)
                + _synth_chord([987.77, 1479.98], 0.16, kind="fm_glass", decay=3.6, gain=0.46)
            ),
            "menu": _synth_tone_sequence([(480.0, 960.0, 0.11, "fm_glass", 4.2)], gain=0.42),
        }

    for pack_id, events_map in specs.items():
        pdir = root / pack_id
        for ev, samples in events_map.items():
            wav_path = pdir / f"{ev}.wav"
            if not wav_path.is_file():
                try:
                    _write_pcm16_wav(wav_path, samples)
                except OSError:
                    pass


def discover_sound_packs() -> list[dict[str, Any]]:
    """
    Retorna la lista de Sound Packs disponibles en `sounds/packs/`
    (primero los 4 integrados y luego cualquier carpeta personalizada del usuario).
    """
    ensure_builtin_sound_packs()
    root = get_sound_packs_dir()
    packs: list[dict[str, Any]] = []
    seen: set[str] = set()

    for pid, (ikey, fallback) in BUILTIN_PACK_META.items():
        pdir = root / pid
        if pdir.is_dir():
            packs.append({
                "id": pid,
                "name": tr(ikey, fallback),
                "path": str(pdir),
                "builtin": True,
            })
            seen.add(pid.lower())

    try:
        entries = sorted(root.iterdir(), key=lambda p: p.name.lower())
    except OSError:
        entries = []

    for entry in entries:
        if not entry.is_dir() or entry.name.lower() in seen:
            continue
        has_audio = any(
            (entry / f"{ev}{ext}").is_file()
            for ev in SOUND_EVENTS
            for ext in SOUND_FILE_EXTS
        ) or any(f.is_file() and f.suffix.lower() in SOUND_FILE_EXTS for f in entry.iterdir())
        if has_audio:
            packs.append({
                "id": entry.name,
                "name": f"🎵 {entry.name}",
                "path": str(entry),
                "builtin": False,
            })
            seen.add(entry.name.lower())

    return packs


def resolve_pack_event_file(pack_id: str, event: str) -> str:
    """Busca el archivo de audio para `event` dentro de `sounds/packs/<pack_id>/`."""
    clean_pack = str(pack_id or "").strip()
    clean_ev = str(event or "").strip().lower()
    if not clean_pack or clean_pack in ("layout", "none", "inherit"):
        return ""
    ensure_builtin_sound_packs()
    root = get_sound_packs_dir()
    pdir = root / clean_pack
    if not pdir.is_dir():
        try:
            for cand in root.iterdir():
                if cand.is_dir() and cand.name.lower() == clean_pack.lower():
                    pdir = cand
                    break
        except OSError:
            return ""
    if not pdir.is_dir():
        return ""

    # Aliases compatibles con colecciones de sonidos externas
    aliases: dict[str, tuple[str, ...]] = {
        "nav": ("nav", "wheel", "move", "cursor", "scroll", "tick"),
        "select": ("select", "launch", "confirm", "start", "enter", "coin"),
        "back": ("back", "cancel", "return", "exit"),
        "letter": ("letter", "page", "jump", "skip"),
        "favorite": ("favorite", "fav", "star"),
        "menu": ("menu", "options", "popup"),
    }
    stems = aliases.get(clean_ev, (clean_ev,))
    for stem in stems:
        for ext in SOUND_FILE_EXTS:
            cand = pdir / f"{stem}{ext}"
            if cand.is_file():
                return str(cand)
    return ""


def resolve_effective_sound_pack(db, list_row: dict | None = None) -> str:
    """
    Resuelve el ID de Sound Pack efectivo:
      1. `list_row['sound_pack']` (si no está vacío ni es `'inherit'`)
      2. `db.get_setting('audio_sound_pack', 'layout')`
    Valores especiales:
      - `'layout'`: usa los sonidos nativos del layout (`SOUND_NAV`/`SOUND_SELECT`) y respaldo sutil para `favorite`/`menu`.
      - `'none'`: silencia todos los efectos de interfaz.
    """
    list_pack = str((list_row or {}).get("sound_pack") or "").strip()
    if list_pack and list_pack.lower() != "inherit":
        return list_pack
    if db is not None:
        try:
            gp = str(db.get_setting("audio_sound_pack", "layout") or "layout").strip()
            if gp:
                return gp
        except Exception:
            pass
    return "layout"


def get_sfx_volume_ratio(db) -> float:
    if db is None:
        return 0.70
    try:
        raw = int(float(db.get_setting("audio_sfx_volume", "70") or 70))
        return max(0.0, min(1.0, raw / 100.0))
    except Exception:
        return 0.70


class SoundPackManager(QObject):
    """Reproductor de baja latencia con caché de `QSoundEffect` (.wav) y fallback `QMediaPlayer` (.mp3/.ogg)."""

    def __init__(self, parent: QObject | None = None):
        super().__init__(parent)
        self._wav_effects: dict[str, QSoundEffect] = {}
        self._stream_players: dict[str, tuple[QMediaPlayer, QAudioOutput]] = {}

    def play_file(self, file_path: str, volume: float = 0.70) -> bool:
        clean = str(file_path or "").strip()
        if not clean or not os.path.isfile(clean):
            return False
        vol = max(0.0, min(1.0, float(volume)))
        if vol <= 0.001:
            return False
        norm = os.path.normcase(os.path.abspath(clean))
        if clean.lower().endswith(".wav"):
            eff = self._wav_effects.get(norm)
            if eff is None:
                eff = QSoundEffect(self)
                eff.setSource(QUrl.fromLocalFile(clean))
                self._wav_effects[norm] = eff
            try:
                eff.setMuted(False)
                eff.setVolume(vol)
                eff.play()
                return True
            except Exception:
                return False

        pair = self._stream_players.get(norm)
        if pair is None:
            mp = QMediaPlayer(self)
            ao = QAudioOutput(self)
            mp.setAudioOutput(ao)
            mp.setSource(QUrl.fromLocalFile(clean))
            pair = (mp, ao)
            self._stream_players[norm] = pair
        mp, ao = pair
        try:
            ao.setMuted(False)
            ao.setVolume(vol)
            mp.setPosition(0)
            mp.play()
            return True
        except Exception:
            return False

    def play_event(
        self,
        event: str,
        db=None,
        list_row: dict | None = None,
        muted: bool = False,
        fallback_pack_for_extra: str = "modern_console",
    ) -> str:
        """
        Intenta reproducir `event` según el Sound Pack efectivo.
        Retorna:
          - `'played'` si reprodujo un sonido del pack,
          - `'muted'` si está silenciado o el pack es `'none'`,
          - `'layout'` si el pack efectivo es `'layout'` y el layout debe usar su `SOUND_NAV`/`SOUND_SELECT`.
        """
        if muted:
            return "muted"
        pack_id = resolve_effective_sound_pack(db, list_row)
        if pack_id.lower() == "none":
            return "muted"
        vol = get_sfx_volume_ratio(db)
        if vol <= 0.001:
            return "muted"

        if pack_id.lower() == "layout":
            if event in ("nav", "select"):
                return "layout"
            if fallback_pack_for_extra:
                fpath = resolve_pack_event_file(fallback_pack_for_extra, event)
                if fpath and self.play_file(fpath, volume=vol * 0.75):
                    return "played"
            return "layout"

        fpath = resolve_pack_event_file(pack_id, event)
        if not fpath and event in ("letter", "back", "favorite", "menu"):
            fpath = resolve_pack_event_file("modern_console", event)
        if fpath and self.play_file(fpath, volume=vol):
            return "played"
        return "layout"


_SOUND_PACK_MANAGER: SoundPackManager | None = None


def get_sound_pack_manager() -> SoundPackManager:
    global _SOUND_PACK_MANAGER
    if _SOUND_PACK_MANAGER is None:
        _SOUND_PACK_MANAGER = SoundPackManager()
    return _SOUND_PACK_MANAGER
