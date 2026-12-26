from __future__ import annotations

from PyQt6.QtCore import QEvent, QObject, QTimer

from log.log import log

from main.window_native_commands import (
    WM_SYSCOMMAND,
    handle_minimize_request,
    handle_native_minimize_command,
    is_native_minimize_command,
    is_native_restore_command,
)
from main.runtime_state import (
    log_startup_metric as emit_startup_metric,
    startup_elapsed_ms,
)
from ui.frame_clock import frame_clock
from ui.windows_screen_presence import (
    SCREEN_PRESENCE_MESSAGES,
    handle_native_screen_presence,
    native_message_id,
    register_screen_presence_notifications,
)


class _FirstPaintProbe(QObject):
    """Один раз отмечает в журнале первое рисование окна.

    StartupTTFF — это только событие показа: окно уже «показано», но пока
    главный поток собирает страницу, на экране ещё ничего нет.
    """

    def eventFilter(self, watched, event):  # noqa: N802 (Qt override)
        if event.type() == QEvent.Type.Paint:
            watched.removeEventFilter(self)
            emit_startup_metric("StartupFirstPaint", "first paint")
        return False


_NATIVE_EVENT_ERRORS_SEEN: set[str] = set()


def _note_native_event_error(error: Exception) -> None:
    """Один раз за сеанс на каждый вид ошибки: сообщений окна сотни в секунду."""
    kind = f"{type(error).__name__}: {error}"[:240]
    if kind in _NATIVE_EVENT_ERRORS_SEEN or len(_NATIVE_EVENT_ERRORS_SEEN) >= 16:
        return
    _NATIVE_EVENT_ERRORS_SEEN.add(kind)
    log(f"Системное сообщение окна не разобрано ({kind}): Qt обработает его сам", "WARNING")


class WindowLifecycleMixin:
    def _get_window_geometry_runtime(self):
        return getattr(self, "window_geometry_runtime", None)

    def _get_visual_state(self):
        return getattr(self, "visual_state", None)

    def _get_startup_state(self):
        return getattr(self, "startup_state", None)

    def _get_window_notification_center(self):
        return getattr(self, "window_notification_center", None)

    def _require_application_lifecycle(self):
        lifecycle = getattr(self, "application_lifecycle", None)
        if lifecycle is None:
            raise RuntimeError("ApplicationLifecycle ещё не подключён к окну")
        return lifecycle

    def closeEvent(self, event):
        """Обрабатывает событие закрытия окна."""
        close_flow = getattr(self, "window_close_flow", None)
        if close_flow is not None and not close_flow.should_continue_final_close(event):
            return

        close_state = getattr(self, "close_state", None)
        if close_state is not None:
            close_state.is_exiting = True
        lifecycle = getattr(self, "application_lifecycle", None)
        if lifecycle is not None:
            lifecycle.run_final_close_cleanup()

        super().closeEvent(event)

    def release_input_interaction_states(self) -> None:
        try:
            self.unsetCursor()
        except Exception:
            pass

    def request_exit(self, stop_dpi: bool, *, restore_after_scan: bool = True) -> None:
        """Общий вход для tray и adapter-слоя."""
        if restore_after_scan:
            self._require_application_lifecycle().request_exit(stop_dpi=bool(stop_dpi))
        else:
            self._require_application_lifecycle().request_exit(stop_dpi=bool(stop_dpi), restore_after_scan=False)

    def exit_keep_dpi(self) -> None:
        """Полный выход из GUI без остановки DPI."""
        self._require_application_lifecycle().exit_keep_dpi()

    def exit_stop_dpi(self) -> None:
        """Полный выход из GUI с остановкой DPI."""
        self._require_application_lifecycle().exit_stop_dpi()

    def exit_for_windows_session_end(self) -> None:
        """Быстрый выход, когда Windows завершает сеанс пользователя."""
        self._require_application_lifecycle().exit_for_windows_session_end()

    def close_to_tray(self) -> bool:
        """Скрывает окно в трей (без выхода из GUI)."""
        self._note_away_intent()
        return self._require_application_lifecycle().close_to_tray()

    def _minimize_to_tray_enabled(self) -> bool:
        close_flow = getattr(self, "window_close_flow", None)
        provider = getattr(close_flow, "minimize_to_tray_enabled", None)
        if not callable(provider):
            return False
        return bool(provider())

    def nativeEvent(self, event_type, message):  # noqa: N802 (Qt override)
        # Сюда приходит каждое сообщение Windows для окна, включая каждое
        # движение мыши, поэтому номер сообщения читаем один раз и дальше
        # идём только по своим.
        message_id = native_message_id(message)
        if message_id == WM_SYSCOMMAND:
            if is_native_restore_command(message):
                self._note_return_intent()
            elif is_native_minimize_command(message):
                self._note_away_intent()
            if handle_native_minimize_command(
                self,
                message,
                minimize_to_tray_enabled=self._minimize_to_tray_enabled,
            ):
                return (True, 0)
        elif message_id in SCREEN_PRESENCE_MESSAGES:
            # Сеанс заблокирован, дисплей выключен — живые анимации встают
            # (ui/frame_clock.py): рисовать кадры некому.
            handle_native_screen_presence(message)
        try:
            handled, result = super().nativeEvent(event_type, message)
        except Exception as exc:
            # Во время UAC и на экране блокировки Windows может отказать
            # рамке окна в чтении координат мыши. Сам Qt обработает сообщение.
            _note_native_event_error(exc)
            return (False, 0)
        # Возврат None вместо числа опасен при преобразовании ответа в C++.
        return (bool(handled), 0 if result is None else result)

    def _note_away_intent(self) -> None:
        """Окно сейчас уйдёт в фон: запомнить «горячую» память, пока Windows её не сжала."""
        presence = getattr(self, "_window_presence", None)
        if presence is None:
            return
        try:
            presence.away_intent()
        except Exception as e:
            log(f"Не удалось подготовить окно к уходу в фон: {e}", "DEBUG")

    def _note_return_intent(self) -> None:
        """Окно сейчас вернут из фона: пусть память подтягивается до того, как Qt начнёт рисовать."""
        presence = getattr(self, "_window_presence", None)
        if presence is None:
            return
        try:
            presence.return_intent()
        except Exception as e:
            log(f"Не удалось подготовить окно к возврату из фона: {e}", "DEBUG")

    def showMinimized(self) -> None:  # noqa: N802 (Qt override)
        self._note_away_intent()
        if handle_minimize_request(
            self,
            minimize_to_tray_enabled=self._minimize_to_tray_enabled,
        ):
            return
        super().showMinimized()

    def _note_window_presence(self) -> None:
        """Отмечает, видно ли окно: это читают фоновые потоки, не трогая Qt."""
        try:
            shown = bool(self.isVisible()) and not bool(self.isMinimized())
        except Exception:
            return
        try:
            from core.runtime.presence import note_window_shown

            note_window_shown(shown)
        except Exception:
            pass
        try:
            # таймеры экрана и анимации идут по тому, что человек видит (ui.ui_activity)
            from ui.ui_activity import ui_activity

            ui_activity().note_window(shown)
        except Exception:
            pass

    def changeEvent(self, event):
        event_type = event.type()

        if event_type == QEvent.Type.ActivationChange:
            try:
                if not self.isActiveWindow():
                    self.release_input_interaction_states()
                else:
                    # Окно активировали — экран точно видят: снимаем паузу
                    # анимаций, даже если уведомление Windows потерялось.
                    frame_clock().resume_all()
            except Exception as e:
                log(f"Не удалось сбросить состояние ввода при смене активности окна: {e}", "DEBUG")

        if event_type == QEvent.Type.WindowStateChange:
            self._note_window_presence()
            geometry_runtime = self._get_window_geometry_runtime()
            if geometry_runtime is not None:
                geometry_runtime.on_window_state_change()

        super().changeEvent(event)

    def hideEvent(self, event):
        self._note_window_presence()
        try:
            self.release_input_interaction_states()
        except Exception as e:
            log(f"Не удалось сбросить состояние ввода при скрытии окна: {e}", "DEBUG")
        super().hideEvent(event)

    def moveEvent(self, event):
        super().moveEvent(event)
        geometry_runtime = self._get_window_geometry_runtime()
        if geometry_runtime is not None:
            geometry_runtime.on_geometry_changed()

    def resizeEvent(self, event):
        """Обновляем геометрию при изменении размера окна."""
        super().resizeEvent(event)
        try:
            reapply_sidebar_intent_on_resize(self)
        except Exception as e:
            log(f"Не удалось восстановить развёрнутый сайдбар после ресайза: {e}", "DEBUG")
        geometry_runtime = self._get_window_geometry_runtime()
        if geometry_runtime is not None:
            geometry_runtime.on_geometry_changed()

    def showEvent(self, event):
        """Первый показ окна."""
        super().showEvent(event)
        self._note_window_presence()
        self._register_screen_presence()

        startup_state = self._get_startup_state()
        if startup_state is not None and not startup_state.ttff_logged:
            startup_state.ttff_logged = True
            startup_state.ttff_ms = startup_elapsed_ms()
            emit_startup_metric("StartupTTFF", "first showEvent")
            install_filter = getattr(self, "installEventFilter", None)
            if callable(install_filter):
                self._first_paint_probe = _FirstPaintProbe()
                install_filter(self._first_paint_probe)

        geometry_runtime = self._get_window_geometry_runtime()
        if geometry_runtime is not None:
            geometry_runtime.apply_saved_maximized_state_if_needed()
            QTimer.singleShot(350, geometry_runtime.enable_persistence)

        QTimer.singleShot(0, self._refresh_titlebar_layout_after_show)
        QTimer.singleShot(120, self._refresh_titlebar_layout_after_show)

        notification_center = self._get_window_notification_center()
        if notification_center is not None:
            notification_center.schedule_startup_notification_queue(0)

    def _register_screen_presence(self) -> None:
        """Уведомления «сеанс заблокирован» и «дисплей выключен» — на текущий HWND.

        HWND у окна меняется, когда Qt пересоздаёт его (смена флагов окна),
        и подписка на старый перестаёт приходить. Поэтому сверяем при
        каждом показе, а подписываемся заново только на новый.
        """
        try:
            hwnd = int(self.winId())
        except Exception:
            return
        if self.__dict__.get("_screen_presence_hwnd") == hwnd:
            return
        if register_screen_presence_notifications(self):
            self._screen_presence_hwnd = hwnd

    def _refresh_titlebar_layout_after_show(self) -> None:
        try:
            refresh_titlebar_layout(self)
        except Exception as e:
            log(f"Не удалось обновить верхнюю панель после показа окна: {e}", "DEBUG")


def reapply_sidebar_intent_on_resize(window) -> None:
    from ui.navigation.sidebar_builder import (
        reapply_sidebar_intent_on_resize as _reapply_sidebar_intent_on_resize,
    )

    _reapply_sidebar_intent_on_resize(window)


def refresh_titlebar_layout(window) -> None:
    from ui.window_adapter import refresh_titlebar_layout as _refresh_titlebar_layout

    _refresh_titlebar_layout(window)
