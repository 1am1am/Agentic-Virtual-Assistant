"""Cho test import thang cac module cua worker (payload, sender, ...).

Chay: python -m pytest workers/facebook_crawler/tests   (moi truong .venv-bot, can Pillow)
"""

import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
