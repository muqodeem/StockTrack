import os
import shutil
import sys
from datetime import date
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
os.environ["DATABASE_URL"] = "sqlite:///./test_stocktrack.db"
os.environ["AGENT_INTERVAL_MIN"] = "0"
# Tests never call a model: the deterministic rule parser stands in.
for k in ("OPENROUTER_API_KEY", "GROQ_API_KEY"):
    os.environ[k] = ""

from stocktrack.db import SessionLocal, engine  # noqa: E402
from stocktrack.seed import reset, seed  # noqa: E402

TODAY = date(2026, 12, 17)


@pytest.fixture
def today():
    return TODAY


DB_FILE = Path("test_stocktrack.db")
TEMPLATE = Path("test_stocktrack.template.db")


@pytest.fixture(scope="session", autouse=True)
def template():
    """Seed once; every test starts from a fresh copy of the seeded file."""
    reset(engine)
    with SessionLocal() as session:
        seed(session, TODAY)
        from stocktrack.agent.planner import scan
        scan(session, TODAY)
        session.commit()
    engine.dispose()
    shutil.copy(DB_FILE, TEMPLATE)
    yield
    engine.dispose()
    for f in (DB_FILE, TEMPLATE):
        f.unlink(missing_ok=True)


def fresh_db():
    engine.dispose()
    shutil.copy(TEMPLATE, DB_FILE)


@pytest.fixture
def s():
    fresh_db()
    session = SessionLocal()
    yield session
    session.close()


@pytest.fixture
def client(monkeypatch):
    import stocktrack.main as main
    monkeypatch.setattr(main, "today", lambda: TODAY)
    fresh_db()
    from fastapi.testclient import TestClient
    with TestClient(main.app) as c:
        yield c


def staff(facility: str, role: str = "storekeeper", name: str = "tester") -> dict:
    return {"X-Actor": name, "X-Role": role, "X-Facility": facility}


COORD = {"X-Actor": "coord", "X-Role": "coordinator"}
