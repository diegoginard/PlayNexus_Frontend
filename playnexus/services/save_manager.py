"""
Gestor de Partidas Guardadas (Saves), Estados Rápidos (Savestates) y Auto-Backup Local / Nube.

Características:
- Auto-detección de carpetas de saves y savestates a partir del ejecutable del emulador
  (RetroArch, PCSX2, DuckStation, Dolphin, PPSSPP, MAME/FBNeo, Flycast, mGBA, Snes9x, DeSmuME, melonDS, etc.),
  además de rutas personalizadas configuradas en cada emulador (`saves_path`, `states_path`)
  y archivos junto a la ROM (`<rom_dir>/<rom_stem>.srm|.sav|.state*`).
- Detección automática de miniaturas de savestates (`.state.png`, `.png`, `.jpg`).
- Snapshots `.zip` versionados con `manifest.json` interno para restauración exacta en 1 clic,
  compatibles con carpetas locales o sincronizadas en la nube (OneDrive, Google Drive, Dropbox).
"""
from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime
from pathlib import Path
from typing import Any
import json
import os
import re
import zipfile

from playnexus.db import APP_DIR
from playnexus.services.launcher import resolve_emulator

SAVE_EXTENSIONS: frozenset[str] = frozenset({
    ".srm", ".sav", ".mcd", ".mcr", ".ps2", ".nv", ".nvram", ".eep",
    ".fla", ".sra", ".dsv", ".gci", ".raw", ".bcr", ".bkr", ".smpc",
    ".rtc", ".hi", ".fs",
})

_STATE_EXACT_EXTS: frozenset[str] = frozenset({
    ".state", ".auto", ".p2s", ".sta", ".savestate", ".dss", ".dst",
})

_STATE_PATTERN_RE = re.compile(
    r"^(?:\.state(?:\d+|\.auto)?|\.st\d+|\.ss\d+|\.s\d{2}|\.ml\d+|\.fc\d+|\.fz\d+|\.cs\d+|\.zs\d+)$",
    re.IGNORECASE,
)

_SLOT_NUM_RE = re.compile(r"(\d+)$")


@dataclass
class SaveEntry:
    path: str
    filename: str
    kind: str  # "save" | "state"
    slot_label: str
    size_bytes: int
    mtime: float
    mtime_ns: int
    thumbnail_path: str = ""


def _safe_slug(text: str, fallback: str = "unknown") -> str:
    cleaned = re.sub(r'[<>:"/\\|?*\x00-\x1f]+', "_", str(text or "").strip()).strip(" ._")
    return cleaned or fallback


def get_save_backup_root(db=None) -> Path:
    custom = ""
    if db is not None and hasattr(db, "get_setting"):
        try:
            custom = str(db.get_setting("save_backup_dir", "") or "").strip()
        except Exception:
            custom = ""
    root = Path(custom) if custom else (APP_DIR / "backups" / "saves")
    try:
        root.mkdir(parents=True, exist_ok=True)
    except OSError:
        root = APP_DIR / "backups" / "saves"
        root.mkdir(parents=True, exist_ok=True)
    return root


def is_savestate_filename(name: str, rom_stem: str) -> tuple[bool, str]:
    """Determina si `name` es un savestate de `rom_stem` y devuelve `(es_state, etiqueta_slot)`."""
    low = name.lower()
    stem_low = rom_stem.lower()
    if not stem_low or not low.startswith(stem_low):
        return False, ""
    tail = low[len(stem_low):]
    if tail.endswith((".png", ".jpg", ".jpeg", ".webp", ".bmp")):
        return False, ""

    if tail == ".state.auto":
        return True, "Auto"
    if _STATE_PATTERN_RE.match(tail) or tail in _STATE_EXACT_EXTS:
        if "auto" in tail:
            return True, "Auto"
        m = _SLOT_NUM_RE.search(tail)
        if m:
            return True, f"Slot {int(m.group(1))}"
        return True, "Slot 0"

    # PCSX2 / Dolphin / PPSSPP suelen nombrar savestates con prefijos o sufijos de slot (ej. SLUS-20062 (1234).01.p2s)
    p = Path(low)
    if p.suffix in _STATE_EXACT_EXTS or _STATE_PATTERN_RE.match(p.suffix):
        if low.startswith(stem_low) and (len(low) == len(stem_low) or not low[len(stem_low)].isalnum()):
            m = re.search(r"[._-](\d{1,2})\.[a-z0-9]+$", low)
            slot = f"Slot {int(m.group(1))}" if m else "State"
            return True, slot
    return False, ""


def is_savefile_filename(name: str, rom_stem: str) -> bool:
    """Determina si `name` es un archivo de partida guardada (SRAM / Memcard / Battery / NVRAM) de `rom_stem`."""
    low = name.lower()
    stem_low = rom_stem.lower()
    if not stem_low or not low.startswith(stem_low):
        return False
    p = Path(low)
    if p.suffix not in SAVE_EXTENSIONS:
        return False
    tail_stem = p.stem
    if tail_stem == stem_low:
        return True
    # Permitir sufijos de slot de memory card como `game_1.mcr`, `game-0.srm`
    if len(tail_stem) > len(stem_low) and tail_stem[len(stem_low)] in ("_", "-", ".", " "):
        return True
    return False


def _find_state_thumbnail(state_file: Path) -> str:
    for cand in (
        Path(f"{state_file}.png"),
        Path(f"{state_file}.jpg"),
        state_file.with_suffix(state_file.suffix + ".png"),
        state_file.with_suffix(".png"),
        state_file.with_suffix(".jpg"),
    ):
        if cand != state_file and cand.is_file():
            return str(cand)
    return ""


def resolve_emulator_save_dirs(emulator: dict | None, rom_path: str = "") -> tuple[list[Path], list[Path]]:
    """
    Retorna `(saves_dirs, states_dirs)` combinando las carpetas explícitas del emulador,
    las subcarpetas estándar autodetectadas junto al ejecutable / Documentos, y la carpeta de la ROM.
    """
    saves_dirs: list[Path] = []
    states_dirs: list[Path] = []
    seen_saves: set[str] = set()
    seen_states: set[str] = set()

    def _add(target: list[Path], seen: set[str], cand: Path | str | None) -> None:
        if not cand:
            return
        p = Path(cand)
        try:
            if p.is_dir():
                nk = os.path.normcase(os.path.abspath(str(p)))
                if nk not in seen:
                    seen.add(nk)
                    target.append(p)
        except OSError:
            pass

    if emulator:
        if emulator.get("saves_path"):
            _add(saves_dirs, seen_saves, emulator.get("saves_path"))
        if emulator.get("states_path"):
            _add(states_dirs, seen_states, emulator.get("states_path"))

        exe_raw = str(emulator.get("executable") or "").strip()
        if exe_raw:
            exe_p = Path(exe_raw)
            if exe_p.is_file() or exe_p.parent.is_dir():
                ed = exe_p.parent
                for rel_s in (
                    "saves",
                    "Save",
                    "Saves",
                    "memcards",
                    "nvram",
                    "hi",
                    "Battery",
                    "sram",
                    "User/GC",
                    "User/Wii",
                    "memstick/PSP/SAVEDATA",
                ):
                    _add(saves_dirs, seen_saves, ed / rel_s)
                for rel_st in (
                    "states",
                    "States",
                    "savestates",
                    "SaveStates",
                    "sstates",
                    "sta",
                    "State",
                    "User/StateSaves",
                    "memstick/PSP/PPSSPP_STATE",
                ):
                    _add(states_dirs, seen_states, ed / rel_st)

            exe_low = exe_p.stem.lower()
            docs = Path.home() / "Documents"
            appdata = Path(os.environ.get("APPDATA", "")) if os.environ.get("APPDATA") else None
            if "pcsx2" in exe_low:
                _add(saves_dirs, seen_saves, docs / "PCSX2" / "memcards")
                _add(states_dirs, seen_states, docs / "PCSX2" / "sstates")
            elif "duckstation" in exe_low:
                _add(saves_dirs, seen_saves, docs / "DuckStation" / "memcards")
                _add(states_dirs, seen_states, docs / "DuckStation" / "savestates")
                if appdata:
                    _add(saves_dirs, seen_saves, appdata / "DuckStation" / "memcards")
                    _add(states_dirs, seen_states, appdata / "DuckStation" / "savestates")
            elif "dolphin" in exe_low:
                _add(saves_dirs, seen_saves, docs / "Dolphin Emulator" / "GC")
                _add(states_dirs, seen_states, docs / "Dolphin Emulator" / "StateSaves")
            elif "retroarch" in exe_low and appdata:
                _add(saves_dirs, seen_saves, appdata / "RetroArch" / "saves")
                _add(states_dirs, seen_states, appdata / "RetroArch" / "states")

    if rom_path:
        rp = Path(rom_path)
        if rp.parent.is_dir():
            _add(saves_dirs, seen_saves, rp.parent)
            _add(states_dirs, seen_states, rp.parent)

    return saves_dirs, states_dirs


def _iter_dir_and_one_level_subdirs(base_dir: Path, include_subdirs: bool = True) -> list[Path]:
    files: list[Path] = []
    try:
        for entry in base_dir.iterdir():
            if entry.is_file():
                files.append(entry)
            elif include_subdirs and entry.is_dir() and entry.name.lower() not in ("_duplicates", "_orig_discs", "backups"):
                try:
                    for sub in entry.iterdir():
                        if sub.is_file():
                            files.append(sub)
                except OSError:
                    pass
    except OSError:
        pass
    return files


def find_game_saves_and_states(
    db,
    game: dict | None,
    emulator: dict | None = None,
) -> dict[str, Any]:
    """
    Localiza todos los archivos de partida guardada y savestates asociados a `game`.
    """
    if not game or game.get("is_menu_target"):
        return {"saves": [], "states": [], "saves_dirs": [], "states_dirs": [], "latest_mtime_ns": 0}

    rom_path = str(game.get("rom_path") or "").strip()
    rom_stem = str(game.get("rom_name") or "").strip() or (Path(rom_path).stem if rom_path else "")
    if not rom_stem:
        return {"saves": [], "states": [], "saves_dirs": [], "states_dirs": [], "latest_mtime_ns": 0}

    if emulator is None and db is not None:
        try:
            emulator, _ = resolve_emulator(db, game)
        except Exception:
            emulator = None

    saves_dirs, states_dirs = resolve_emulator_save_dirs(emulator, rom_path=rom_path)
    rom_parent_norm = os.path.normcase(os.path.abspath(str(Path(rom_path).parent))) if rom_path else ""

    saves: list[SaveEntry] = []
    states: list[SaveEntry] = []
    seen_paths: set[str] = set()
    latest_ns = 0

    for sdir in saves_dirs:
        is_rom_dir = os.path.normcase(os.path.abspath(str(sdir))) == rom_parent_norm
        # Soporte MAME nvram/<rom_stem>/ (carpeta con archivos de nvram sin extensión estándar)
        if not is_rom_dir and sdir.name.lower() in ("nvram", "sta"):
            rom_sub = sdir / rom_stem
            if rom_sub.is_dir():
                for f in _iter_dir_and_one_level_subdirs(rom_sub, include_subdirs=False):
                    nk = os.path.normcase(os.path.abspath(str(f)))
                    if nk in seen_paths:
                        continue
                    try:
                        st = f.stat()
                    except OSError:
                        continue
                    seen_paths.add(nk)
                    latest_ns = max(latest_ns, int(st.st_mtime_ns))
                    kind = "state" if sdir.name.lower() == "sta" else "save"
                    entry = SaveEntry(
                        path=str(f),
                        filename=f"{rom_stem}/{f.name}",
                        kind=kind,
                        slot_label=f"Slot {f.stem}" if kind == "state" else "NVRAM",
                        size_bytes=int(st.st_size),
                        mtime=float(st.st_mtime),
                        mtime_ns=int(st.st_mtime_ns),
                        thumbnail_path=_find_state_thumbnail(f) if kind == "state" else "",
                    )
                    (states if kind == "state" else saves).append(entry)

        for f in _iter_dir_and_one_level_subdirs(sdir, include_subdirs=(not is_rom_dir)):
            nk = os.path.normcase(os.path.abspath(str(f)))
            if nk in seen_paths:
                continue
            if is_savefile_filename(f.name, rom_stem):
                try:
                    st = f.stat()
                except OSError:
                    continue
                seen_paths.add(nk)
                latest_ns = max(latest_ns, int(st.st_mtime_ns))
                saves.append(
                    SaveEntry(
                        path=str(f),
                        filename=f.name,
                        kind="save",
                        slot_label=f.suffix.lstrip(".").upper() or "SAVE",
                        size_bytes=int(st.st_size),
                        mtime=float(st.st_mtime),
                        mtime_ns=int(st.st_mtime_ns),
                    )
                )

    for stdir in states_dirs:
        is_rom_dir = os.path.normcase(os.path.abspath(str(stdir))) == rom_parent_norm
        if not is_rom_dir and stdir.name.lower() == "sta":
            rom_sub = stdir / rom_stem
            if rom_sub.is_dir():
                for f in _iter_dir_and_one_level_subdirs(rom_sub, include_subdirs=False):
                    nk = os.path.normcase(os.path.abspath(str(f)))
                    if nk in seen_paths or f.suffix.lower() in (".png", ".jpg"):
                        continue
                    try:
                        st = f.stat()
                    except OSError:
                        continue
                    seen_paths.add(nk)
                    latest_ns = max(latest_ns, int(st.st_mtime_ns))
                    states.append(
                        SaveEntry(
                            path=str(f),
                            filename=f"{rom_stem}/{f.name}",
                            kind="state",
                            slot_label=f"Slot {f.stem}",
                            size_bytes=int(st.st_size),
                            mtime=float(st.st_mtime),
                            mtime_ns=int(st.st_mtime_ns),
                            thumbnail_path=_find_state_thumbnail(f),
                        )
                    )

        for f in _iter_dir_and_one_level_subdirs(stdir, include_subdirs=(not is_rom_dir)):
            nk = os.path.normcase(os.path.abspath(str(f)))
            if nk in seen_paths:
                continue
            ok_st, slot_lbl = is_savestate_filename(f.name, rom_stem)
            if ok_st:
                try:
                    st = f.stat()
                except OSError:
                    continue
                seen_paths.add(nk)
                latest_ns = max(latest_ns, int(st.st_mtime_ns))
                states.append(
                    SaveEntry(
                        path=str(f),
                        filename=f.name,
                        kind="state",
                        slot_label=slot_lbl,
                        size_bytes=int(st.st_size),
                        mtime=float(st.st_mtime),
                        mtime_ns=int(st.st_mtime_ns),
                        thumbnail_path=_find_state_thumbnail(f),
                    )
                )

    saves.sort(key=lambda e: e.mtime, reverse=True)
    states.sort(key=lambda e: e.mtime, reverse=True)
    return {
        "saves": saves,
        "states": states,
        "saves_dirs": [str(d) for d in saves_dirs],
        "states_dirs": [str(d) for d in states_dirs],
        "latest_mtime_ns": latest_ns,
    }


def get_latest_save_mtime_ns(db, game: dict | None, emulator: dict | None = None) -> int:
    info = find_game_saves_and_states(db, game, emulator=emulator)
    return int(info.get("latest_mtime_ns") or 0)


def _resolve_game_backup_dir(db, game: dict) -> Path:
    root = get_save_backup_root(db)
    platform = str(game.get("platform") or "").strip()
    if not platform and db is not None and game.get("list_id"):
        lrow = db.get_list(int(game["list_id"]))
        if lrow:
            platform = str(lrow.get("platform") or lrow.get("name") or "").strip()
    rom_stem = str(game.get("rom_name") or "").strip() or Path(str(game.get("rom_path") or "game")).stem
    gdir = root / _safe_slug(platform, "Platform") / _safe_slug(rom_stem, "game")
    gdir.mkdir(parents=True, exist_ok=True)
    return gdir


def create_save_backup_snapshot(
    db,
    game: dict,
    emulator: dict | None = None,
    reason: str = "manual",
) -> dict[str, Any]:
    """
    Empaqueta todas las partidas guardadas y savestates actuales de `game` en un `.zip`
    versionado con `manifest.json` y aplica retención máxima (`save_backup_max_keep`).
    """
    info = find_game_saves_and_states(db, game, emulator=emulator)
    entries: list[SaveEntry] = list(info["saves"]) + list(info["states"])
    if not entries:
        return {"ok": False, "zip_path": "", "file_count": 0, "reason": "no_saves"}

    if emulator is None and db is not None:
        try:
            emulator, _ = resolve_emulator(db, game)
        except Exception:
            emulator = None

    bdir = _resolve_game_backup_dir(db, game)
    rom_stem = _safe_slug(str(game.get("rom_name") or Path(str(game.get("rom_path") or "game")).stem), "game")
    now = datetime.now()
    tag = "auto" if str(reason).lower() == "auto" else "manual"
    stamp = now.strftime("%Y%m%d_%H%M%S")
    zip_path = bdir / f"{rom_stem}_{stamp}_{tag}.zip"
    counter = 1
    while zip_path.exists():
        counter += 1
        zip_path = bdir / f"{rom_stem}_{stamp}_{counter}_{tag}.zip"

    manifest_items: list[dict[str, Any]] = []
    with zipfile.ZipFile(zip_path, "w", compression=zipfile.ZIP_DEFLATED, compresslevel=6) as zf:
        idx = 0
        for ent in entries:
            src = Path(ent.path)
            if not src.is_file():
                continue
            idx += 1
            arc = f"files/{idx:03d}_{src.name}"
            zf.write(src, arcname=arc)
            manifest_items.append({
                "arcname": arc,
                "orig_path": str(src),
                "filename": ent.filename,
                "kind": ent.kind,
                "slot_label": ent.slot_label,
                "size_bytes": ent.size_bytes,
                "mtime": ent.mtime,
            })
            if ent.thumbnail_path and Path(ent.thumbnail_path).is_file():
                tp = Path(ent.thumbnail_path)
                idx += 1
                t_arc = f"files/{idx:03d}_{tp.name}"
                zf.write(tp, arcname=t_arc)
                manifest_items.append({
                    "arcname": t_arc,
                    "orig_path": str(tp),
                    "filename": tp.name,
                    "kind": "thumb",
                    "slot_label": ent.slot_label,
                    "size_bytes": int(tp.stat().st_size),
                    "mtime": float(tp.stat().st_mtime),
                })

        manifest = {
            "version": 1,
            "created_at": now.strftime("%Y-%m-%d %H:%M:%S"),
            "reason": tag,
            "game_title": str(game.get("title") or rom_stem),
            "rom_name": str(game.get("rom_name") or rom_stem),
            "emulator_name": str((emulator or {}).get("name") or ""),
            "entries": manifest_items,
        }
        zf.writestr("manifest.json", json.dumps(manifest, indent=2, ensure_ascii=False))

    # Aplicar retención de snapshots antiguos
    max_keep = 10
    if db is not None and hasattr(db, "get_setting"):
        try:
            max_keep = max(1, int(db.get_setting("save_backup_max_keep", "10") or 10))
        except Exception:
            max_keep = 10
    all_zips = sorted(bdir.glob("*.zip"), key=lambda p: p.stat().st_mtime, reverse=True)
    for old_z in all_zips[max_keep:]:
        try:
            old_z.unlink()
        except OSError:
            pass

    return {
        "ok": True,
        "zip_path": str(zip_path),
        "file_count": sum(1 for it in manifest_items if it.get("kind") in ("save", "state")),
        "zip_bytes": int(zip_path.stat().st_size) if zip_path.is_file() else 0,
    }


def list_save_backups(db, game: dict | None) -> list[dict[str, Any]]:
    """Lista los snapshots `.zip` disponibles para `game` del más reciente al más antiguo."""
    if not game or game.get("is_menu_target"):
        return []
    bdir = _resolve_game_backup_dir(db, game)
    if not bdir.is_dir():
        return []

    snapshots: list[dict[str, Any]] = []
    for zp in sorted(bdir.glob("*.zip"), key=lambda p: p.stat().st_mtime, reverse=True):
        try:
            st = zp.stat()
            created_at = datetime.fromtimestamp(st.st_mtime).strftime("%Y-%m-%d %H:%M:%S")
            reason = "auto" if "_auto" in zp.stem.lower() else "manual"
            saves_n = 0
            states_n = 0
            emu_name = ""
            with zipfile.ZipFile(zp, "r") as zf:
                if "manifest.json" in zf.namelist():
                    mdata = json.loads(zf.read("manifest.json").decode("utf-8", errors="replace"))
                    created_at = str(mdata.get("created_at") or created_at)
                    reason = str(mdata.get("reason") or reason)
                    emu_name = str(mdata.get("emulator_name") or "")
                    for it in mdata.get("entries") or []:
                        if it.get("kind") == "save":
                            saves_n += 1
                        elif it.get("kind") == "state":
                            states_n += 1
                else:
                    saves_n = len([n for n in zf.namelist() if not n.endswith("/")])
            snapshots.append({
                "zip_path": str(zp),
                "filename": zp.name,
                "created_at": created_at,
                "reason": reason,
                "emulator_name": emu_name,
                "saves_count": saves_n,
                "states_count": states_n,
                "zip_bytes": int(st.st_size),
            })
        except Exception:
            continue
    return snapshots


def restore_save_backup(snapshot_zip_path: str | Path, fallback_dir: str | Path | None = None) -> dict[str, Any]:
    """Restaura en 1 clic los archivos de un snapshot `.zip` en sus rutas exactas originales."""
    zp = Path(snapshot_zip_path)
    if not zp.is_file():
        raise FileNotFoundError(f"Backup not found: {zp}")

    restored_paths: list[str] = []
    with zipfile.ZipFile(zp, "r") as zf:
        if "manifest.json" not in zf.namelist():
            if not fallback_dir:
                raise ValueError("Snapshot does not contain manifest.json and no target folder was provided.")
            dst_root = Path(fallback_dir)
            dst_root.mkdir(parents=True, exist_ok=True)
            for name in zf.namelist():
                if name.endswith("/"):
                    continue
                out_p = dst_root / Path(name).name
                out_p.write_bytes(zf.read(name))
                restored_paths.append(str(out_p))
            return {"restored_count": len(restored_paths), "paths": restored_paths}

        manifest = json.loads(zf.read("manifest.json").decode("utf-8", errors="replace"))
        for entry in manifest.get("entries") or []:
            arc = str(entry.get("arcname") or "")
            orig = str(entry.get("orig_path") or "")
            if not arc or not orig or arc not in zf.namelist():
                continue
            dest = Path(orig)
            try:
                dest.parent.mkdir(parents=True, exist_ok=True)
            except OSError:
                if fallback_dir:
                    dest = Path(fallback_dir) / dest.name
                    dest.parent.mkdir(parents=True, exist_ok=True)
                else:
                    raise
            dest.write_bytes(zf.read(arc))
            mtime = entry.get("mtime")
            if isinstance(mtime, (int, float)) and mtime > 0:
                try:
                    os.utime(dest, (float(mtime), float(mtime)))
                except OSError:
                    pass
            if entry.get("kind") in ("save", "state"):
                restored_paths.append(str(dest))

    return {"restored_count": len(restored_paths), "paths": restored_paths}
