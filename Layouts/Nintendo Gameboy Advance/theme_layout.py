"""
=============================================================================
Layout Declarativo: Nintendo Gameboy Advance
=============================================================================
"""
from pathlib import Path

from playnexus.ui.layouts.theme_base import ConsoleThemeLayout

LAYOUT_DIR = Path(__file__).resolve().parent
COMMON_DIR = LAYOUT_DIR.parent / "gtc-common"


class ThemeLayout(ConsoleThemeLayout):
    LAYOUT_NAME = 'Nintendo Gameboy Advance'
    LAYOUT_DESCRIPTION = 'Layout temático de Game Boy Advance con consola portátil, LCD snap, carátula, cartucho y avatar animado'
    LAYOUT_DIR = LAYOUT_DIR
    COMMON_DIR = COMMON_DIR

    # 1. Requerimientos de medios (Regla 4 y 8)
    MEDIA_REQUIREMENTS = [
        {'key': 'video', 'label': 'Video Snaps', 'extensions': ['.mp4', '.mkv', '.avi', '.webm'], 'required': True},
        {'key': 'wheel', 'label': 'Wheel Logos', 'extensions': ['.png', '.webp'], 'required': True},
        {'key': 'cartart', 'label': 'Cartuchos', 'extensions': ['.png', '.webp'], 'required': True},
        {'key': 'boxart', 'label': 'Box Art / Cajas', 'extensions': ['.png', '.jpg', '.jpeg', '.webp'], 'required': True},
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
    TV_IMAGE = None
    CONSOLE_IMAGE = LAYOUT_DIR / "console.png"
    CONSOLE_COVER_IMAGE = None
    JOYSTICK_IMAGE = None
    AVATAR_IMAGE = LAYOUT_DIR / "avatar.png"
    LOGO_IMAGE = LAYOUT_DIR / "logo.png"
    DISCART_IMAGE = None
    CARTART_IMAGE = LAYOUT_DIR / "cartart.png"
    BOXART_IMAGE = LAYOUT_DIR / "boxart.png"
    WHEEL_IMAGE = COMMON_DIR / "wheel" / "wheel.png"
    POINTER_IMAGE = LAYOUT_DIR / "pointers/default.png"

    # 4. Geometría y estilo del tema
    TV_RECT = (0.184, 0.274, 0.222, 0.284)
    SCANLINES_AUTO_LOAD = True
    SCANLINES_OPACITY = 0.35

    CART_RECT = (0.293, 0.6218, 0.2146, 0.3647)
    CART_END_Y = 0.6218
    IS_CD = False

    BOXART_X = 0.022
    BOXART_Y = 0.4206
    BOXART_W = 0.19
    BOXART_H = 0.65
    BOXART_ANCHOR = "center"
    BOXART_SLIDE_OFFSET_X = 0.30

    LAYER_ORDER = (
        "bg_image", "video_snap", "scanlines_crt", "scratches", "console",
        "avatar", "logo", "wheel_shadow", "wheel_list", "boxart", "cartart", "pointer", "footer_frame",
    )

    BOTTOM_BAR_BG_COLOR = (15, 15, 20, 220)
    BOTTOM_COUNTER_COLOR = (245, 185, 35)
    BOTTOM_COUNTER_PREFIX = "GBA"
    AVATAR_SCALE = 1.0
    AVATAR_X = -0.0332
    AVATAR_Y = -0.2516
    CART_END_X = 0.293

    def configure_animations(self):
        self.animate_avatar()
        self.animate_logo()
        self.animate_cart(end_x=0.293, end_y=0.6218)
        self.animate_boxart(slide_offset_x=0.3)
        self.animate_pointer()
