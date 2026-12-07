"""Consultas oficiales de Leaderboards y estadísticas de perfil RetroAchievements."""

from __future__ import annotations

import time
from typing import Any, Optional

from playnexus.services.retroachievements import RAConfig, RetroAchievementsClient, load_ra_config


class RALeaderboardsService:
    """Consultas cacheadas con TTL diferenciado para leaderboards y perfil."""

    def __init__(self, db: object, ttl_seconds: int = 120):
        self.db = db
        self.ttl_seconds = max(30, int(ttl_seconds))
        self._cache: dict[str, tuple[float, Any]] = {}

    def _get_cached(self, key: str) -> Optional[Any]:
        entry = self._cache.get(key)
        if not entry:
            return None
        ts, val = entry
        if time.monotonic() - ts > self.ttl_seconds:
            self._cache.pop(key, None)
            return None
        return val

    def _set_cached(self, key: str, val: Any) -> Any:
        self._cache[key] = (time.monotonic(), val)
        return val

    def get_game_leaderboards(self, ra_game_id: int, cfg: Optional[RAConfig] = None) -> list[dict[str, Any]]:
        key = f"lb:{int(ra_game_id)}"
        cached = self._get_cached(key)
        if cached is not None:
            return cached
        c = cfg or load_ra_config(self.db)
        if not c.is_configured or int(ra_game_id) <= 0:
            return []
        client = RetroAchievementsClient(self.db, config=c)
        data = client._get_json("API_GetGameLeaderboards.php", {"y": c.api_key, "i": int(ra_game_id)})
        results = list(data.get("Results") or []) if isinstance(data, dict) else []
        return self._set_cached(key, results)

    def get_recent_unlocks(self, count: int = 15, cfg: Optional[RAConfig] = None) -> list[dict[str, Any]]:
        c = cfg or load_ra_config(self.db)
        if not c.is_configured:
            return []
        key = f"recent:{c.username}:{int(count)}"
        cached = self._get_cached(key)
        if cached is not None:
            return cached
        client = RetroAchievementsClient(self.db, config=c)
        data = client._get_json("API_GetUserRecentAchievements.php", {"y": c.api_key, "u": c.username, "m": 4320})
        results = list(data)[:count] if isinstance(data, list) else []
        return self._set_cached(key, results)

    def get_completed_games(self, cfg: Optional[RAConfig] = None) -> list[dict[str, Any]]:
        c = cfg or load_ra_config(self.db)
        if not c.is_configured:
            return []
        key = f"completed:{c.username}"
        cached = self._get_cached(key)
        if cached is not None:
            return cached
        client = RetroAchievementsClient(self.db, config=c)
        data = client._get_json("API_GetUserCompletedGames.php", {"y": c.api_key, "u": c.username})
        results = list(data) if isinstance(data, list) else []
        return self._set_cached(key, results)
