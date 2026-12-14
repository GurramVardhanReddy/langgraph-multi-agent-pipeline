import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))
from make_data import make  # noqa: E402


@pytest.fixture(scope="session")
def df():
    return make(n=3000, seed=1)
