from collections import OrderedDict
import math
import os
import time
from pathlib import Path
from typing import Any

from PySide6.QtCore import QElapsedTimer, QPointF, QRect, QRectF, Qt, QTimer, QUrl
from PySide6.QtGui import QColor, QImage, QPainter, QPixmap, QTransform
from PySide6.QtMultimedia import QMediaPlayer, QVideoSink

from playnexus.services.hyperspin_theme import (
    HyperSpinLayerSpec,
    HyperSpinThemeSpec,
    SwfAnimationClip,
    clear_hyperspin_theme_cache,
    compute_hyperspin_layer_transform,
    decode_swf_clip,
    resolve_hyperspin_theme,
)
from playnexus.services.media import IMAGE_EXTS, VIDEO_EXTS, find_media_file
from playnexus.ui.gpu_renderer import (
    GpuQuadCommand,
    GpuSceneViewport,
    GpuVideoSurface,
    build_rect_ndc_points,
    is_gpu_rendering_permitted,
    normalize_render_backend,
    pixels_to_ndc,
)
from playnexus.ui.layout_studio.runtime_hook import _WheelGpuCollector
from playnexus.ui.layouts.theme_base import CommonThemeLayout
from playnexus.ui.particles import ParticleSystem, normalize_particle_preset
from playnexus.ui.shaders import normalize_shader_preset


class ThemeLayout(CommonThemeLayout):
    """Layout universal HyperSpin en 100% GPU (OpenGL) con SWF animado cuadro a cuadro, partículas y respaldo software."""

    SKIP_AUTO_STUDIO_OVERRIDES = True

    # 1. Requerimientos de Medios (leídos explícitamente por Creador de Listas y Rom Manager)
    MEDIA_REQUIREMENTS = [
        {"key": "wheel", "label": "Logos Wheel", "extensions": [".png", ".webp", ".jpg"], "required": False},
        {"key": "video", "label": "Carpeta Videos", "extensions": [".mp4", ".mkv", ".avi", ".mov", ".webm"], "required": False},
        {"key": "marquee", "label": "Carpeta Pointers", "extensions": [".png", ".webp", ".jpg"], "required": False},
        {"key": "bezel", "label": "Carpeta Themes HyperSpin", "extensions": [".xml", ".zip", ".png"], "required": False},
    ]

    # 2. Fuentes Tipográficas
    LAYOUT_DIR = Path(__file__).resolve().parent
    COMMON_DIR = LAYOUT_DIR.parent / "gtc-common"
    FONT_TITLE_FILE = COMMON_DIR / "fonts" / "BebasNeue Bold.otf"
    FONT_MAIN_FILE = COMMON_DIR / "fonts" / "Handel Gothic BT.ttf"
    FONT_FILES = [FONT_TITLE_FILE, FONT_MAIN_FILE]

    # 3. Recursos de Medios Compartidos (gtc-common) y Locales
    WHEEL_SHADOW_IMAGE = COMMON_DIR / "wheel" / "wheel_shadow.png"
    COMMON_WHEEL_ART = COMMON_DIR / "art" / "wheel_art.png"
    COMMON_FRAME = COMMON_DIR / "art" / "frame.png"
    POINTER_IMAGE = LAYOUT_DIR / "pointers" / "default.png" if (LAYOUT_DIR / "pointers" / "default.png").is_file() else None
    STATIC_VIDEO = COMMON_DIR / "videos" / "static.mp4"
    SOUND_NAV = COMMON_DIR / "sounds" / "joystick.mp3"
    SOUND_SELECT = COMMON_DIR / "sounds" / "Mame_coin.mp3"

    BKG_IMAGE = None
    TV_IMAGE = None
    CONSOLE_IMAGE = None
    CARTART_IMAGE = None
    BOXART_IMAGE = None

    # 4. Configuración Geométrica y Métricas
    WHEEL_FADEOUT_DELAY_MS = 3000
    SHADER_PRESET = None
    SHADER_TARGET = "tv_rect"
    PARTICLE_PRESET = None
    HS_PIX_CACHE_MAX = 128
    HS_SWF_CACHE_MAX = 48
    HS_PATH_KEY_CACHE_MAX = 256

    def __init__(self, theme_name: str = "HyperSpin", parent=None):
        super().__init__(theme_name=theme_name, parent=parent)
        self._hs_theme: HyperSpinThemeSpec | None = None
        self._hs_theme_idx: int = -1
        self._studio_theme_overrides: dict[str, HyperSpinThemeSpec] = {}
        self._default_pix_pointer: QPixmap | None = self._pix_pointer
        self._hs_pix_cache: OrderedDict[str, QPixmap] = OrderedDict()
        self._hs_swf_cache: OrderedDict[str, SwfAnimationClip | None] = OrderedDict()
        self._hs_path_key_cache: OrderedDict[str, str] = OrderedDict()
        self._hs_max_entrance_s: float = 0.0
        self._hs_has_continuous_fx: bool = False

        # Relojes de animación y partículas HyperSpin
        self._hs_anim_clock = QElapsedTimer()
        self._hs_anim_clock.start()
        self._hs_fx_start_ts: float = time.monotonic()
        self._hs_last_fx_ts: float = self._hs_fx_start_ts
        self._hs_particles = ParticleSystem("none", "high")

        # Superficies GPU cero-copia (Video Snap + Video de Fondo continuo)
        self._render_backend: str = "auto"
        self._gpu_video_surface = GpuVideoSurface()
        self._gpu_bg_video_surface = GpuVideoSurface()
        self._bg_video_fallback_img: QImage | None = None
        self._active_bg_video_path: str = ""
        self._bg_player: QMediaPlayer | None = None
        self._bg_sink: QVideoSink | None = None

        self._gpu_viewport: GpuSceneViewport | None = None
        self._init_gpu_viewport()

        self._hs_anim_timer = QTimer(self)
        self._hs_anim_timer.setInterval(16)
        self._hs_anim_timer.timeout.connect(self._on_hs_anim_tick)

        self.configure_animations()

    def _init_gpu_viewport(self) -> None:
        if not is_gpu_rendering_permitted(self._render_backend):
            return
        try:
            vp = GpuSceneViewport(self)
            vp.setAttribute(Qt.WidgetAttribute.WA_TransparentForMouseEvents, True)
            vp.setFocusPolicy(Qt.FocusPolicy.NoFocus)
            vp.set_scene_builder(self._build_gpu_scene)
            vp.register_video_surface(self._gpu_video_surface)
            vp.register_video_surface(self._gpu_bg_video_surface)
            vp.setGeometry(0, 0, max(1, self.width()), max(1, self.height()))
            vp.lower()
            vp.show()
            self._gpu_viewport = vp
        except Exception:
            self._gpu_viewport = None

    def is_gpu_active(self) -> bool:
        vp = self._gpu_viewport
        return (
            vp is not None
            and vp.isVisible()
            and not getattr(vp, "_fallback_triggered", True)
            and is_gpu_rendering_permitted(self._render_backend)
        )

    def set_render_backend(self, backend: str | None) -> bool:
        self._render_backend = normalize_render_backend(backend)
        permitted = is_gpu_rendering_permitted(self._render_backend)
        if permitted and self._gpu_viewport is None:
            self._init_gpu_viewport()
        if self._gpu_viewport is not None:
            if permitted and not getattr(self._gpu_viewport, "_fallback_triggered", True):
                self._gpu_viewport.setGeometry(0, 0, max(1, self.width()), max(1, self.height()))
                self._gpu_viewport.show()
                self._gpu_viewport.update()
                return True
            self._gpu_viewport.hide()
        self.update()
        return False

    apply_render_backend = set_render_backend

    def resizeEvent(self, event):
        super().resizeEvent(event)
        if self._gpu_viewport is not None:
            self._gpu_viewport.setGeometry(0, 0, max(1, self.width()), max(1, self.height()))

    def update(self, *args):
        super().update(*args)
        if self._gpu_viewport is not None and self._gpu_viewport.isVisible():
            self._gpu_viewport.update()

    def configure_animations(self):
        """Configura animaciones compartidas de theme_base.py."""
        self.animate_pointer()

    def _on_hs_anim_tick(self):
        now = time.monotonic()
        dt = max(0.004, min(0.08, now - self._hs_last_fx_ts))
        self._hs_last_fx_ts = now
        if self._hs_particles.preset != "none":
            self._hs_particles.step(dt)
        elapsed_s = self._hs_anim_clock.elapsed() / 1000.0
        if (not self._hs_has_continuous_fx) and elapsed_s > (self._hs_max_entrance_s + 0.15):
            self._hs_anim_timer.stop()
        win = self.window()
        if self.isVisible() and not (win is not None and win.isMinimized()):
            if self.is_gpu_active() and self._gpu_viewport is not None:
                self._gpu_viewport.update()
            else:
                super().update()

    def _pause_ambient_timers(self):
        super()._pause_ambient_timers()
        if hasattr(self, "_hs_anim_timer") and self._hs_anim_timer.isActive():
            self._hs_anim_timer.stop()

    def _resume_ambient_timers(self):
        super()._resume_ambient_timers()
        self._sync_hs_anim_timer_state()

    # ------------------------------------------------------------------
    # Video Snap y Video de Fondo Continuo en GPU (sin frame.toImage())
    # ------------------------------------------------------------------
    def _on_video_frame_changed(self, frame):
        if not frame.isValid() or not self._want_video_playing or not self.player:
            return
        p_path = self._pending_video_path
        if p_path and self.player.source() != QUrl.fromLocalFile(p_path):
            return
        if self.is_gpu_active():
            if self._gpu_video_surface.set_frame(frame):
                if self._gpu_viewport is not None:
                    self._gpu_viewport.update()
                return
        img = frame.toImage()
        if not img.isNull():
            self._current_video_image = img
            self.update()

    def _ensure_hs_bg_player(self) -> None:
        if self._bg_player is not None:
            return
        self._bg_sink = QVideoSink(self)
        self._bg_sink.videoFrameChanged.connect(self._on_hs_bg_video_frame)
        self._bg_player = QMediaPlayer(self)
        self._bg_player.setAudioOutput(None)
        self._bg_player.setLoops(QMediaPlayer.Loops.Infinite)
        self._bg_player.setVideoSink(self._bg_sink)

    def _on_hs_bg_video_frame(self, frame) -> None:
        if not frame.isValid():
            return
        if self.is_gpu_active():
            if self._gpu_bg_video_surface.set_frame(frame):
                if self._gpu_viewport is not None:
                    self._gpu_viewport.update()
                return
        img = frame.toImage()
        if not img.isNull():
            self._bg_video_fallback_img = img
            self.update()

    def _set_hs_background_video(self, video_path: str) -> None:
        clean = str(video_path or "").strip()
        if not clean or not os.path.isfile(clean):
            self._active_bg_video_path = ""
            self._bg_video_fallback_img = None
            self._gpu_bg_video_surface.clear()
            if self._bg_player is not None:
                try:
                    self._bg_player.stop()
                except Exception:
                    pass
            return
        if os.path.normcase(os.path.abspath(clean)) == os.path.normcase(os.path.abspath(self._active_bg_video_path or "")):
            if self._bg_player and self._bg_player.playbackState() != QMediaPlayer.PlaybackState.PlayingState:
                self._bg_player.play()
            return
        self._active_bg_video_path = clean
        self._ensure_hs_bg_player()
        if self._bg_player is not None:
            self._bg_player.setSource(QUrl.fromLocalFile(clean))
            if self.isVisible():
                self._bg_player.play()

    def stop_media(self):
        super().stop_media()
        self._gpu_video_surface.clear()
        if self._bg_player is not None:
            try:
                self._bg_player.pause()
            except Exception:
                pass

    def resume_media(self):
        if hasattr(super(), "resume_media"):
            super().resume_media()
        if self._bg_player is not None and self._active_bg_video_path:
            try:
                self._bg_player.play()
            except Exception:
                pass

    def cleanup(self):
        if hasattr(self, "_hs_anim_timer") and self._hs_anim_timer.isActive():
            self._hs_anim_timer.stop()
        if self._bg_player is not None:
            try:
                self._bg_player.stop()
                self._bg_player.setSource(QUrl())
            except Exception:
                pass
        if self._gpu_viewport is not None:
            try:
                self._gpu_viewport.cleanup_gl()
            except Exception:
                pass
        if hasattr(super(), "cleanup"):
            super().cleanup()

    # ------------------------------------------------------------------
    # Caché de Assets Estáticos y Clips SWF Animados Cuadro a Cuadro
    # ------------------------------------------------------------------
    def set_studio_theme_override(self, spec: HyperSpinThemeSpec | None, item_key: str = "*") -> None:
        norm_key = (item_key or "*").strip().lower()
        if spec is None:
            self._studio_theme_overrides.pop(norm_key, None)
        else:
            self._studio_theme_overrides[norm_key] = spec
        self._hs_path_key_cache.clear()
        self._hs_theme_idx = -1
        self._update_current_selection()
        self.update()

    def reload_hyperspin_theme(self) -> None:
        clear_hyperspin_theme_cache()
        self._hs_pix_cache.clear()
        self._hs_swf_cache.clear()
        self._hs_path_key_cache.clear()
        self._hs_theme_idx = -1
        self._update_current_selection()
        self.update()

    def _asset_cache_key(self, path: str, raw_bytes: bytes | None) -> str:
        if path:
            cached_k = self._hs_path_key_cache.get(path)
            if cached_k is not None:
                self._hs_path_key_cache.move_to_end(path)
                return cached_k
            try:
                st = os.stat(path)
                ck = f"{path}|{st.st_mtime_ns}|{st.st_size}"
            except OSError:
                ck = path
            self._hs_path_key_cache[path] = ck
            while len(self._hs_path_key_cache) > self.HS_PATH_KEY_CACHE_MAX:
                self._hs_path_key_cache.popitem(last=False)
            return ck
        if raw_bytes:
            return f"bytes:{hash((len(raw_bytes), raw_bytes[:48], raw_bytes[-48:]))}"
        return ""

    def _is_swf_asset(self, path: str, raw_bytes: bytes | None) -> bool:
        if path and path.lower().endswith(".swf"):
            return True
        if raw_bytes and raw_bytes[:3] in (b"CWS", b"FWS"):
            return True
        return False

    def _swf_clip_from_spec(self, path: str, raw_bytes: bytes | None) -> SwfAnimationClip | None:
        key = self._asset_cache_key(path, raw_bytes)
        if not key:
            return None
        if key in self._hs_swf_cache:
            self._hs_swf_cache.move_to_end(key)
            return self._hs_swf_cache[key]
        data = raw_bytes
        if not data and path and os.path.isfile(path):
            try:
                data = Path(path).read_bytes()
            except OSError:
                data = None
        clip = decode_swf_clip(data) if data else None
        self._hs_swf_cache[key] = clip
        while len(self._hs_swf_cache) > self.HS_SWF_CACHE_MAX:
            self._hs_swf_cache.popitem(last=False)
        return clip

    def _resolve_drawable_frame(
        self, path: str, raw_bytes: bytes | None, elapsed_s: float
    ) -> tuple[QPixmap | QImage | None, Any, int | None, int, int]:
        """
        Resuelve `(pixmap_or_qimage, tex_key, dynamic_rev, width, height)` para PNG/JPG/WebP o SWF (estático/animado).
        - Imágenes estáticas y SWF de 1 cuadro quedan residentes en VRAM (`dynamic_rev = None`).
        - SWF animados cuadro a cuadro actualizan su textura en VRAM *in-place* con `dynamic_rev`.
        """
        key = self._asset_cache_key(path, raw_bytes)
        if not key:
            return None, None, None, 0, 0

        if self._is_swf_asset(path, raw_bytes):
            clip = self._swf_clip_from_spec(path, raw_bytes)
            if clip is None:
                return None, None, None, 0, 0
            if clip.is_animated:
                qimg, rev = clip.render_frame(elapsed_s)
                if qimg is None or qimg.isNull():
                    return None, None, None, 0, 0
                return qimg, ("hs_swf_anim", key), rev, qimg.width(), qimg.height()
            if key not in self._hs_pix_cache:
                q0 = clip.first_image()
                self._hs_pix_cache[key] = QPixmap.fromImage(q0) if (q0 is not None and not q0.isNull()) else QPixmap()
                while len(self._hs_pix_cache) > self.HS_PIX_CACHE_MAX:
                    self._hs_pix_cache.popitem(last=False)
            else:
                self._hs_pix_cache.move_to_end(key)
            pm = self._hs_pix_cache[key]
            return (pm, ("hs_pm", pm.cacheKey()), None, pm.width(), pm.height()) if not pm.isNull() else (None, None, None, 0, 0)

        if key not in self._hs_pix_cache:
            if path:
                prefix = f"{path}|"
                for old_k in [k for k in self._hs_pix_cache if k == path or k.startswith(prefix)]:
                    self._hs_pix_cache.pop(old_k, None)
            pm = QPixmap()
            if path:
                pm = QPixmap(path)
            elif raw_bytes:
                pm.loadFromData(raw_bytes)
            self._hs_pix_cache[key] = pm
            while len(self._hs_pix_cache) > self.HS_PIX_CACHE_MAX:
                self._hs_pix_cache.popitem(last=False)
        else:
            self._hs_pix_cache.move_to_end(key)
        pm = self._hs_pix_cache[key]
        if pm.isNull():
            return None, None, None, 0, 0
        return pm, ("hs_pm", pm.cacheKey()), None, pm.width(), pm.height()

    def _pix_from_spec(self, path: str, raw_bytes: bytes | None, elapsed_s: float = 0.0) -> QPixmap:
        obj, _tk, _rev, _w, _h = self._resolve_drawable_frame(path, raw_bytes, elapsed_s)
        if isinstance(obj, QPixmap):
            return obj
        if isinstance(obj, QImage) and not obj.isNull():
            return QPixmap.fromImage(obj)
        return QPixmap()

    # ------------------------------------------------------------------
    # Selección de Theme, Puntero, Videos y Partículas
    # ------------------------------------------------------------------
    def _resolve_active_theme(self) -> HyperSpinThemeSpec | None:
        g = self.games[self.selected_index] if (self.games and 0 <= self.selected_index < len(self.games)) else {}
        list_name = str(g.get("list_name") or g.get("origin_list_name") or "").strip()
        rom_name = str(g.get("rom_name") or g.get("title") or g.get("name") or g.get("platform") or "").strip()

        if self._studio_theme_overrides:
            if rom_name.lower() in self._studio_theme_overrides:
                return self._studio_theme_overrides[rom_name.lower()]
            if "*" in self._studio_theme_overrides:
                return self._studio_theme_overrides["*"]

        list_bezel = str((getattr(self, "list_info", None) or {}).get("bezel_path") or "").strip()
        game_bezel = str(g.get("bezel_path") or "").strip()
        roots = [list_bezel, game_bezel] if g.get("is_menu_target") else [game_bezel, list_bezel]
        for root in roots:
            if not root:
                continue
            spec = resolve_hyperspin_theme(root, list_name=list_name, rom_name=rom_name)
            if spec is not None:
                return spec
        return None

    def _resolve_item_media_in_folder(self, game: dict, folder_key: str, exts: tuple[str, ...]) -> str:
        list_folder = str((getattr(self, "list_info", None) or {}).get(folder_key) or "").strip()
        game_folder = str(game.get(folder_key) or "").strip()
        folders = [list_folder, game_folder] if game.get("is_menu_target") else [game_folder, list_folder]
        stems: list[str] = []
        for s in (game.get("rom_name"), game.get("title"), game.get("name"), game.get("platform")):
            st = str(s or "").strip()
            if st and st not in stems:
                stems.append(st)
        for folder in folders:
            if not folder:
                continue
            for stem in stems:
                hit = find_media_file(folder, stem, exts)
                if hit and os.path.isfile(hit):
                    return hit
        return ""

    def _clear_selected_media(self):
        self._hs_theme = None
        self._hs_theme_idx = -1
        self._hs_max_entrance_s = 0.0
        self._hs_has_continuous_fx = False
        if hasattr(self, "_hs_anim_timer") and self._hs_anim_timer.isActive():
            self._hs_anim_timer.stop()
        self._hs_particles.set_preset("none")
        self._set_hs_background_video("")
        self._pix_pointer = self._default_pix_pointer
        super()._clear_selected_media()

    def _sync_hs_anim_timer_state(self) -> None:
        theme = self._hs_theme
        max_end = 0.0
        cont = self._hs_particles.preset != "none"
        if theme is not None:
            if theme.reload_backgrounds_sec > 0.0 and (
                len(theme.extra_background_paths) + len(theme.extra_background_bytes) > 0
            ):
                cont = True
            layers = list(theme.artworks.values())
            if theme.video is not None:
                layers.append(theme.video)
            for lyr in layers:
                if lyr.anim_type and lyr.anim_type.lower() != "none":
                    max_end = max(max_end, float(lyr.delay or 0.0) + float(lyr.time or 0.0))
                if lyr.rest and lyr.rest.lower() != "none":
                    cont = True
                if self._is_swf_asset(lyr.image_path, lyr.image_bytes):
                    clip = self._swf_clip_from_spec(lyr.image_path, lyr.image_bytes)
                    if clip is not None and clip.is_animated:
                        cont = True
            for p_item, b_item in (
                (theme.background_path, theme.background_bytes),
                (theme.video_overlay_path, theme.video_overlay_bytes),
            ):
                if self._is_swf_asset(p_item, b_item):
                    clip = self._swf_clip_from_spec(p_item, b_item)
                    if clip is not None and clip.is_animated:
                        cont = True
        self._hs_max_entrance_s = max_end
        self._hs_has_continuous_fx = cont
        if cont or max_end > 0.0:
            if not self._hs_anim_timer.isActive():
                self._hs_anim_timer.start()
        elif self._hs_anim_timer.isActive():
            self._hs_anim_timer.stop()

    def _update_current_selection(self):
        super()._update_current_selection()
        if not self.games or not (0 <= self.selected_index < len(self.games)):
            self._pix_pointer = self._default_pix_pointer
            self._set_hs_background_video("")
            return
        self._hs_theme = self._resolve_active_theme()
        self._hs_theme_idx = self.selected_index
        self._hs_anim_clock.restart()

        # Configurar partículas del Theme HyperSpin o preset del layout
        raw_pt = (
            (self._hs_theme.particle_preset if self._hs_theme and self._hs_theme.particle_preset != "none" else None)
            or getattr(self, "_studio_particle_preset", None)
            or self.PARTICLE_PRESET
        )
        self._hs_particles.set_preset(normalize_particle_preset(raw_pt))
        self._sync_hs_anim_timer_state()

        # Configurar video de fondo animado del Theme (si existe Background.mp4/.webm o video de fondo de lista)
        bg_vid = (self._hs_theme.background_video_path if self._hs_theme else "") or str(
            (getattr(self, "list_info", None) or {}).get("bg_video_path") or ""
        ).strip()
        self._set_hs_background_video(bg_vid)

        game = self.games[self.selected_index]

        ptr_path = self._resolve_item_media_in_folder(game, "marquee_path", IMAGE_EXTS)
        if not ptr_path:
            list_ptr_dir = str((getattr(self, "list_info", None) or {}).get("marquee_path") or "").strip()
            game_ptr_dir = str(game.get("marquee_path") or "").strip()
            for pdir in (list_ptr_dir, game_ptr_dir):
                if pdir:
                    cand_def = find_media_file(pdir, "default", IMAGE_EXTS)
                    if cand_def and os.path.isfile(cand_def):
                        ptr_path = cand_def
                        break
        if ptr_path:
            pm = self._pix_from_spec(ptr_path, None)
            self._pix_pointer = pm if not pm.isNull() else self._default_pix_pointer
        else:
            self._pix_pointer = self._default_pix_pointer
        self.animate_pointer(enabled=bool(self._pix_pointer))

        video_path = self._resolve_item_media_in_folder(game, "video_path", VIDEO_EXTS)
        if not video_path and self._hs_theme and self._hs_theme.theme_video_path and os.path.isfile(self._hs_theme.theme_video_path):
            video_path = self._hs_theme.theme_video_path
        if not video_path:
            self._gpu_video_surface.clear()
            self._current_video_image = None
        self._queue_video_playback(video_path if video_path else None)

    def _get_effective_video_path(self, game: dict) -> str:
        v = super()._get_effective_video_path(game) if hasattr(super(), "_get_effective_video_path") else ""
        if v:
            return v
        if self._hs_theme and self._hs_theme.theme_video_path:
            return self._hs_theme.theme_video_path
        return ""

    # ------------------------------------------------------------------
    # Primitivas Compartidas y Compositor 100 % GPU (OpenGL)
    # ------------------------------------------------------------------
    def _draw_pointer(self, painter, sr: QRect):
        """Dibuja el puntero manteniendo su relación de aspecto original (compatible con QPainter y _WheelGpuCollector)."""
        if not self._pix_pointer or self._pix_pointer.isNull() or not self.games:
            return
        fade_factor = (self._wheel_alpha / 255.0) if self.WHEEL_FADEOUT_DELAY_MS else 1.0
        if fade_factor <= 0.01:
            return

        sx, sy, sw, sh = sr.x(), sr.y(), sr.width(), sr.height()
        ptr_h = int(sh * 0.24)
        pm_w = max(1, self._pix_pointer.width())
        pm_h = max(1, self._pix_pointer.height())
        ptr_w = max(24, int(round(ptr_h * (pm_w / pm_h))))

        slot_center_y_ratio = self.CONVEYOR_Y[7] + (self.CONVEYOR_H[7] / 2.0)
        ptr_y = sy + int(sh * slot_center_y_ratio) - (ptr_h // 2)

        edge_margin = max(4, int(sw * 0.004))
        base_x = sx + sw - edge_margin - ptr_w
        pulse_offset = int(sw * (self._pointer_rest_x_ratio - self._pointer_current_x_ratio))
        idle_osc = int(sw * (math.sin(self._pointer_anim_tick * (8.0 / 60.0)) * 0.009375))
        ptr_x = base_x - pulse_offset + idle_osc

        painter.save()
        painter.setOpacity(painter.opacity() * fade_factor)
        painter.drawPixmap(ptr_x, ptr_y, ptr_w, ptr_h, self._pix_pointer)
        painter.restore()

    @staticmethod
    def _canon_quad_to_ndc(
        cx: float,
        cy: float,
        w: float,
        h: float,
        rot_deg: float,
        sx_scale: float,
        sy_scale: float,
        sr: QRect,
        vp_w: int,
        vp_h: int,
        local_offset_x: float = 0.0,
        local_offset_y: float = 0.0,
    ) -> list[tuple[float, float]]:
        t = QTransform()
        t.translate(float(sr.x()), float(sr.y()))
        t.scale(sr.width() / 1920.0, sr.height() / 1080.0)
        t.translate(cx, cy)
        if abs(rot_deg) > 1e-4:
            t.rotate(rot_deg)
        if sx_scale != 1.0 or sy_scale != 1.0:
            t.scale(sx_scale, sy_scale)
        x0 = local_offset_x - w * 0.5
        y0 = local_offset_y - h * 0.5
        corners = [
            t.map(QPointF(x0, y0)),
            t.map(QPointF(x0 + w, y0)),
            t.map(QPointF(x0 + w, y0 + h)),
            t.map(QPointF(x0, y0 + h)),
        ]
        return [pixels_to_ndc(pt.x(), pt.y(), vp_w, vp_h) for pt in corners]

    def _emit_gpu_video_and_overlay(
        self,
        cmds: list[GpuQuadCommand],
        theme: HyperSpinThemeSpec | None,
        v_layer: HyperSpinLayerSpec | None,
        tv_rect_px: QRect,
        elapsed_s: float,
        sr: QRect,
        vp_w: int,
        vp_h: int,
        vid_shader: str,
        fx_elapsed: float,
    ) -> None:
        ov_obj, ov_tk, ov_rev, ov_iw, ov_ih = (
            self._resolve_drawable_frame(theme.video_overlay_path, theme.video_overlay_bytes, elapsed_s)
            if theme
            else (None, None, None, 0, 0)
        )
        has_ov = ov_obj is not None
        has_vid = self._gpu_video_surface.has_video

        if v_layer is not None:
            dx, dy, sx, sy, opacity, rot_delta = compute_hyperspin_layer_transform(v_layer, elapsed_s)
            if opacity <= 0.01:
                return
            cx, cy = v_layer.x + dx, v_layer.y + dy
            tot_r = v_layer.r + rot_delta
            vw = float(tv_rect_px.width())
            vh = float(tv_rect_px.height())

            vid_pts = self._canon_quad_to_ndc(cx, cy, vw, vh, tot_r, sx, sy, sr, vp_w, vp_h)
            ov_pts: list[tuple[float, float]] = []
            if has_ov:
                s_sc = theme.size_scale if theme else (1080.0 / 768.0)
                ov_w = v_layer.overlay_w if v_layer.overlay_w is not None else float(ov_iw) * s_sc
                ov_h = v_layer.overlay_h if v_layer.overlay_h is not None else float(ov_ih) * s_sc
                ov_pts = self._canon_quad_to_ndc(
                    cx,
                    cy,
                    ov_w,
                    ov_h,
                    tot_r,
                    sx,
                    sy,
                    sr,
                    vp_w,
                    vp_h,
                    local_offset_x=v_layer.overlay_offset_x,
                    local_offset_y=v_layer.overlay_offset_y,
                )

            if v_layer.overlay_below and has_ov:
                cmds.append(
                    GpuQuadCommand(
                        kind="pixmap",
                        dst_ndc_pts=ov_pts,
                        opacity=opacity,
                        tex_key=ov_tk,
                        pixmap=ov_obj,
                        dynamic_rev=ov_rev,
                    )
                )
            if has_vid:
                cmds.append(
                    GpuQuadCommand(
                        kind="video",
                        dst_ndc_pts=vid_pts,
                        opacity=opacity,
                        video_surface=self._gpu_video_surface,
                        shader_preset=vid_shader,
                        shader_elapsed=fx_elapsed,
                        target_px=(max(16, int(round(vw))), max(16, int(round(vh)))),
                    )
                )
            if (not v_layer.overlay_below) and has_ov:
                cmds.append(
                    GpuQuadCommand(
                        kind="pixmap",
                        dst_ndc_pts=ov_pts,
                        opacity=opacity,
                        tex_key=ov_tk,
                        pixmap=ov_obj,
                        dynamic_rev=ov_rev,
                    )
                )
        else:
            pts = self._canon_quad_to_ndc(
                tv_rect_px.center().x(),
                tv_rect_px.center().y(),
                float(tv_rect_px.width()),
                float(tv_rect_px.height()),
                0.0,
                1.0,
                1.0,
                sr,
                vp_w,
                vp_h,
            )
            if has_vid:
                cmds.append(
                    GpuQuadCommand(
                        kind="video",
                        dst_ndc_pts=pts,
                        opacity=1.0,
                        video_surface=self._gpu_video_surface,
                        shader_preset=vid_shader,
                        shader_elapsed=fx_elapsed,
                    )
                )
            if has_ov:
                cmds.append(
                    GpuQuadCommand(
                        kind="pixmap",
                        dst_ndc_pts=pts,
                        opacity=1.0,
                        tex_key=ov_tk,
                        pixmap=ov_obj,
                        dynamic_rev=ov_rev,
                    )
                )

    def _build_gpu_scene(self, log_w: int, log_h: int) -> tuple[list[GpuQuadCommand], dict[str, Any]]:
        sr = self._get_target_rect()
        theme = self._hs_theme
        elapsed_s = self._hs_anim_clock.elapsed() / 1000.0
        fx_elapsed = max(0.0, time.monotonic() - self._hs_fx_start_ts)

        raw_sh = normalize_shader_preset(getattr(self, "_studio_shader_preset", None) or self.SHADER_PRESET)
        sh_target = str(getattr(self, "_studio_shader_target", None) or self.SHADER_TARGET or "tv_rect").strip().lower()
        vid_shader = raw_sh if sh_target == "tv_rect" else "none"
        global_shader = raw_sh if sh_target == "global" else "none"

        cmds: list[GpuQuadCommand] = []
        bg_pts = build_rect_ndc_points(float(sr.x()), float(sr.y()), float(sr.width()), float(sr.height()), log_w, log_h)

        # 1. Fondo del Theme (Video de Fondo GPU, <reloadbackgrounds> multicapa o Imagen/SWF)
        if self._gpu_bg_video_surface.has_video and self._active_bg_video_path:
            cmds.append(
                GpuQuadCommand(
                    kind="video",
                    dst_ndc_pts=bg_pts,
                    opacity=1.0,
                    video_surface=self._gpu_bg_video_surface,
                )
            )
        elif theme is not None:
            all_bgs: list[tuple[str, bytes | None]] = []
            if theme.background_path or theme.background_bytes:
                all_bgs.append((theme.background_path, theme.background_bytes))
            for ep in theme.extra_background_paths:
                all_bgs.append((ep, None))
            for eb in theme.extra_background_bytes:
                all_bgs.append(("", eb))

            if len(all_bgs) > 1 and theme.reload_backgrounds_sec > 0.0:
                period = max(0.5, theme.reload_backgrounds_sec)
                pos = elapsed_s / period
                idx0 = int(pos) % len(all_bgs)
                idx1 = (idx0 + 1) % len(all_bgs)
                frac = pos - math.floor(pos)
                blend = max(0.0, (frac - 0.80) / 0.20) if frac > 0.80 else 0.0

                b0_obj, b0_tk, b0_rev, _, _ = self._resolve_drawable_frame(all_bgs[idx0][0], all_bgs[idx0][1], elapsed_s)
                if b0_obj is not None:
                    cmds.append(
                        GpuQuadCommand(kind="pixmap", dst_ndc_pts=bg_pts, opacity=1.0, tex_key=b0_tk, pixmap=b0_obj, dynamic_rev=b0_rev)
                    )
                if blend > 0.01:
                    b1_obj, b1_tk, b1_rev, _, _ = self._resolve_drawable_frame(all_bgs[idx1][0], all_bgs[idx1][1], elapsed_s)
                    if b1_obj is not None:
                        cmds.append(
                            GpuQuadCommand(kind="pixmap", dst_ndc_pts=bg_pts, opacity=blend, tex_key=b1_tk, pixmap=b1_obj, dynamic_rev=b1_rev)
                        )
            elif all_bgs:
                b_obj, b_tk, b_rev, _, _ = self._resolve_drawable_frame(all_bgs[0][0], all_bgs[0][1], elapsed_s)
                if b_obj is not None:
                    cmds.append(
                        GpuQuadCommand(kind="pixmap", dst_ndc_pts=bg_pts, opacity=1.0, tex_key=b_tk, pixmap=b_obj, dynamic_rev=b_rev)
                    )

        # 2. Rectángulo del video
        v_layer = theme.video if (theme and theme.video) else None
        if v_layer:
            vw = v_layer.w or 800.0
            vh = v_layer.h or 600.0
            vx = v_layer.x - vw / 2.0
            vy = v_layer.y - vh / 2.0
            tv_rect_px = QRect(int(round(vx)), int(round(vy)), int(round(vw)), int(round(vh)))
            self.TV_RECT = (vx / 1920.0, vy / 1080.0, vw / 1920.0, vh / 1080.0)
        else:
            tv_rect_px = QRect(220, 220, 960, 640)
            self.TV_RECT = (220.0 / 1920.0, 220.0 / 1080.0, 960.0 / 1920.0, 640.0 / 1080.0)

        if v_layer and v_layer.below:
            self._emit_gpu_video_and_overlay(cmds, theme, v_layer, tv_rect_px, elapsed_s, sr, log_w, log_h, vid_shader, fx_elapsed)

        # 3. Artworks dinámicos (artwork1..artworkN con SWF estático o animado en VRAM)
        if theme:
            art_keys = sorted(
                theme.artworks.keys(),
                key=lambda k: int(k[7:]) if k.startswith("artwork") and k[7:].isdigit() else 999,
            )
            for key in art_keys:
                layer = theme.artworks[key]
                obj, tk, rev, iw, ih = self._resolve_drawable_frame(layer.image_path, layer.image_bytes, elapsed_s)
                if obj is None or iw <= 0 or ih <= 0:
                    continue
                dx, dy, sx, sy, opacity, rot_delta = compute_hyperspin_layer_transform(layer, elapsed_s)
                if opacity <= 0.01:
                    continue
                w = layer.w if layer.w is not None else float(iw) * theme.size_scale
                h = layer.h if layer.h is not None else float(ih) * theme.size_scale
                pts = self._canon_quad_to_ndc(layer.x + dx, layer.y + dy, w, h, layer.r + rot_delta, sx, sy, sr, log_w, log_h)
                cmds.append(
                    GpuQuadCommand(
                        kind="pixmap",
                        dst_ndc_pts=pts,
                        opacity=opacity,
                        tex_key=tk,
                        pixmap=obj,
                        dynamic_rev=rev,
                    )
                )

        # 4. Video encima si below == False
        if not (v_layer and v_layer.below):
            self._emit_gpu_video_and_overlay(cmds, theme, v_layer, tv_rect_px, elapsed_s, sr, log_w, log_h, vid_shader, fx_elapsed)

        # 5. Sombra de ruleta, Ruleta curva de 14 nodos, Puntero y Barra inferior vía _WheelGpuCollector
        dpr = max(1.0, float(self.devicePixelRatioF() or 1.0))
        map_screen_pts = lambda qpts: [pixels_to_ndc(pt.x(), pt.y(), log_w, log_h) for pt in qpts]
        collector = _WheelGpuCollector(self, map_screen_pts, 1.0, dpr_boost=dpr)
        self._draw_wheel_shadow_layer(collector, sr)
        self._draw_wheel_conveyor(collector, sr)
        self._draw_pointer(collector, sr)
        self._draw_bottom_bar(collector, sr)
        collector._flush_vbatch()
        cmds.extend(collector.commands)

        parts = self._hs_particles if self._hs_particles.preset != "none" else None
        return cmds, {
            "global_shader": global_shader,
            "elapsed": fx_elapsed,
            "particles": parts,
            "particle_scale": max(0.45, min(1.5, log_w / 1280.0)),
        }

    # ------------------------------------------------------------------
    # Respaldo Software (QPainter — modo 'software' o entorno headless)
    # ------------------------------------------------------------------
    def _draw_hs_layer(
        self,
        painter: QPainter,
        layer: HyperSpinLayerSpec,
        pm: QPixmap,
        elapsed_s: float,
        size_scale: float = 1080.0 / 768.0,
    ):
        if pm.isNull():
            return
        dx, dy, sx, sy, opacity, rot_delta = compute_hyperspin_layer_transform(layer, elapsed_s)
        if opacity <= 0.01:
            return

        w = layer.w if layer.w is not None else float(pm.width()) * size_scale
        h = layer.h if layer.h is not None else float(pm.height()) * size_scale

        painter.save()
        painter.setOpacity(opacity)
        painter.translate(layer.x + dx, layer.y + dy)
        tot_r = layer.r + rot_delta
        if tot_r:
            painter.rotate(tot_r)
        if sx != 1.0 or sy != 1.0:
            painter.scale(sx, sy)
        painter.drawPixmap(QRectF(-w / 2.0, -h / 2.0, w, h), pm, QRectF(pm.rect()))
        painter.restore()

    def _draw_video_and_overlay(
        self,
        painter: QPainter,
        theme: HyperSpinThemeSpec | None,
        v_layer: HyperSpinLayerSpec | None,
        tv_rect_px: QRect,
        elapsed_s: float,
    ):
        ov_pm = self._pix_from_spec(theme.video_overlay_path, theme.video_overlay_bytes, elapsed_s) if theme else QPixmap()
        has_ov = not ov_pm.isNull()
        has_vid = bool(getattr(self, "_current_video_image", None) and not self._current_video_image.isNull())

        if v_layer:
            dx, dy, sx, sy, opacity, rot_delta = compute_hyperspin_layer_transform(v_layer, elapsed_s)
            if opacity <= 0.01:
                return
            cx, cy = v_layer.x + dx, v_layer.y + dy
            vw = float(tv_rect_px.width())
            vh = float(tv_rect_px.height())
            vid_local_rect = QRectF(-vw / 2.0, -vh / 2.0, vw, vh)

            if has_ov:
                s_sc = theme.size_scale if theme else (1080.0 / 768.0)
                ov_w = v_layer.overlay_w if v_layer.overlay_w is not None else float(ov_pm.width()) * s_sc
                ov_h = v_layer.overlay_h if v_layer.overlay_h is not None else float(ov_pm.height()) * s_sc
                ov_local_rect = QRectF(
                    v_layer.overlay_offset_x - ov_w / 2.0,
                    v_layer.overlay_offset_y - ov_h / 2.0,
                    ov_w,
                    ov_h,
                )

            painter.save()
            painter.setOpacity(opacity)
            painter.translate(cx, cy)
            tot_r = v_layer.r + rot_delta
            if tot_r:
                painter.rotate(tot_r)
            if sx != 1.0 or sy != 1.0:
                painter.scale(sx, sy)

            if v_layer.overlay_below and has_ov:
                painter.drawPixmap(ov_local_rect, ov_pm, QRectF(ov_pm.rect()))
            if has_vid:
                painter.drawImage(vid_local_rect, self._current_video_image)
            if (not v_layer.overlay_below) and has_ov:
                painter.drawPixmap(ov_local_rect, ov_pm, QRectF(ov_pm.rect()))
            painter.restore()
        else:
            if has_vid:
                painter.drawImage(tv_rect_px, self._current_video_image)
            if has_ov:
                painter.drawPixmap(tv_rect_px, ov_pm)

    def paintEvent(self, event):
        if self.is_gpu_active():
            return
        painter = QPainter(self)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing, True)
        painter.setRenderHint(QPainter.RenderHint.SmoothPixmapTransform, True)
        try:
            painter.fillRect(self.rect(), QColor(0, 0, 0))
            sr = self._get_target_rect()
            theme = self._hs_theme
            elapsed_s = self._hs_anim_clock.elapsed() / 1000.0

            painter.save()
            painter.translate(sr.x(), sr.y())
            painter.scale(sr.width() / 1920.0, sr.height() / 1080.0)

            # 1. Fondo del Theme
            if self._bg_video_fallback_img is not None and not self._bg_video_fallback_img.isNull():
                painter.drawImage(QRect(0, 0, 1920, 1080), self._bg_video_fallback_img)
            elif theme:
                bg_pm = self._pix_from_spec(theme.background_path, theme.background_bytes, elapsed_s)
                if not bg_pm.isNull():
                    painter.drawPixmap(QRect(0, 0, 1920, 1080), bg_pm)

            # 2. Rectángulo del video
            v_layer = theme.video if (theme and theme.video) else None
            if v_layer:
                vw = v_layer.w or 800.0
                vh = v_layer.h or 600.0
                vx = v_layer.x - vw / 2.0
                vy = v_layer.y - vh / 2.0
                tv_rect_px = QRect(int(round(vx)), int(round(vy)), int(round(vw)), int(round(vh)))
                self.TV_RECT = (vx / 1920.0, vy / 1080.0, vw / 1920.0, vh / 1080.0)
            else:
                tv_rect_px = QRect(220, 220, 960, 640)
                self.TV_RECT = (220.0 / 1920.0, 220.0 / 1080.0, 960.0 / 1920.0, 640.0 / 1080.0)

            if v_layer and v_layer.below:
                self._draw_video_and_overlay(painter, theme, v_layer, tv_rect_px, elapsed_s)

            # 3. Artworks dinámicos (incluyendo SWF animados cuadro a cuadro)
            if theme:
                art_keys = sorted(
                    theme.artworks.keys(),
                    key=lambda k: int(k[7:]) if k.startswith("artwork") and k[7:].isdigit() else 999,
                )
                for key in art_keys:
                    layer = theme.artworks[key]
                    pm = self._pix_from_spec(layer.image_path, layer.image_bytes, elapsed_s)
                    self._draw_hs_layer(painter, layer, pm, elapsed_s, size_scale=theme.size_scale)

            # 4. Video encima si below == False
            if not (v_layer and v_layer.below):
                self._draw_video_and_overlay(painter, theme, v_layer, tv_rect_px, elapsed_s)

            painter.restore()

            # 5. Sombra de ruleta, Ruleta de Wheels, Puntero, Barra inferior y Partículas
            self._draw_wheel_shadow_layer(painter, sr)
            self._draw_wheel_conveyor(painter, sr)
            self._draw_pointer(painter, sr)
            self._draw_bottom_bar(painter, sr)
            if self._hs_particles.preset != "none":
                self._hs_particles.paint(painter, QRectF(sr), scale=max(0.45, min(1.5, sr.width() / 1280.0)))
        finally:
            painter.end()
