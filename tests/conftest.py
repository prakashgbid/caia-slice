"""Pytest path shim — make `from app import ...` work from any cwd.

The DoD-gate CI invokes `pytest apps/caia-slice/tests` from the repo root;
the app's imports assume the app dir (parent of tests/) is on sys.path.
"""
import sys
from pathlib import Path

_APP_DIR = str(Path(__file__).resolve().parent.parent)
if _APP_DIR not in sys.path:
    sys.path.insert(0, _APP_DIR)
