"""Use project-local optional serial dependency without changing the Fe environment."""
from pathlib import Path
import sys


def enable_local_dependencies():
    local = Path(__file__).resolve().parent / '.deps'
    if local.is_dir() and str(local) not in sys.path:
        sys.path.insert(0, str(local))
