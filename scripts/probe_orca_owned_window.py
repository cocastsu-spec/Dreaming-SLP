"""Minimize only one verified Windows CI fixture window before Orca panel acts."""
import ctypes
from ctypes import wintypes
import sys
import time


def set_exact_window_state(pid, windows, owner, in_state, change, *, pause=time.sleep):
    """Return the exact handle only if owned before, during and after the action."""
    if type(pid) is not int or pid < 1:
        return None
    matches = [window for window in windows() if owner(window) == pid]
    if len(matches) != 1:
        return None
    window, = matches
    if owner(window) != pid:
        return None
    if not in_state(window):
        if not change(window):
            return None
        for _ in range(30):
            if owner(window) != pid:
                return None
            if in_state(window):
                break
            pause(0.1)
    return window if owner(window) == pid and in_state(window) else None


def minimize_exact_window(pid, windows, owner, is_iconic, minimize, *, pause=time.sleep):
    return set_exact_window_state(pid, windows, owner, is_iconic, minimize, pause=pause) is not None


def restore_fixture_window(pid):
    return _set_fixture_window(pid, restore=True)


def minimize_fixture_window(pid):
    return _set_fixture_window(pid, restore=False) is not None


def _set_fixture_window(pid, *, restore):

    if sys.platform != "win32":
        return None
    user32 = ctypes.WinDLL("user32", use_last_error=True)
    callback_t = ctypes.WINFUNCTYPE(wintypes.BOOL, wintypes.HWND, wintypes.LPARAM)
    user32.EnumWindows.argtypes = (callback_t, wintypes.LPARAM)
    user32.EnumWindows.restype = wintypes.BOOL
    user32.GetWindowThreadProcessId.argtypes = (wintypes.HWND, ctypes.POINTER(wintypes.DWORD))
    user32.GetWindowThreadProcessId.restype = wintypes.DWORD
    for func in (user32.IsWindowVisible,user32.IsIconic):
        func.argtypes = (wintypes.HWND,)
        func.restype = wintypes.BOOL
    user32.ShowWindowAsync.argtypes = (wintypes.HWND,wintypes.INT)
    user32.ShowWindowAsync.restype = wintypes.BOOL

    def windows():
        handles = []

        @callback_t
        def collect(window, _):
            if user32.IsWindowVisible(window) or user32.IsIconic(window):
                handles.append(window)
            return True

        return handles if user32.EnumWindows(collect, 0) else []

    def owner(window):
        process = wintypes.DWORD()
        return process.value if user32.GetWindowThreadProcessId(window, ctypes.byref(process)) else None

    def restored(window):
        return user32.IsWindowVisible(window) and not user32.IsIconic(window)

    return set_exact_window_state(pid, windows, owner, restored if restore else user32.IsIconic,
                                  lambda window: user32.ShowWindowAsync(window, 9 if restore else 6))
