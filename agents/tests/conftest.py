import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "agents"))
# modules the orchestrator imports by name (no packages on purpose; see mcp/*/tests/conftest.py)
sys.path.insert(0, str(ROOT / "mcp" / "board"))
sys.path.insert(0, str(ROOT / "testapp"))
