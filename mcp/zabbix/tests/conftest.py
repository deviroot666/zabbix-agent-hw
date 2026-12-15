import sys
from pathlib import Path

# server modules live one directory up (mcp/zabbix); there is no package on purpose,
# so the repo's mcp/ folder never shadows the installed "mcp" SDK.
sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
