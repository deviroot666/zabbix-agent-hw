import sys
from pathlib import Path

# append (not insert): the repo root holds a folder named "mcp" that must never shadow the SDK
sys.path.append(str(Path(__file__).resolve().parents[2]))
