"""
Gestor y monitor de procesos de emuladores para PlayNexus.
Funcionalidades clave:
1. Silencia el audio de los videos mientras el emulador está ejecutándose y lo reactiva al salir.
2. Monitorea globalmente la tecla configurada (ej: Escape) y/o combo de mando (Back + Start)
   para permitir cerrar el emulador al instante, restaurando el foco en PlayNexus.
"""

import sys
import time
import ctypes
import subprocess
from PySide6.QtCore import QObject, QTimer, Signal, Qt
from playnexus.services.controls import (
    get_binding, key_name_to_vk, get_gamepad_binding,
    ACTION_CLOSE_EMULATOR, ACTION_TOGGLE_BEZEL, GAMEPAD_ACTION_ALIASES
)

# Estructuras para XInput (mando de juegos en Windows)
class _XINPUT_GAMEPAD(ctypes.Structure):
    _fields_ = [
        ("wButtons", ctypes.c_ushort),
        ("bLeftTrigger", ctypes.c_ubyte),
        ("bRightTrigger", ctypes.c_ubyte),
        ("sThumbLX", ctypes.c_short),
        ("sThumbLY", ctypes.c_short),
        ("sThumbRX", ctypes.c_short),
        ("sThumbRY", ctypes.c_short),
    ]

class _XINPUT_STATE(ctypes.Structure):
    _fields_ = [
        ("dwPacketNumber", ctypes.c_ulong),
        ("Gamepad", _XINPUT_GAMEPAD),
    ]


class EmulatorManager(QObject):
    """
    Monitor singleton de emuladores en ejecución.
    Supervisa el ciclo de vida del emulador, gestiona el silenciamiento
    de medios y la interceptación de la tecla global de salida.
    """
    emulator_started = Signal(str)      # Emite el nombre o título del emulador/juego
    emulator_finished = Signal(int)     # Emite el código de retorno al salir
    telemetry_updated = Signal(int)     # Emite game_id tras registrar lanzamiento o tiempo de juego

    def __init__(self, parent=None):
        super().__init__(parent)
        self.active_proc: subprocess.Popen | None = None
        self._last_launch_time: float = 0.0
        self.active_layout = None
        self.parent_window = None
        self.db = None
        self.exit_vk = 0x1B  # VK_ESCAPE por defecto
        self.mute_on_run = True
        self.global_exit_enabled = True
        self.gamepad_exit_enabled = True
        self.bezel_overlay = None
        self.loading_overlay = None
        self.exit_loading_overlay = None
        self.toggle_bezel_key_name: str | None = None
        self.toggle_bezel_vk: int | None = None
        self.toggle_bezel_pad_name: str | None = None
        self._prev_toggle_bezel_down: bool = False
        self._current_emulator = None
        self._current_game = None
        self._session_start_mono: float | None = None
        self._tick_counter = 0
        self._target_emu_hwnd: int | None = None
        self._exit_locked = False
        self._bezel_delay_timer: QTimer | None = None
        self._unlock_timer: QTimer | None = None

        self._timer = QTimer(self)
        self._timer.setInterval(50)  # Chequeo a 20 Hz (muy bajo impacto en CPU)
        self._timer.timeout.connect(self._on_check_tick)

        # Cargar DLL de XInput si está disponible
        self._xinput = None
        if sys.platform == "win32":
            for dll in ("xinput1_4.dll", "xinput1_3.dll", "xinput9_1_0.dll"):
                try:
                    self._xinput = ctypes.windll.LoadLibrary(dll)
                    break
                except Exception:
                    pass

    # Ventana (segundos) durante la cual se ignoran nuevos lanzamientos tras iniciar uno
    LAUNCH_GUARD_SECONDS = 2.5

    def is_running(self) -> bool:
        """Retorna True si hay un emulador actualmente en ejecución activa.
        No modifica 'active_proc': su limpieza la realiza '_on_process_ended'
        para no saltear la reanudación de medios y la restauración del foco."""
        proc = self.active_proc
        return proc is not None and proc.poll() is None

    def is_launching_or_running(self) -> bool:
        """Retorna True si un emulador está corriendo o en proceso inmediato de iniciarse."""
        if self.is_running():
            return True
        last = self._last_launch_time
        return bool(last) and (time.perf_counter() - last < self.LAUNCH_GUARD_SECONDS)

    def mark_launching(self):
        """Registra el instante de inicio para evitar ráfagas o dobles instancias."""
        self._last_launch_time = time.perf_counter()

    def clear_launching(self):
        """Libera el bloqueo de lanzamiento (ej: si el inicio falló antes de crear el proceso)."""
        self._last_launch_time = 0.0

    def start_monitoring(self, proc: subprocess.Popen, game_title: str, layout, db, parent_window=None, game=None, emulator=None):
        """
        Inicia la supervisión del proceso de emulador recién ejecutado.
        """
        self.active_proc = proc
        self.active_layout = layout
        self.parent_window = parent_window
        self.db = db
        self._current_emulator = emulator
        self._current_game = game
        self._session_start_mono = time.monotonic()
        self._pre_launch_save_mtime_ns: int = 0
        if db and game and not game.get("is_menu_target"):
            try:
                from playnexus.services.save_manager import get_latest_save_mtime_ns
                self._pre_launch_save_mtime_ns = get_latest_save_mtime_ns(db, game, emulator=emulator)
            except Exception:
                self._pre_launch_save_mtime_ns = 0
        self._tick_counter = 0
        self._exit_locked = True
        self._target_emu_hwnd = None

        if sys.platform == "win32" and proc is not None:
            try:
                ctypes.windll.user32.AllowSetForegroundWindow(-1)
                ctypes.windll.user32.AllowSetForegroundWindow(proc.pid)
            except Exception:
                pass

        if db and game and game.get("id") and not game.get("is_menu_target"):
            try:
                gid = int(game["id"])
                db.record_game_launch(gid)
                self.telemetry_updated.emit(gid)
            except Exception:
                pass

        # Iniciar sesión RetroAchievements Runtime si el emulador es compatible
        self._ra_session = None
        if db and game and emulator and not game.get("is_menu_target"):
            try:
                from playnexus.services.ra_runtime import RARuntimeSession
                ra_gid = int(game.get("ra_game_id") or 0)
                if ra_gid <= 0 and hasattr(db, "get_game_ra_info"):
                    info = db.get_game_ra_info(int(game["id"]))
                    ra_gid = int((info or {}).get("ra_game_id") or 0)
                if ra_gid > 0:
                    self._ra_session = RARuntimeSession(
                        db=db,
                        game=dict(game),
                        emulator_name=str(emulator.get("name") or ""),
                        exe_path=str(emulator.get("executable") or ""),
                        ra_game_id=ra_gid,
                    )
                    self._ra_session.start([])
            except Exception:
                self._ra_session = None

        # Detener temporizadores previos si existieran
        if self._bezel_delay_timer and self._bezel_delay_timer.isActive():
            self._bezel_delay_timer.stop()
        if self._unlock_timer and self._unlock_timer.isActive():
            self._unlock_timer.stop()

        # Resolver emulador para extraer retardo, fade y tiempos de loading
        if emulator is None and db and game:
            try:
                from playnexus.services.launcher import resolve_emulator
                emulator, _ = resolve_emulator(db, game)
                self._current_emulator = emulator
            except Exception:
                emulator = None

        delay_sec = 0.0
        fade_sec = 0.3
        loading_time = 1.5
        exit_loading_time = 1.0
        if emulator:
            try:
                delay_sec = max(0.0, float(emulator.get("bezel_delay", 0.0) or 0.0))
            except (ValueError, TypeError):
                delay_sec = 0.0
            try:
                fade_sec = max(0.0, float(emulator.get("bezel_fade", 0.3) if emulator.get("bezel_fade") is not None else 0.3))
            except (ValueError, TypeError):
                fade_sec = 0.3
            try:
                loading_time = max(0.0, float(emulator.get("loading_time", 1.5) if emulator.get("loading_time") is not None else 1.5))
            except (ValueError, TypeError):
                loading_time = 1.5
            try:
                exit_loading_time = max(0.0, float(emulator.get("exit_loading_time", 1.0) if emulator.get("exit_loading_time") is not None else 1.0))
            except (ValueError, TypeError):
                exit_loading_time = 1.0

        target_screen = 0
        if db:
            try:
                target_screen = int(db.get_setting("target_screen", db.get_setting("video_monitor", "0")))
            except Exception:
                target_screen = 0

        # Desplegar pantalla de carga (Loading HUD) de apertura si está habilitada (> 0 seg)
        if loading_time > 0.0:
            try:
                from playnexus.services.media import resolve_loading_image
                from playnexus.ui.loading_overlay import LoadingOverlayWindow
                img_in = resolve_loading_image(db, game, is_exit=False)
                if img_in:
                    self.loading_overlay = LoadingOverlayWindow(
                        img_in,
                        target_screen_idx=target_screen,
                        duration=loading_time,
                        fade_duration=0.3
                    )
                    self.loading_overlay.start_display()
            except Exception:
                pass

        # Leer configuración de la base de datos
        self.exit_key_name = get_binding(db, ACTION_CLOSE_EMULATOR)
        self.exit_vk = key_name_to_vk(self.exit_key_name)
        self.toggle_bezel_key_name = get_binding(db, ACTION_TOGGLE_BEZEL) if db else "F11"
        self.toggle_bezel_vk = key_name_to_vk(self.toggle_bezel_key_name)
        self.toggle_bezel_pad_name = get_gamepad_binding(db, ACTION_TOGGLE_BEZEL) if db else "L-Thumb"
        self._prev_toggle_bezel_down = False

        self.mute_on_run = (db.get_setting("emulator_mute_video", "true").lower() == "true") if db else True
        self.global_exit_enabled = (db.get_setting("emulator_global_exit", "true").lower() == "true") if db else True
        self.gamepad_exit_enabled = (db.get_setting("emulator_gamepad_exit", "true").lower() == "true") if db else True

        # Iniciar Bezel Overlay si está configurado y existe bezel para el juego o lista
        bezel_enabled = (db.get_setting("emulator_bezel_overlay", "true").lower() == "true") if db else True
        bezel_started = False
        if bezel_enabled and game:
            try:
                from playnexus.services.media import resolve_game_bezel
                bezel_path = resolve_game_bezel(db, game)
                if bezel_path:
                    target_screen = 0
                    if db:
                        try:
                            target_screen = int(db.get_setting("target_screen", db.get_setting("video_monitor", "0")))
                        except Exception:
                            target_screen = 0
                    from playnexus.ui.bezel_overlay import BezelOverlayWindow
                    self.bezel_overlay = BezelOverlayWindow(
                        bezel_path,
                        target_screen_idx=target_screen,
                        fade_duration=fade_sec
                    )
                    self.bezel_overlay.fade_finished.connect(self._unlock_exit)

                    if delay_sec > 0:
                        self._bezel_delay_timer = QTimer(self)
                        self._bezel_delay_timer.setSingleShot(True)
                        self._bezel_delay_timer.timeout.connect(self._on_bezel_delay_timeout)
                        self._bezel_delay_timer.start(int(delay_sec * 1000))
                    else:
                        self.bezel_overlay.show()
                        self.bezel_overlay.start_fade()
                    bezel_started = True
            except Exception:
                pass

        if not bezel_started:
            # Si no hay bezel activo, el bloqueo de salida previene crasheos durante el inicio
            safety_time_sec = max(delay_sec + fade_sec, 1.5)
            self._unlock_timer = QTimer(self)
            self._unlock_timer.setSingleShot(True)
            self._unlock_timer.timeout.connect(self._unlock_exit)
            self._unlock_timer.start(int(safety_time_sec * 1000))

        # 1. Pausar video, música BGM y silenciar audio del layout mientras el emulador se ejecuta
        try:
            from playnexus.services.bgm_manager import get_bgm_manager
            get_bgm_manager().set_emulator_running(True)
        except Exception:
            pass
        if self.active_layout:
            try:
                if hasattr(self.active_layout, "pause_media"):
                    self.active_layout.pause_media()
                elif self.mute_on_run:
                    if hasattr(self.active_layout, "set_media_muted"):
                        self.active_layout.set_media_muted(True)
                    elif hasattr(self.active_layout, "audio_output") and self.active_layout.audio_output:
                        self.active_layout.audio_output.setMuted(True)
            except Exception:
                pass

        self._timer.start()
        self.emulator_started.emit(game_title)

    def _find_emulator_hwnd(self) -> int | None:
        """Encuentra la ventana principal visible del proceso del emulador activo."""
        if sys.platform != "win32" or not self.active_proc:
            return None
        pid = self.active_proc.pid
        candidates = []
        user32 = ctypes.windll.user32

        def enum_cb(hwnd, lparam):
            if user32.IsWindowVisible(hwnd):
                p_pid = ctypes.c_ulong()
                user32.GetWindowThreadProcessId(hwnd, ctypes.byref(p_pid))
                if p_pid.value == pid:
                    rect = (ctypes.c_long * 4)()
                    user32.GetWindowRect(hwnd, rect)
                    w = rect[2] - rect[0]
                    h = rect[3] - rect[1]
                    if w > 100 and h > 100:
                        candidates.append((w * h, hwnd))
            return True

        WNDENUMPROC = ctypes.WINFUNCTYPE(ctypes.c_bool, ctypes.c_void_p, ctypes.c_void_p)
        user32.EnumWindows(WNDENUMPROC(enum_cb), 0)
        if candidates:
            candidates.sort(key=lambda x: x[0], reverse=True)
            return candidates[0][1]
        return None

    def refocus_emulator(self):
        """Asegura que la ventana del emulador tenga el foco de primer plano en Windows."""
        if sys.platform != "win32" or not self._target_emu_hwnd:
            return
        try:
            user32 = ctypes.windll.user32
            kernel32 = ctypes.windll.kernel32
            if not user32.IsWindow(self._target_emu_hwnd):
                return

            if self.active_proc:
                try:
                    user32.AllowSetForegroundWindow(self.active_proc.pid)
                except Exception:
                    pass

            fore_hwnd = user32.GetForegroundWindow()
            if fore_hwnd == self._target_emu_hwnd:
                return

            cur_thread = kernel32.GetCurrentThreadId()
            fore_thread = user32.GetWindowThreadProcessId(fore_hwnd, None) if fore_hwnd else 0
            target_thread = user32.GetWindowThreadProcessId(self._target_emu_hwnd, None)

            attached_cur = False
            attached_fore = False
            if target_thread and cur_thread != target_thread:
                attached_cur = bool(user32.AttachThreadInput(cur_thread, target_thread, True))
            if target_thread and fore_thread and fore_thread != target_thread:
                attached_fore = bool(user32.AttachThreadInput(fore_thread, target_thread, True))

            user32.SetForegroundWindow(self._target_emu_hwnd)
            user32.SetActiveWindow(self._target_emu_hwnd)
            user32.SetFocus(self._target_emu_hwnd)

            if attached_cur:
                user32.AttachThreadInput(cur_thread, target_thread, False)
            if attached_fore:
                user32.AttachThreadInput(fore_thread, target_thread, False)
        except Exception:
            pass

    def _on_bezel_delay_timeout(self):
        if self.is_running() and self.bezel_overlay:
            try:
                self.bezel_overlay.show()
                if not self._target_emu_hwnd:
                    self._target_emu_hwnd = self._find_emulator_hwnd()
                if self._target_emu_hwnd:
                    self.bezel_overlay.attach_to_target_hwnd(self._target_emu_hwnd)
                self.bezel_overlay.bring_to_top()
                self.bezel_overlay.start_fade()
                self.refocus_emulator()
            except Exception:
                self._unlock_exit()
        else:
            self._unlock_exit()

    def _unlock_exit(self):
        """Habilita la interceptación de salida (Escape y combo de mando) tras concluir el arranque del bezel."""
        self._exit_locked = False

    def _on_check_tick(self):
        proc = self.active_proc
        if not proc:
            self._timer.stop()
            return

        # 1. Verificar si el proceso terminó por su cuenta
        ret = proc.poll()
        if ret is not None:
            self._on_process_ended(ret)
            return

        self._tick_counter += 1
        # Polling asíncrono de RetroAchievements (~12s) sin bloquear el hilo principal de Qt
        ra_sess = getattr(self, "_ra_session", None)
        if ra_sess is not None and ra_sess.active and (self._tick_counter == 40 or self._tick_counter % 240 == 0):
            import threading
            threading.Thread(target=ra_sess.poll, daemon=True).start()
        # Localizar el HWND del emulador aunque no haya bezel activo (para foco fiable al arrancar)
        if sys.platform == "win32" and not self._target_emu_hwnd and (self._tick_counter <= 10 or self._tick_counter % 4 == 0) and self._tick_counter <= 120:
            self._target_emu_hwnd = self._find_emulator_hwnd()
            if self._target_emu_hwnd:
                if self.bezel_overlay and self.bezel_overlay.isVisible():
                    self.bezel_overlay.attach_to_target_hwnd(self._target_emu_hwnd)
                self.refocus_emulator()

        # Reafirmar prioridad TOPMOST y asociación como Owned Window ante emuladores (SDL2/SDL3/DirectX)
        if self.bezel_overlay and self.bezel_overlay.isVisible():
            check_interval = 4 if self._tick_counter < 100 else 15
            if self._tick_counter % check_interval == 0:
                self.bezel_overlay.bring_to_top()

        # Durante los primeros segundos del emulador, asegurar que no haya perdido el foco frente al frontend/configurador
        if sys.platform == "win32" and self._target_emu_hwnd and self._tick_counter in (2, 6, 12, 24, 40):
            try:
                fore = ctypes.windll.user32.GetForegroundWindow()
                if fore != self._target_emu_hwnd:
                    self.refocus_emulator()
            except Exception:
                pass

        # 2. Verificar tecla o botón de mando para alternar Bezel Overlay (ocultar / mostrar)
        if self.bezel_overlay and sys.platform == "win32":
            key_down = False
            if self.toggle_bezel_vk:
                try:
                    state = ctypes.windll.user32.GetAsyncKeyState(self.toggle_bezel_vk)
                    if state & 0x8000:
                        parts = [p.strip().lower() for p in (self.toggle_bezel_key_name or "").split("+")]
                        req_ctrl = "ctrl" in parts[:-1]
                        req_alt = "alt" in parts[:-1]
                        req_shift = "shift" in parts[:-1]

                        ctrl_pressed = bool(ctypes.windll.user32.GetAsyncKeyState(0x11) & 0x8000)
                        alt_pressed = bool(ctypes.windll.user32.GetAsyncKeyState(0x12) & 0x8000)
                        shift_pressed = bool(ctypes.windll.user32.GetAsyncKeyState(0x10) & 0x8000)

                        if (req_ctrl == ctrl_pressed) and (req_alt == alt_pressed) and (req_shift == shift_pressed):
                            key_down = True
                except Exception:
                    pass

            pad_down = False
            # Detección directa por XInput para mínima latencia y máxima compatibilidad
            if self.toggle_bezel_pad_name and self._xinput:
                try:
                    _PAD_MASKS = {
                        "l-thumb": 0x0040, "l3": 0x0040, "ls": 0x0040, "button 9": 0x0040,
                        "r-thumb": 0x0080, "r3": 0x0080, "rs": 0x0080, "button 10": 0x0080,
                        "lb": 0x0100, "button 5": 0x0100,
                        "rb": 0x0200, "button 6": 0x0200,
                        "a": 0x1000, "button 1": 0x1000,
                        "b": 0x2000, "button 2": 0x2000,
                        "x": 0x4000, "button 3": 0x4000,
                        "y": 0x8000, "button 4": 0x8000,
                        "start": 0x0010, "back": 0x0020, "select": 0x0020,
                    }
                    target_mask = _PAD_MASKS.get(self.toggle_bezel_pad_name.strip().lower(), 0)
                    if not target_mask:
                        for alias in GAMEPAD_ACTION_ALIASES.get(ACTION_TOGGLE_BEZEL, []):
                            target_mask = _PAD_MASKS.get(alias.strip().lower(), 0)
                            if target_mask:
                                break
                    if target_mask:
                        for port in range(4):
                            x_state = _XINPUT_STATE()
                            if self._xinput.XInputGetState(port, ctypes.byref(x_state)) == 0:
                                if x_state.Gamepad.wButtons & target_mask:
                                    pad_down = True
                                    break
                except Exception:
                    pass

            # Fallback general para mandos DirectInput / USB Arcade mediante poll_raw_gamepad_inputs
            if not pad_down and self.toggle_bezel_pad_name:
                try:
                    from playnexus.services.gamepad import poll_raw_gamepad_inputs
                    pressed_inputs = poll_raw_gamepad_inputs()
                    if pressed_inputs:
                        pad_down = self._is_gamepad_action_pressed(pressed_inputs, self.toggle_bezel_pad_name, ACTION_TOGGLE_BEZEL)
                except Exception:
                    pass

            is_active = key_down or pad_down
            if is_active and not getattr(self, "_prev_toggle_bezel_down", False):
                self.toggle_bezel_overlay()
            self._prev_toggle_bezel_down = is_active

        # Si el cierre aún está bloqueado (aguardando que aparezca el bezel para evitar crasheos), ignorar comandos de salida
        if self._exit_locked:
            return

        # 3. Verificar tecla global de salida en Windows
        if self.global_exit_enabled and sys.platform == "win32":
            try:
                # GetAsyncKeyState retorna < 0 (bit 15 en 1) si la tecla está presionada
                state = ctypes.windll.user32.GetAsyncKeyState(self.exit_vk)
                if state & 0x8000:
                    # Si el atajo requiere modificadores (Ctrl, Alt, Shift), comprobar que coincidan
                    parts = [p.strip().lower() for p in (self.exit_key_name or "").split("+")]
                    req_ctrl = "ctrl" in parts[:-1]
                    req_alt = "alt" in parts[:-1]
                    req_shift = "shift" in parts[:-1]

                    ctrl_pressed = bool(ctypes.windll.user32.GetAsyncKeyState(0x11) & 0x8000)
                    alt_pressed = bool(ctypes.windll.user32.GetAsyncKeyState(0x12) & 0x8000)
                    shift_pressed = bool(ctypes.windll.user32.GetAsyncKeyState(0x10) & 0x8000)

                    if (req_ctrl == ctrl_pressed) and (req_alt == alt_pressed) and (req_shift == shift_pressed):
                        self.terminate_active_emulator()
                        return
            except Exception:
                pass

        # 4. Verificar combo de salida en mando (Back + Start)
        if self.gamepad_exit_enabled and self._xinput:
            try:
                for port in range(4):
                    x_state = _XINPUT_STATE()
                    if self._xinput.XInputGetState(port, ctypes.byref(x_state)) == 0:
                        buttons = x_state.Gamepad.wButtons
                        # Back (0x0020) + Start (0x0010) = 0x0030
                        if (buttons & 0x0030) == 0x0030:
                            self.terminate_active_emulator()
                            return
            except Exception:
                pass

    def _is_gamepad_action_pressed(self, pressed_inputs: set[str], assigned: str, action: str) -> bool:
        """Determina si las entradas actuales del mando coinciden con la asignación o sus alias."""
        if not pressed_inputs or not assigned:
            return False
        if "+" in assigned:
            parts = [p.strip() for p in assigned.split("+")]
            if all(p in pressed_inputs for p in parts):
                return True
        elif assigned in pressed_inputs:
            return True

        if action in GAMEPAD_ACTION_ALIASES:
            for alias in GAMEPAD_ACTION_ALIASES[action]:
                if "+" in alias:
                    parts = [p.strip() for p in alias.split("+")]
                    if all(p in pressed_inputs for p in parts):
                        return True
                elif alias in pressed_inputs:
                    return True
        return False

    def toggle_bezel_overlay(self):
        """Alterna la visibilidad del marco decorativo (Bezel Overlay) durante la emulación."""
        if not self.bezel_overlay:
            return
        try:
            if self.bezel_overlay.isVisible():
                self.bezel_overlay.hide()
            else:
                self.bezel_overlay.show()
                if sys.platform == "win32":
                    try:
                        hwnd = int(self.bezel_overlay.winId())
                        ctypes.windll.user32.ShowWindow(hwnd, 4)  # SW_SHOWNOACTIVATE
                    except Exception:
                        pass
                self.bezel_overlay.bring_to_top()
                self.refocus_emulator()
        except Exception:
            pass

    def terminate_active_emulator(self):
        """Fuerza el cierre inmediato y limpio del proceso del emulador y sus subprocesos."""
        if self._bezel_delay_timer and self._bezel_delay_timer.isActive():
            self._bezel_delay_timer.stop()
        if self._unlock_timer and self._unlock_timer.isActive():
            self._unlock_timer.stop()
        self._exit_locked = False

        if self.loading_overlay:
            try:
                self.loading_overlay.dismiss_now()
            except Exception:
                pass
            self.loading_overlay = None

        if self.loading_overlay:
            try:
                self.loading_overlay.dismiss_now()
            except Exception:
                pass
            self.loading_overlay = None

        if self.bezel_overlay:
            try:
                self.bezel_overlay.stop_fade()
                self.bezel_overlay.close()
                self.bezel_overlay.deleteLater()
            except Exception:
                pass
            self.bezel_overlay = None

        # Si el proceso terminó por su cuenta (ej: saliendo desde el propio menú del emulador)
        # y no se había lanzado la pantalla de cierre, lanzarla ahora
        if not self.exit_loading_overlay:
            exit_time = 1.0
            if self._current_emulator:
                try:
                    exit_time = max(0.0, float(self._current_emulator.get("exit_loading_time", 1.0) if self._current_emulator.get("exit_loading_time") is not None else 1.0))
                except (ValueError, TypeError):
                    exit_time = 1.0

            if exit_time > 0.0 and self.db:
                try:
                    from playnexus.services.media import resolve_loading_image
                    from playnexus.ui.loading_overlay import LoadingOverlayWindow
                    img_out = resolve_loading_image(self.db, self._current_game, is_exit=True)
                    if img_out:
                        target_screen = 0
                        try:
                            target_screen = int(self.db.get_setting("target_screen", self.db.get_setting("video_monitor", "0")))
                        except Exception:
                            target_screen = 0
                        self.exit_loading_overlay = LoadingOverlayWindow(
                            img_out,
                            target_screen_idx=target_screen,
                            duration=exit_time,
                            fade_duration=0.3
                        )
                        self.exit_loading_overlay.start_display()
                except Exception:
                    pass

        # Mostrar de inmediato la pantalla de cierre (Out) si está configurada
        exit_time = 1.0
        if self._current_emulator:
            try:
                exit_time = max(0.0, float(self._current_emulator.get("exit_loading_time", 1.0) if self._current_emulator.get("exit_loading_time") is not None else 1.0))
            except (ValueError, TypeError):
                exit_time = 1.0

        if exit_time > 0.0 and self.db:
            try:
                from playnexus.services.media import resolve_loading_image
                from playnexus.ui.loading_overlay import LoadingOverlayWindow
                img_out = resolve_loading_image(self.db, self._current_game, is_exit=True)
                if img_out:
                    target_screen = 0
                    try:
                        target_screen = int(self.db.get_setting("target_screen", self.db.get_setting("video_monitor", "0")))
                    except Exception:
                        target_screen = 0
                    self.exit_loading_overlay = LoadingOverlayWindow(
                        img_out,
                        target_screen_idx=target_screen,
                        duration=exit_time,
                        fade_duration=0.3
                    )
                    self.exit_loading_overlay.start_display()
            except Exception:
                pass

        proc = self.active_proc
        if not proc:
            return

        try:
            if sys.platform == "win32":
                # taskkill /F /T termina el proceso y todo su árbol de subprocesos
                subprocess.run(
                    ["taskkill", "/F", "/T", "/PID", str(proc.pid)],
                    capture_output=True,
                    creationflags=0x08000000  # CREATE_NO_WINDOW
                )
            else:
                proc.terminate()
        except Exception:
            try:
                proc.kill()
            except Exception:
                pass

    def _on_process_ended(self, return_code: int):
        ra_sess = getattr(self, "_ra_session", None)
        self._ra_session = None
        if ra_sess is not None and ra_sess.active:
            import threading
            def _sync_ra():
                try:
                    ra_sess.end()
                    gid = ra_sess.game.get("id")
                    if gid:
                        self.telemetry_updated.emit(int(gid))
                except Exception:
                    pass
            threading.Thread(target=_sync_ra, daemon=True).start()
        self._timer.stop()
        self.active_proc = None
        self.clear_launching()

        elapsed_sec = 0
        if self._session_start_mono is not None:
            elapsed_sec = int(max(0.0, time.monotonic() - self._session_start_mono))
            self._session_start_mono = None
        if elapsed_sec >= 2 and self.db and self._current_game and self._current_game.get("id") and not self._current_game.get("is_menu_target"):
            try:
                gid = int(self._current_game["id"])
                rom_p = str(self._current_game.get("rom_path") or "")
                updated = self.db.record_game_play_time(gid, elapsed_sec, rom_path=rom_p)
                self.telemetry_updated.emit(int(updated["id"]) if updated else gid)
            except Exception:
                pass

        # Auto-Backup silencioso de Saves / Savestates si fueron creados o modificados durante la sesión
        if self.db and self._current_game and not self._current_game.get("is_menu_target"):
            try:
                ab_en = str(self.db.get_setting("save_autobackup_enabled", "true")).strip().lower() in ("true", "1", "yes")
                if ab_en:
                    cur_game_copy = dict(self._current_game)
                    cur_emu_copy = dict(self._current_emulator) if self._current_emulator else None
                    pre_ns = int(getattr(self, "_pre_launch_save_mtime_ns", 0) or 0)
                    db_ref = self.db

                    def _auto_backup_worker():
                        try:
                            from playnexus.services.save_manager import (
                                create_save_backup_snapshot,
                                get_latest_save_mtime_ns,
                            )
                            post_ns = get_latest_save_mtime_ns(db_ref, cur_game_copy, emulator=cur_emu_copy)
                            if post_ns > 0 and post_ns > pre_ns:
                                create_save_backup_snapshot(db_ref, cur_game_copy, emulator=cur_emu_copy, reason="auto")
                                gid_b = cur_game_copy.get("id")
                                if gid_b:
                                    self.telemetry_updated.emit(int(gid_b))
                        except Exception:
                            pass

                    import threading
                    threading.Thread(target=_auto_backup_worker, daemon=True).start()
            except Exception:
                pass

        if self._bezel_delay_timer and self._bezel_delay_timer.isActive():
            self._bezel_delay_timer.stop()
        if self._unlock_timer and self._unlock_timer.isActive():
            self._unlock_timer.stop()
        self._exit_locked = False

        if self.loading_overlay:
            try:
                self.loading_overlay.dismiss_now()
            except Exception:
                pass
            self.loading_overlay = None

        if self.bezel_overlay:
            try:
                self.bezel_overlay.stop_fade()
                self.bezel_overlay.close()
                self.bezel_overlay.deleteLater()
            except Exception:
                pass
            self.bezel_overlay = None

        # Si el proceso terminó por su cuenta (ej: saliendo desde el propio menú del emulador)
        # y no se había lanzado la pantalla de cierre, lanzarla ahora
        if not self.exit_loading_overlay:
            exit_time = 1.0
            if self._current_emulator:
                try:
                    exit_time = max(0.0, float(self._current_emulator.get("exit_loading_time", 1.0) if self._current_emulator.get("exit_loading_time") is not None else 1.0))
                except (ValueError, TypeError):
                    exit_time = 1.0

            if exit_time > 0.0 and self.db:
                try:
                    from playnexus.services.media import resolve_loading_image
                    from playnexus.ui.loading_overlay import LoadingOverlayWindow
                    img_out = resolve_loading_image(self.db, self._current_game, is_exit=True)
                    if img_out:
                        target_screen = 0
                        try:
                            target_screen = int(self.db.get_setting("target_screen", self.db.get_setting("video_monitor", "0")))
                        except Exception:
                            target_screen = 0
                        self.exit_loading_overlay = LoadingOverlayWindow(
                            img_out,
                            target_screen_idx=target_screen,
                            duration=exit_time,
                            fade_duration=0.3
                        )
                        self.exit_loading_overlay.start_display()
                except Exception:
                    pass

        # 0. Revalidar endpoints de audio WASAPI/HDMI antes y después de restaurar medios
        try:
            from playnexus.services.audio_guard import refresh_audio_devices, schedule_audio_recovery
            refresh_audio_devices(force_rebind=True)
            schedule_audio_recovery(delay_ms=350, force_rebind=True)
        except Exception:
            pass

        # 1. Reanudar video, BGM y audio en el layout activo y liberar bloqueos de clic
        try:
            from playnexus.services.bgm_manager import get_bgm_manager
            get_bgm_manager().set_emulator_running(False)
        except Exception:
            pass
        if self.active_layout:
            try:
                if hasattr(self.active_layout, "_last_activate_time"):
                    self.active_layout._last_activate_time = 0.0
                if hasattr(self.active_layout, "releaseMouse"):
                    self.active_layout.releaseMouse()
                if hasattr(self.active_layout, "resume_media"):
                    self.active_layout.resume_media()
                elif hasattr(self.active_layout, "set_media_muted"):
                    self.active_layout.set_media_muted(False)
                elif hasattr(self.active_layout, "audio_output") and self.active_layout.audio_output:
                    self.active_layout.audio_output.setMuted(False)
            except Exception:
                pass

        # 2. Restaurar ventana y traer PlayNexus al primer plano
        if self.parent_window:
            try:
                if hasattr(self.parent_window, "_last_activation_time"):
                    self.parent_window._last_activation_time = 0.0
                if hasattr(self.parent_window, "releaseMouse"):
                    self.parent_window.releaseMouse()
                if getattr(self.parent_window, "_restore_after_emulator", False):
                    was_max = bool(getattr(self.parent_window, "_was_maximized_before_emu", False))
                    self.parent_window._restore_after_emulator = False
                    if was_max:
                        self.parent_window.showMaximized()
                    else:
                        self.parent_window.showNormal()
                elif hasattr(self.parent_window, "isMinimized") and self.parent_window.isMinimized():
                    self.parent_window.showNormal()
                if hasattr(self.parent_window, "resume_active_media"):
                    self.parent_window.resume_active_media()
                self.parent_window.show()
                self.parent_window.raise_()
                self.parent_window.activateWindow()
            except Exception:
                pass

        # 3. En Windows: asegurar liberación de captura nativa y forzar primer plano de forma limpia sin Alt
        if sys.platform == "win32":
            try:
                ctypes.windll.user32.ReleaseCapture()
                if self.parent_window:
                    hwnd = int(self.parent_window.winId())
                    fg_hwnd = ctypes.windll.user32.GetForegroundWindow()
                    if fg_hwnd and fg_hwnd != hwnd:
                        fg_thread = ctypes.windll.user32.GetWindowThreadProcessId(fg_hwnd, None)
                        app_thread = ctypes.windll.kernel32.GetCurrentThreadId()
                        if fg_thread != app_thread:
                            ctypes.windll.user32.AttachThreadInput(fg_thread, app_thread, True)
                            ctypes.windll.user32.AllowSetForegroundWindow(-1)
                            ctypes.windll.user32.SetForegroundWindow(hwnd)
                            ctypes.windll.user32.BringWindowToTop(hwnd)
                            ctypes.windll.user32.AttachThreadInput(fg_thread, app_thread, False)
                        else:
                            ctypes.windll.user32.SetForegroundWindow(hwnd)
                            ctypes.windll.user32.BringWindowToTop(hwnd)
                    else:
                        ctypes.windll.user32.SetForegroundWindow(hwnd)
                        ctypes.windll.user32.BringWindowToTop(hwnd)
            except Exception:
                pass

        # 4. Asignar foco explícito al layout activo (inmediato y con retardo seguro)
        target_layout = self.active_layout
        if not target_layout and self.parent_window and hasattr(self.parent_window, "layout_stack"):
            target_layout = self.parent_window.layout_stack.currentWidget()
        if target_layout:
            try:
                target_layout.setFocus(Qt.OtherFocusReason)
            except Exception:
                pass

        if self.parent_window and hasattr(self.parent_window, "layout_stack"):
            from PySide6.QtCore import QTimer
            def _ensure_layout_focus():
                if self.parent_window and hasattr(self.parent_window, "layout_stack"):
                    cur = self.parent_window.layout_stack.currentWidget()
                    if cur:
                        cur.setFocus(Qt.OtherFocusReason)
            QTimer.singleShot(50, _ensure_layout_focus)
            QTimer.singleShot(150, _ensure_layout_focus)
            QTimer.singleShot(300, _ensure_layout_focus)

        self.emulator_finished.emit(return_code)


# Instancia global compartida
EMULATOR_MANAGER = EmulatorManager()
