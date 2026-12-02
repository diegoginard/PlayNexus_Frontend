from __future__ import annotations

import os
import ast
import inspect
import math
import textwrap
import time
from collections import OrderedDict
from pathlib import Path
from typing import Any
import weakref

from PySide6.QtCore import Qt, QRect, QRectF, QPointF
from PySide6.QtGui import (
    QPainter, QPainterPath, QColor, QFont, QFontMetricsF, QPen, QBrush, QTransform,
    QPolygonF, QImage, QPixmap
)

from playnexus.i18n import tr
from playnexus.services.library import format_game_template
from playnexus.ui.gpu_renderer import (
    GpuQuadCommand,
    GpuSceneViewport,
    GpuVideoSurface,
    is_gpu_rendering_permitted,
    normalize_render_backend,
    pixels_to_ndc,
)
from playnexus.ui.layout_studio.models import LayoutElement, CANONICAL_W, CANONICAL_H
from playnexus.ui.shaders import (
    apply_shader_to_image,
    normalize_shader_preset,
    normalize_shader_target,
    render_shader_overlay_painter,
    resolve_widget_effect_settings,
)
from playnexus.ui.particles import ParticleSystem, normalize_particle_preset

NATIVE_LAYER_IDS: set[str] = {
    "bg_image",
    "video_snap",
    "scanlines_crt",
    "scratches",
    "bezel",
    "tv_bezel",
    "marquee",
    "cabinet",
    "avatar",
    "logo",
    "console",
    "cartart",
    "console_cover",
    "joystick",
    "boxart",
    "flyer",
    "wheel_shadow",
    "wheel_list",
    "pointer",
    "footer_frame",
    "title_text",
    "counter_text",
}


def get_qimage_alpha_bbox(img: QImage) -> tuple[float, float, float, float] | None:
    """
    Escanea el canal alfa de un QImage y devuelve su caja delimitadora (x, y, w, h)
    en coordenadas canónicas 1920x1080.
    """
    if img.isNull() or img.width() <= 0 or img.height() <= 0:
        return None

    scan_w, scan_h = 480, 270
    small = img if (img.width() == scan_w and img.height() == scan_h) else img.scaled(
        scan_w, scan_h, Qt.IgnoreAspectRatio, Qt.FastTransformation
    )

    min_x, min_y = scan_w, scan_h
    max_x, max_y = -1, -1

    for sy in range(scan_h):
        for sx in range(scan_w):
            alpha = (small.pixel(sx, sy) >> 24) & 0xFF
            if alpha > 12:
                if sx < min_x:
                    min_x = sx
                if sx > max_x:
                    max_x = sx
                if sy < min_y:
                    min_y = sy
                if sy > max_y:
                    max_y = sy

    if max_x < min_x or max_y < min_y:
        return None

    cx = round((min_x / scan_w) * CANONICAL_W, 1)
    cy = round((min_y / scan_h) * CANONICAL_H, 1)
    cw = max(10.0, round(((max_x - min_x + 1) / scan_w) * CANONICAL_W, 1))
    ch = max(10.0, round(((max_y - min_y + 1) / scan_h) * CANONICAL_H, 1))
    return (cx, cy, cw, ch)


def get_trimmed_image_info(
    file_path: str | Path,
    trim_alpha: bool = True
) -> tuple[QPixmap, tuple[float, float, float, float]]:
    """
    Mantiene compatibilidad para medir la caja visible de un PNG en disco cuando se requiere.
    """
    p_str = str(Path(file_path).resolve()) if file_path else ""
    if not p_str or not os.path.isfile(p_str):
        return QPixmap(), (0.0, 0.0, float(CANONICAL_W), float(CANONICAL_H))
    pix = QPixmap(p_str)
    if pix.isNull():
        return pix, (0.0, 0.0, float(CANONICAL_W), float(CANONICAL_H))
    if not trim_alpha or not pix.hasAlphaChannel():
        return pix, (0.0, 0.0, float(CANONICAL_W), float(CANONICAL_H))
    bbox = get_qimage_alpha_bbox(pix.toImage())
    if not bbox:
        return pix, (0.0, 0.0, float(CANONICAL_W), float(CANONICAL_H))
    cx, cy, cw, ch = bbox
    pw, ph = pix.width(), pix.height()
    rx = max(0, int((cx / CANONICAL_W) * pw))
    ry = max(0, int((cy / CANONICAL_H) * ph))
    rw = max(1, min(pw - rx, int((cw / CANONICAL_W) * pw)))
    rh = max(1, min(ph - ry, int((ch / CANONICAL_H) * ph)))
    return pix.copy(rx, ry, rw, rh), bbox


def should_trim_alpha(elem_id: str, resource_path: str = "") -> bool:
    return False


def _get_native_snap_rect(inst) -> QRect:
    """Obtiene el rectángulo canónico (1920x1080) del monitor/TV tal cual está en theme_layout.py."""
    if hasattr(inst, "SNAP_LOCAL_RECT"):
        r = inst.SNAP_LOCAL_RECT
        return QRect(int(r.x()), int(r.y()), int(r.width()), int(r.height()))
    if hasattr(inst, "TV_RECT"):
        vx, vy, vw, vh = inst.TV_RECT
        return QRect(
            int(CANONICAL_W * vx),
            int(CANONICAL_H * vy),
            int(CANONICAL_W * vw),
            int(CANONICAL_H * vh),
        )
    return QRect(0, 0, CANONICAL_W, CANONICAL_H)


def _get_native_marquee_rect(inst) -> QRect:
    """Obtiene el rectángulo canónico (1920x1080) de la marquesina tal cual está en theme_layout.py."""
    if hasattr(inst, "MARQUEE_LOCAL_RECT"):
        r = inst.MARQUEE_LOCAL_RECT
        return QRect(int(r.x()), int(r.y()), int(r.width()), int(r.height()))
    return QRect(138, 0, 832, 227)


def _get_cached_scaled_pixmap(
    inst,
    cache_key: tuple,
    src_pix: QPixmap | None,
    crop_canonical: tuple[float, float, float, float] | None,
    dst_w: int,
    dst_h: int,
) -> QPixmap | None:
    """
    Recorta opcionalmente un QPixmap de lienzo 1920x1080 a su región visible `crop_canonical`
    y cachea su versión pre-escalada a `(dst_w, dst_h)` para dibujo instantáneo 1:1 en GPU/CPU.
    """
    if src_pix is None or src_pix.isNull() or dst_w <= 0 or dst_h <= 0:
        return None
    cache = getattr(inst, "_studio_pix_cache", None)
    if cache is None:
        cache = {}
        inst._studio_pix_cache = cache
    cached = cache.get(cache_key)
    if cached is not None:
        return cached

    work_pix = src_pix
    if crop_canonical is not None:
        ox, oy, ow, oh = crop_canonical
        pw, ph = src_pix.width(), src_pix.height()
        if pw > 0 and ph > 0 and (ox > 0 or oy > 0 or ow < CANONICAL_W or oh < CANONICAL_H):
            rx = max(0, int(round((ox / float(CANONICAL_W)) * pw)))
            ry = max(0, int(round((oy / float(CANONICAL_H)) * ph)))
            rw = max(1, min(pw - rx, int(round((ow / float(CANONICAL_W)) * pw))))
            rh = max(1, min(ph - ry, int(round((oh / float(CANONICAL_H)) * ph))))
            work_pix = src_pix.copy(rx, ry, rw, rh)

    if work_pix.width() == dst_w and work_pix.height() == dst_h:
        scaled = work_pix
    else:
        scaled = work_pix.scaled(dst_w, dst_h, Qt.IgnoreAspectRatio, Qt.SmoothTransformation)

    if len(cache) > 120:
        cache.clear()
    cache[cache_key] = scaled
    return scaled


def _get_widget_anim_clocks(inst) -> tuple[float, float, float]:
    """Devuelve `(game_t, ambient_t, layout_t)` en segundos respetando el estado de pausa."""
    now = time.time()
    if getattr(inst, "_studio_is_paused", False):
        g_p = getattr(inst, "_studio_paused_elapsed", None)
        a_p = getattr(inst, "_studio_paused_ambient_elapsed", None)
        l_p = getattr(inst, "_studio_paused_layout_elapsed", None)
        if g_p is not None:
            game_t = max(0.0, float(g_p))
            ambient_t = max(0.0, float(a_p if a_p is not None else g_p))
            layout_t = max(0.0, float(l_p if l_p is not None else g_p))
            return game_t, ambient_t, layout_t

    game_t = max(0.0, now - float(getattr(inst, "_studio_anim_start_time", now) or now))
    amb_start = getattr(inst, "_studio_ambient_start_time", None)
    lay_start = getattr(inst, "_studio_layout_start_time", None)
    ambient_t = max(0.0, now - float(amb_start)) if amb_start else game_t
    layout_t = max(0.0, now - float(lay_start)) if lay_start else game_t
    return game_t, ambient_t, layout_t


def render_native_layer(painter: QPainter, inst, elem_id: str, sr: QRect | None = None, elem: LayoutElement | None = None):
    """
    Ejecuta el paso de renderizado nativo directamente sobre la instancia real `inst` (ThemeLayout)
    leída desde `theme_layout.py`, sin diccionarios ni reimplementaciones externas.
    """
    if sr is None:
        sr = QRect(0, 0, CANONICAL_W, CANONICAL_H)
    sw, sh = sr.width(), sr.height()
    sx, sy = sr.x(), sr.y()
    eid = elem_id.lower()

    # 1. Fondo (ejecuta la lógica exacta de fondo del ThemeLayout)
    if eid == "bg_image":
        bg_vid = getattr(inst, "_bg_video_image", None)
        if bg_vid and not bg_vid.isNull():
            painter.drawImage(sr, bg_vid)
            return
        pix_bg = getattr(inst, "_pix_bg_fallback", None) or getattr(inst, "_pix_bkg", None)
        if pix_bg and not pix_bg.isNull():
            painter.drawPixmap(sr, pix_bg)
            return
        art_pix = getattr(inst, "_current_artwork_pixmap", None)
        if art_pix and not art_pix.isNull():
            painter.drawPixmap(sr, art_pix)
            return
        painter.fillRect(sr, QColor(10, 8, 16))
        return

    # 2. Video Snap (CRT / TV / Fondo Main Menu)
    if eid == "video_snap":
        snap_rect = _get_native_snap_rect(inst)
        if getattr(inst, "DRAW_VIDEO_BACKDROP", True):
            painter.fillRect(snap_rect, QColor(0, 0, 0))
        vid_img = getattr(inst, "_game_video_image", None) or getattr(inst, "_current_video_image", None)
        if vid_img and not vid_img.isNull():
            sh_preset, sh_target, _pt_preset, fx_perf = resolve_widget_effect_settings(inst)
            if fx_perf != "off" and sh_preset != "none" and sh_target == "tv_rect":
                _game_t, elapsed, _layout_t = _get_widget_anim_clocks(inst)
                vid_img = apply_shader_to_image(vid_img, snap_rect.size(), sh_preset, elapsed=elapsed)
            if hasattr(inst, "SNAP_LOCAL_RECT"):
                vw, vh = vid_img.width(), vid_img.height()
                s = min(snap_rect.width() / vw, snap_rect.height() / vh) if vw > 0 and vh > 0 else 1.0
                dw, dh = int(vw * s), int(vh * s)
                vx = snap_rect.x() + (snap_rect.width() - dw) // 2
                vy = snap_rect.y() + (snap_rect.height() - dh) // 2
                painter.drawImage(QRect(vx, vy, dw, dh), vid_img)
            else:
                painter.drawImage(snap_rect, vid_img)
        return

    # 3. Scanlines CRT
    if eid == "scanlines_crt":
        if not getattr(inst, "_pix_scanlines", None):
            scan_const = getattr(inst, "SCANLINES_IMAGE", None)
            if scan_const and Path(scan_const).is_file() and hasattr(inst, "_load_pixmap"):
                inst._pix_scanlines = inst._load_pixmap(str(scan_const))
            elif hasattr(inst, "layout_dir"):
                scan_path = Path(inst.layout_dir).parent / "gtc-common" / "art" / "scanlines_1920.png"
                if scan_path.is_file() and hasattr(inst, "_load_pixmap"):
                    inst._pix_scanlines = inst._load_pixmap(str(scan_path))
        pix_scan = getattr(inst, "_pix_scanlines", None)
        if pix_scan and not pix_scan.isNull():
            snap_rect = _get_native_snap_rect(inst)
            painter.save()
            painter.setOpacity(painter.opacity() * 0.35)
            painter.drawPixmap(snap_rect, pix_scan)
            painter.restore()
        return

    # 4. Scratches (Vidrio rayado CRT)
    if eid == "scratches":
        pix_scr = getattr(inst, "_pix_scratches", None)
        if pix_scr and not pix_scr.isNull():
            snap_rect = _get_native_snap_rect(inst)
            painter.save()
            painter.setOpacity(painter.opacity() * 0.40)
            painter.drawPixmap(snap_rect, pix_scr)
            painter.restore()
        return

    # 5. Bezel Arcade
    if eid == "bezel":
        pix_bz = getattr(inst, "_current_bezel_pix", None) or getattr(inst, "_pix_bezel", None)
        if pix_bz and not pix_bz.isNull():
            snap_rect = _get_native_snap_rect(inst)
            painter.drawPixmap(snap_rect, pix_bz)
        return

    # 6. TV Bezel (Consolas)
    if eid == "tv_bezel":
        pix_tv = getattr(inst, "_pix_tv", None)
        if pix_tv and not pix_tv.isNull():
            painter.drawPixmap(sr, pix_tv)
        return

    # 7. Marquee Arcade
    if eid == "marquee":
        pix_mq = getattr(inst, "_current_marquee_pix", None) or getattr(inst, "_pix_marquee", None)
        if pix_mq and not pix_mq.isNull():
            mrect = _get_native_marquee_rect(inst)
            painter.drawPixmap(mrect, pix_mq)
            painter.fillRect(mrect, QColor(255, 255, 255, 25))
        return

    # 8. Cabinet Arcade
    if eid == "cabinet":
        pix_cab = getattr(inst, "_current_cabinet_pix", None) or getattr(inst, "_pix_cabinet", None)
        if pix_cab and not pix_cab.isNull():
            cw = int(getattr(inst, "CAB_BASE_W", 1300))
            ch = int(getattr(inst, "CAB_BASE_H", 1080))
            painter.drawPixmap(QRect(0, 0, cw, ch), pix_cab)
        return

    # 9. Avatar / Nave Espacial (llama directamente a inst._draw_avatar)
    if eid == "avatar":
        if hasattr(inst, "_draw_avatar"):
            inst._draw_avatar(painter, sr)
        return

    # 10. Logo del Sistema (llama directamente a inst._draw_logo)
    if eid == "logo":
        if hasattr(inst, "_draw_logo"):
            inst._draw_logo(painter, sr)
        return

    # 11. Consola
    if eid == "console":
        pix_con = getattr(inst, "_pix_console", None)
        if pix_con and not pix_con.isNull():
            painter.drawPixmap(sr, pix_con)
        return

    # 12. Cartucho / Disco (llama directamente a inst._draw_cart_or_disc)
    if eid == "cartart":
        if hasattr(inst, "_draw_cart_or_disc"):
            inst._draw_cart_or_disc(painter, sr)
        return

    # 13. Tapa de Consola
    if eid == "console_cover":
        pix_cov = getattr(inst, "_pix_console_cover", None)
        if pix_cov and not pix_cov.isNull():
            painter.drawPixmap(sr, pix_cov)
        return

    # 14. Joystick / Mando
    if eid == "joystick":
        pix_joy = getattr(inst, "_pix_joystick", None)
        if pix_joy and not pix_joy.isNull():
            painter.drawPixmap(sr, pix_joy)
        return

    # 15. Boxart / Carátula (llama directamente a inst._draw_boxart)
    if eid == "boxart":
        if hasattr(inst, "_draw_boxart"):
            inst._draw_boxart(painter, sr)
        return

    # 16. Flyer Arcade (llama directamente a inst._draw_flyer)
    if eid == "flyer":
        if hasattr(inst, "_draw_flyer"):
            inst._draw_flyer(painter, sw, sh)
        return

    # 17. Sombra de Ruleta (gtc-common/wheel/wheel_shadow.png)
    if eid == "wheel_shadow":
        pix_ws = getattr(inst, "_pix_wheel_shadow", None)
        if pix_ws and not pix_ws.isNull():
            painter.drawPixmap(sr, pix_ws)
        elif getattr(inst, "_pix_wheel_art", None):
            bg_w = int(sw * 0.36)
            bg_x = sx + int(sw * 0.65)
            painter.drawPixmap(QRect(bg_x, sy, bg_w, sh), inst._pix_wheel_art)
        return

    # 18. Ruleta de Ruedas (llama directamente a inst._draw_wheel_conveyor o inst._draw_wheel sin el puntero)
    if eid == "wheel_list":
        if hasattr(inst, "_draw_wheel_conveyor"):
            inst._draw_wheel_conveyor(painter, sr)
        elif hasattr(inst, "_draw_wheel"):
            saved_ptr = getattr(inst, "_pix_pointer", None)
            try:
                inst._pix_pointer = None
                inst._draw_wheel(painter, sw, sh)
            finally:
                inst._pix_pointer = saved_ptr
        return

    # 19. Puntero de Ruleta (llama directamente a inst._draw_pointer o al bloque de puntero de inst._draw_wheel)
    if eid == "pointer":
        if hasattr(inst, "_draw_pointer"):
            inst._draw_pointer(painter, sr)
        elif hasattr(inst, "_draw_wheel"):
            saved_off = getattr(inst, "_wheel_spin_offset", 0.0)
            try:
                inst._wheel_spin_offset = 999.0
                inst._draw_wheel(painter, sw, sh)
            finally:
                inst._wheel_spin_offset = saved_off
        return

    # 20. Marco / Barra Inferior (llama directamente a inst._draw_bottom_bar o inst._draw_footer sin texto)
    if eid == "footer_frame":
        if hasattr(inst, "_draw_bottom_bar"):
            saved_games = getattr(inst, "games", [])
            try:
                inst.games = []
                inst._draw_bottom_bar(painter, sr)
            finally:
                inst.games = saved_games
        elif hasattr(inst, "_draw_footer"):
            saved_games = getattr(inst, "games", [])
            try:
                inst.games = []
                inst._draw_footer(painter, sw, sh)
            finally:
                inst.games = saved_games
        return

    # 21. Título del Juego en Barra Inferior (ejecuta inst._draw_bottom_bar o inst._draw_footer en el área izquierda)
    if eid == "title_text":
        split_ratio = float(getattr(inst, "BOTTOM_COUNTER_X_RATIO", 0.70))
        painter.save()
        painter.setClipRect(QRect(sx, sy, max(1, int(round(sw * split_ratio))), sh))
        if hasattr(inst, "_draw_bottom_bar"):
            saved_frame = getattr(inst, "_pix_frame", None)
            saved_skip_bg = getattr(inst, "_skip_footer_bg", False)
            try:
                inst._pix_frame = None
                inst._skip_footer_bg = True
                inst._draw_bottom_bar(painter, sr)
            finally:
                inst._pix_frame = saved_frame
                inst._skip_footer_bg = saved_skip_bg
        elif hasattr(inst, "_draw_footer"):
            inst._draw_footer(painter, sw, sh)
        painter.restore()
        return

    # 22. Contador de Juegos en Barra Inferior (ejecuta inst._draw_bottom_bar o inst._draw_footer en el área derecha)
    if eid == "counter_text":
        split_ratio = float(getattr(inst, "BOTTOM_COUNTER_X_RATIO", 0.70))
        clip_x = sx + int(round(sw * split_ratio))
        clip_w = max(1, (sx + sw) - clip_x)
        painter.save()
        painter.setClipRect(QRect(clip_x, sy, clip_w, sh))
        if hasattr(inst, "_draw_bottom_bar"):
            saved_frame = getattr(inst, "_pix_frame", None)
            saved_skip_bg = getattr(inst, "_skip_footer_bg", False)
            try:
                inst._pix_frame = None
                inst._skip_footer_bg = True
                inst._draw_bottom_bar(painter, sr)
            finally:
                inst._pix_frame = saved_frame
                inst._skip_footer_bg = saved_skip_bg
        elif hasattr(inst, "_draw_footer"):
            inst._draw_footer(painter, sw, sh)
        painter.restore()
        return

    # 23. Capas personalizadas añadidas manualmente por el usuario en el Studio
    if elem is not None:
        rect = QRectF(elem.x, elem.y, elem.w, elem.h).toRect()
        if elem.type == "text":
            games = getattr(inst, "games", [])
            sel_idx = int(getattr(inst, "selected_index", 0))
            cur_game = games[sel_idx] if (games and 0 <= sel_idx < len(games)) else {}
            txt = format_game_template(
                elem.text_template or "{title}",
                cur_game,
                index=(sel_idx + 1) if games else 0,
                total=len(games),
                default_title=tr("studio.runtime.default_game", "Game"),
            )
            font_fam = getattr(inst, "_font_title", getattr(inst, "_font_bebas", "Segoe UI"))
            painter.setFont(QFont(font_fam, elem.font_size, QFont.Bold))
            painter.setPen(QColor(elem.text_color))
            painter.drawText(rect, Qt.AlignVCenter | Qt.AlignLeft, txt.upper())
        elif elem.type == "effect" and not elem.resource_path:
            _game_t, elapsed, _layout_t = _get_widget_anim_clocks(inst)
            render_shader_overlay_painter(
                painter,
                rect,
                elem.effect_type,
                elapsed=elapsed,
                intensity=elem.effect_intensity,
            )
        elif elem.resource_path:
            p = Path(elem.resource_path)
            if not p.is_file() and hasattr(inst, "layout_dir"):
                p = Path(inst.layout_dir) / elem.resource_path
            if p.is_file():
                pix = QPixmap(str(p))
                if not pix.isNull():
                    painter.drawPixmap(rect, pix)


def _first_not_none_attr(inst, *names: str, default=None):
    """Retorna el primer atributo no nulo encontrado en `inst` o `default`."""
    for name in names:
        val = getattr(inst, name, None)
        if val is not None:
            return val
    return default


def _resolve_cart_or_disc_rect(inst) -> tuple[float, float, float, float]:
    """Resuelve la geometría activa del cartucho o disco respetando `IS_CD` y `None` explícitos."""
    if getattr(inst, "IS_CD", False):
        rect = _first_not_none_attr(inst, "DISC_RECT", "CART_RECT")
    else:
        rect = _first_not_none_attr(inst, "CART_RECT", "DISC_RECT")
    return tuple(rect) if rect is not None else (0.55, 0.60, 0.19, 0.30)


def _set_instance_rest_animations(inst) -> None:
    """Coloca las variables animadas de `inst` en reposo para medir cajas e inicializar Studio."""
    if hasattr(inst, "_flyer_ready"):
        inst._flyer_ready = True
    if hasattr(inst, "_flyer_slide"):
        inst._flyer_slide = 0.0
    if hasattr(inst, "_wheel_alpha"):
        inst._wheel_alpha = 255.0
    if hasattr(inst, "_wheel_spin_offset"):
        inst._wheel_spin_offset = 0.0
    if hasattr(inst, "_logo_current_y_offset_ratio"):
        inst._logo_current_y_offset_ratio = 0.0
    if hasattr(inst, "_boxart_current_x_offset_ratio"):
        inst._boxart_current_x_offset_ratio = 0.0
    if hasattr(inst, "_boxart_current_x_ratio"):
        inst._boxart_current_x_ratio = _first_not_none_attr(inst, "_boxart_end_x_ratio", "BOXART_END_X", "BOXART_X", default=0.015)
    if hasattr(inst, "_boxart_current_y_ratio"):
        inst._boxart_current_y_ratio = _first_not_none_attr(inst, "_boxart_end_y_ratio", "BOXART_END_Y", "BOXART_BOTTOM_Y", "BOXART_Y", default=0.928)
    if hasattr(inst, "_boxart_alpha"):
        inst._boxart_alpha = 1.0
    if hasattr(inst, "_avatar_offset_x"):
        inst._avatar_offset_x = 0.0
    if hasattr(inst, "_avatar_offset_y"):
        inst._avatar_offset_y = 0.0
    rect_attr = _resolve_cart_or_disc_rect(inst)
    if hasattr(inst, "CART_RECT") or hasattr(inst, "_cart_current_y_ratio"):
        inst._cart_current_x_ratio = _first_not_none_attr(inst, "_cart_end_x_ratio", "CART_END_X", default=rect_attr[0])
        inst._cart_current_y_ratio = _first_not_none_attr(inst, "_cart_end_y_ratio", "CART_END_Y", default=rect_attr[1])
    if hasattr(inst, "DISC_RECT") or hasattr(inst, "_disc_current_y_ratio"):
        if hasattr(inst, "_disc_current_x_ratio"):
            inst._disc_current_x_ratio = _first_not_none_attr(inst, "_disc_end_x_ratio", "DISC_END_X", "_cart_end_x_ratio", "CART_END_X", default=rect_attr[0])
        inst._disc_current_y_ratio = _first_not_none_attr(inst, "_disc_end_y_ratio", "DISC_END_Y", "_cart_end_y_ratio", "CART_END_Y", default=rect_attr[1])
    if hasattr(inst, "_pointer_rest_x_ratio"):
        inst._pointer_current_x_ratio = inst._pointer_rest_x_ratio
        inst._pointer_anim_tick = 0


def measure_native_layer_bbox(inst, elem_id: str) -> tuple[float, float, float, float]:
    """
    Mide la caja delimitadora exacta (ox, oy, ow, oh) en 1920x1080 ejecutando el renderizado
    nativo de `inst` para esa capa sobre un buffer transparente.
    """
    eid = elem_id.lower()
    if eid == "bg_image":
        return (0.0, 0.0, float(CANONICAL_W), float(CANONICAL_H))

    if eid in ("video_snap", "scanlines_crt", "scratches", "bezel"):
        r = _get_native_snap_rect(inst)
        return (float(r.x()), float(r.y()), float(r.width()), float(r.height()))

    if eid == "marquee":
        r = _get_native_marquee_rect(inst)
        return (float(r.x()), float(r.y()), float(r.width()), float(r.height()))

    if eid == "cabinet":
        return (0.0, 0.0, float(getattr(inst, "CAB_BASE_W", 1300)), float(getattr(inst, "CAB_BASE_H", 1080)))

    if eid == "flyer":
        w = round(CANONICAL_W * 0.22 * 1.30, 1)
        h = round(CANONICAL_H * 0.52 * 1.30, 1)
        x = round(CANONICAL_W * 0.67, 1)
        y = round(CANONICAL_H * 0.26, 1)
        return (x, y, w, h)

    if eid == "cartart" and (_first_not_none_attr(inst, "CART_RECT", "DISC_RECT") is not None):
        rect_attr = _resolve_cart_or_disc_rect(inst)
        cx = float(_first_not_none_attr(inst, "_disc_end_x_ratio", "DISC_END_X", "_cart_end_x_ratio", "CART_END_X", default=rect_attr[0]))
        cy = float(_first_not_none_attr(inst, "_disc_end_y_ratio", "DISC_END_Y", "_cart_end_y_ratio", "CART_END_Y", default=rect_attr[1]))
        cw = float(rect_attr[2])
        ch = float(rect_attr[3])
        return (
            round(cx * CANONICAL_W, 1),
            round(cy * CANONICAL_H, 1),
            round(cw * CANONICAL_W, 1),
            round(ch * CANONICAL_H, 1),
        )

    if eid == "boxart" and hasattr(inst, "BOXART_W") and hasattr(inst, "BOXART_H"):
        bw = round(float(inst.BOXART_W) * CANONICAL_W, 1)
        bh = round(float(inst.BOXART_H) * CANONICAL_H, 1)
        bx = round(float(getattr(inst, "BOXART_X", 0.015)) * CANONICAL_W, 1)
        if getattr(inst, "BOXART_ANCHOR", "bottom") == "bottom":
            bottom_y = float(getattr(inst, "BOXART_BOTTOM_Y", 0.928)) * CANONICAL_H
            by = round(bottom_y - bh, 1)
        else:
            by = round(float(getattr(inst, "BOXART_Y", 0.43)) * CANONICAL_H, 1)
        return (bx, by, bw, bh)

    if eid in ("footer_frame", "title_text", "counter_text"):
        has_bottom_bar = hasattr(inst, "_draw_bottom_bar")
        default_h = float(int(CANONICAL_H * 0.075)) if has_bottom_bar else float(max(26, int(CANONICAL_H * 0.042)))
        if hasattr(inst, "BOTTOM_BAR_H_RATIO"):
            bar_h = float(max(32, int(round(CANONICAL_H * float(inst.BOTTOM_BAR_H_RATIO)))))
        else:
            bar_h = default_h
        bar_y = float(CANONICAL_H) - bar_h
        if eid == "footer_frame":
            return (0.0, bar_y, float(CANONICAL_W), bar_h)
        if eid == "title_text":
            x_r = float(getattr(inst, "BOTTOM_TITLE_X_RATIO", 0.08 if has_bottom_bar else 0.04))
            w_r = float(getattr(inst, "BOTTOM_TITLE_W_RATIO", 0.62))
            return (round(CANONICAL_W * x_r, 1), bar_y, round(CANONICAL_W * w_r, 1), bar_h)
        if eid == "counter_text":
            x_r = float(getattr(inst, "BOTTOM_COUNTER_X_RATIO", 0.70))
            w_r = float(getattr(inst, "BOTTOM_COUNTER_W_RATIO", 0.26))
            return (round(CANONICAL_W * x_r, 1), bar_y, round(CANONICAL_W * w_r, 1), bar_h)

    # Para cualquier otra capa (tv_bezel, console, console_cover, joystick, avatar, logo,
    # wheel_shadow, wheel_list, pointer), ejecutamos su renderizado real en un QImage 480x270
    # y medimos los píxeles reales que el código de theme_layout.py pintó.
    scan_w, scan_h = 480, 270
    img = QImage(scan_w, scan_h, QImage.Format_ARGB32_Premultiplied)
    img.fill(Qt.transparent)
    p = QPainter(img)
    p.setRenderHint(QPainter.Antialiasing, True)
    p.setRenderHint(QPainter.SmoothPixmapTransform, True)
    p.scale(scan_w / float(CANONICAL_W), scan_h / float(CANONICAL_H))
    try:
        render_native_layer(p, inst, elem_id, QRect(0, 0, CANONICAL_W, CANONICAL_H))
    finally:
        p.end()

    bbox = get_qimage_alpha_bbox(img)
    if bbox:
        return bbox
    return (0.0, 0.0, float(CANONICAL_W), float(CANONICAL_H))


def sync_quiet_studio_instance(inst, games: list[dict[str, Any]], selected_game: dict[str, Any] | None = None):
    """
    Sincroniza la instancia real de ThemeLayout (`inst`) para el editor de Layout Studio:
    - Detiene todos los temporizadores y reproductores en segundo plano (0% CPU en reposo).
    - Carga los artes del juego de muestra (`_update_current_selection`, `_on_art_debounce_timeout`, `_load_pending_art`).
    - Coloca las variables de animación en su posición final de reposo para que todos los elementos
      (`flyer`, `cartart`, `boxart`, `logo`, `avatar`, `pointer`, `wheel`) sean 100% visibles y editables.
    """
    if not inst:
        return

    from PySide6.QtCore import QTimer
    from PySide6.QtMultimedia import QMediaPlayer

    inst.hide()
    inst.resize(CANONICAL_W, CANONICAL_H)
    if hasattr(inst, "set_media_muted"):
        inst.set_media_muted(True)

    # Detener worker asíncrono si existe
    if hasattr(inst, "_wheel_worker") and inst._wheel_worker:
        try:
            inst._wheel_worker.stop()
            inst._wheel_worker.wait(100)
        except Exception:
            pass

    # Asignar lista de juegos y seleccionar el índice actual
    safe_games = list(games) if games else []
    if not safe_games and selected_game:
        safe_games = [selected_game]
    inst.games = safe_games

    sel_idx = 0
    if selected_game and safe_games:
        target_id = selected_game.get("id")
        for i, g in enumerate(safe_games):
            if g.get("id") == target_id:
                sel_idx = i
                break
    inst.selected_index = sel_idx

    # Ejecutar la lógica nativa de selección de juego del propio ThemeLayout
    try:
        if hasattr(inst, "_update_current_selection"):
            inst._update_current_selection()
        if hasattr(inst, "_on_art_debounce_timeout"):
            inst._on_art_debounce_timeout()
        if hasattr(inst, "_load_pending_art"):
            inst._load_pending_art()
        if hasattr(inst, "_on_flyer_delay_timeout"):
            inst._on_flyer_delay_timeout()
    except Exception:
        pass

    # Si el juego seleccionado no tenía flyer en disco, buscar en la lista actual el primer flyer real disponible
    if hasattr(inst, "_current_flyer_pix") and (inst._current_flyer_pix is None or inst._current_flyer_pix.isNull()):
        if safe_games and hasattr(inst, "_resolve_game_media") and hasattr(inst, "_get_cached_art_pixmap"):
            for g in safe_games[:80]:
                try:
                    m = inst._resolve_game_media(g)
                    ff = m.get("flyer") if m else None
                    if ff and os.path.isfile(ff):
                        fpix = inst._get_cached_art_pixmap(ff)
                        if fpix and not fpix.isNull():
                            inst._current_flyer_pix = fpix
                            break
                except Exception:
                    pass

    # Si el juego seleccionado no tenía cartucho en disco, buscar en la lista actual el primer cartucho disponible
    if hasattr(inst, "_current_cart_pixmap") and (inst._current_cart_pixmap is None or inst._current_cart_pixmap.isNull()):
        if safe_games and hasattr(inst, "_resolve_game_media") and hasattr(inst, "_load_pixmap"):
            for g in safe_games[:80]:
                try:
                    m = inst._resolve_game_media(g)
                    cf = m.get("cartart") if m else None
                    if cf and os.path.isfile(cf):
                        cpix = inst._load_pixmap(cf)
                        if cpix and not cpix.isNull():
                            inst._current_cart_pixmap = cpix
                            break
                except Exception:
                    pass

    # Si el juego seleccionado no tenía boxart en disco, buscar en la lista actual la primera carátula disponible
    if hasattr(inst, "_current_box_pixmap") and (inst._current_box_pixmap is None or inst._current_box_pixmap.isNull()):
        if safe_games and hasattr(inst, "_resolve_game_media"):
            from playnexus.ui.cover_utils import load_cover
            for g in safe_games[:80]:
                try:
                    m = inst._resolve_game_media(g)
                    bf = m.get("boxart") if m else None
                    if bf and os.path.isfile(bf):
                        bpix = load_cover(bf, 463, 600)
                        if bpix and not bpix.isNull():
                            inst._current_box_pixmap = bpix
                            break
                except Exception:
                    pass

    # Precargar sincrónicamente solo los 13 logos visibles alrededor del juego seleccionado
    if safe_games and hasattr(inst, "_wheel_pixmaps"):
        from playnexus.services.media import resolve_game_media
        n = len(safe_games)
        for off in range(-6, 7):
            g = safe_games[(sel_idx + off) % n]
            gid = g.get("id")
            if gid and gid not in inst._wheel_pixmaps:
                m = resolve_game_media(g)
                wf = m.get("wheel")
                if wf and os.path.isfile(wf):
                    pix = QPixmap(wf)
                    if not pix.isNull():
                        inst._wheel_pixmaps[gid] = pix

    # Desactivar banderas de reproducción automática para que ningún callback de Media Foundation
    # reactive videos en segundo plano en la instancia oculta del editor
    inst._is_emulator_running = True
    inst._want_game_video_playing = False
    inst._want_video_playing = False

    # Detener todos los QTimer, QMediaPlayer y QThread hijos de esta instancia de edición
    from PySide6.QtCore import QUrl
    if hasattr(inst, "_wheel_worker") and inst._wheel_worker:
        try:
            inst._wheel_worker.stop()
        except Exception:
            pass
    for timer in inst.findChildren(QTimer):
        try:
            timer.stop()
        except Exception:
            pass
    for player in inst.findChildren(QMediaPlayer):
        try:
            player.blockSignals(True)
            player.stop()
            player.setSource(QUrl())
        except Exception:
            pass

    # Fijar estado de reposo para que todos los elementos animados se dibujen en su posición final
    _set_instance_rest_animations(inst)


def extract_elements_from_theme_instance(inst, code: str) -> list[LayoutElement]:
    """
    Lee el AST de `paintEvent` en `theme_layout.py` en orden exacto de líneas de ejecución
    y consulta los atributos y métodos reales cargados en `inst` para construir las capas
    del Studio con 100% de fidelidad al código del layout.
    """
    # Mapear tokens de atributos/métodos de self usados en paintEvent -> (elem_id, nombre, tipo, media_key, anim_type)
    TOKEN_SPEC: dict[str, tuple[str, str, str, str, str]] = {
        "_bg_video_image": ("bg_image", tr("studio.layer.bg_video_image", "Background (Video / Image)"), "image", "", ""),
        "_pix_bg_fallback": ("bg_image", tr("studio.layer.bg_common", "Background (gtc-common)"), "image", "", ""),
        "_pix_bkg": ("bg_image", tr("studio.layer.bg_layout", "Layout Background"), "image", "", ""),
        "_current_artwork_pixmap": ("bg_image", tr("studio.layer.bg_artwork", "Background Artwork"), "image", "", ""),
        "_game_video_image": ("video_snap", tr("studio.layer.video_crt", "CRT Screen (Video Snap)"), "video", "video", ""),
        "_current_video_image": ("video_snap", tr("studio.layer.video_tv", "TV Screen / Video Snap"), "video", "video", ""),
        "_pix_scanlines": ("scanlines_crt", tr("studio.layer.scanlines", "CRT Scanlines (gtc-common)"), "effect", "", ""),
        "_pix_scratches": ("scratches", tr("studio.layer.scratches", "CRT Glass Glare (gtc-common)"), "effect", "", ""),
        "_current_bezel_pix": ("bezel", tr("studio.layer.bezel", "Monitor Bezel"), "image", "bezel", ""),
        "_pix_tv": ("tv_bezel", tr("studio.layer.tv_bezel", "CRT Television (tv.png)"), "image", "", ""),
        "_current_marquee_pix": ("marquee", tr("studio.layer.marquee", "Marquee"), "marquee", "marquee", ""),
        "_current_cabinet_pix": ("cabinet", tr("studio.layer.cabinet", "Arcade Cabinet"), "cabinet", "cabinet", ""),
        "_pix_cabinet": ("cabinet", tr("studio.layer.cabinet", "Arcade Cabinet"), "cabinet", "cabinet", ""),
        "_draw_avatar": ("avatar", tr("studio.layer.avatar", "Avatar / Character"), "image", "", "avatar_float"),
        "_draw_logo": ("logo", tr("studio.layer.logo", "System Logo"), "image", "", "logo_bounce"),
        "_pix_console": ("console", tr("studio.layer.console", "Console (console.png)"), "image", "", ""),
        "_draw_cart_or_disc": ("cartart", tr("studio.layer.cartart", "Cartridge / Disc"), "image", "cartart", "cart_drop"),
        "_pix_console_cover": ("console_cover", tr("studio.layer.console_cover", "Console Cover (console_cover.png)"), "image", "", ""),
        "_pix_joystick": ("joystick", tr("studio.layer.joystick", "Joystick / Controller (joystick.png)"), "image", "", ""),
        "_draw_boxart": ("boxart", tr("studio.layer.boxart", "Box Art"), "image", "boxart", "boxart_slide_fade"),
        "_draw_flyer": ("flyer", tr("studio.layer.flyer", "Promotional Flyer"), "image", "flyer", "flyer_slide_right"),
        "_pix_wheel_shadow": ("wheel_shadow", tr("studio.layer.wheel_shadow", "Wheel Shadow (gtc-common)"), "image", "", ""),
        "_draw_wheel_conveyor": ("wheel_list", tr("studio.layer.wheel_conveyor", "Curved Wheel (Conveyor)"), "wheel", "wheel", ""),
        "_draw_pointer": ("pointer", tr("studio.layer.pointer", "Wheel Pointer"), "image", "", "pointer_pulse"),
    }

    ordered_tokens: list[str] = []
    layer_order = getattr(inst, "LAYER_ORDER", None)
    if layer_order:
        LAYER_TO_TOKEN = {
            "bg_image": "_pix_bkg",
            "video_snap": "_current_video_image",
            "scanlines_crt": "_pix_scanlines",
            "scratches": "_pix_scratches",
            "bezel": "_current_bezel_pix",
            "tv_bezel": "_pix_tv",
            "marquee": "_current_marquee_pix",
            "cabinet": "_pix_cabinet",
            "avatar": "_draw_avatar",
            "logo": "_draw_logo",
            "console": "_pix_console",
            "cartart": "_draw_cart_or_disc",
            "console_cover": "_pix_console_cover",
            "joystick": "_pix_joystick",
            "boxart": "_draw_boxart",
            "flyer": "_draw_flyer",
            "wheel_shadow": "_pix_wheel_shadow",
            "wheel_list": "_draw_wheel_conveyor",
            "pointer": "_draw_pointer",
            "footer_frame": "_draw_bottom_bar",
        }
        for lid in layer_order:
            tok = LAYER_TO_TOKEN.get(str(lid))
            if tok:
                ordered_tokens.append(tok)

    def _collect_paint_tokens(src_text: str) -> list[str]:
        tokens: list[str] = []
        try:
            tree = ast.parse(textwrap.dedent(src_text))
            for node in ast.walk(tree):
                if isinstance(node, ast.FunctionDef) and node.name == "paintEvent":
                    subnodes = [
                        sub for sub in ast.walk(node)
                        if isinstance(sub, ast.Attribute)
                        and isinstance(sub.value, ast.Name)
                        and sub.value.id == "self"
                    ]
                    subnodes.sort(key=lambda s: (getattr(s, "lineno", 0), getattr(s, "col_offset", 0)))
                    tokens.extend(sub.attr for sub in subnodes)
                    break
        except Exception:
            pass
        return tokens

    if not ordered_tokens and code:
        ordered_tokens = _collect_paint_tokens(code)

    if not ordered_tokens and inst is not None:
        for cls in type(inst).__mro__:
            if cls.__name__ in ("BaseLayout", "QWidget", "QObject", "object"):
                break
            if "paintEvent" in cls.__dict__:
                try:
                    ordered_tokens = _collect_paint_tokens(inspect.getsource(cls.__dict__["paintEvent"]))
                    if ordered_tokens:
                        break
                except Exception:
                    continue

    # Asegurar que las animaciones de `inst` estén en su estado de reposo para medir su caja exacta
    _set_instance_rest_animations(inst)

    elements: list[LayoutElement] = []
    seen_ids: set[str] = set()
    z_counter = 5

    def _add_step(eid: str, name: str, etype: str, media_key: str, anim_type: str):
        nonlocal z_counter
        if eid in seen_ids:
            return
        # Verificar si el recurso opcional realmente existe en esta instancia
        if eid == "console_cover" and not getattr(inst, "_pix_console_cover", None):
            return
        if eid == "joystick" and not getattr(inst, "_pix_joystick", None):
            return
        if eid == "tv_bezel" and not getattr(inst, "_pix_tv", None):
            return
        if eid == "console" and not getattr(inst, "_pix_console", None):
            return
        if eid == "avatar" and not getattr(inst, "_pix_avatar", None):
            return
        if eid == "logo" and not getattr(inst, "_pix_logo", None):
            return
        if eid == "scratches" and not getattr(inst, "_pix_scratches", None):
            return
        if eid == "wheel_shadow" and not (getattr(inst, "_pix_wheel_shadow", None) or getattr(inst, "_pix_wheel_art", None)):
            return

        seen_ids.add(eid)
        ox, oy, ow, oh = measure_native_layer_bbox(inst, eid)
        elem = LayoutElement(
            id=eid,
            name=name,
            type=etype,
            x=ox,
            y=oy,
            w=ow,
            h=oh,
            orig_rect=(ox, oy, ow, oh),
            z_index=z_counter,
            media_key=media_key,
            anim_type=anim_type,
        )
        elements.append(elem)
        z_counter += 5

    for tok in ordered_tokens:
        if tok in TOKEN_SPEC:
            eid, ename, etype, emkey, eatype = TOKEN_SPEC[tok]
            if tok == "_draw_cart_or_disc" and getattr(inst, "IS_CD", False):
                eatype = "disc_rise,disc_spin"
            _add_step(eid, ename, etype, emkey, eatype)
        elif tok == "_draw_wheel":
            # En At-The-Arcade Flex, _draw_wheel dibuja la ruleta y el puntero
            _add_step("wheel_list", tr("studio.layer.wheel_list", "Wheel List"), "wheel", "wheel", "")
            _add_step("pointer", tr("studio.layer.pointer", "Wheel Pointer"), "image", "", "pointer_pulse")
        elif tok in ("_draw_bottom_bar", "_draw_footer"):
            if getattr(inst, "_pix_frame", None) or tok == "_draw_footer" or hasattr(inst, "BOTTOM_BAR_H_RATIO"):
                _add_step("footer_frame", tr("studio.layer.footer_frame", "Bottom Bar (Footer)"), "image", "", "")
            _add_step("title_text", tr("studio.layer.title_text", "Game Title (Footer)"), "text", "", "")
            _add_step("counter_text", tr("studio.layer.counter_text", "Game Counter (Footer)"), "text", "", "")

    # Si AST detectó `video_snap` antes que `bg_image` (p. ej. Main Menu), mover `bg_image`
    # al fondo (índice 0) y reindexar `z_index` para respetar la precedencia de capas.
    idx_bg = next((i for i, e in enumerate(elements) if e.id == "bg_image"), -1)
    idx_vs = next((i for i, e in enumerate(elements) if e.id == "video_snap"), -1)
    if idx_bg > idx_vs >= 0:
        bg_elem = elements.pop(idx_bg)
        elements.insert(0, bg_elem)
        for idx, el in enumerate(elements):
            el.z_index = (idx + 1) * 5

    return elements


def _get_cached_rest_layer_pixmap(
    inst,
    elem_id: str,
    orig_rect: tuple[float, float, float, float],
    dst_w: int,
    dst_h: int,
) -> QPixmap | None:
    """
    Renderiza una única vez la capa estática/en reposo (`avatar`, `logo`, `pointer`) en 1920x1080,
    recorta su `orig_rect` y cachea el `QPixmap` pre-escalado a `(dst_w, dst_h)` para dibujo 1:1 en ~0.1 ms.
    """
    if dst_w <= 0 or dst_h <= 0:
        return None
    cache = getattr(inst, "_studio_pix_cache", None)
    if cache is None:
        cache = {}
        inst._studio_pix_cache = cache

    ox, oy, ow, oh = orig_rect
    key = ("rest_layer", elem_id, round(ox, 1), round(oy, 1), round(ow, 1), round(oh, 1), dst_w, dst_h)
    cached = cache.get(key)
    if cached is not None:
        return cached

    base_key = ("rest_base_1080", elem_id, round(ox, 1), round(oy, 1), round(ow, 1), round(oh, 1))
    cropped_base = cache.get(base_key)
    if cropped_base is None:
        # Guardar y fijar estado de reposo temporalmente para capturar la textura base exacta
        saved_av_x = getattr(inst, "_avatar_offset_x", 0.0)
        saved_av_y = getattr(inst, "_avatar_offset_y", 0.0)
        saved_logo_y = getattr(inst, "_logo_current_y_offset_ratio", 0.0)
        saved_ptr_x = getattr(inst, "_pointer_current_x_ratio", getattr(inst, "_pointer_rest_x_ratio", 0.0))
        saved_ptr_t = getattr(inst, "_pointer_anim_tick", 0)
        try:
            if hasattr(inst, "_avatar_offset_x"):
                inst._avatar_offset_x = 0.0
                inst._avatar_offset_y = 0.0
            if hasattr(inst, "_logo_current_y_offset_ratio"):
                inst._logo_current_y_offset_ratio = 0.0
            if hasattr(inst, "_pointer_rest_x_ratio"):
                inst._pointer_current_x_ratio = inst._pointer_rest_x_ratio
                inst._pointer_anim_tick = 0

            full_img = QImage(CANONICAL_W, CANONICAL_H, QImage.Format_ARGB32_Premultiplied)
            full_img.fill(Qt.transparent)
            p = QPainter(full_img)
            p.setRenderHint(QPainter.Antialiasing, True)
            p.setRenderHint(QPainter.SmoothPixmapTransform, True)
            render_native_layer(p, inst, elem_id, QRect(0, 0, CANONICAL_W, CANONICAL_H))
            p.end()

            rx = max(0, int(round(ox)))
            ry = max(0, int(round(oy)))
            rw = max(1, min(CANONICAL_W - rx, int(round(ow))))
            rh = max(1, min(CANONICAL_H - ry, int(round(oh))))
            cropped_base = QPixmap.fromImage(full_img.copy(rx, ry, rw, rh))
            cache[base_key] = cropped_base
        finally:
            if hasattr(inst, "_avatar_offset_x"):
                inst._avatar_offset_x = saved_av_x
                inst._avatar_offset_y = saved_av_y
            if hasattr(inst, "_logo_current_y_offset_ratio"):
                inst._logo_current_y_offset_ratio = saved_logo_y
            if hasattr(inst, "_pointer_rest_x_ratio"):
                inst._pointer_current_x_ratio = saved_ptr_x
                inst._pointer_anim_tick = saved_ptr_t

    if cropped_base.width() == dst_w and cropped_base.height() == dst_h:
        scaled = cropped_base
    else:
        scaled = cropped_base.scaled(dst_w, dst_h, Qt.IgnoreAspectRatio, Qt.SmoothTransformation)
    cache[key] = scaled
    return scaled


def render_element_in_screen_space(
    painter: QPainter,
    inst,
    elem: LayoutElement,
    sr: QRect,
    anim_dx: float = 0.0,
    anim_dy: float = 0.0,
    anim_op: float = 1.0,
    anim_rot: float = 0.0,
):
    """
    Renderiza una capa directamente en las coordenadas reales de pantalla `sr = QRect(sx, sy, sw, sh)`
    usando texturas `QPixmap` pre-recortadas y pre-escaladas a relación 1:1 (~0.2 ms por capa)
    y respetando el 100% del tamaño real y animaciones de `theme_layout.py`.
    """
    sx, sy, sw, sh = sr.x(), sr.y(), sr.width(), sr.height()
    if sw <= 0 or sh <= 0:
        return

    scale_x = sw / float(CANONICAL_W)
    scale_y = sh / float(CANONICAL_H)

    ox, oy, ow, oh = elem.orig_rect if (elem.orig_rect and len(elem.orig_rect) == 4) else (elem.x, elem.y, elem.w, elem.h)
    ow = max(1.0, ow)
    oh = max(1.0, oh)

    pins = elem.corner_pins
    if pins and len(pins) == 4:
        # Si tiene deformación de perspectiva de 4 esquinas, usar matriz proyectiva quadToQuad
        painter.save()
        painter.translate(sx, sy)
        painter.scale(scale_x, scale_y)
        render_element_with_transform(painter, inst, elem, anim_dx=anim_dx, anim_dy=anim_dy, anim_op=anim_op, anim_rot=anim_rot)
        painter.restore()
        return

    painter.save()
    painter.setOpacity(max(0.0, min(1.0, elem.opacity * anim_op)))

    tx = elem.x + anim_dx
    ty = elem.y + anim_dy
    tw = max(1.0, elem.w)
    th = max(1.0, elem.h)

    rel_sx = tw / ow
    rel_sy = th / oh

    dst_x = sx + int(round(tx * scale_x))
    dst_y = sy + int(round(ty * scale_y))
    dst_w = max(1, int(round(tw * scale_x)))
    dst_h = max(1, int(round(th * scale_y)))
    dst_rect = QRect(dst_x, dst_y, dst_w, dst_h)

    tot_rot = (getattr(elem, "rotation", 0.0) or 0.0) + (anim_rot or 0.0)
    if tot_rot != 0.0:
        rcx = dst_x + dst_w / 2.0
        rcy = dst_y + dst_h / 2.0
        painter.translate(rcx, rcy)
        painter.rotate(tot_rot)
        painter.translate(-rcx, -rcy)

    # Rectángulo virtual 16:9 que proyecta linealmente orig_rect -> dst_rect para métodos nativos _draw_*
    mw = max(1, int(round(sw * rel_sx)))
    mh = max(1, int(round(sh * rel_sy)))
    mx = dst_x - int(round((ox / float(CANONICAL_W)) * mw))
    my = dst_y - int(round((oy / float(CANONICAL_H)) * mh))
    sr_mapped = QRect(mx, my, mw, mh)

    eid = elem.id.lower()

    if eid == "bg_image":
        bg_vid = getattr(inst, "_bg_video_image", None)
        if bg_vid and not bg_vid.isNull():
            painter.drawImage(dst_rect, bg_vid)
        else:
            pix_bg = (
                getattr(inst, "_pix_bg_fallback", None)
                or getattr(inst, "_pix_bkg", None)
                or getattr(inst, "_current_artwork_pixmap", None)
            )
            if pix_bg and not pix_bg.isNull():
                spix = _get_cached_scaled_pixmap(inst, ("bg_image", id(pix_bg), dst_w, dst_h), pix_bg, None, dst_w, dst_h)
                if spix:
                    painter.drawPixmap(dst_x, dst_y, spix)
            else:
                painter.fillRect(dst_rect, QColor(10, 8, 16))
        painter.restore()
        return

    if eid == "video_snap":
        painter.fillRect(dst_rect, QColor(0, 0, 0))
        vid_img = getattr(inst, "_game_video_image", None) or getattr(inst, "_current_video_image", None)
        if vid_img and not vid_img.isNull():
            if hasattr(inst, "SNAP_LOCAL_RECT"):
                vw, vh = vid_img.width(), vid_img.height()
                s = min(dst_w / vw, dst_h / vh) if vw > 0 and vh > 0 else 1.0
                dw, dh = int(vw * s), int(vh * s)
                vx = dst_x + (dst_w - dw) // 2
                vy = dst_y + (dst_h - dh) // 2
                painter.drawImage(QRect(vx, vy, dw, dh), vid_img)
            else:
                painter.drawImage(dst_rect, vid_img)
        painter.restore()
        return

    if eid == "scanlines_crt":
        if not getattr(inst, "_pix_scanlines", None):
            scan_const = getattr(inst, "SCANLINES_IMAGE", None)
            if scan_const and Path(scan_const).is_file() and hasattr(inst, "_load_pixmap"):
                inst._pix_scanlines = inst._load_pixmap(str(scan_const))
            elif hasattr(inst, "layout_dir"):
                scan_path = Path(inst.layout_dir).parent / "gtc-common" / "art" / "scanlines_1920.png"
                if scan_path.is_file() and hasattr(inst, "_load_pixmap"):
                    inst._pix_scanlines = inst._load_pixmap(str(scan_path))
        pix_scan = getattr(inst, "_pix_scanlines", None)
        if pix_scan and not pix_scan.isNull():
            spix = _get_cached_scaled_pixmap(inst, ("scanlines", id(pix_scan), dst_w, dst_h), pix_scan, None, dst_w, dst_h)
            if spix:
                painter.setOpacity(painter.opacity() * 0.35)
                painter.drawPixmap(dst_x, dst_y, spix)
        painter.restore()
        return

    if eid == "scratches":
        pix_scr = getattr(inst, "_pix_scratches", None)
        if pix_scr and not pix_scr.isNull():
            spix = _get_cached_scaled_pixmap(inst, ("scratches", id(pix_scr), dst_w, dst_h), pix_scr, None, dst_w, dst_h)
            if spix:
                painter.setOpacity(painter.opacity() * 0.40)
                painter.drawPixmap(dst_x, dst_y, spix)
        painter.restore()
        return

    if eid == "bezel":
        pix_bz = getattr(inst, "_current_bezel_pix", None) or getattr(inst, "_pix_bezel", None)
        if pix_bz and not pix_bz.isNull():
            spix = _get_cached_scaled_pixmap(inst, ("bezel", id(pix_bz), dst_w, dst_h), pix_bz, None, dst_w, dst_h)
            if spix:
                painter.drawPixmap(dst_x, dst_y, spix)
        painter.restore()
        return

    if eid == "marquee":
        pix_mq = getattr(inst, "_current_marquee_pix", None) or getattr(inst, "_pix_marquee", None)
        if pix_mq and not pix_mq.isNull():
            spix = _get_cached_scaled_pixmap(inst, ("marquee", id(pix_mq), dst_w, dst_h), pix_mq, None, dst_w, dst_h)
            if spix:
                painter.drawPixmap(dst_x, dst_y, spix)
                painter.fillRect(dst_rect, QColor(255, 255, 255, 25))
        painter.restore()
        return

    if eid == "cabinet":
        pix_cab = getattr(inst, "_current_cabinet_pix", None) or getattr(inst, "_pix_cabinet", None)
        if pix_cab and not pix_cab.isNull():
            spix = _get_cached_scaled_pixmap(inst, ("cabinet", id(pix_cab), dst_w, dst_h), pix_cab, None, dst_w, dst_h)
            if spix:
                painter.drawPixmap(dst_x, dst_y, spix)
        painter.restore()
        return

    if eid in ("tv_bezel", "console", "console_cover", "joystick", "wheel_shadow"):
        attr_map = {
            "tv_bezel": "_pix_tv",
            "console": "_pix_console",
            "console_cover": "_pix_console_cover",
            "joystick": "_pix_joystick",
            "wheel_shadow": "_pix_wheel_shadow",
        }
        pix = getattr(inst, attr_map[eid], None)
        if pix and not pix.isNull():
            spix = _get_cached_scaled_pixmap(inst, (eid, id(pix), dst_w, dst_h), pix, (ox, oy, ow, oh), dst_w, dst_h)
            if spix:
                painter.drawPixmap(dst_x, dst_y, spix)
        elif eid == "wheel_shadow" and getattr(inst, "_pix_wheel_art", None):
            w_art = inst._pix_wheel_art
            spix = _get_cached_scaled_pixmap(inst, ("wheel_art", id(w_art), dst_w, dst_h), w_art, None, dst_w, dst_h)
            if spix:
                painter.drawPixmap(dst_x, dst_y, spix)
        painter.restore()
        return

    if eid == "avatar":
        spix = _get_cached_rest_layer_pixmap(inst, "avatar", (ox, oy, ow, oh), dst_w, dst_h)
        if spix:
            anim_tokens = (elem.anim_type or "").replace("+", ",")
            if "avatar_float" in anim_tokens:
                adx, ady = 0, 0
            else:
                adx = int(round(getattr(inst, "_avatar_offset_x", 0.0) * scale_x * rel_sx))
                ady = int(round(getattr(inst, "_avatar_offset_y", 0.0) * scale_y * rel_sy))
            painter.drawPixmap(dst_x + adx, dst_y + ady, spix)
        painter.restore()
        return

    if eid == "logo":
        spix = _get_cached_rest_layer_pixmap(inst, "logo", (ox, oy, ow, oh), dst_w, dst_h)
        if spix:
            anim_tokens = (elem.anim_type or "").replace("+", ",")
            ady = 0 if "logo_bounce" in anim_tokens else int(round(mh * getattr(inst, "_logo_current_y_offset_ratio", 0.0)))
            painter.drawPixmap(dst_x, dst_y + ady, spix)
        painter.restore()
        return

    if eid == "pointer":
        spix = _get_cached_rest_layer_pixmap(inst, "pointer", (ox, oy, ow, oh), dst_w, dst_h)
        if spix:
            anim_tokens = (elem.anim_type or "").replace("+", ",")
            rest_r = getattr(inst, "_pointer_rest_x_ratio", 0.0)
            cur_r = getattr(inst, "_pointer_current_x_ratio", rest_r)
            tick = getattr(inst, "_pointer_anim_tick", 0)
            pulse = int(round(mw * (rest_r - cur_r)))
            osc = 0 if "pointer_pulse" in anim_tokens else int(round(mw * (math.sin(tick * (8.0 / 60.0)) * 0.009375)))
            if hasattr(inst, "_wheel_alpha"):
                painter.setOpacity(painter.opacity() * (getattr(inst, "_wheel_alpha", 255.0) / 255.0))
            painter.drawPixmap(dst_x - pulse + osc, dst_y, spix)
        painter.restore()
        return

    if eid == "cartart":
        cart_pix = getattr(inst, "_current_cart_pixmap", None) or getattr(inst, "_pix_cartart_frame", None)
        if cart_pix and not cart_pix.isNull():
            pw, ph = cart_pix.width(), cart_pix.height()
            s = min(dst_w / pw, dst_h / ph) if pw > 0 and ph > 0 else 1.0
            dw, dh = int(pw * s), int(ph * s)
            ax = dst_x + (dst_w - dw) // 2
            ay = dst_y + (dst_h - dh) // 2
            painter.drawPixmap(QRect(ax, ay, dw, dh), cart_pix)
        painter.restore()
        return

    if eid == "boxart":
        box_pix = getattr(inst, "_current_box_pixmap", None) or getattr(inst, "_pix_boxart_frame", None)
        if box_pix and not box_pix.isNull():
            pw, ph = box_pix.width(), box_pix.height()
            s = min(dst_w / pw, dst_h / ph) if pw > 0 and ph > 0 else 1.0
            dw, dh = int(pw * s), int(ph * s)
            ax = dst_x + (dst_w - dw) // 2
            ay = dst_y + (dst_h - dh) // 2
            painter.drawPixmap(QRect(ax, ay, dw, dh), box_pix)
        painter.restore()
        return

    if eid == "wheel_list":
        if hasattr(inst, "_wheel_alpha"):
            painter.setOpacity(painter.opacity() * (getattr(inst, "_wheel_alpha", 255.0) / 255.0))
        if not hasattr(inst, "_draw_wheel_conveyor") and hasattr(inst, "_draw_wheel"):
            painter.translate(mx, my)
            render_native_layer(painter, inst, eid, QRect(0, 0, mw, mh), elem=elem)
        else:
            render_native_layer(painter, inst, eid, sr_mapped, elem=elem)
        painter.restore()
        return

    if eid == "flyer":
        painter.translate(mx, my)
        render_native_layer(painter, inst, eid, QRect(0, 0, mw, mh), elem=elem)
        painter.restore()
        return

    if eid in ("footer_frame", "title_text", "counter_text"):
        if hasattr(inst, "_draw_bottom_bar"):
            render_native_layer(painter, inst, eid, sr_mapped, elem=elem)
        else:
            painter.translate(mx, my)
            render_native_layer(painter, inst, eid, QRect(0, 0, mw, mh), elem=elem)
        painter.restore()
        return

    # Capas personalizadas
    render_native_layer(painter, inst, eid, sr_mapped, elem=elem)
    painter.restore()


def render_element_with_transform(
    painter: QPainter,
    inst,
    elem: LayoutElement,
    anim_dx: float = 0.0,
    anim_dy: float = 0.0,
    anim_op: float = 1.0,
    anim_rot: float = 0.0,
):
    """
    Renderiza un elemento en coordenadas canónicas 1920x1080 (o con 4 pines de perspectiva).
    """
    pins = elem.corner_pins
    if not (pins and len(pins) == 4):
        render_element_in_screen_space(
            painter,
            inst,
            elem,
            QRect(0, 0, CANONICAL_W, CANONICAL_H),
            anim_dx=anim_dx,
            anim_dy=anim_dy,
            anim_op=anim_op,
            anim_rot=anim_rot,
        )
        return

    painter.save()
    painter.setOpacity(max(0.0, min(1.0, elem.opacity * anim_op)))

    ox, oy, ow, oh = elem.orig_rect if (elem.orig_rect and len(elem.orig_rect) == 4) else (elem.x, elem.y, elem.w, elem.h)
    ow = max(1.0, ow)
    oh = max(1.0, oh)

    tot_rot = (getattr(elem, "rotation", 0.0) or 0.0) + (anim_rot or 0.0)
    if tot_rot != 0.0:
        rcx = ox + ow / 2.0
        rcy = oy + oh / 2.0
        painter.translate(rcx, rcy)
        painter.rotate(tot_rot)
        painter.translate(-rcx, -rcy)

    src_poly = QPolygonF([
        QPointF(ox, oy),
        QPointF(ox + ow, oy),
        QPointF(ox + ow, oy + oh),
        QPointF(ox, oy + oh),
    ])
    dst_poly = QPolygonF([QPointF(p[0] + anim_dx, p[1] + anim_dy) for p in pins])

    if src_poly != dst_poly:
        trans = QTransform()
        if QTransform.quadToQuad(src_poly, dst_poly, trans):
            painter.setTransform(trans * painter.transform())

    render_native_layer(painter, inst, elem.id, QRect(0, 0, CANONICAL_W, CANONICAL_H), elem=elem)
    painter.restore()


def update_studio_overrides(layout_widget, elements_list: list[LayoutElement | dict[str, Any]]):
    """Actualiza en caliente la lista de elementos del Sandbox sin reiniciar la ventana."""
    parsed: list[LayoutElement] = []
    for item in elements_list:
        if isinstance(item, LayoutElement):
            parsed.append(item)
        elif isinstance(item, dict):
            parsed.append(LayoutElement.from_dict(item))
    layout_widget._studio_elements = sorted(parsed, key=lambda e: e.z_index)
    layout_widget._studio_elements_map = {e.id: e for e in parsed}
    layout_widget.update()


def _compute_single_animation(atype: str, elem: LayoutElement, t: float, dur: float) -> tuple[float, float, float, float]:
    """Calcula la transformación (dx, dy, op, rot) de un tipo de animación individual."""
    if atype == "flyer_slide_right":
        prog = max(0.0, min(1.0, t / max(0.8, dur)))
        ease = 1.0 - (1.0 - prog) ** 3
        dx = (CANONICAL_W - elem.x) * (1.0 - ease)
        return dx, 0.0, max(0.75, prog), 0.0

    elif atype == "cart_drop":
        prog = max(0.0, min(1.0, t / max(0.7, dur)))
        ease = 1.0 - (1.0 - prog) ** 3
        dy = -(elem.y + elem.h * 0.85) * (1.0 - ease)
        return 0.0, dy, max(0.80, prog), 0.0

    elif atype == "disc_rise":
        prog = max(0.0, min(1.0, t / max(0.6, dur)))
        ease = 1.0 - (1.0 - prog) ** 3
        dy = (CANONICAL_H - elem.y + 120.0) * (1.0 - ease)
        return 0.0, dy, max(0.40, prog), 0.0

    elif atype == "boxart_slide_fade":
        prog = max(0.0, min(1.0, t / max(0.6, dur)))
        ease = 1.0 - (1.0 - prog) ** 3
        dx = -(elem.x + elem.w * 0.85) * (1.0 - ease)
        return dx, 0.0, max(0.30, prog), 0.0

    elif atype == "logo_bounce":
        prog = max(0.0, min(1.0, t / max(1.0, dur)))
        p = 0.3
        s = p / 4.0
        ease = 2.0 ** (-10.0 * prog) * math.sin((prog - s) * (2.0 * math.pi) / p) + 1.0 if prog < 1.0 else 1.0
        dy = -160.0 * (1.0 - ease)
        return 0.0, dy, min(1.0, 0.4 + prog * 1.5), 0.0

    elif atype == "avatar_float":
        dx = math.sin(t * 2.5 * 0.9) * 14.0
        dy = (math.sin(t * 2.5 * 1.8) * 18.0) + (math.cos(t * 2.5 * 0.45) * 6.0)
        return dx, dy, 1.0, 0.0

    elif atype == "pointer_pulse":
        dx = math.sin(t * 8.0) * 18.0
        return dx, 0.0, 1.0, 0.0

    elif atype == "disc_spin":
        rot = (t * 72.0) % 360.0
        return 0.0, 0.0, 1.0, rot

    return 0.0, 0.0, 1.0, 0.0


_CONTINUOUS_ANIM_TYPES = frozenset({"avatar_float", "pointer_pulse", "disc_spin"})


def compute_element_animation(
    elem: LayoutElement,
    t: float,
    *,
    ambient_t: float | None = None,
    layout_t: float | None = None,
) -> tuple[float, float, float, float]:
    """
    Calcula el desplazamiento cinemático (dx, dy), factor de opacidad y rotación angular
    según el instante de tiempo t (en segundos) para el elemento según su anim_type.
    Soporta múltiples animaciones combinadas separadas por coma o '+' (ej: 'disc_rise,disc_spin').
    """
    if not elem.has_animation():
        return 0.0, 0.0, 1.0, 0.0

    raw_type = elem.anim_type or ""
    types = [a.strip() for a in raw_type.replace("+", ",").split(",") if a.strip() and a.strip() != "none"]
    if not types:
        return 0.0, 0.0, 1.0, 0.0

    dur = max(0.2, elem.anim_duration)
    tot_dx, tot_dy, tot_op, tot_rot = 0.0, 0.0, 1.0, 0.0

    for at in types:
        if at in _CONTINUOUS_ANIM_TYPES:
            at_time = ambient_t if ambient_t is not None else t
        elif at == "logo_bounce":
            at_time = layout_t if layout_t is not None else t
        else:
            at_time = t
        dx, dy, op, rot = _compute_single_animation(at, elem, at_time, dur)
        tot_dx += dx
        tot_dy += dy
        tot_op = min(1.0, tot_op * op)
        tot_rot = (tot_rot + rot) % 360.0

    return tot_dx, tot_dy, tot_op, tot_rot


def update_studio_effects(
    layout_widget,
    shader_preset: str | None = None,
    shader_target: str | None = None,
    particle_preset: str | None = None,
) -> None:
    """Actualiza en vivo shader y partículas del proyecto dentro del Sandbox."""
    if shader_preset is not None:
        layout_widget._studio_shader_preset = normalize_shader_preset(shader_preset)
    if shader_target is not None:
        layout_widget._studio_shader_target = normalize_shader_target(shader_target)
    if particle_preset is not None:
        norm_pt = normalize_particle_preset(particle_preset)
        layout_widget._studio_particle_preset = norm_pt
        ps = getattr(layout_widget, "_studio_particles", None)
        if ps is None:
            ps = ParticleSystem(norm_pt, "high")
            layout_widget._studio_particles = ps
        else:
            ps.set_preset(norm_pt)

    sh_preset, _sh_target, pt_preset, fx_perf = resolve_widget_effect_settings(layout_widget)
    ps = getattr(layout_widget, "_studio_particles", None)
    if ps is not None:
        ps.set_perf_profile(fx_perf)
        ps.set_preset(pt_preset)

    timer = getattr(layout_widget, "_studio_anim_timer", None)
    if timer is not None and fx_perf != "off" and (pt_preset != "none" or sh_preset == "vhs_arcade"):
        if not timer.isActive():
            timer.start()
    layout_widget.update()


def _get_widget_target_rect(layout_widget, fallback_w: int, fallback_h: int) -> QRect:
    """Obtiene el área canónica escalada desde `_get_target_rect()` o `_get_scaled_canvas()`."""
    if hasattr(layout_widget, "_get_target_rect"):
        return layout_widget._get_target_rect()
    if hasattr(layout_widget, "_get_scaled_canvas"):
        return layout_widget._get_scaled_canvas()
    return QRect(0, 0, max(1, int(fallback_w)), max(1, int(fallback_h)))


def apply_render_backend_to_layout(layout_widget, render_backend: str | None) -> bool:
    """Aplica dinámicamente el backend de renderizado ('auto', 'gpu' o 'software') sobre un layout."""
    if layout_widget is None:
        return False
    norm = normalize_render_backend(render_backend)
    layout_widget._pn_render_backend = norm
    if not getattr(layout_widget, "_studio_override_installed", False) and hasattr(layout_widget, "apply_render_backend"):
        try:
            return bool(layout_widget.apply_render_backend(norm))
        except Exception:
            pass
    vp = getattr(layout_widget, "_gpu_viewport", None)
    permitted = is_gpu_rendering_permitted(norm)
    if vp is not None:
        if permitted and not getattr(vp, "_fallback_triggered", True):
            if vp.width() != layout_widget.width() or vp.height() != layout_widget.height():
                vp.setGeometry(0, 0, max(1, layout_widget.width()), max(1, layout_widget.height()))
            if not vp.isVisible():
                vp.show()
                vp.lower()
            vp.update()
            return bool(vp.gl_ready)
        if vp.isVisible():
            vp.hide()
        for vid_attr in ("_current_video_image", "_game_video_image", "_bg_video_image"):
            val = getattr(layout_widget, vid_attr, None)
            if isinstance(val, _GpuVideoFrameMarker):
                conv = val.to_qimage()
                setattr(layout_widget, vid_attr, conv if (conv and not conv.isNull()) else None)
    layout_widget.update()
    return False


class _GpuVideoFrameMarker:
    """Marcador liviano que satisface los watchdogs de ThemeLayout sin ejecutar `toImage()` en CPU."""

    def __init__(self, frame) -> None:
        self._frame = frame
        self._w = max(1, int(frame.width())) if frame is not None else 1
        self._h = max(1, int(frame.height())) if frame is not None else 1
        self._fallback_img: QImage | None = None

    def isNull(self) -> bool:  # noqa: N802
        return False

    def width(self) -> int:
        return self._w

    def height(self) -> int:
        return self._h

    def to_qimage(self) -> QImage | None:
        if self._fallback_img is None and self._frame is not None and self._frame.isValid():
            self._fallback_img = self._frame.toImage()
        return self._fallback_img


def _get_cropped_native_pixmap(
    inst,
    cache_key: tuple,
    src_pix: QPixmap | None,
    crop_canonical: tuple[float, float, float, float] | None,
) -> QPixmap | None:
    """Recorta opcionalmente un QPixmap a su región visible en 1920x1080 sin reescalar en CPU."""
    if src_pix is None or src_pix.isNull():
        return None
    cache = getattr(inst, "_gpu_crop_pix_cache", None)
    if cache is None:
        cache = {}
        inst._gpu_crop_pix_cache = cache
    cached = cache.get(cache_key)
    if cached is not None:
        return cached

    work_pix = src_pix
    if crop_canonical is not None:
        ox, oy, ow, oh = crop_canonical
        pw, ph = src_pix.width(), src_pix.height()
        if pw > 0 and ph > 0 and (ox > 0 or oy > 0 or ow < CANONICAL_W or oh < CANONICAL_H):
            rx = max(0, int(round((ox / float(CANONICAL_W)) * pw)))
            ry = max(0, int(round((oy / float(CANONICAL_H)) * ph)))
            rw = max(1, min(pw - rx, int(round((ow / float(CANONICAL_W)) * pw))))
            rh = max(1, min(ph - ry, int(round((oh / float(CANONICAL_H)) * ph))))
            work_pix = src_pix.copy(rx, ry, rw, rh)
    cache[cache_key] = work_pix
    return work_pix


def _compute_layer_quad_ndc(
    sx: float,
    sy: float,
    sw: float,
    sh: float,
    viewport_w: float,
    viewport_h: float,
    elem: LayoutElement,
    *,
    anim_dx: float = 0.0,
    anim_dy: float = 0.0,
    anim_rot: float = 0.0,
    sub_norm: tuple[float, float, float, float] = (0.0, 0.0, 1.0, 1.0),
    canonical_offset: tuple[float, float] = (0.0, 0.0),
) -> list[tuple[float, float]]:
    """Proyecta un elemento (y opcional sub-rectángulo normalizado 0..1) a los 4 vértices NDC."""
    scale_x = sw / float(CANONICAL_W)
    scale_y = sh / float(CANONICAL_H)
    ox, oy, ow, oh = (
        elem.orig_rect
        if (elem.orig_rect and len(elem.orig_rect) == 4)
        else (elem.x, elem.y, elem.w, elem.h)
    )
    ow = max(1.0, float(ow))
    oh = max(1.0, float(oh))
    u0, v0, u1, v1 = sub_norm
    tot_rot = float(getattr(elem, "rotation", 0.0) or 0.0) + float(anim_rot or 0.0)
    cdx, cdy = canonical_offset

    pins = elem.corner_pins
    if pins and len(pins) == 4:
        src_poly = QPolygonF([
            QPointF(ox, oy),
            QPointF(ox + ow, oy),
            QPointF(ox + ow, oy + oh),
            QPointF(ox, oy + oh),
        ])
        dst_poly = QPolygonF([QPointF(p[0] + anim_dx, p[1] + anim_dy) for p in pins])
        proj = QTransform()
        if not QTransform.quadToQuad(src_poly, dst_poly, proj):
            proj = QTransform()

        rot_t = QTransform()
        if abs(tot_rot) > 1e-4:
            rcx = ox + ow / 2.0
            rcy = oy + oh / 2.0
            rot_t.translate(rcx, rcy)
            rot_t.rotate(tot_rot)
            rot_t.translate(-rcx, -rcy)

        sub_pts = [
            QPointF(ox + u0 * ow + cdx, oy + v0 * oh + cdy),
            QPointF(ox + u1 * ow + cdx, oy + v0 * oh + cdy),
            QPointF(ox + u1 * ow + cdx, oy + v1 * oh + cdy),
            QPointF(ox + u0 * ow + cdx, oy + v1 * oh + cdy),
        ]
        ndc_pts: list[tuple[float, float]] = []
        for pt in sub_pts:
            p_proj = proj.map(pt)
            p_fin = rot_t.map(p_proj)
            px = sx + p_fin.x() * scale_x
            py = sy + p_fin.y() * scale_y
            ndc_pts.append(pixels_to_ndc(px, py, viewport_w, viewport_h))
        return ndc_pts

    tx = float(elem.x) + anim_dx
    ty = float(elem.y) + anim_dy
    tw = max(1.0, float(elem.w))
    th = max(1.0, float(elem.h))

    dst_x = sx + tx * scale_x
    dst_y = sy + ty * scale_y
    dst_w = max(1.0, tw * scale_x)
    dst_h = max(1.0, th * scale_y)
    rel_sx = tw / ow
    rel_sy = th / oh

    sub_x = dst_x + u0 * dst_w + cdx * rel_sx * scale_x
    sub_y = dst_y + v0 * dst_h + cdy * rel_sy * scale_y
    sub_r = dst_x + u1 * dst_w + cdx * rel_sx * scale_x
    sub_b = dst_y + v1 * dst_h + cdy * rel_sy * scale_y
    corners = [(sub_x, sub_y), (sub_r, sub_y), (sub_r, sub_b), (sub_x, sub_b)]

    if abs(tot_rot) > 1e-4:
        rcx = dst_x + dst_w / 2.0
        rcy = dst_y + dst_h / 2.0
        rot_t = QTransform()
        rot_t.translate(rcx, rcy)
        rot_t.rotate(tot_rot)
        rot_t.translate(-rcx, -rcy)
        rotated: list[tuple[float, float]] = []
        for px, py in corners:
            mp = rot_t.map(QPointF(px, py))
            rotated.append((mp.x(), mp.y()))
        corners = rotated

    return [pixels_to_ndc(px, py, viewport_w, viewport_h) for px, py in corners]


def _aspect_fit_sub_norm(src_w: float, src_h: float, box_w: float, box_h: float) -> tuple[float, float, float, float]:
    """Devuelve el sub-rectángulo normalizado (u0, v0, u1, v1) centrado manteniendo relación de aspecto."""
    if src_w <= 0 or src_h <= 0 or box_w <= 0 or box_h <= 0:
        return (0.0, 0.0, 1.0, 1.0)
    s = min(box_w / src_w, box_h / src_h)
    dw = src_w * s
    dh = src_h * s
    u0 = max(0.0, (box_w - dw) * 0.5 / box_w)
    v0 = max(0.0, (box_h - dh) * 0.5 / box_h)
    return (u0, v0, min(1.0, 1.0 - u0), min(1.0, 1.0 - v0))


def _dynamic_layer_fingerprint(inst, elem: LayoutElement, cap_w: int, cap_h: int, anim_tick: int = 0) -> Any:
    """Calcula una huella liviana para invalidar la textura de capas dinámicas solo cuando cambian."""
    eid = elem.id.lower()
    if eid == "wheel_list":
        games = getattr(inst, "games", None) or []
        sel = int(getattr(inst, "selected_index", 0) or 0)
        wmap = getattr(inst, "_wheel_pixmaps", None) or {}
        vis = tuple(
            id(wmap.get(games[(sel + off) % len(games)].get("id")))
            for off in range(-5, 6)
        ) if games else ()
        return (
            "wheel_list",
            sel,
            len(games),
            round(float(getattr(inst, "_wheel_offset", 0.0) or 0.0), 4),
            round(float(getattr(inst, "_wheel_spin_offset", 0.0) or 0.0), 4),
            round(float(getattr(inst, "_wheel_target_offset", 0.0) or 0.0), 4),
            round(float(getattr(inst, "_wheel_alpha", 255.0) or 255.0), 1),
            getattr(inst, "current_game_id", None),
            vis,
            cap_w,
            cap_h,
        )
    if eid == "flyer":
        fpix = getattr(inst, "_current_flyer_pixmap", getattr(inst, "_pix_flyer", None))
        return (
            "flyer",
            getattr(inst, "current_game_id", None),
            bool(getattr(inst, "_flyer_ready", False)),
            round(float(getattr(inst, "_flyer_slide", 0.0) or 0.0), 2),
            fpix.cacheKey() if fpix and not fpix.isNull() else 0,
            cap_w,
            cap_h,
        )
    if eid == "footer_frame":
        return ("footer_frame", cap_w, cap_h)
    if eid in ("title_text", "counter_text"):
        games = getattr(inst, "games", None) or []
        sel = int(getattr(inst, "selected_index", -1) or -1)
        cur_title = games[sel].get("title", "") if (0 <= sel < len(games)) else ""
        return (eid, getattr(inst, "current_game_id", None), sel, len(games), cur_title, cap_w, cap_h)
    if elem.type == "effect":
        return (eid, "effect", elem.effect_type, round(float(elem.effect_intensity), 2), anim_tick, cap_w, cap_h)
    return (
        eid,
        elem.type,
        elem.text_content,
        elem.resource_path,
        getattr(inst, "current_game_id", None),
        cap_w,
        cap_h,
    )


def _get_cached_dynamic_layer_image(
    inst,
    elem: LayoutElement,
    sx: float,
    sy: float,
    sw: float,
    sh: float,
    t_sec: float,
) -> tuple[QImage | None, int]:
    """Renderiza una capa compuesta dinámica (`wheel_list`, `flyer`, `footer_*`) solo si cambió."""
    eid = elem.id.lower()
    has_pins = bool(elem.corner_pins and len(elem.corner_pins) == 4)
    ox, oy, ow, oh = (
        elem.orig_rect
        if (elem.orig_rect and len(elem.orig_rect) == 4)
        else (elem.x, elem.y, elem.w, elem.h)
    )
    ow = max(1.0, float(ow))
    oh = max(1.0, float(oh))

    if has_pins:
        cap_x, cap_y = int(round(ox)), int(round(oy))
        cap_w, cap_h = max(1, int(round(ow))), max(1, int(round(oh)))
        sr_draw = QRect(0, 0, CANONICAL_W, CANONICAL_H)
    else:
        scale_x = sw / float(CANONICAL_W)
        scale_y = sh / float(CANONICAL_H)
        cap_x = int(round(sx + float(elem.x) * scale_x))
        cap_y = int(round(sy + float(elem.y) * scale_y))
        cap_w = max(1, int(round(max(1.0, float(elem.w)) * scale_x)))
        cap_h = max(1, int(round(max(1.0, float(elem.h)) * scale_y)))
        rel_sx = max(1.0, float(elem.w)) / ow
        rel_sy = max(1.0, float(elem.h)) / oh
        mw = max(1, int(round(sw * rel_sx)))
        mh = max(1, int(round(sh * rel_sy)))
        mx = cap_x - int(round((ox / float(CANONICAL_W)) * mw))
        my = cap_y - int(round((oy / float(CANONICAL_H)) * mh))
        sr_draw = QRect(mx, my, mw, mh)

    # Cuantizar tick solo para capas efecto animadas (ej. vhs_arcade)
    anim_tick = int(t_sec * 30.0) if elem.type == "effect" else 0
    fp = _dynamic_layer_fingerprint(inst, elem, cap_w, cap_h, anim_tick=anim_tick)

    cache = getattr(inst, "_gpu_dynamic_cache", None)
    if cache is None:
        cache = {}
        inst._gpu_dynamic_cache = cache

    prev = cache.get(eid)
    if prev is not None and prev[0] == fp:
        return prev[1], int(prev[2])

    rev = (int(prev[2]) + 1) if prev is not None else 1
    img = QImage(cap_w, cap_h, QImage.Format.Format_RGBA8888_Premultiplied)
    img.fill(Qt.GlobalColor.transparent)
    p = QPainter(img)
    p.setRenderHint(QPainter.RenderHint.Antialiasing, True)
    p.setRenderHint(QPainter.RenderHint.SmoothPixmapTransform, True)
    try:
        p.translate(-cap_x, -cap_y)
        if eid == "wheel_list" and not has_pins and not hasattr(inst, "_draw_wheel_conveyor") and hasattr(inst, "_draw_wheel"):
            p.translate(sr_draw.x(), sr_draw.y())
            render_native_layer(p, inst, eid, QRect(0, 0, sr_draw.width(), sr_draw.height()), elem=elem)
        elif eid == "flyer" and not has_pins:
            p.translate(sr_draw.x(), sr_draw.y())
            render_native_layer(p, inst, eid, QRect(0, 0, sr_draw.width(), sr_draw.height()), elem=elem)
        elif eid in ("footer_frame", "title_text", "counter_text") and not has_pins and not hasattr(inst, "_draw_bottom_bar"):
            p.translate(sr_draw.x(), sr_draw.y())
            render_native_layer(p, inst, eid, QRect(0, 0, sr_draw.width(), sr_draw.height()), elem=elem)
        else:
            render_native_layer(p, inst, eid, sr_draw, elem=elem)
    finally:
        p.end()

    cache[eid] = (fp, img, rev)
    return img, rev


def _enum_int(val: Any) -> int:
    try:
        return int(val.value)
    except Exception:
        try:
            return int(val)
        except Exception:
            return 0


def _path_norm_sig(path: QPainterPath, bx: float, by: float, bw: float, bh: float) -> tuple:
    br = path.boundingRect()
    inv_w = 24.0 / max(1.0, bw)
    inv_h = 24.0 / max(1.0, bh)
    elems: list[tuple[int, int, int]] = []
    cnt = min(int(path.elementCount()), 32)
    for idx in range(cnt):
        el = path.elementAt(idx)
        elems.append((
            _enum_int(el.type),
            round((float(el.x) - bx) * inv_w),
            round((float(el.y) - by) * inv_h),
        ))
    return (
        _enum_int(path.fillRule()),
        int(path.elementCount()),
        round((float(br.x()) - bx) * inv_w),
        round((float(br.y()) - by) * inv_h),
        round(float(br.width()) * inv_w),
        round(float(br.height()) * inv_h),
        tuple(elems),
    )


def _qrgba_key(col: QColor) -> int:
    """Cuantiza suavemente canales RGBA intermedios de rotación para reutilizar tarjetas en GPU."""
    a = int(col.alpha())
    if a <= 0:
        qa = 0
    elif a >= 250:
        qa = 255
    else:
        qa = min(240, max(16, (a // 24) * 24))
    return (int(col.rgb()) & 0x00FFFFFF) | (qa << 24)


def _rect_norm_sig(r: QRectF, bx: float, by: float, bw: float, bh: float) -> tuple[int, int, int, int]:
    inv_w = 24.0 / max(1.0, bw)
    inv_h = 24.0 / max(1.0, bh)
    return (
        round((float(r.x()) - bx) * inv_w),
        round((float(r.y()) - by) * inv_h),
        round(float(r.width()) * inv_w),
        round(float(r.height()) * inv_h),
    )


def _make_canonical_to_ndc_mapper(
    sx: float,
    sy: float,
    sw: float,
    sh: float,
    viewport_w: float,
    viewport_h: float,
    elem: LayoutElement,
    *,
    anim_dx: float = 0.0,
    anim_dy: float = 0.0,
    anim_rot: float = 0.0,
):
    """Devuelve una función que mapea 4 QPointF canónicos (1920x1080) a coordenadas NDC."""
    scale_x = sw / float(CANONICAL_W)
    scale_y = sh / float(CANONICAL_H)
    ox, oy, ow, oh = (
        elem.orig_rect
        if (elem.orig_rect and len(elem.orig_rect) == 4)
        else (elem.x, elem.y, elem.w, elem.h)
    )
    ox = float(ox)
    oy = float(oy)
    ow = max(1.0, float(ow))
    oh = max(1.0, float(oh))
    tot_rot = float(getattr(elem, "rotation", 0.0) or 0.0) + float(anim_rot or 0.0)
    has_rot = abs(tot_rot) > 1e-4

    pins = elem.corner_pins
    if pins and len(pins) == 4:
        src_poly = QPolygonF([
            QPointF(ox, oy),
            QPointF(ox + ow, oy),
            QPointF(ox + ow, oy + oh),
            QPointF(ox, oy + oh),
        ])
        dst_poly = QPolygonF([QPointF(p[0] + anim_dx, p[1] + anim_dy) for p in pins])
        proj = QTransform()
        if not QTransform.quadToQuad(src_poly, dst_poly, proj):
            proj = QTransform()

        rot_t = QTransform()
        if has_rot:
            rcx = ox + ow * 0.5
            rcy = oy + oh * 0.5
            rot_t.translate(rcx, rcy)
            rot_t.rotate(tot_rot)
            rot_t.translate(-rcx, -rcy)

        def _map_pins(pts: list[QPointF]) -> list[tuple[float, float]]:
            out: list[tuple[float, float]] = []
            for pt in pts:
                p_proj = proj.map(pt)
                p_fin = rot_t.map(p_proj) if has_rot else p_proj
                px = sx + p_fin.x() * scale_x
                py = sy + p_fin.y() * scale_y
                out.append(pixels_to_ndc(px, py, viewport_w, viewport_h))
            return out

        return _map_pins

    tx = float(elem.x) + anim_dx
    ty = float(elem.y) + anim_dy
    tw = max(1.0, float(elem.w))
    th = max(1.0, float(elem.h))
    rel_sx = tw / ow
    rel_sy = th / oh
    rot_t = QTransform()
    if has_rot:
        rcx = sx + (tx + tw * 0.5) * scale_x
        rcy = sy + (ty + th * 0.5) * scale_y
        rot_t.translate(rcx, rcy)
        rot_t.rotate(tot_rot)
        rot_t.translate(-rcx, -rcy)

    def _map_affine(pts: list[QPointF]) -> list[tuple[float, float]]:
        out: list[tuple[float, float]] = []
        for pt in pts:
            can_x = tx + (pt.x() - ox) * rel_sx
            can_y = ty + (pt.y() - oy) * rel_sy
            px = sx + can_x * scale_x
            py = sy + can_y * scale_y
            if has_rot:
                mp = rot_t.map(QPointF(px, py))
                px, py = mp.x(), mp.y()
            out.append(pixels_to_ndc(px, py, viewport_w, viewport_h))
        return out

    return _map_affine


class _WheelGpuCollector:
    """Pseudo-QPainter ligero que traduce los draws de ruleta del layout a quads GPU."""

    def __init__(self, inst: Any, map_pts: Any, base_opacity: float, dpr_boost: float = 1.0) -> None:
        self._inst = inst
        self._map_pts = map_pts
        self._base_op = float(base_opacity)
        self._dpr_boost = max(1.0, min(2.0, float(dpr_boost)))
        self.commands: list[GpuQuadCommand] = []

        self._transform = QTransform()
        self._opacity = 1.0
        self._pen = QPen(Qt.GlobalColor.black)
        self._brush = QBrush(Qt.BrushStyle.NoBrush)
        self._font = QFont()
        self._stack: list[tuple[QTransform, float, QPen, QBrush, QFont]] = []

        self._vbatch: list[tuple] = []
        self._vorigin: QTransform | None = None
        self._vopacity: float = 1.0
        self._vbbox: QRectF | None = None

    def isActive(self) -> bool:  # noqa: N802
        return True

    def setRenderHint(self, *_args, **_kwargs) -> None:  # noqa: N802
        return None

    def transform(self) -> QTransform:
        return QTransform(self._transform)

    def opacity(self) -> float:
        return self._opacity

    def pen(self) -> QPen:
        return QPen(self._pen)

    def brush(self) -> QBrush:
        return QBrush(self._brush)

    def font(self) -> QFont:
        return QFont(self._font)

    def save(self) -> None:
        self._stack.append((
            QTransform(self._transform),
            self._opacity,
            QPen(self._pen),
            QBrush(self._brush),
            QFont(self._font),
        ))

    def restore(self) -> None:
        self._flush_vbatch()
        if self._stack:
            t, op, pen, brush, font = self._stack.pop()
            self._transform = t
            self._opacity = op
            self._pen = pen
            self._brush = brush
            self._font = font

    def setOpacity(self, op: float) -> None:  # noqa: N802
        self._opacity = float(op)

    def setPen(self, pen: Any) -> None:  # noqa: N802
        self._pen = QPen(pen)

    def setBrush(self, brush: Any) -> None:  # noqa: N802
        self._brush = brush if isinstance(brush, QBrush) else QBrush(brush)

    def setFont(self, font: QFont) -> None:  # noqa: N802
        self._font = QFont(font)

    def translate(self, dx: float, dy: float = 0.0) -> None:
        if isinstance(dx, QPointF):
            self._transform.translate(dx.x(), dx.y())
        else:
            self._transform.translate(float(dx), float(dy))

    def rotate(self, angle: float) -> None:
        self._transform.rotate(float(angle))

    def scale(self, sx: float, sy: float) -> None:
        self._transform.scale(float(sx), float(sy))

    def shear(self, sh: float, sv: float) -> None:
        self._transform.shear(float(sh), float(sv))

    def resetTransform(self) -> None:  # noqa: N802
        self._transform = QTransform()

    def setTransform(self, t: QTransform, combine: bool = False) -> None:  # noqa: N802
        if combine:
            self._transform = QTransform(t) * self._transform
        else:
            self._transform = QTransform(t)

    def _emit_quad_for_rect(self, t: QTransform, rect: QRectF, pix: QPixmap | QImage, tex_key: Any, eff_op: float) -> None:
        tl = t.map(QPointF(rect.left(), rect.top()))
        tr = t.map(QPointF(rect.right(), rect.top()))
        br = t.map(QPointF(rect.right(), rect.bottom()))
        bl = t.map(QPointF(rect.left(), rect.bottom()))
        self.commands.append(
            GpuQuadCommand(
                kind="pixmap",
                dst_ndc_pts=self._map_pts([tl, tr, br, bl]),
                opacity=eff_op,
                tex_key=tex_key,
                pixmap=pix,
            )
        )

    def drawPixmap(self, *args) -> None:  # noqa: N802
        self._flush_vbatch()
        eff_op = max(0.0, min(1.0, self._opacity * self._base_op))
        if eff_op <= 0.001 or not args:
            return

        src_rect: QRectF | None = None
        if len(args) == 2:
            target, pix = args
            if isinstance(target, QPointF):
                if pix is None or pix.isNull():
                    return
                dst_rect = QRectF(target.x(), target.y(), float(pix.width()), float(pix.height()))
            else:
                dst_rect = QRectF(target)
        elif len(args) == 3:
            if isinstance(args[0], (int, float)) and isinstance(args[1], (int, float)):
                pix = args[2]
                if pix is None or pix.isNull():
                    return
                dst_rect = QRectF(float(args[0]), float(args[1]), float(pix.width()), float(pix.height()))
            else:
                dst_rect = QRectF(args[0])
                pix = args[1]
                src_rect = QRectF(args[2])
        elif len(args) == 5:
            dst_rect = QRectF(float(args[0]), float(args[1]), float(args[2]), float(args[3]))
            pix = args[4]
        else:
            return

        if pix is None or pix.isNull() or dst_rect.width() <= 0.0 or dst_rect.height() <= 0.0:
            return

        if src_rect is not None and not src_rect.isNull():
            sr = src_rect.toRect()
            if sr.width() > 0 and sr.height() > 0 and (
                sr.x() != 0 or sr.y() != 0 or sr.width() < pix.width() or sr.height() < pix.height()
            ):
                cropped = pix.copy(sr)
                tex_key = ("wheel_pix_sub", pix.cacheKey(), sr.x(), sr.y(), sr.width(), sr.height())
                self._emit_quad_for_rect(self._transform, dst_rect, cropped, tex_key, eff_op)
                return

        self._emit_quad_for_rect(self._transform, dst_rect, pix, ("wheel_pix", pix.cacheKey()), eff_op)

    def _begin_vop(self, kind: str, data: Any, local_rect: QRectF) -> None:
        if not self._vbatch:
            self._vorigin = QTransform(self._transform)
            self._vopacity = float(self._opacity)
        rel_t = QTransform()
        if self._vorigin is not None and self._vorigin != self._transform:
            inv, ok = self._vorigin.inverted()
            if ok:
                rel_t = self._transform * inv

        if rel_t.isIdentity():
            mapped_rect = local_rect
        else:
            mapped_rect = rel_t.mapRect(local_rect)
        self._vbbox = mapped_rect if self._vbbox is None else self._vbbox.united(mapped_rect)
        self._vbatch.append((
            kind,
            data,
            rel_t,
            QPen(self._pen),
            QBrush(self._brush),
            QFont(self._font),
            float(self._opacity),
        ))

    def fillPath(self, path: QPainterPath, brush: Any) -> None:  # noqa: N802
        br = path.boundingRect().adjusted(-1.0, -1.0, 1.0, 1.0)
        qbrush = brush if isinstance(brush, QBrush) else QBrush(brush)
        self._begin_vop("fillPath", (QPainterPath(path), qbrush), br)

    def drawPath(self, path: QPainterPath) -> None:  # noqa: N802
        m = max(2.0, float(self._pen.widthF() or 1.0))
        br = path.boundingRect().adjusted(-m, -m, m, m)
        self._begin_vop("drawPath", QPainterPath(path), br)

    def fillRect(self, *args) -> None:  # noqa: N802
        if len(args) == 2:
            r, brush = QRectF(args[0]), args[1]
        elif len(args) == 5:
            r = QRectF(float(args[0]), float(args[1]), float(args[2]), float(args[3]))
            brush = args[4]
        else:
            return
        qbrush = brush if isinstance(brush, QBrush) else QBrush(brush)
        self._begin_vop("fillRect", (r, qbrush), r.adjusted(-1.0, -1.0, 1.0, 1.0))

    def drawRect(self, *args) -> None:  # noqa: N802
        if len(args) == 1:
            r = QRectF(args[0])
        elif len(args) == 4:
            r = QRectF(float(args[0]), float(args[1]), float(args[2]), float(args[3]))
        else:
            return
        m = max(2.0, float(self._pen.widthF() or 1.0))
        self._begin_vop("drawRect", r, r.adjusted(-m, -m, m, m))

    def drawRoundedRect(self, *args) -> None:  # noqa: N802
        if len(args) >= 3 and not isinstance(args[0], (int, float)):
            r = QRectF(args[0])
            rx, ry = float(args[1]), float(args[2])
        elif len(args) >= 6:
            r = QRectF(float(args[0]), float(args[1]), float(args[2]), float(args[3]))
            rx, ry = float(args[4]), float(args[5])
        else:
            return
        m = max(2.0, float(self._pen.widthF() or 1.0))
        self._begin_vop("drawRoundedRect", (r, rx, ry), r.adjusted(-m, -m, m, m))

    def drawText(self, *args) -> None:  # noqa: N802
        if len(args) == 3 and not isinstance(args[0], (int, float)):
            r = QRectF(args[0])
            flags = _enum_int(args[1])
            text = str(args[2])
            self._begin_vop("drawTextRect", (r, flags, text), r)
        elif len(args) >= 2 and not isinstance(args[0], (int, float)):
            r = QRectF(args[0])
            text = str(args[1])
            self._begin_vop("drawTextRect", (r, _enum_int(Qt.AlignmentFlag.AlignCenter), text), r)
        elif len(args) == 3 and isinstance(args[0], (int, float)) and isinstance(args[1], (int, float)):
            x, y, text = float(args[0]), float(args[1]), str(args[2])
            fm = QFontMetricsF(self._font)
            br = fm.boundingRect(text).translated(x, y).adjusted(-2.0, -2.0, 2.0, 2.0)
            self._begin_vop("drawTextPt", (x, y, text), br)

    def _flush_vbatch(self) -> None:
        if not self._vbatch or self._vbbox is None or self._vorigin is None:
            self._vbatch.clear()
            self._vorigin = None
            self._vbbox = None
            return

        eff_op = max(0.0, min(1.0, self._vopacity * self._base_op))
        bbox = self._vbbox.normalized()
        ops = list(self._vbatch)
        origin = self._vorigin
        vopacity = self._vopacity
        self._vbatch.clear()
        self._vorigin = None
        self._vbbox = None

        if eff_op <= 0.001 or bbox.width() <= 0.5 or bbox.height() <= 0.5:
            return

        bx, by = float(bbox.left()), float(bbox.top())
        bw = max(2.0, float(bbox.width()))
        bh = max(2.0, float(bbox.height()))
        qw = min(1024, max(32, ((int(math.ceil(bw * self._dpr_boost)) + 15) // 16) * 16))
        qh = min(1024, max(16, ((int(math.ceil(bh * self._dpr_boost)) + 15) // 16) * 16))

        sig_ops: list[tuple] = []
        for kind, data, _rel_t, pen, brush, font, op_val in ops:
            pen_sig = (_qrgba_key(pen.color()), round(float(pen.widthF()), 1), _enum_int(pen.style()))
            brush_sig = (_qrgba_key(brush.color()), _enum_int(brush.style()))
            f_px = font.pixelSize() if font.pixelSize() > 0 else round(float(font.pointSizeF()))
            font_sig = (font.family(), max(1, round((f_px / bh) * 20.0)), int(font.weight()), font.italic())
            rel_op_q = round(op_val / max(1e-6, vopacity), 2)
            if kind == "fillPath":
                path, qbrush = data
                sig_ops.append((kind, _path_norm_sig(path, bx, by, bw, bh), _qrgba_key(qbrush.color()), _enum_int(qbrush.style()), rel_op_q))
            elif kind == "drawPath":
                sig_ops.append((kind, _path_norm_sig(data, bx, by, bw, bh), pen_sig, brush_sig, rel_op_q))
            elif kind == "fillRect":
                r, qbrush = data
                sig_ops.append((kind, _rect_norm_sig(r, bx, by, bw, bh), _qrgba_key(qbrush.color()), _enum_int(qbrush.style()), rel_op_q))
            elif kind == "drawRect":
                sig_ops.append((kind, _rect_norm_sig(data, bx, by, bw, bh), pen_sig, brush_sig, rel_op_q))
            elif kind == "drawRoundedRect":
                r, rx, ry = data
                sig_ops.append((kind, _rect_norm_sig(r, bx, by, bw, bh), round(rx), round(ry), pen_sig, brush_sig, rel_op_q))
            elif kind == "drawTextRect":
                r, flags, text = data
                sig_ops.append((kind, _rect_norm_sig(r, bx, by, bw, bh), flags, text, font_sig, pen_sig, rel_op_q))
            elif kind == "drawTextPt":
                x, y, text = data
                sig_ops.append((kind, round((x - bx) / bw * 24.0), round((y - by) / bh * 24.0), text, font_sig, pen_sig, rel_op_q))

        card_key = (qw, qh, tuple(sig_ops))
        card_cache: OrderedDict[Any, tuple[QImage, int]] | None = getattr(self._inst, "_gpu_wheel_card_cache", None)
        if card_cache is None:
            card_cache = OrderedDict()
            self._inst._gpu_wheel_card_cache = card_cache

        cached = card_cache.get(card_key)
        if cached is not None:
            card_cache.move_to_end(card_key)
            card_img, card_uid = cached
        else:
            card_img = QImage(qw, qh, QImage.Format.Format_RGBA8888_Premultiplied)
            card_img.fill(Qt.GlobalColor.transparent)
            p = QPainter(card_img)
            p.setRenderHint(QPainter.RenderHint.Antialiasing, True)
            p.setRenderHint(QPainter.RenderHint.TextAntialiasing, True)
            p.setRenderHint(QPainter.RenderHint.SmoothPixmapTransform, True)
            try:
                p.scale(qw / bw, qh / bh)
                p.translate(-bx, -by)
                for kind, data, rel_t, pen, brush, font, op_val in ops:
                    p.save()
                    if not rel_t.isIdentity():
                        p.setTransform(rel_t, True)
                    p.setOpacity(max(0.0, min(1.0, op_val / max(1e-6, vopacity))))
                    p.setPen(pen)
                    p.setBrush(brush)
                    p.setFont(font)
                    if kind == "fillPath":
                        path, qbrush = data
                        p.fillPath(path, qbrush)
                    elif kind == "drawPath":
                        p.drawPath(data)
                    elif kind == "fillRect":
                        r, qbrush = data
                        p.fillRect(r, qbrush)
                    elif kind == "drawRect":
                        p.drawRect(data)
                    elif kind == "drawRoundedRect":
                        r, rx, ry = data
                        p.drawRoundedRect(r, rx, ry)
                    elif kind == "drawTextRect":
                        r, flags, text = data
                        p.drawText(r, flags, text)
                    elif kind == "drawTextPt":
                        x, y, text = data
                        p.drawText(QPointF(x, y), text)
                    p.restore()
            finally:
                p.end()

            card_uid = int(getattr(self._inst, "_gpu_wheel_card_seq", 0) or 0) + 1
            self._inst._gpu_wheel_card_seq = card_uid
            card_cache[card_key] = (card_img, card_uid)
            while len(card_cache) > 192:
                card_cache.popitem(last=False)

        self._emit_quad_for_rect(origin, bbox, card_img, ("wheel_card", card_uid), eff_op)


def _emit_wheel_gpu_commands(
    layout_widget: Any,
    elem: LayoutElement,
    sx: float,
    sy: float,
    sw: float,
    sh: float,
    viewport_w: float,
    viewport_h: float,
    *,
    anim_dx: float,
    anim_dy: float,
    anim_rot: float,
    layer_op: float,
) -> tuple[list[GpuQuadCommand], bool]:
    """Emite quads GPU por logo/tarjeta de `wheel_list` sin rasterizar capas enteras en CPU."""
    if not hasattr(layout_widget, "_draw_wheel_conveyor") and not hasattr(layout_widget, "_draw_wheel"):
        return [], False
    map_pts = _make_canonical_to_ndc_mapper(
        sx,
        sy,
        sw,
        sh,
        viewport_w,
        viewport_h,
        elem,
        anim_dx=anim_dx,
        anim_dy=anim_dy,
        anim_rot=anim_rot,
    )
    dpr_boost = max(sw / float(CANONICAL_W), sh / float(CANONICAL_H))
    collector = _WheelGpuCollector(layout_widget, map_pts, layer_op, dpr_boost=dpr_boost)
    try:
        render_native_layer(
            collector,  # type: ignore[arg-type]
            layout_widget,
            "wheel_list",
            QRect(0, 0, CANONICAL_W, CANONICAL_H),
            elem=elem,
        )
        collector._flush_vbatch()
    except Exception:
        return [], False
    return collector.commands, True


def build_studio_gpu_scene(layout_widget, log_w: int, log_h: int) -> tuple[list[GpuQuadCommand], dict[str, Any]]:
    """Traduce las capas declarativas y videos de `layout_widget` a comandos GPU OpenGL."""
    if log_w <= 0 or log_h <= 0:
        return [], {}

    sr = _get_widget_target_rect(layout_widget, log_w, log_h)
    sx, sy = float(sr.x()), float(sr.y())
    sw, sh = max(1.0, float(sr.width())), max(1.0, float(sr.height()))
    scale_x = sw / float(CANONICAL_W)
    scale_y = sh / float(CANONICAL_H)

    t, ambient_t, layout_t = _get_widget_anim_clocks(layout_widget)

    sh_p, sh_t, pt_p, fx_perf = resolve_widget_effect_settings(layout_widget)
    tv_shader = sh_p if (fx_perf != "off" and sh_p != "none" and sh_t == "tv_rect") else "none"
    external_ov = bool(getattr(layout_widget, "_pn_external_overlay", False))
    global_shader = sh_p if (not external_ov and fx_perf != "off" and sh_p != "none" and sh_t == "global") else "none"
    particles = (
        getattr(layout_widget, "_studio_particles", None)
        if (not external_ov and fx_perf != "off" and pt_p != "none")
        else None
    )

    commands: list[GpuQuadCommand] = []
    elems: list[LayoutElement] = getattr(layout_widget, "_studio_elements", [])

    for elem in elems:
        if not elem.visible:
            continue
        adx, ady, aop, arot = compute_element_animation(elem, t, ambient_t=ambient_t, layout_t=layout_t)
        layer_op = max(0.0, min(1.0, float(elem.opacity) * float(aop)))
        if layer_op <= 0.001:
            continue

        ox, oy, ow, oh = (
            elem.orig_rect
            if (elem.orig_rect and len(elem.orig_rect) == 4)
            else (elem.x, elem.y, elem.w, elem.h)
        )
        ow = max(1.0, float(ow))
        oh = max(1.0, float(oh))
        eid = elem.id.lower()

        def _quad(sub_norm=(0.0, 0.0, 1.0, 1.0), can_off=(0.0, 0.0)) -> list[tuple[float, float]]:
            return _compute_layer_quad_ndc(
                sx,
                sy,
                sw,
                sh,
                float(log_w),
                float(log_h),
                elem,
                anim_dx=adx,
                anim_dy=ady,
                anim_rot=arot,
                sub_norm=sub_norm,
                canonical_offset=can_off,
            )

        if eid == "bg_image":
            bg_surf = getattr(layout_widget, "_gpu_bg_video_surface", None)
            bg_state = getattr(layout_widget, "_bg_video_image", None)
            if bg_surf is not None and bg_surf.has_video and bg_state is not None:
                commands.append(GpuQuadCommand(kind="video", dst_ndc_pts=_quad(), opacity=layer_op, video_surface=bg_surf))
                continue
            if isinstance(bg_state, QImage) and not bg_state.isNull():
                commands.append(
                    GpuQuadCommand(
                        kind="pixmap",
                        dst_ndc_pts=_quad(),
                        opacity=layer_op,
                        tex_key=("bg_vid_qimg", bg_state.cacheKey()),
                        pixmap=bg_state,
                    )
                )
                continue
            pix_bg = (
                getattr(layout_widget, "_pix_bg_fallback", None)
                or getattr(layout_widget, "_pix_bkg", None)
                or getattr(layout_widget, "_current_artwork_pixmap", None)
            )
            if pix_bg and not pix_bg.isNull():
                commands.append(
                    GpuQuadCommand(
                        kind="pixmap",
                        dst_ndc_pts=_quad(),
                        opacity=layer_op,
                        tex_key=("bg_image", pix_bg.cacheKey()),
                        pixmap=pix_bg,
                    )
                )
            else:
                commands.append(GpuQuadCommand(kind="solid", dst_ndc_pts=_quad(), opacity=layer_op, color=QColor(10, 8, 16)))
            continue

        if eid == "video_snap":
            dst_w = max(1, int(round(max(1.0, float(elem.w)) * scale_x)))
            dst_h = max(1, int(round(max(1.0, float(elem.h)) * scale_y)))

            game_surf = getattr(layout_widget, "_gpu_game_video_surface", None)
            vid_state = getattr(layout_widget, "_game_video_image", None)
            if vid_state is None:
                vid_state = getattr(layout_widget, "_current_video_image", None)

            has_gpu_vid = game_surf is not None and game_surf.has_video and vid_state is not None
            has_cpu_vid = isinstance(vid_state, QImage) and not vid_state.isNull()
            has_vid_now = has_gpu_vid or has_cpu_vid

            has_dedicated_snap = (
                hasattr(layout_widget, "TV_RECT")
                or hasattr(layout_widget, "SNAP_RECT")
                or hasattr(layout_widget, "SNAP_LOCAL_RECT")
            )
            art_fb = getattr(layout_widget, "_current_artwork_pixmap", None)
            is_fullscreen_art_menu = (not has_dedicated_snap) and bool(art_fb and not art_fb.isNull())
            if getattr(layout_widget, "DRAW_VIDEO_BACKDROP", True) and (not is_fullscreen_art_menu or has_vid_now):
                commands.append(GpuQuadCommand(kind="solid", dst_ndc_pts=_quad(), opacity=layer_op, color=QColor(0, 0, 0)))

            def _snap_sub_norm(vw: int, vh: int) -> tuple[float, float, float, float]:
                if hasattr(layout_widget, "SNAP_LOCAL_RECT"):
                    return _aspect_fit_sub_norm(vw, vh, dst_w, dst_h)
                if not has_dedicated_snap and vw > 0 and vh > 0 and dst_h > 0:
                    if abs((float(vw) / float(vh)) - (float(dst_w) / float(dst_h))) >= 0.15:
                        return _aspect_fit_sub_norm(vw, vh, dst_w, dst_h)
                return (0.0, 0.0, 1.0, 1.0)

            if has_gpu_vid:
                vw, vh = game_surf.video_size
                sub = _snap_sub_norm(vw, vh)
                commands.append(
                    GpuQuadCommand(
                        kind="video",
                        dst_ndc_pts=_quad(sub),
                        opacity=layer_op,
                        video_surface=game_surf,
                        shader_preset=tv_shader,
                        shader_elapsed=ambient_t,
                        target_px=(dst_w, dst_h),
                    )
                )
            elif has_cpu_vid:
                sub = _snap_sub_norm(vid_state.width(), vid_state.height())
                commands.append(
                    GpuQuadCommand(
                        kind="pixmap",
                        dst_ndc_pts=_quad(sub),
                        opacity=layer_op,
                        tex_key=("vid_qimg", vid_state.cacheKey()),
                        pixmap=vid_state,
                    )
                )
            continue

        if eid == "scanlines_crt":
            if not getattr(layout_widget, "_pix_scanlines", None):
                scan_const = getattr(layout_widget, "SCANLINES_IMAGE", None)
                if scan_const and Path(scan_const).is_file() and hasattr(layout_widget, "_load_pixmap"):
                    layout_widget._pix_scanlines = layout_widget._load_pixmap(str(scan_const))
                elif hasattr(layout_widget, "layout_dir"):
                    scan_path = Path(layout_widget.layout_dir).parent / "gtc-common" / "art" / "scanlines_1920.png"
                    if scan_path.is_file() and hasattr(layout_widget, "_load_pixmap"):
                        layout_widget._pix_scanlines = layout_widget._load_pixmap(str(scan_path))
            pix_scan = getattr(layout_widget, "_pix_scanlines", None)
            if pix_scan and not pix_scan.isNull():
                commands.append(
                    GpuQuadCommand(
                        kind="pixmap",
                        dst_ndc_pts=_quad(),
                        opacity=layer_op * 0.35,
                        tex_key=("scanlines", pix_scan.cacheKey()),
                        pixmap=pix_scan,
                    )
                )
            continue

        if eid == "scratches":
            pix_scr = getattr(layout_widget, "_pix_scratches", None)
            if pix_scr and not pix_scr.isNull():
                commands.append(
                    GpuQuadCommand(
                        kind="pixmap",
                        dst_ndc_pts=_quad(),
                        opacity=layer_op * 0.40,
                        tex_key=("scratches", pix_scr.cacheKey()),
                        pixmap=pix_scr,
                    )
                )
            continue

        if eid in ("bezel", "marquee", "cabinet"):
            attr_pairs = {
                "bezel": ("_current_bezel_pix", "_pix_bezel"),
                "marquee": ("_current_marquee_pix", "_pix_marquee"),
                "cabinet": ("_current_cabinet_pix", "_pix_cabinet"),
            }[eid]
            pix_m = getattr(layout_widget, attr_pairs[0], None) or getattr(layout_widget, attr_pairs[1], None)
            if pix_m and not pix_m.isNull():
                qpts = _quad()
                commands.append(
                    GpuQuadCommand(
                        kind="pixmap",
                        dst_ndc_pts=qpts,
                        opacity=layer_op,
                        tex_key=(eid, pix_m.cacheKey()),
                        pixmap=pix_m,
                    )
                )
                if eid == "marquee":
                    commands.append(GpuQuadCommand(kind="solid", dst_ndc_pts=qpts, opacity=layer_op, color=QColor(255, 255, 255, 25)))
            continue

        if eid in ("tv_bezel", "console", "console_cover", "joystick", "wheel_shadow"):
            attr_map = {
                "tv_bezel": "_pix_tv",
                "console": "_pix_console",
                "console_cover": "_pix_console_cover",
                "joystick": "_pix_joystick",
                "wheel_shadow": "_pix_wheel_shadow",
            }
            pix = getattr(layout_widget, attr_map[eid], None)
            if pix and not pix.isNull():
                crop_pix = _get_cropped_native_pixmap(
                    layout_widget,
                    ("native_crop", eid, pix.cacheKey(), round(ox, 1), round(oy, 1), round(ow, 1), round(oh, 1)),
                    pix,
                    (ox, oy, ow, oh),
                )
                if crop_pix is not None:
                    commands.append(
                        GpuQuadCommand(
                            kind="pixmap",
                            dst_ndc_pts=_quad(),
                            opacity=layer_op,
                            tex_key=("native_crop", eid, crop_pix.cacheKey()),
                            pixmap=crop_pix,
                        )
                    )
            elif eid == "wheel_shadow" and getattr(layout_widget, "_pix_wheel_art", None):
                w_art = layout_widget._pix_wheel_art
                commands.append(
                    GpuQuadCommand(
                        kind="pixmap",
                        dst_ndc_pts=_quad(),
                        opacity=layer_op,
                        tex_key=("wheel_art", w_art.cacheKey()),
                        pixmap=w_art,
                    )
                )
            continue

        if eid in ("avatar", "logo", "pointer"):
            cw = max(1, int(round(ow)))
            ch = max(1, int(round(oh)))
            spix = _get_cached_rest_layer_pixmap(layout_widget, eid, (ox, oy, ow, oh), cw, ch)
            if spix and not spix.isNull():
                can_off = (0.0, 0.0)
                final_op = layer_op
                anim_tokens = (elem.anim_type or "").replace("+", ",")
                if eid == "avatar":
                    if "avatar_float" not in anim_tokens:
                        can_off = (
                            float(getattr(layout_widget, "_avatar_offset_x", 0.0) or 0.0),
                            float(getattr(layout_widget, "_avatar_offset_y", 0.0) or 0.0),
                        )
                elif eid == "logo":
                    if "logo_bounce" not in anim_tokens:
                        can_off = (0.0, float(CANONICAL_H) * float(getattr(layout_widget, "_logo_current_y_offset_ratio", 0.0) or 0.0))
                elif eid == "pointer":
                    rest_r = float(getattr(layout_widget, "_pointer_rest_x_ratio", 0.0) or 0.0)
                    cur_r = float(getattr(layout_widget, "_pointer_current_x_ratio", rest_r) or rest_r)
                    tick = float(getattr(layout_widget, "_pointer_anim_tick", 0) or 0)
                    pulse = float(CANONICAL_W) * (rest_r - cur_r)
                    osc = 0.0 if "pointer_pulse" in anim_tokens else (float(CANONICAL_W) * (math.sin(tick * (8.0 / 60.0)) * 0.009375))
                    can_off = (-pulse + osc, 0.0)
                    if hasattr(layout_widget, "_wheel_alpha"):
                        final_op *= float(getattr(layout_widget, "_wheel_alpha", 255.0)) / 255.0
                commands.append(
                    GpuQuadCommand(
                        kind="pixmap",
                        dst_ndc_pts=_quad(can_off=can_off),
                        opacity=final_op,
                        tex_key=("rest_1080", eid, spix.cacheKey()),
                        pixmap=spix,
                    )
                )
            continue

        if eid in ("cartart", "boxart"):
            if eid == "cartart":
                art_pix = getattr(layout_widget, "_current_cart_pixmap", None) or getattr(layout_widget, "_pix_cartart_frame", None)
            else:
                art_pix = getattr(layout_widget, "_current_box_pixmap", None) or getattr(layout_widget, "_pix_boxart_frame", None)
            if art_pix and not art_pix.isNull():
                sub = _aspect_fit_sub_norm(art_pix.width(), art_pix.height(), float(elem.w), float(elem.h))
                commands.append(
                    GpuQuadCommand(
                        kind="pixmap",
                        dst_ndc_pts=_quad(sub),
                        opacity=layer_op,
                        tex_key=(eid, art_pix.cacheKey()),
                        pixmap=art_pix,
                    )
                )
            continue

        if eid == "wheel_list":
            wheel_cmds, ok = _emit_wheel_gpu_commands(
                layout_widget,
                elem,
                sx,
                sy,
                sw,
                sh,
                float(log_w),
                float(log_h),
                anim_dx=adx,
                anim_dy=ady,
                anim_rot=arot,
                layer_op=layer_op,
            )
            if ok:
                commands.extend(wheel_cmds)
                continue

        # Capas compuestas dinámicas (flyer, footer_frame, title_text, counter_text, etc.)
        dyn_img, rev = _get_cached_dynamic_layer_image(layout_widget, elem, sx, sy, sw, sh, ambient_t)
        if dyn_img is not None and not dyn_img.isNull():
            final_op = layer_op
            if eid == "wheel_list" and not hasattr(layout_widget, "_draw_wheel") and hasattr(layout_widget, "_wheel_alpha"):
                final_op *= float(getattr(layout_widget, "_wheel_alpha", 255.0)) / 255.0
            commands.append(
                GpuQuadCommand(
                    kind="pixmap",
                    dst_ndc_pts=_quad(),
                    opacity=final_op,
                    tex_key=("dyn_layer", eid, dyn_img.width(), dyn_img.height()),
                    pixmap=dyn_img,
                    dynamic_rev=rev,
                )
            )

    meta = {
        "global_shader": global_shader,
        "elapsed": ambient_t,
        "particles": particles,
        "particle_scale": max(0.45, min(1.5, log_w / float(CANONICAL_W))),
    }
    return commands, meta


def install_studio_overrides(
    layout_widget,
    elements_list: list[LayoutElement | dict[str, Any]],
    shader_preset: str | None = None,
    shader_target: str | None = None,
    particle_preset: str | None = None,
):
    """
    Instala el motor de renderizado de alta velocidad (GPU OpenGL / fallback 1:1 pre-escalado)
    sobre `layout_widget`, respetando el 100% del tamaño real y animaciones del layout.
    """
    from PySide6.QtCore import QTimer, QUrl

    update_studio_overrides(layout_widget, elements_list)

    # Superficies y viewport OpenGL hardware (con fallback transparente a QPainter)
    game_surface = getattr(layout_widget, "_gpu_game_video_surface", None)
    if game_surface is None:
        game_surface = GpuVideoSurface()
        layout_widget._gpu_game_video_surface = game_surface
    bg_surface = getattr(layout_widget, "_gpu_bg_video_surface", None)
    if bg_surface is None:
        bg_surface = GpuVideoSurface()
        layout_widget._gpu_bg_video_surface = bg_surface

    gpu_vp: GpuSceneViewport | None = getattr(layout_widget, "_gpu_viewport", None)
    if gpu_vp is None and is_gpu_rendering_permitted(getattr(layout_widget, "_pn_render_backend", None)):
        try:
            gpu_vp = GpuSceneViewport(layout_widget)
            lw_ref = weakref.ref(layout_widget)

            def _build_scene(w: int, h: int, _ref: weakref.ref[Any] = lw_ref):
                lw = _ref()
                if lw is None:
                    return []
                return build_studio_gpu_scene(lw, w, h)

            gpu_vp.set_scene_builder(_build_scene)
            gpu_vp.register_video_surface(game_surface)
            gpu_vp.register_video_surface(bg_surface)
            gpu_vp.setGeometry(0, 0, max(1, layout_widget.width()), max(1, layout_widget.height()))
            gpu_vp.lower()
            gpu_vp.show()
            layout_widget._gpu_viewport = gpu_vp
        except Exception:
            gpu_vp = None
            layout_widget._gpu_viewport = None

    def _is_gpu_active() -> bool:
        vp = getattr(layout_widget, "_gpu_viewport", None)
        return (
            vp is not None
            and not getattr(vp, "_fallback_triggered", True)
            and is_gpu_rendering_permitted(getattr(layout_widget, "_pn_render_backend", None))
        )

    # Envolver handlers de frames de video para evitar `frame.toImage()` en el camino GPU
    if hasattr(layout_widget, "_on_video_frame_changed"):
        orig_vf = layout_widget._on_video_frame_changed
        if not getattr(orig_vf, "_is_gpu_video_wrapped", False):
            def _gpu_vf_wrapper(frame, _orig=orig_vf):
                if _is_gpu_active():
                    if (
                        not getattr(layout_widget, "_want_video_playing", False)
                        or not layout_widget.isVisible()
                        or getattr(layout_widget, "_is_emulator_running", False)
                    ):
                        return
                    if frame is not None and frame.isValid():
                        game_surface.set_frame(frame)
                        layout_widget._current_video_image = _GpuVideoFrameMarker(frame)
                        layout_widget.update()
                    return
                _orig(frame)
            _gpu_vf_wrapper._is_gpu_video_wrapped = True
            layout_widget._on_video_frame_changed = _gpu_vf_wrapper

    if hasattr(layout_widget, "_on_game_frame"):
        orig_gf = layout_widget._on_game_frame
        if not getattr(orig_gf, "_is_gpu_video_wrapped", False):
            def _gpu_gf_wrapper(frame, _orig=orig_gf):
                if _is_gpu_active():
                    gp = getattr(layout_widget, "game_player", None)
                    if frame is None or not frame.isValid() or gp is None:
                        return
                    if (
                        not getattr(layout_widget, "_want_game_video_playing", False)
                        and not getattr(layout_widget, "_is_emulator_running", False)
                    ):
                        return
                    pending = getattr(layout_widget, "_pending_video_path", None)
                    if pending and gp.source() != QUrl.fromLocalFile(pending):
                        return
                    game_surface.set_frame(frame)
                    layout_widget._game_video_image = _GpuVideoFrameMarker(frame)
                    layout_widget.update()
                    return
                _orig(frame)
            _gpu_gf_wrapper._is_gpu_video_wrapped = True
            layout_widget._on_game_frame = _gpu_gf_wrapper

    if hasattr(layout_widget, "_on_bg_frame"):
        orig_bf = layout_widget._on_bg_frame
        if not getattr(orig_bf, "_is_gpu_video_wrapped", False):
            def _gpu_bf_wrapper(frame, _orig=orig_bf):
                if _is_gpu_active():
                    if frame is not None and frame.isValid():
                        bg_surface.set_frame(frame)
                        layout_widget._bg_video_image = _GpuVideoFrameMarker(frame)
                        layout_widget.update()
                    return
                _orig(frame)
            _gpu_bf_wrapper._is_gpu_video_wrapped = True
            layout_widget._on_bg_frame = _gpu_bf_wrapper

    if gpu_vp is not None and not getattr(layout_widget, "_gpu_events_wrapped", False):
        layout_widget._gpu_events_wrapped = True
        orig_resize = getattr(layout_widget, "resizeEvent", None)
        def _gpu_resize_event(event, _orig=orig_resize):
            if _orig is not None:
                _orig(event)
            vp = getattr(layout_widget, "_gpu_viewport", None)
            if vp is not None:
                vp.setGeometry(0, 0, max(1, layout_widget.width()), max(1, layout_widget.height()))
                if not getattr(vp, "_fallback_triggered", True):
                    vp.update()
        layout_widget.resizeEvent = _gpu_resize_event

        orig_update = layout_widget.update
        def _gpu_update(*args, _orig=orig_update):
            vp = getattr(layout_widget, "_gpu_viewport", None)
            if vp is not None and is_gpu_rendering_permitted(getattr(layout_widget, "_pn_render_backend", None)):
                if getattr(vp, "_fallback_triggered", False):
                    if vp.isVisible():
                        vp.hide()
                    _orig(*args)
                    return
                if not vp.isVisible():
                    vp.show()
                if vp.width() != layout_widget.width() or vp.height() != layout_widget.height():
                    vp.setGeometry(0, 0, max(1, layout_widget.width()), max(1, layout_widget.height()))
                if vp.gl_ready:
                    vp.update()
                    return
                vp.update()
            elif vp is not None and vp.isVisible():
                vp.hide()
            _orig(*args)
        layout_widget.update = _gpu_update

    init_sh = shader_preset if shader_preset is not None else getattr(layout_widget, "SHADER_PRESET", None)
    init_tg = shader_target if shader_target is not None else getattr(layout_widget, "SHADER_TARGET", "tv_rect")
    init_pt = particle_preset if particle_preset is not None else getattr(layout_widget, "PARTICLE_PRESET", None)
    layout_widget._studio_particles = ParticleSystem(normalize_particle_preset(init_pt), "high")
    layout_widget._studio_last_fx_tick = time.monotonic()
    update_studio_effects(
        layout_widget,
        shader_preset=init_sh or "none",
        shader_target=init_tg or "tv_rect",
        particle_preset=init_pt or "none",
    )

    # Motor cinemático de animaciones de entrada en tiempo de ejecución (~60 FPS)
    # Tres relojes separados para que cambiar de juego NO corte ni reinicie animaciones continuas ni el logo del sistema:
    #   - _studio_anim_start_time: entrada de arte por juego (cart_drop, disc_rise, boxart_slide_fade, flyer_slide_right)
    #   - _studio_ambient_start_time: animaciones continuas/shaders/partículas (avatar_float, pointer_pulse, disc_spin)
    #   - _studio_layout_start_time: entrada única del sistema/lista (logo_bounce)
    now_wall = time.time()
    layout_widget._studio_anim_start_time = now_wall
    if not getattr(layout_widget, "_studio_ambient_start_time", None):
        layout_widget._studio_ambient_start_time = now_wall
    layout_widget._studio_layout_start_time = now_wall
    layout_widget._studio_is_paused = False
    layout_widget._studio_paused_elapsed = None
    layout_widget._studio_paused_ambient_elapsed = None
    layout_widget._studio_paused_layout_elapsed = None

    anim_timer = getattr(layout_widget, "_studio_anim_timer", None)
    if anim_timer is None:
        anim_timer = QTimer(layout_widget)
        anim_timer.setInterval(16)

        def _studio_needs_running() -> tuple[bool, float]:
            sh_p, _sh_t, pt_p, fx_perf = resolve_widget_effect_settings(layout_widget)
            elems = getattr(layout_widget, "_studio_elements", [])
            has_continuous = any(
                any(k in getattr(e, "anim_type", "") for k in ("pointer_pulse", "avatar_float", "disc_spin"))
                for e in elems
            )
            has_live_fx = fx_perf != "off" and (pt_p != "none" or sh_p == "vhs_arcade")
            max_dur = max(
                [1.0] + [float(getattr(e, "anim_duration", 0.8) or 0.8) for e in elems if getattr(e, "has_animation", lambda: False)()]
            )
            min_active_win = max(1.5, max_dur + 0.25)
            now_t = time.time()
            game_elapsed = now_t - float(getattr(layout_widget, "_studio_anim_start_time", 0.0) or 0.0)
            layout_elapsed = now_t - float(getattr(layout_widget, "_studio_layout_start_time", 0.0) or 0.0)
            return (game_elapsed < min_active_win or layout_elapsed < min_active_win or has_continuous or has_live_fx), game_elapsed

        def _on_studio_anim_tick():
            if getattr(layout_widget, "_studio_is_paused", False):
                anim_timer.stop()
                return
            now_m = time.monotonic()
            dt = max(0.004, min(0.08, now_m - float(getattr(layout_widget, "_studio_last_fx_tick", now_m))))
            layout_widget._studio_last_fx_tick = now_m

            sh_p, _sh_t, pt_p, fx_perf = resolve_widget_effect_settings(layout_widget)
            ps = getattr(layout_widget, "_studio_particles", None)
            if ps is not None and fx_perf != "off" and pt_p != "none":
                ps.set_perf_profile(fx_perf)
                ps.set_preset(pt_p)
                ps.step(dt)

            should_run, _elapsed = _studio_needs_running()
            layout_widget.update()
            if not should_run:
                anim_timer.stop()

        anim_timer.timeout.connect(_on_studio_anim_tick)
        layout_widget._studio_anim_timer = anim_timer
        layout_widget._studio_needs_running_fn = _studio_needs_running

    needs_running_fn = getattr(layout_widget, "_studio_needs_running_fn")

    def _trigger_game_animations(*_args, **_kwargs):
        layout_widget._studio_is_paused = False
        layout_widget._studio_paused_elapsed = None
        layout_widget._studio_anim_start_time = time.time()
        layout_widget._studio_last_fx_tick = time.monotonic()
        if not anim_timer.isActive():
            anim_timer.start()

    def _trigger_layout_animations(*_args, **_kwargs):
        now_t = time.time()
        layout_widget._studio_is_paused = False
        layout_widget._studio_paused_elapsed = None
        layout_widget._studio_paused_layout_elapsed = None
        layout_widget._studio_anim_start_time = now_t
        layout_widget._studio_layout_start_time = now_t
        layout_widget._studio_last_fx_tick = time.monotonic()
        if not anim_timer.isActive():
            anim_timer.start()

    def _pause_studio_animations():
        if not getattr(layout_widget, "_studio_is_paused", False):
            now_t = time.time()
            layout_widget._studio_is_paused = True
            layout_widget._studio_paused_elapsed = max(
                0.0,
                now_t - float(getattr(layout_widget, "_studio_anim_start_time", now_t) or now_t),
            )
            layout_widget._studio_paused_ambient_elapsed = max(
                0.0,
                now_t - float(getattr(layout_widget, "_studio_ambient_start_time", now_t) or now_t),
            )
            layout_widget._studio_paused_layout_elapsed = max(
                0.0,
                now_t - float(getattr(layout_widget, "_studio_layout_start_time", now_t) or now_t),
            )
        if anim_timer.isActive():
            anim_timer.stop()

    def _resume_studio_animations():
        was_paused = bool(getattr(layout_widget, "_studio_is_paused", False))
        paused_game = getattr(layout_widget, "_studio_paused_elapsed", None)
        paused_amb = getattr(layout_widget, "_studio_paused_ambient_elapsed", None)
        paused_lay = getattr(layout_widget, "_studio_paused_layout_elapsed", None)
        layout_widget._studio_is_paused = False
        layout_widget._studio_paused_elapsed = None
        layout_widget._studio_paused_ambient_elapsed = None
        layout_widget._studio_paused_layout_elapsed = None
        if was_paused:
            now_t = time.time()
            if paused_game is not None:
                layout_widget._studio_anim_start_time = now_t - float(paused_game)
            if paused_amb is not None:
                layout_widget._studio_ambient_start_time = now_t - float(paused_amb)
            if paused_lay is not None:
                layout_widget._studio_layout_start_time = now_t - float(paused_lay)
        layout_widget._studio_last_fx_tick = time.monotonic()
        should_run, _ = needs_running_fn()
        if should_run and not anim_timer.isActive():
            anim_timer.start()
        layout_widget.update()

    layout_widget._resume_studio_animations = _resume_studio_animations

    def _get_active_gid() -> Any:
        if hasattr(layout_widget, "get_selected_game_id"):
            try:
                sgid = layout_widget.get_selected_game_id()
                if sgid is not None:
                    return sgid
            except Exception:
                pass
        return getattr(layout_widget, "current_game_id", None)

    # Enlazar inicio de animaciones ante cambio real de juego (sin envolver _load_pending_art,
    # que se vuelve a llamar a los ~100 ms dentro de _play_debounced_video y cortaba la animación).
    for hook_name in ("_update_current_selection", "_commit_selection", "select_game_by_id"):
        if hasattr(layout_widget, hook_name):
            orig_hook = getattr(layout_widget, hook_name)
            if not getattr(orig_hook, "_is_studio_anim_hook", False):
                def _make_game_hook(orig, hname):
                    def _wrapper(*a, **k):
                        depth = int(getattr(layout_widget, "_studio_sel_hook_depth", 0) or 0)
                        layout_widget._studio_sel_hook_depth = depth + 1
                        prev_pending = bool(getattr(layout_widget, "_nav_pending_commit", False))
                        prev_active_gid = _get_active_gid()
                        try:
                            res = orig(*a, **k)
                        finally:
                            layout_widget._studio_sel_hook_depth = depth
                        if depth == 0:
                            now_pending = bool(getattr(layout_widget, "_nav_pending_commit", False))
                            active_gid = _get_active_gid()
                            last_anim_gid = getattr(layout_widget, "_studio_last_anim_gid", None)
                            if active_gid is not None:
                                # Si _commit_selection salió temprano esperando reposo de la ruleta, no disparar todavía
                                deferred_commit = (hname == "_commit_selection" and prev_pending and now_pending)
                                if not deferred_commit and (active_gid != last_anim_gid or active_gid != prev_active_gid):
                                    layout_widget._studio_last_anim_gid = active_gid
                                    _trigger_game_animations()
                        return res
                    _wrapper._is_studio_anim_hook = True
                    return _wrapper
                setattr(layout_widget, hook_name, _make_game_hook(orig_hook, hook_name))

    if hasattr(layout_widget, "set_games"):
        orig_set_games = layout_widget.set_games
        if not getattr(orig_set_games, "_is_studio_anim_hook", False):
            def _set_games_wrapper(*a, **k):
                depth = int(getattr(layout_widget, "_studio_sel_hook_depth", 0) or 0)
                layout_widget._studio_sel_hook_depth = depth + 1
                layout_widget._studio_last_anim_gid = None
                try:
                    res = orig_set_games(*a, **k)
                finally:
                    layout_widget._studio_sel_hook_depth = depth
                if depth == 0:
                    active_gid = _get_active_gid()
                    if active_gid is not None:
                        layout_widget._studio_last_anim_gid = active_gid
                    _trigger_layout_animations()
                return res
            _set_games_wrapper._is_studio_anim_hook = True
            layout_widget.set_games = _set_games_wrapper

    if hasattr(layout_widget, "pause_media"):
        orig_pause = layout_widget.pause_media
        if not getattr(orig_pause, "_is_studio_anim_wrapped", False):
            def _pause_wrapper(*a, **k):
                _pause_studio_animations()
                res = orig_pause(*a, **k)
                if anim_timer.isActive():
                    anim_timer.stop()
                return res
            _pause_wrapper._is_studio_anim_wrapped = True
            layout_widget.pause_media = _pause_wrapper

    if hasattr(layout_widget, "resume_media"):
        orig_resume = layout_widget.resume_media
        if not getattr(orig_resume, "_is_studio_anim_wrapped", False):
            def _resume_wrapper(*a, **k):
                res = orig_resume(*a, **k)
                _resume_studio_animations()
                return res
            _resume_wrapper._is_studio_anim_wrapped = True
            layout_widget.resume_media = _resume_wrapper

    _trigger_layout_animations()

    def _studio_paint_event(event):
        vp = getattr(layout_widget, "_gpu_viewport", None)
        if vp is not None and is_gpu_rendering_permitted(getattr(layout_widget, "_pn_render_backend", None)):
            if getattr(vp, "_fallback_triggered", False):
                if vp.isVisible():
                    vp.hide()
            else:
                if vp.width() != layout_widget.width() or vp.height() != layout_widget.height():
                    vp.setGeometry(0, 0, max(1, layout_widget.width()), max(1, layout_widget.height()))
                if vp.gl_ready:
                    vp.update()
                    return

        # Conversión diferida solo si alguna vez se cae al respaldo CPU tras haber recibido GPU frames
        for vid_attr in ("_current_video_image", "_game_video_image", "_bg_video_image"):
            val = getattr(layout_widget, vid_attr, None)
            if isinstance(val, _GpuVideoFrameMarker):
                conv = val.to_qimage()
                setattr(layout_widget, vid_attr, conv if (conv and not conv.isNull()) else None)

        painter = QPainter(layout_widget)
        painter.setRenderHint(QPainter.Antialiasing, True)
        painter.setRenderHint(QPainter.SmoothPixmapTransform, True)

        w, h = layout_widget.width(), layout_widget.height()
        if w <= 0 or h <= 0:
            painter.end()
            return

        painter.fillRect(0, 0, w, h, QColor(0, 0, 0))

        sr = _get_widget_target_rect(layout_widget, w, h)

        t, ambient_t, layout_t = _get_widget_anim_clocks(layout_widget)
        elems: list[LayoutElement] = getattr(layout_widget, "_studio_elements", [])
        for elem in elems:
            if not elem.visible:
                continue
            adx, ady, aop, arot = compute_element_animation(elem, t, ambient_t=ambient_t, layout_t=layout_t)
            render_element_in_screen_space(painter, layout_widget, elem, sr, anim_dx=adx, anim_dy=ady, anim_op=aop, anim_rot=arot)

        if not getattr(layout_widget, "_pn_external_overlay", False):
            sh_p, sh_t, pt_p, fx_perf = resolve_widget_effect_settings(layout_widget)
            if fx_perf != "off":
                if pt_p != "none":
                    ps = getattr(layout_widget, "_studio_particles", None)
                    if ps is not None:
                        scale = max(0.45, min(1.5, w / float(CANONICAL_W)))
                        ps.paint(painter, QRectF(0, 0, w, h), scale=scale)
                if sh_p != "none" and sh_t == "global":
                    render_shader_overlay_painter(painter, QRect(0, 0, w, h), sh_p, elapsed=ambient_t)

        painter.end()

    layout_widget._studio_override_installed = True
    layout_widget.paintEvent = _studio_paint_event

    lw_cleanup_ref = weakref.ref(layout_widget)
    orig_cleanup = getattr(layout_widget, "cleanup", None)
    if not getattr(orig_cleanup, "_is_studio_cleanup_wrapped", False):
        def _studio_cleanup() -> None:
            lw = lw_cleanup_ref()
            if lw is None:
                return
            try:
                if anim_timer.isActive():
                    anim_timer.stop()
            except Exception:
                pass
            for t_attr in ("_anim_timer", "_debounce_timer", "_commit_timer"):
                tm = getattr(lw, t_attr, None)
                if tm is not None:
                    try:
                        if tm.isActive():
                            tm.stop()
                    except Exception:
                        pass
            ww = getattr(lw, "_wheel_worker", None)
            if ww is not None:
                try:
                    ww.stop()
                    ww.wait(500)
                except Exception:
                    pass
            if callable(orig_cleanup):
                try:
                    orig_cleanup()
                except Exception:
                    pass
            if hasattr(lw, "stop_media"):
                try:
                    lw.stop_media()
                except Exception:
                    pass
            gs = getattr(lw, "_gpu_game_video_surface", None)
            bs = getattr(lw, "_gpu_bg_video_surface", None)
            vp = getattr(lw, "_gpu_viewport", None)
            if vp is not None:
                try:
                    vp.register_video_surface(gs)
                    vp.register_video_surface(bs)
                    vp.cleanup_gl()
                except Exception:
                    pass
            for surf_obj in (gs, bs):
                if surf_obj is not None:
                    try:
                        surf_obj.clear()
                    except Exception:
                        pass

        _studio_cleanup._is_studio_cleanup_wrapped = True
        layout_widget.cleanup = _studio_cleanup

    orig_close_ev = getattr(layout_widget, "closeEvent", None)
    if not getattr(orig_close_ev, "_is_studio_close_wrapped", False):
        def _studio_close_event(event) -> None:
            lw = lw_cleanup_ref()
            if lw is not None:
                try:
                    lw.cleanup()
                except Exception:
                    pass
            if callable(orig_close_ev):
                orig_close_ev(event)

        _studio_close_event._is_studio_close_wrapped = True
        layout_widget.closeEvent = _studio_close_event
