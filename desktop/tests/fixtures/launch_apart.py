"""Become the program in the first argument, as if it had been opened from Finder.

macOS counts the processes of a page to the app that is responsible for the window's process.
That is the terminal for a program started there, unless the starter gives it up as here. A
test can then tell the page's process apart from those of all other windows.
"""

import ctypes
import os
import sys

REPLACE_THIS_PROCESS = 0x40

system = ctypes.CDLL(None)
options = ctypes.c_void_p()
program = sys.argv[1].encode()
variables = [f"{name}={value}".encode() for name, value in os.environ.items()]
system.posix_spawnattr_init(ctypes.byref(options))
system.posix_spawnattr_setflags(ctypes.byref(options), ctypes.c_short(REPLACE_THIS_PROCESS))
system.responsibility_spawnattrs_setdisclaim(ctypes.byref(options), 1)
error = system.posix_spawn(
    None,
    program,
    None,
    ctypes.byref(options),
    (ctypes.c_char_p * 2)(program, None),
    (ctypes.c_char_p * (len(variables) + 1))(*variables, None),
)
sys.exit(f"The program could not be started: {os.strerror(error)}")
