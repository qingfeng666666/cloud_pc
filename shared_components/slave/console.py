"""Prevent classic Windows console text selection from pausing slave I/O."""
import os

def disable_quick_edit():
    if os.name != 'nt':return False
    try:
        import ctypes
        from ctypes import wintypes
        kernel=ctypes.WinDLL('kernel32',use_last_error=True)
        kernel.GetStdHandle.argtypes=[wintypes.DWORD];kernel.GetStdHandle.restype=wintypes.HANDLE
        kernel.GetConsoleMode.argtypes=[wintypes.HANDLE,ctypes.POINTER(wintypes.DWORD)]
        kernel.SetConsoleMode.argtypes=[wintypes.HANDLE,wintypes.DWORD]
        handle=kernel.GetStdHandle(wintypes.DWORD(-10).value)
        mode=wintypes.DWORD()
        if not kernel.GetConsoleMode(handle,ctypes.byref(mode)):return False
        return bool(kernel.SetConsoleMode(handle,(mode.value|0x0080)&~0x0040))
    except (AttributeError,OSError):return False
