#!/usr/bin/env python3
# SPDX-License-Identifier: GPL-3.0-or-later
"""Universal desktop GUI entry point for Clarion QY7 and QY8 map cards."""

from __future__ import annotations

import os
import sys

HERE = os.path.dirname(os.path.abspath(__file__))
if HERE not in sys.path:
    sys.path.insert(0, HERE)

import qy8_map_gui  # noqa: E402


if __name__ == "__main__":
    raise SystemExit(qy8_map_gui.main())
