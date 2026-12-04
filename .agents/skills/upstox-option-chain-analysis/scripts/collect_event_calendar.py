#!/usr/bin/env python3
"""Collect explicitly configured JSON event calendars into MongoDB.

Set MARKET_EVENT_FEEDS_JSON to a JSON array of {name, url} objects.
Each endpoint must return JSON events with title, scheduled_at,
source_timestamp and source_url. Only HTTP GET is used.
"""
from __future__ import annotations

import json
import os
import sys
from pathlib import Path

import requests

ROOT = Path(__file__).resolve().parents[4]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from algoai.cli.option_decision import _num  # noqa: F401 - ensure package import is valid
from . import _unused  # type: ignore  # noqa: F401
