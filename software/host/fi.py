"""python fi.py <command> ...  (python fi.py --help; README.md)"""
import sys

from mldsafi.cli import main

if __name__ == "__main__":
    # A garbled UART line holds U+FFFD; printed to a redirected stdout (cp1252 on Windows) it raised UnicodeEncodeError
    # and ended the run (2026-11-19). Replace what the console cannot encode instead.
    for stream in (sys.stdout, sys.stderr):
        if hasattr(stream, "reconfigure"):
            stream.reconfigure(errors="replace")
    sys.exit(main())
