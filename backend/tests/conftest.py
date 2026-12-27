import os, tempfile
_d = tempfile.mkdtemp()
os.environ["DATABASE_URL"] = f"sqlite:///{_d}/test.db"
os.environ["DISABLE_SCHEDULER"] = "1"
os.environ["BATCH_SYNC"] = "1"
import pytest
from fastapi.testclient import TestClient


@pytest.fixture()
def client():
    from app.main import app
    from app.db import Base, engine
    Base.metadata.drop_all(engine)
    with TestClient(app) as c:       # lifespan: create_all + seed
        yield c


@pytest.fixture()
def api(client):
    class Api:
        def __init__(self, c): self.c = c
        def call(self, method, url, user, **kw):
            return self.c.request(method, url, headers={"X-User": user}, **kw)
        def get(self, url, user, **kw): return self.call("GET", url, user, **kw)
        def post(self, url, user, json=None): return self.call("POST", url, user, json=json)
        def put(self, url, user, json=None): return self.call("PUT", url, user, json=json)
        def delete(self, url, user): return self.call("DELETE", url, user)
    return Api(client)


@pytest.fixture()
def force_random(monkeypatch):
    def setter(v):
        monkeypatch.setattr("app.services.draw_rnd", lambda seed: v)
    return setter
