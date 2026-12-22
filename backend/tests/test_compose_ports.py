"""Most services behind Arya have no password of their own, so compose must
not publish them to the network. Only what a browser connects to is open."""

import pathlib
import re

import pytest

COMPOSE = pathlib.Path(__file__).resolve().parents[2] / "docker-compose.yml"
OPEN = {"7880", "7881", "50000-50100", "8000"}


@pytest.mark.skipif(not COMPOSE.is_file(), reason="only backend/ is mounted")
def test_only_browser_facing_ports_leave_the_machine():
    published = re.findall(r'^\s+- "([\d.:-]+)(?:/udp)?"', COMPOSE.read_text(), re.M)
    assert len(published) >= 10
    for spec in published:
        if not spec.startswith("127.0.0.1:"):
            assert spec.split(":")[0] in OPEN, f"{spec} is open to the network"
