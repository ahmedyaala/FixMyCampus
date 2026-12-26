import os
import sys

# Ensure the project root is importable when Vercel invokes api/index.py
_ROOT_DIR = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if _ROOT_DIR not in sys.path:
    sys.path.insert(0, _ROOT_DIR)

from app import app  # noqa: E402,F401
