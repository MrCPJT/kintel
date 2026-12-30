import logging

import pytest

from kintel import claims, collect, store


@pytest.fixture
def db(tmp_path, monkeypatch, caplog):
    caplog.set_level(logging.INFO)
    monkeypatch.setenv("KINTEL_HOME", str(tmp_path))
    return store.connect()


@pytest.fixture
def set_time(monkeypatch):
    def set_time(now):
        for module in (store, claims, collect):
            monkeypatch.setattr(module, "utc_now", lambda: now)

    return set_time
