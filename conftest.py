"""Keep pytest state separate for Windows logins sharing a user profile."""

import os
from pathlib import Path

if os.name == "nt":
    root = Path(__file__).resolve().parent / f".pytest-run-{os.getlogin()}"
    root.mkdir(mode=0o700, exist_ok=True)
    os.environ.setdefault("PYTEST_DEBUG_TEMPROOT", str(root))
    os.environ["VOXCART_PYTEST_CACHE"] = str(root / "cache")
else:
    os.environ["VOXCART_PYTEST_CACHE"] = ".pytest_cache"
