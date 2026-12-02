"""
=============================================================================
Layout Declarativo: Atari Jaguar CD
=============================================================================
"""
from pathlib import Path

from playnexus.ui.layouts.theme_base import ConsoleThemeLayout

LAYOUT_DIR = Path(__file__).resolve().parent
COMMON_DIR = LAYOUT_DIR.parent / "gtc-common"


class ThemeLayout(ConsoleThemeLayout):
    LAYOUT_NAME = 'Atari Jaguar CD'
    LAYOUT_DESCRIPTION = 'Layout temático de Atari Jaguar CD fiel a Attract-Mode con CD giratorio, TV CRT y avatar animado'
    LAYOUT_DIR = LAYOUT_DIR
    COMMON_DIR = COMMON_DIR

    # 1. Requerimientos de medios (Regla 4 y 8)
    MEDIA_REQUIREMENTS = [
        {'key': 'video', 'label': 'Video Snaps', 'extensions': ['.mp4', '.mkv', '.avi', '.webm'], 'required': True},
        {'key': 'wheel', 'label': 'Wheel Logos', 'extensions': ['.png', '.webp'], 'required': True},
        {'key': 'discart', 'label': 'Discos', 'extensions': ['.png', '.webp'], 'required': True},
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

    BKG_IMAGE = LAYOUT_DIR / "bkg.jpg"
    TV_IMAGE = LAYOUT_DIR / "tv.png"
    CONSOLE_IMAGE = LAYOUT_DIR / "console.png"
    CONSOLE_COVER_IMAGE = None
    JOYSTICK_IMAGE = None
    AVATAR_IMAGE = LAYOUT_DIR / "avatar.png"
    LOGO_IMAGE = LAYOUT_DIR / "logo.png"
    DISCART_IMAGE = LAYOUT_DIR / "discart.png" if (LAYOUT_DIR / "discart.png").is_file() else LAYOUT_DIR / "cartart.png"
    CARTART_IMAGE = DISCART_IMAGE
    BOXART_IMAGE = None
    WHEEL_IMAGE = COMMON_DIR / "wheel" / "wheel.png"
    POINTER_IMAGE = LAYOUT_DIR / "pointers/default.png"

    # 4. Geometría y estilo del tema
    TV_RECT = (0.054, 0.196, 0.313, 0.430)
    DISC_RECT = (0.550, 0.600, 0.190, 0.300)
    CART_RECT = (0.5354, 0.6189, 0.19, 0.3)
    DISC_END_Y = 0.6189
    CART_END_Y = 0.6189
    IS_CD = True
    CD_SPIN_SPEED = 1.2

    BOXART_X = 0.400
    BOXART_Y = 0.530
    BOXART_W = 0.165
    BOXART_H = 0.410
    BOXART_ANCHOR = "center"
    BOXART_SLIDE_OFFSET_X = -0.30

    LAYER_ORDER = (
        "bg_image", "video_snap", "scanlines_crt", "scratches", "tv_bezel",
        "avatar", "logo", "console", "boxart", "cartart",
        "wheel_shadow", "wheel_list", "pointer", "footer_frame",
    )

    BOTTOM_BAR_BG_COLOR = (15, 8, 10, 235)
    BOTTOM_COUNTER_COLOR = (235, 35, 35)
    BOTTOM_UPPERCASE_TITLE = True
    BOTTOM_INCLUDE_YEAR_MANU = False
    BOTTOM_LETTER_SPACING = 1.5
    BOTTOM_TITLE_W_RATIO = 0.65
    BOTTOM_COUNTER_W_RATIO = 0.25
    AVATAR_SCALE = 1.1647
    AVATAR_X = -0.0947
    AVATAR_Y = -0.0203
    CONSOLE_SCALE = 1.0
    CONSOLE_X = -0.0344
    CONSOLE_Y = -0.007
    CART_END_X = 0.5354

    def configure_animations(self):
        self.animate_avatar()
        self.animate_logo()
        self.animate_disc(end_y=0.6189, spin_speed=1.2)
        self.animate_boxart(slide_offset_x=-0.3)
        self.animate_pointer()
