"""
=============================================================================
Layout Declarativo: Sega Dreamcast
=============================================================================
"""
from pathlib import Path

from playnexus.ui.layouts.theme_base import ConsoleThemeLayout

LAYOUT_DIR = Path(__file__).resolve().parent
COMMON_DIR = LAYOUT_DIR.parent / "gtc-common"


class ThemeLayout(ConsoleThemeLayout):
    LAYOUT_NAME = "Sega Dreamcast"
    LAYOUT_DESCRIPTION = "Layout temático interactivo oficial de Sega Dreamcast"
    LAYOUT_DIR = LAYOUT_DIR
    COMMON_DIR = COMMON_DIR

    # 1. Requerimientos de medios (Regla 4 y 8)
    MEDIA_REQUIREMENTS = [
        {
            "key": "video",
            "label": "Video Snaps",
            "extensions": [".mp4", ".mkv", ".avi", ".webm"],
            "required": True,
        },
        {
            "key": "wheel",
            "label": "Wheel Logos",
            "extensions": [".png", ".webp"],
            "required": True,
        },
        {
            "key": "discart",
            "label": "Discos / CDs",
            "extensions": [".png", ".webp"],
            "required": False,
        },
        {
            "key": "boxart",
            "label": "Box Art / Cajas",
            "extensions": [".png", ".jpg", ".jpeg", ".webp"],
            "required": False,
        },
    ]

    # 2. Fuentes tipográficas
    FONT_TITLE_FILE = COMMON_DIR / "fonts" / "BebasNeue Bold.otf"
    FONT_MAIN_FILE = COMMON_DIR / "fonts" / "Handel Gothic BT.ttf"
    FONT_FILES = [FONT_TITLE_FILE, FONT_MAIN_FILE]

    # 3. Recursos compartidos (gtc-common) y locales
    WHEEL_SHADOW_IMAGE = COMMON_DIR / "wheel" / "wheel_shadow.png"
    COMMON_WHEEL_ART = COMMON_DIR / "art" / "wheel_art.png"
    COMMON_FRAME = COMMON_DIR / "art" / "frame.png"
    STATIC_VIDEO = COMMON_DIR / "videos" / "static.mp4"
    SOUND_NAV = COMMON_DIR / "sounds" / "joystick.mp3"
    SOUND_SELECT = COMMON_DIR / "sounds" / "Mame_coin.mp3"
    SCANLINES_IMAGE = COMMON_DIR / "art" / "scanlines_1920.png"
    SCRATCHES_IMAGE = COMMON_DIR / "art" / "arcade" / "scratched_cover.png"

    BKG_IMAGE = LAYOUT_DIR / "bg.jpg" if (LAYOUT_DIR / "bg.jpg").is_file() else None
    TV_IMAGE = LAYOUT_DIR / "tv.png" if (LAYOUT_DIR / "tv.png").is_file() else None
    CONSOLE_IMAGE = LAYOUT_DIR / "console.png" if (LAYOUT_DIR / "console.png").is_file() else None
    CONSOLE_COVER_IMAGE = LAYOUT_DIR / "console_cover.png" if (LAYOUT_DIR / "console_cover.png").is_file() else None
    JOYSTICK_IMAGE = None
    AVATAR_IMAGE = LAYOUT_DIR / "avatar.png" if (LAYOUT_DIR / "avatar.png").is_file() else None
    LOGO_IMAGE = LAYOUT_DIR / "logo.png" if (LAYOUT_DIR / "logo.png").is_file() else None
    DISCART_IMAGE = LAYOUT_DIR / "discart.png" if (LAYOUT_DIR / "discart.png").is_file() else None
    CARTART_IMAGE = DISCART_IMAGE
    BOXART_IMAGE = LAYOUT_DIR / "boxart.png" if (LAYOUT_DIR / "boxart.png").is_file() else None
    WHEEL_IMAGE = COMMON_DIR / "wheel" / "wheel.png"
    POINTER_IMAGE = (
        LAYOUT_DIR / "pointers" / "default.png"
        if (LAYOUT_DIR / "pointers" / "default.png").is_file()
        else (LAYOUT_DIR / "default.png" if (LAYOUT_DIR / "default.png").is_file() else None)
    )

    # 4. Geometría y orden de capas
    TV_RECT = (0.054, 0.196, 0.313, 0.43)
    CART_RECT = (0.550, 0.600, 0.190, 0.300)
    DISC_RECT = CART_RECT
    CART_END_Y = 0.600
    IS_CD = True

    BOXART_X = 0.400
    BOXART_Y = 0.530
    BOXART_W = 0.165
    BOXART_H = 0.410
    BOXART_ANCHOR = "center"

    AVATAR_SCALE = 1.0
    AVATAR_X = 0.0
    AVATAR_Y = 0.0
    AVATAR_Y_ADJUST = 0
    LOGO_SCALE = 1.0

    LAYER_ORDER = (
        "bg_image",
        "video_snap",
        "scratches",
        "tv_bezel",
        "avatar",
        "console",
        "cartart",
        "boxart",
        "logo",
        "wheel_shadow",
        "wheel_list",
        "pointer",
        "footer_frame",
    )

    BOTTOM_USE_FRAME = False
    BOTTOM_BAR_BG_COLOR = (10, 15, 25, 210)
    BOTTOM_TITLE_X_RATIO = 0.05
    BOTTOM_TITLE_W_RATIO = 0.65
    BOTTOM_COUNTER_X_RATIO = 0.72
    BOTTOM_COUNTER_W_RATIO = 0.24
    BOTTOM_COUNTER_PREFIX = ""
    CONSOLE_SCALE = 0.9223
    CONSOLE_X = -0.1535
    CONSOLE_Y = 0.0393

    def configure_animations(self):
        self.animate_avatar()
        self.animate_logo()
        self.animate_disc(end_y=0.6)
        self.animate_boxart()
        self.animate_pointer()
