"""Unit tests are offline by contract: never load the project's real .env."""

import pytest

import deal_prep.config as config


@pytest.fixture(autouse=True)
def _no_dotenv(monkeypatch):
    monkeypatch.setattr(config, "load_dotenv", lambda *a, **k: False)
