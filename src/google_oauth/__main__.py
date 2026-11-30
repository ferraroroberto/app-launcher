"""``python -m src.google_oauth``: the consent command."""

from __future__ import annotations

import sys

from .consent import main

# A redirected stream is cp1252 on Windows, where the status glyphs do not encode.
for _stream in (sys.stdout, sys.stderr):
    _reconfigure = getattr(_stream, "reconfigure", None)
    if callable(_reconfigure):
        _reconfigure(encoding="utf-8")

sys.exit(main())
