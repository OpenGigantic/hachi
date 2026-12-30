"""Move, close, hide, and raise an app's window through the accessibility interface of macOS."""

from __future__ import annotations

import contextlib
import ctypes
import re
import subprocess
from functools import cache

_FRAMEWORKS = "/System/Library/Frameworks"
_UTF8 = 0x08000100
_POINT_VALUE, _SIZE_VALUE = 1, 2


class _Point(ctypes.Structure):
    _fields_ = (("x", ctypes.c_double), ("y", ctypes.c_double))


class _Size(ctypes.Structure):
    _fields_ = (("width", ctypes.c_double), ("height", ctypes.c_double))


class _Rectangle(ctypes.Structure):
    _fields_ = (("origin", _Point), ("size", _Size))


class WindowError(RuntimeError):
    """The window isn't as the benchmark needs it."""


def may_control_windows() -> bool:
    """Say whether macOS lets this terminal control the windows of other apps."""
    trusted = _accessibility().AXIsProcessTrusted
    trusted.restype = ctypes.c_bool
    return bool(trusted())


def close_window(app: int) -> None:
    """Press the close button of the app's first window."""
    button = _read(_find_window(app), "AXCloseButton")
    _check(_accessibility().AXUIElementPerformAction(button, _text("AXPress")))


def hide_app(app: int) -> None:
    """Hide the app, as Command+H does."""
    _write(_open_app(app), "AXHidden", value=True)


def bring_to_front(app: int) -> None:
    """Show the app in front of the others. This takes the keyboard focus."""
    element = _open_app(app)
    _write(element, "AXHidden", value=False)
    _write(element, "AXFrontmost", value=True)


def find_front_app() -> int:
    """Return the process id of the app that has the keyboard focus.

    Raises:
        WindowError: If there is none.
    """
    answer = _run_lsappinfo("info", "-only", "pid", _run_lsappinfo("front"))
    # It answers `"pid"=677` for most apps, and with `pid = 677` in a longer text for others.
    found = re.search(r'pid"?\s*=\s*(\d+)', answer)
    if found is None:
        raise WindowError("No app has the keyboard focus. Unlock the screen first.")
    return int(found[1])


def step_aside(app: int, front: int) -> None:
    """Move the app's window to the lower right corner, and give the focus back to `front`.

    There, part of the window is likely to stay in view beside the one that you work in. That is
    enough for WebKit and Chrome to go on drawing all of the page.
    """
    window = _find_window(app)
    display = _graphics().CGMainDisplayID()
    screen = _graphics().CGDisplayBounds(display)
    size = _Size()
    _accessibility().AXValueGetValue(_read(window, "AXSize"), _SIZE_VALUE, ctypes.byref(size))
    corner = _Point(screen.size.width - size.width, screen.size.height - size.height)
    create = _accessibility().AXValueCreate
    create.restype = ctypes.c_void_p
    position = ctypes.c_void_p(create(_POINT_VALUE, ctypes.byref(corner)))
    _check(_accessibility().AXUIElementSetAttributeValue(window, _text("AXPosition"), position))
    # That app may have ended by now.
    with contextlib.suppress(WindowError):
        _write(_open_app(front), "AXFrontmost", value=True)


def _run_lsappinfo(*arguments: str) -> str:
    command = ["/usr/bin/lsappinfo", *arguments]
    return subprocess.run(command, capture_output=True, text=True, check=True).stdout.strip()


def _find_window(app: int) -> ctypes.c_void_p:
    windows = _read(_open_app(app), "AXWindows")
    if not _foundation().CFArrayGetCount(windows):
        raise WindowError("The app has no window.")
    return ctypes.c_void_p(_foundation().CFArrayGetValueAtIndex(windows, ctypes.c_long(0)))


def _open_app(app: int) -> ctypes.c_void_p:
    create = _accessibility().AXUIElementCreateApplication
    create.restype = ctypes.c_void_p
    return ctypes.c_void_p(create(ctypes.c_int(app)))


def _read(element: ctypes.c_void_p, attribute: str) -> ctypes.c_void_p:
    value = ctypes.c_void_p()
    copy = _accessibility().AXUIElementCopyAttributeValue
    _check(copy(element, _text(attribute), ctypes.byref(value)))
    return value


def _write(element: ctypes.c_void_p, attribute: str, *, value: bool) -> None:
    name = "kCFBooleanTrue" if value else "kCFBooleanFalse"
    constant = ctypes.c_void_p.in_dll(_foundation(), name)
    _check(_accessibility().AXUIElementSetAttributeValue(element, _text(attribute), constant))


def _text(text: str) -> ctypes.c_void_p:
    create = _foundation().CFStringCreateWithCString
    create.restype = ctypes.c_void_p
    return ctypes.c_void_p(create(None, text.encode(), ctypes.c_uint32(_UTF8)))


def _check(error: int) -> None:
    if error:
        raise WindowError(f"macOS refused to control the window (accessibility error {error})")


@cache
def _accessibility() -> ctypes.CDLL:
    return ctypes.CDLL(f"{_FRAMEWORKS}/ApplicationServices.framework/ApplicationServices")


@cache
def _graphics() -> ctypes.CDLL:
    library = ctypes.CDLL(f"{_FRAMEWORKS}/CoreGraphics.framework/CoreGraphics")
    library.CGDisplayBounds.restype = _Rectangle
    return library


@cache
def _foundation() -> ctypes.CDLL:
    library = ctypes.CDLL(f"{_FRAMEWORKS}/CoreFoundation.framework/CoreFoundation")
    library.CFArrayGetCount.restype = ctypes.c_long
    library.CFArrayGetValueAtIndex.restype = ctypes.c_void_p
    return library
