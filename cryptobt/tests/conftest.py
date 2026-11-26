import pytest

from synthetic import make_bars, make_funding


@pytest.fixture
def synthetic_bars():
    return make_bars


@pytest.fixture
def synthetic_funding():
    return make_funding
