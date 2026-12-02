"""
=============================================================================
Layout Declarativo: NEC TurboGrafx-16
=============================================================================
"""
from pathlib import Path

from playnexus.ui.layouts.theme_base import ConsoleThemeLayout

LAYOUT_DIR = Path(__file__).resolve().parent
COMMON_DIR = LAYOUT_DIR.parent / "gtc-common"


class ThemeLayout(ConsoleThemeLayout):
    LAYOUT_NAME = 'NEC TurboGrafx-16'
    LAYOUT_DESCRIPTION = 'Layout temático de NEC TurboGrafx-16 con inserción de tarjeta HuCard, TV CRT y nave espacial animada'
    LAYOUT_DIR = LAYOUT_DIR
    COMMON_DIR = COMMON_DIR

    # 1. Requerimientos de medios (Regla 4 y 8)
    MEDIA_REQUIREMENTS = [
        {'key': 'video', 'label': 'Video Snaps', 'extensions': ['.mp4', '.mkv', '.avi', '.webm'], 'required': True},
        {'key': 'wheel', 'label': 'Wheel Logos', 'extensions': ['.png', '.webp'], 'required': True},
        {'key': 'cartart', 'label': 'Tarjetas HuCard', 'extensions': ['.png', '.webp'], 'required': True},
        {'key': 'boxart', 'label': 'Box Art / Cajas', 'extensions': ['.png', '.jpg', '.jpeg', '.webp'], 'required': False},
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
    JOYSTICK_IMAGE = LAYOUT_DIR / "joystick.png"
    AVATAR_IMAGE = LAYOUT_DIR / "spaceship.png"
    LOGO_IMAGE = LAYOUT_DIR / "logo.png"
    DISCART_IMAGE = None
    CARTART_IMAGE = LAYOUT_DIR / "cartart.png"
    BOXART_IMAGE = None
    WHEEL_IMAGE = COMMON_DIR / "wheel" / "wheel.png"
    POINTER_IMAGE = LAYOUT_DIR / "pointers" / "default.png"

    # 4. Geometría y estilo del tema
    TV_RECT = (0.054, 0.196, 0.313, 0.430)
    SCANLINES_AUTO_LOAD = True
    SCANLINES_OPACITY = 0.35
    CART_RECT = (0.446, 0.655, 0.069, 0.200)
    CART_START_X = 0.480
    CART_END_X = 0.446
    CART_START_Y = 1.100
    CART_END_Y = 0.655
    IS_CD = False

    BOXART_X = -0.0445
    BOXART_W = 0.24
    BOXART_H = 0.38
    BOXART_BOTTOM_Y = 0.9797
    BOXART_ANCHOR = "bottom"
    BOXART_SLIDE_OFFSET_X = -0.30

    LAYER_ORDER = (
        "bg_image", "video_snap", "scanlines_crt", "tv_bezel", "avatar", "logo",
        "console", "cartart", "console_cover", "joystick", "boxart",
        "wheel_shadow", "wheel_list", "pointer", "footer_frame",
    )

    BOTTOM_BAR_BG_COLOR = (15, 10, 8, 235)
    BOTTOM_COUNTER_COLOR = (255, 140, 0)
    BOTTOM_UPPERCASE_TITLE = True
    BOTTOM_INCLUDE_YEAR_MANU = False
    BOTTOM_LETTER_SPACING = 1.5
    BOTTOM_TITLE_W_RATIO = 0.65
    BOTTOM_COUNTER_W_RATIO = 0.25
    AVATAR_SCALE = 1.0527
    AVATAR_X = 0.0197
    AVATAR_Y = -0.1467

    def configure_animations(self):
        self.animate_avatar()
        self.animate_logo()
        self.animate_cart(start_x=0.48, end_x=0.446, start_y=1.1, end_y=0.655)
        self.animate_boxart(slide_offset_x=-0.3)
        self.animate_pointer()
