import pytest
import pytest_asyncio

from src.db.connection import get_db_connection
from src.db.schema import init_db

@pytest.fixture(autouse=True)
def _incident_log_never_touches_the_real_file(tmp_path, monkeypatch):
    """No test may ever append to logs/incidents.jsonl.

    It happened twice: a handler test that forgot to stub report_incident wrote a
    text_extraction_empty line with a made-up message, and the 24/7 monitor read it
    as a real user incident.
    """
    from src.services import incident

    monkeypatch.setattr(incident, "INCIDENT_LOG", tmp_path / "incidents.jsonl")


@pytest_asyncio.fixture
async def test_db():
    """In-memory SQLite connection fixture with initialized schema."""
    async with get_db_connection(":memory:") as db:
        await init_db(db)
        yield db
