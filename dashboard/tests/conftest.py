import sys
from pathlib import Path

import pytest

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE.parent))  # dashboard/ modules (no package on purpose, like mcp/*)
sys.path.insert(0, str(HERE))         # dash_testdata

import dash_testdata  # noqa: E402


@pytest.fixture
def var_dir(tmp_path):
    return dash_testdata.build_var(tmp_path)
