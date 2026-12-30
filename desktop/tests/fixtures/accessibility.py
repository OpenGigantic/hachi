"""Read and press what is in the windows of one app, as VoiceOver does.

Usage: accessibility.py <process id> trusted | text | close | minimize
       accessibility.py <process id> press <title of a link or button>
       accessibility.py <process id> menu <title of a menu item>

It only ever talks to that one process. The terminal needs the Accessibility permission, and
this never asks for it.
"""

from __future__ import annotations

import ctypes
import sys
from collections.abc import Iterator
from ctypes import byref, c_bool, c_char_p, c_int, c_long, c_uint32, c_void_p

FRAMEWORKS = "/System/Library/Frameworks/{0}.framework/{0}"
UTF8 = 0x08000100
MAX_DEPTH = 40

cf = ctypes.CDLL(FRAMEWORKS.format("CoreFoundation"))
ax = ctypes.CDLL(FRAMEWORKS.format("ApplicationServices"))
for function, result, arguments in (
    (cf.CFStringCreateWithCString, c_void_p, [c_void_p, c_char_p, c_uint32]),
    (cf.CFStringGetCString, c_bool, [c_void_p, c_char_p, c_long, c_uint32]),
    (cf.CFStringGetTypeID, c_long, []),
    (cf.CFArrayGetTypeID, c_long, []),
    (cf.CFGetTypeID, c_long, [c_void_p]),
    (cf.CFArrayGetCount, c_long, [c_void_p]),
    (cf.CFArrayGetValueAtIndex, c_void_p, [c_void_p, c_long]),
    (ax.AXIsProcessTrusted, c_bool, []),
    (ax.AXUIElementCreateApplication, c_void_p, [c_int]),
    (ax.AXUIElementCopyAttributeValue, c_int, [c_void_p, c_void_p, c_void_p]),
    (ax.AXUIElementSetAttributeValue, c_int, [c_void_p, c_void_p, c_void_p]),
    (ax.AXUIElementPerformAction, c_int, [c_void_p, c_void_p]),
):
    function.restype = result
    function.argtypes = arguments


def to_cf(text: str) -> int:
    return cf.CFStringCreateWithCString(None, text.encode(), UTF8)


def read(element: int, name: str) -> int | None:
    value = c_void_p()
    error = ax.AXUIElementCopyAttributeValue(element, to_cf(name), byref(value))
    return None if error else value.value


def read_text(element: int, name: str) -> str:
    value = read(element, name)
    if value is None or cf.CFGetTypeID(value) != cf.CFStringGetTypeID():
        return ""
    buffer = ctypes.create_string_buffer(100_000)
    cf.CFStringGetCString(value, buffer, len(buffer), UTF8)
    return buffer.value.decode()


def children(element: int) -> list[int]:
    found = read(element, "AXChildren")
    if found is None or cf.CFGetTypeID(found) != cf.CFArrayGetTypeID():
        return []
    return [cf.CFArrayGetValueAtIndex(found, i) for i in range(cf.CFArrayGetCount(found))]


def walk(element: int, depth: int = 0) -> Iterator[int]:
    yield element
    if depth < MAX_DEPTH:
        for child in children(element):
            yield from walk(child, depth + 1)


def names(element: int) -> list[str]:
    return [read_text(element, name) for name in ("AXTitle", "AXDescription", "AXValue")]


def is_called(element: int, title: str) -> bool:
    """Compare the names of an element, or the text inside it, as a link has."""
    texts = [name for item in (element, *children(element)) for name in names(item)]
    return title in texts


def press(elements: Iterator[int], roles: set[str], title: str) -> None:
    for element in elements:
        if read_text(element, "AXRole") in roles and is_called(element, title):
            sys.exit(ax.AXUIElementPerformAction(element, to_cf("AXPress")))
    sys.exit(f"Nothing is called {title!r}")


def main() -> None:
    pid, action, *more = sys.argv[1:]
    app = ax.AXUIElementCreateApplication(int(pid))
    windows = [child for child in children(app) if read_text(child, "AXRole") == "AXWindow"]
    if action == "trusted":
        sys.exit(not ax.AXIsProcessTrusted())
    if action == "text":
        found = [name for window in windows for item in walk(window) for name in names(item)]
        print("\n".join(filter(None, found)))
    elif action == "menu":
        bar = read(app, "AXMenuBar")
        press(walk(bar) if bar else iter(()), {"AXMenuItem"}, more[0])
    elif action == "press":
        items = (item for window in windows for item in walk(window))
        press(items, {"AXLink", "AXButton", "AXDisclosureTriangle"}, more[0])
    elif not windows:
        sys.exit("The app has no window")
    elif action == "close":
        button = read(windows[0], "AXCloseButton")
        sys.exit(ax.AXUIElementPerformAction(button, to_cf("AXPress")))
    elif action == "minimize":
        true = c_void_p.in_dll(cf, "kCFBooleanTrue")
        sys.exit(ax.AXUIElementSetAttributeValue(windows[0], to_cf("AXMinimized"), true))


main()
