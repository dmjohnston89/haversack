import pytest


@pytest.fixture(autouse=True)
def _clean_config_env(monkeypatch):
    monkeypatch.delenv("HAVERSACK_CONFIG", raising=False)
