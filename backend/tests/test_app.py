"""Smoke tests for the API shell."""

from app.main import app


def test_app_has_stageguard_title() -> None:
    assert app.title == "StageGuard API"
