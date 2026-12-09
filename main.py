#!/usr/bin/env python3
"""
Compatibility entry point.

Prefer ``python -m local_vless_mgr`` (or the ``local-vless-mgr`` script);
this shim exists so ``python main.py`` keeps working from a source checkout.
"""

from __future__ import annotations

import sys
from pathlib import Path

SRC = Path(__file__).resolve().parent / "src"
if SRC.is_dir() and str(SRC) not in sys.path:
    sys.path.insert(0, str(SRC))

from local_vless_mgr.cli import main  # noqa: E402

if __name__ == "__main__":
    main()
