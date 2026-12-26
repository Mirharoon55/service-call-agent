import sys
from datetime import datetime
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parent.parent
sys.path[:0] = [str(ROOT), str(ROOT / "tests")]

from agent.business import Business  # noqa: E402
from agent.desk import Caller, Desk  # noqa: E402


class Clock:
    def __init__(self, zone):
        self.t = datetime(2027, 1, 4, 9, 30, tzinfo=zone)  # a Monday, office open

    def __call__(self):
        return self.t


@pytest.fixture
def business():
    return Business.load(ROOT / "business.toml")


@pytest.fixture
def clock(business):
    return Clock(business.zone)


@pytest.fixture
def desk(business, clock):
    return Desk(business, now=clock)


@pytest.fixture
def caller():
    return Caller("CA1", "+16145550142")
