"""
=============================================================================
Layout Declarativo: Nintendo 64 (N64)
=============================================================================
"""
from pathlib import Path

from playnexus.ui.layouts.theme_base import ConsoleThemeLayout

LAYOUT_DIR = Path(__file__).resolve().parent
COMMON_DIR = LAYOUT_DIR.parent / "gtc-common"


class ThemeLayout(ConsoleThemeLayout):
    LAYOUT_NAME = "Nintendo 64"
    LAYOUT_DESCRIPTION = "Layout temático de Nintendo 64 fiel a Attract-Mode con TV CRT y cartucho insertándose"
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
            "key": "cartart",
            "label": "Cartuchos",
            "extensions": [".png", ".webp"],
            "required": True,
        },
        {
            "key": "boxart",
            "label": "Box Art / Cajas",
            "extensions": [".png", ".jpg", ".jpeg", ".webp"],
            "required": True,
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

    BKG_IMAGE = LAYOUT_DIR / "bg.jpg"
    TV_IMAGE = LAYOUT_DIR / "tv.png"
    CONSOLE_IMAGE = LAYOUT_DIR / "console.png"
    CONSOLE_COVER_IMAGE = LAYOUT_DIR / "console_cover.png"
    JOYSTICK_IMAGE = None
    AVATAR_IMAGE = LAYOUT_DIR / "avatar.png"
    LOGO_IMAGE = LAYOUT_DIR / "logo.png"
    CARTART_IMAGE = LAYOUT_DIR / "cartart.png"
    BOXART_IMAGE = None
    WHEEL_IMAGE = COMMON_DIR / "wheel" / "wheel.png"
    POINTER_IMAGE = LAYOUT_DIR / "pointers/default.png"

    # 4. Geometría y estilo de Nintendo 64
    TV_RECT = (0.044, 0.240, 0.315, 0.425)
    CART_RECT = (0.428, 0.540, 0.121, 0.250)
    CART_END_Y = 0.540
    IS_CD = False

    AVATAR_SCALE = 1.1973
    AVATAR_X = -0.0775
    AVATAR_Y = 0.0302
    AVATAR_Y_ADJUST = 0
    LOGO_SCALE = 1.0

    BOXART_X = 0.0137
    BOXART_W = 0.24
    BOXART_H = 0.38
    BOXART_BOTTOM_Y = 1.0008
    BOXART_ANCHOR = "bottom"
    BOXART_START_X = -0.140
    BOXART_END_X = 0.015
    BOXART_START_Y = 0.928
    BOXART_END_Y = 0.928
    BOXART_DURATION = 400

    BOTTOM_COUNTER_COLOR = (80, 220, 120)
    BOTTOM_UPPERCASE_TITLE = True
    BOTTOM_INCLUDE_YEAR_MANU = False
    BOTTOM_LETTER_SPACING = 1.5
    BOTTOM_TITLE_W_RATIO = 0.65
    BOTTOM_COUNTER_W_RATIO = 0.25
    WHEEL_OFFSET_X = 0.0027
    WHEEL_OFFSET_Y = -0.0529

    def configure_animations(self):
        self.animate_avatar()
        self.animate_logo()
        self.animate_cart(end_y=0.54)
        self.animate_boxart(duration_ms=400, start_x=-0.14, end_x=0.015, start_y=0.928, end_y=0.928)
        self.animate_pointer()
