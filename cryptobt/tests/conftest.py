import os

# joblib/loky cannot count physical cores under the sandbox and warns; pin it.
os.environ.setdefault("LOKY_MAX_CPU_COUNT", "1")

import pytest

from synthetic import make_bars, make_funding


@pytest.fixture
def synthetic_bars():
    return make_bars


@pytest.fixture
def synthetic_funding():
    return make_funding
