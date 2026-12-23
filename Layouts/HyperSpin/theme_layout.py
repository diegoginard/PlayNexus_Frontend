import math
import os
from pathlib import Path

from PySide6.QtCore import Qt, QRect, QRectF, QElapsedTimer, QTimer
from PySide6.QtGui import QColor, QFont, QPainter, QPixmap

from playnexus.services.media import find_media_file, IMAGE_EXTS, VIDEO_EXTS
from playnexus.services.hyperspin_theme import (
    HyperSpinLayerSpec,
    HyperSpinThemeSpec,
    clear_hyperspin_theme_cache,
    compute_hyperspin_layer_transform,
    decode_swf_image,
    resolve_hyperspin_theme,
)
from playnexus.ui.layout_studio.runtime_hook import install_studio_overrides
from playnexus.ui.layouts.theme_base import CommonThemeLayout


class ThemeLayout(CommonThemeLayout):
    """Layout universal compatible con Themes de HyperSpin (carpetas y .zip) en 100% GPU."""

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

    # 4. Configuración Geométrica y Métricas (hereda CONVEYOR_* normalizados de CommonThemeLayout)
    WHEEL_FADEOUT_DELAY_MS = 3000
    SHADER_PRESET = None
    SHADER_TARGET = 'tv_rect'
    PARTICLE_PRESET = None

    def __init__(self, theme_name: str = "HyperSpin", parent=None):
        super().__init__(theme_name=theme_name, parent=parent)
        self._hs_theme: HyperSpinThemeSpec | None = None
        self._hs_theme_idx: int = -1
        self._studio_theme_overrides: dict[str, HyperSpinThemeSpec] = {}
        self._default_pix_pointer: QPixmap | None = self._pix_pointer
        self._hs_pix_cache: dict[str, QPixmap] = {}
        self._hs_anim_clock = QElapsedTimer()
        self._hs_anim_clock.start()

        self._hs_anim_timer = QTimer(self)
        self._hs_anim_timer.setInterval(16)
        self._hs_anim_timer.timeout.connect(self._on_hs_anim_tick)
        self._hs_anim_timer.start()

        self.configure_animations()

    def configure_animations(self):
        """Configura animaciones compartidas de theme_base.py."""
        self.animate_pointer()

    def _on_hs_anim_tick(self):
        if self.isVisible():
            self.update()

    def set_studio_theme_override(self, spec: HyperSpinThemeSpec | None, item_key: str = "*") -> None:
        """Inyecta una especificación en vivo desde Layout Studio para previsualizar en Sandbox sin reiniciar."""
        norm_key = (item_key or "*").strip().lower()
        if spec is None:
            self._studio_theme_overrides.pop(norm_key, None)
        else:
            self._studio_theme_overrides[norm_key] = spec
        self._hs_theme_idx = -1
        self._update_current_selection()
        self.update()

    def reload_hyperspin_theme(self) -> None:
        """Limpia cachés de XML/texturas del theme activo y recarga en caliente sin reiniciar."""
        clear_hyperspin_theme_cache()
        self._hs_pix_cache.clear()
        self._hs_theme_idx = -1
        self._update_current_selection()
        self.update()

    def _pix_from_spec(self, path: str, raw_bytes: bytes | None) -> QPixmap:
        if path:
            try:
                st = os.stat(path)
                key = f"{path}|{st.st_mtime_ns}|{st.st_size}"
            except OSError:
                key = path
        elif raw_bytes:
            key = f"bytes:{hash(raw_bytes)}"
        else:
            return QPixmap()
        if key in self._hs_pix_cache:
            return self._hs_pix_cache[key]
        if path:
            prefix = f"{path}|"
            for old_k in [k for k in self._hs_pix_cache if k == path or k.startswith(prefix)]:
                self._hs_pix_cache.pop(old_k, None)
        pm = QPixmap()
        if path and path.lower().endswith(".swf"):
            try:
                qimg = decode_swf_image(Path(path).read_bytes())
                if qimg is not None and not qimg.isNull():
                    pm = QPixmap.fromImage(qimg)
            except Exception:
                pass
        elif raw_bytes and raw_bytes[:3] in (b"CWS", b"FWS"):
            qimg = decode_swf_image(raw_bytes)
            if qimg is not None and not qimg.isNull():
                pm = QPixmap.fromImage(qimg)
        elif path:
            pm = QPixmap(path)
        elif raw_bytes:
            pm.loadFromData(raw_bytes)
        self._hs_pix_cache[key] = pm
        return pm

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
        # Si es ítem de menú, priorizar la carpeta de themes configurada en el menú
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

    def _update_current_selection(self):
        super()._update_current_selection()
        if not self.games or not (0 <= self.selected_index < len(self.games)):
            self._pix_pointer = self._default_pix_pointer
            return
        self._hs_theme = self._resolve_active_theme()
        self._hs_theme_idx = self.selected_index
        self._hs_anim_clock.restart()

        game = self.games[self.selected_index]

        # Pointer personalizado desde Carpeta Pointers (marquee_path), con fallback a <Carpeta Pointers>/default.png y luego pointers/default.png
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

        # Video desde Carpeta Videos (video_path) o fallback al video dentro de la carpeta del theme
        video_path = self._resolve_item_media_in_folder(game, "video_path", VIDEO_EXTS)
        if not video_path and self._hs_theme and self._hs_theme.theme_video_path and os.path.isfile(self._hs_theme.theme_video_path):
            video_path = self._hs_theme.theme_video_path
        self._queue_video_playback(video_path if video_path else None)

    def _get_effective_video_path(self, game: dict) -> str:
        v = super()._get_effective_video_path(game) if hasattr(super(), "_get_effective_video_path") else ""
        if v:
            return v
        if self._hs_theme and self._hs_theme.theme_video_path:
            return self._hs_theme.theme_video_path
        return ""

    def _draw_pointer(self, painter: QPainter, sr: QRect):
        """Dibuja el puntero manteniendo su relación de aspecto original y su animación."""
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

        visible_w = ptr_w
        edge_margin = max(4, int(sw * 0.004))
        base_x = sx + sw - edge_margin - visible_w
        pulse_offset = int(sw * (self._pointer_rest_x_ratio - self._pointer_current_x_ratio))
        idle_osc = int(sw * (math.sin(self._pointer_anim_tick * (8.0 / 60.0)) * 0.009375))
        ptr_x = base_x - pulse_offset + idle_osc

        painter.save()
        painter.setOpacity(painter.opacity() * fade_factor)
        painter.drawPixmap(ptr_x, ptr_y, ptr_w, ptr_h, self._pix_pointer)
        painter.restore()

    def _draw_hs_layer(self, painter: QPainter, layer: HyperSpinLayerSpec, pm: QPixmap, elapsed_s: float, size_scale: float = 1080.0 / 768.0):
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
        """Dibuja el video y su marco Video.png en 1920x1080 respetando escala real, offsets, overlaybelow y animación."""
        ov_pm = self._pix_from_spec(theme.video_overlay_path, theme.video_overlay_bytes) if theme else QPixmap()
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
        painter = QPainter(self)
        painter.setRenderHint(QPainter.Antialiasing, True)
        painter.setRenderHint(QPainter.SmoothPixmapTransform, True)
        try:
            painter.fillRect(self.rect(), QColor(0, 0, 0))
            sr = self._get_target_rect()
            if self._hs_theme_idx != self.selected_index:
                self._update_current_selection()
            theme = self._hs_theme
            elapsed_s = self._hs_anim_clock.elapsed() / 1000.0

            # Dibujar capas HyperSpin en espacio canónico 1920x1080 mapeado a sr
            painter.save()
            painter.translate(sr.x(), sr.y())
            painter.scale(sr.width() / 1920.0, sr.height() / 1080.0)

            # 1. Fondo del Theme
            if theme:
                bg_pm = self._pix_from_spec(theme.background_path, theme.background_bytes)
                if not bg_pm.isNull():
                    painter.drawPixmap(QRect(0, 0, 1920, 1080), bg_pm)

            # 2. Rectángulo del video en 1920x1080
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

            # 3. Artworks dinámicos (artwork1..artworkN en orden numérico)
            if theme:
                art_keys = sorted(
                    theme.artworks.keys(),
                    key=lambda k: int(k[7:]) if k.startswith("artwork") and k[7:].isdigit() else 999,
                )
                for key in art_keys:
                    layer = theme.artworks[key]
                    pm = self._pix_from_spec(layer.image_path, layer.image_bytes)
                    self._draw_hs_layer(painter, layer, pm, elapsed_s, size_scale=theme.size_scale)

            # 4. Video y overlay encima si below == False
            if not (v_layer and v_layer.below):
                self._draw_video_and_overlay(painter, theme, v_layer, tv_rect_px, elapsed_s)

            painter.restore()

            # 5. Sombra de ruleta, Ruleta de Wheels, Puntero y Barra inferior (en coordenadas sr)
            self._draw_wheel_shadow_layer(painter, sr)
            self._draw_wheel_conveyor(painter, sr)
            self._draw_pointer(painter, sr)
            self._draw_bottom_bar(painter, sr)
        finally:
            painter.end()
