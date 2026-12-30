"""Print the processes that draw the pages of the app whose process id is the first argument."""

import ctypes
import subprocess
import sys

find_responsible = ctypes.CDLL(None).responsibility_get_pid_responsible_for_pid
listing = subprocess.run(["ps", "-axo", "pid=,comm="], capture_output=True, text=True, check=True)
for line in listing.stdout.splitlines():
    pid, program = line.split(None, 1)
    is_page = program.endswith("com.apple.WebKit.WebContent")
    if is_page and find_responsible(int(pid)) == int(sys.argv[1]):
        print(pid)
