"""
Boot entry point: hands over to the supervisor at once.

MicroPython runs main.py from the filesystem, so in a firmware build this is
the one file outside the frozen image. Keeping it to one import and one call
keeps everything that decides behaviour inside the image and its hash; the
supervisor starts app and resets the board when it fails.
"""

import supervisor

supervisor.main()
