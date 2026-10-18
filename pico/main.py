"""
Boot entry point: hands over to app at once.

MicroPython runs main.py from the filesystem, so in a firmware build this is
the one file outside the frozen image. Keeping it to a single import keeps
everything that decides behaviour inside the image and its hash.
"""

import app
