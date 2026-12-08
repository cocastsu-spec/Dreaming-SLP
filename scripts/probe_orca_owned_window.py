"""Minimize only one verified Windows CI fixture window before Orca panel acts."""
import ctypes
from ctypes import wintypes
import sys
import time


def minimize_exact_window(pid, windows, owner, is_iconic, minimize, *, pause=time.sleep):
    """Fail closed on ambiguous windows or changed ownership."""
    if type(pid) is not int or pid < 1:
        return False
    matches = [window for window in windows() if owner(window) == pid]
    if len(matches) != 1:
        return False
    window, = matches
    if owner(window) != pid:
        return False
    if not is_iconic(window):
        if not minimize(window):
            return False
        for _ in range(30):
            if owner(window) != pid:
                return False
            if is_iconic(window):
                break
            pause(0.1)
    return owner(window) == pid and is_iconic(window)


def minimize_fixture_window(pid):
    if sys.platform != "win32":
        return False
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

    return minimize_exact_window(pid, windows, owner, user32.IsIconic,
                                 lambda window: user32.ShowWindowAsync(window, 6))
