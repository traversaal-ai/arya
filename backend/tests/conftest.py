"""backend/src holds flat modules (import config, import connectors), not a
package, so put it on sys.path for the tests. Run from backend/:
uv run pytest

Also the settings the tests run with, so a clean copy needs no .env.local.
They are set here, before any test imports api or agent, and win over the
developer's own: load_dotenv never overrides a variable that already exists.
So the tests cannot reach the database, document store or shop this machine
uses for real. The tests that do need a database use only
ARYA_TEST_DSN (and ARYA_TEST_SHOP_DSN for the demo shop), and skip without
them. The user in ARYA_TEST_DSN must be allowed to create tables."""

import datetime
import os
import pathlib
import sys
import types

import pytest

SRC = pathlib.Path(__file__).resolve().parent.parent / "src"
if str(SRC) not in sys.path:
    sys.path.insert(0, str(SRC))

# Port 1 answers nothing, so a test that forgets to stub a service fails
# straight away instead of using a real one.
os.environ.update({
    "DATABASE_URL": "postgresql://test:test@127.0.0.1:1/test",
    "QDRANT_URL": "http://127.0.0.1:1",
    "S3_ENDPOINT": "127.0.0.1:1",
    "S3_ACCESS_KEY": "test",
    "S3_SECRET_KEY": "test",
    # Empty means unset to tools.shop_dsn().
    "ARYA_SHOP_DSN": "",
})


@pytest.fixture
def freeze_now(monkeypatch):
    """freeze_now(module, "2027-01-15T12:00:00+00:00") makes that module's
    `datetime` read a fixed clock. For tests whose dates would otherwise
    pass, or whose answer depends on the season."""

    def freeze(module, iso: str) -> None:
        moment = datetime.datetime.fromisoformat(iso)

        class Date(datetime.date):
            @classmethod
            def today(cls):
                return cls(moment.year, moment.month, moment.day)

        class DateTime(datetime.datetime):
            @classmethod
            def now(cls, tz=None):
                return moment.astimezone(tz) if tz else moment.replace(tzinfo=None)

        monkeypatch.setattr(module, "datetime", types.SimpleNamespace(
            **{**vars(datetime), "date": Date, "datetime": DateTime}))

    return freeze
