"""Source entry point; preserves the existing module and data layout."""
from pathlib import Path
import sys

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
from mcp_gradient import mcp

if __name__ == '__main__':
    mcp.run()
