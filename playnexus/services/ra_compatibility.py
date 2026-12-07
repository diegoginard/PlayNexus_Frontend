"""RetroAchievements Compatibility Service para PlayNexus.

Evalúa de forma independiente si un juego y su emulador efectivo
disponen de soporte real de runtime para RetroAchievements.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Optional


@dataclass(frozen=True)
class RACapability:
    emulator_key: str
    display_name: str
    supports_runtime: bool
    mechanism: str
    hardcore_supported: bool = True
    notes: str = ""


# Matriz oficial de capacidades por emulador (extensible sin tocar el lanzador)
EMULATOR_RA_MATRIX: dict[str, RACapability] = {
    "retroarch": RACapability(
        emulator_key="retroarch",
        display_name="RetroArch",
        supports_runtime=True,
        mechanism="native_rcheevos",
        hardcore_supported=True,
        notes="Integración oficial rcheevos en cores compatibles.",
    ),
    "fbneo": RACapability(
        emulator_key="fbneo",
        display_name="FinalBurn Neo",
        supports_runtime=True,
        mechanism="native_rcheevos",
        hardcore_supported=True,
        notes="Soporte oficial RA para arcade y consolas soportadas.",
    ),
    "duckstation": RACapability(
        emulator_key="duckstation",
        display_name="DuckStation",
        supports_runtime=True,
        mechanism="native_rcheevos",
        hardcore_supported=True,
        notes="Integración nativa de RetroAchievements en DuckStation.",
    ),
    "pcsx2": RACapability(
        emulator_key="pcsx2",
        display_name="PCSX2",
        supports_runtime=True,
        mechanism="native_rcheevos",
        hardcore_supported=True,
        notes="Integración nativa de RetroAchievements en PCSX2 Qt.",
    ),
    "ppsspp": RACapability(
        emulator_key="ppsspp",
        display_name="PPSSPP",
        supports_runtime=True,
        mechanism="native_rcheevos",
        hardcore_supported=True,
        notes="Integración nativa de RetroAchievements en PPSSPP.",
    ),
    "mame": RACapability(
        emulator_key="mame",
        display_name="MAME Standalone",
        supports_runtime=False,
        mechanism="none",
        hardcore_supported=False,
        notes="MAME Standalone no posee integración oficial de RetroAchievements.",
    ),
}


@dataclass
class RACompatibilityReport:
    game_recognized: bool
    has_catalog: bool
    runtime_compatible: bool
    emulator_key: str
    emulator_name: str
    reason: str = ""
    suggested_alternative: Optional[str] = None


def detect_emulator_key(emulator_name: str = "", exe_path: str = "") -> str:
    text = f"{emulator_name} {exe_path}".lower()
    if "retroarch" in text:
        return "retroarch"
    if "fbneo" in text or "finalburn" in text:
        return "fbneo"
    if "duckstation" in text:
        return "duckstation"
    if "pcsx2" in text:
        return "pcsx2"
    if "ppsspp" in text:
        return "ppsspp"
    if "mame" in text:
        return "mame"
    return "unknown"


def evaluate_ra_compatibility(
    *,
    ra_game_id: int = 0,
    has_catalog: bool = False,
    emulator_name: str = "",
    exe_path: str = "",
) -> RACompatibilityReport:
    """Diferencia reconocimiento en catálogo vs compatibilidad real de runtime."""
    emu_key = detect_emulator_key(emulator_name, exe_path)
    cap = EMULATOR_RA_MATRIX.get(emu_key)
    game_recognized = int(ra_game_id or 0) > 0

    if not game_recognized:
        return RACompatibilityReport(
            game_recognized=False,
            has_catalog=False,
            runtime_compatible=False,
            emulator_key=emu_key,
            emulator_name=cap.display_name if cap else (emulator_name or "Desconocido"),
            reason="El juego no tiene un hash reconocido por RetroAchievements.",
        )

    if cap is None:
        return RACompatibilityReport(
            game_recognized=True,
            has_catalog=has_catalog,
            runtime_compatible=False,
            emulator_key=emu_key,
            emulator_name=emulator_name or "Desconocido",
            reason="El emulador seleccionado no tiene adaptador de runtime RA verificado.",
        )

    if not cap.supports_runtime:
        alt = "FinalBurn Neo (o RetroArch + FBNeo)" if emu_key == "mame" else None
        return RACompatibilityReport(
            game_recognized=True,
            has_catalog=has_catalog,
            runtime_compatible=False,
            emulator_key=emu_key,
            emulator_name=cap.display_name,
            reason=cap.notes,
            suggested_alternative=alt,
        )

    return RACompatibilityReport(
        game_recognized=True,
        has_catalog=has_catalog,
        runtime_compatible=True,
        emulator_key=emu_key,
        emulator_name=cap.display_name,
        reason=cap.notes,
    )
