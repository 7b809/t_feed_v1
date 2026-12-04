#!/usr/bin/env python3
"""Fetch and immutably archive one Upstox index option-chain snapshot."""
from __future__ import annotations

import argparse
from datetime import datetime, timezone
import os
from pathlib import Path
import sys

ROOT = Path(__file__).resolve().parents[4]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from algoai.cli.option_decision import _num  # noqa: F401
