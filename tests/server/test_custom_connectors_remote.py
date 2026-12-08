"""[custom] OAuth callback via a public URL and opt-in connector auto-sync."""

from __future__ import annotations

import threading
from datetime import datetime
from typing import Iterator, Optional
from urllib.parse import parse_qs, urlparse

import pytest

from openjarvis.connectors._stubs import BaseConnector, Document, SyncStatus


@pytest.fixture(autouse=True)
def _no_embedder(monkeypatch):
    monkeypatch.setattr(
        "openjarvis.connectors.embeddings.OllamaEmbedder.is_available",
        lambda self: False,
    )


@pytest.fixture
def router_and_client():
    try:
        from fastapi import FastAPI
        from fastapi.testclient import TestClient
    except ImportError:
        pytest.skip("fastapi not installed")
    from openjarvis.server.connectors_router import create_connectors_router

    app = FastAPI()
    router = create_connectors_router()
    app.include_router(router)
    return router, TestClient(app)


def _redirect_uri(client, connector_id: str) -> str:
    resp = client.get(
        f"/v1/connectors/{connector_id}/oauth/start", follow_redirects=False
    )
    assert resp.status_code in (302, 307), resp.text
    query = parse_qs(urlparse(resp.headers["location"]).query)
    return query["redirect_uri"][0]


@pytest.fixture
def google_client_env(monkeypatch):
    monkeypatch.setenv("OPENJARVIS_GOOGLE_CLIENT_ID", "id.apps.googleusercontent.com")
    monkeypatch.setenv("OPENJARVIS_GOOGLE_CLIENT_SECRET", "secret")


def test_oauth_redirect_uses_public_url(
    router_and_client, google_client_env, monkeypatch
):
    _, client = router_and_client
    monkeypatch.setenv("OPENJARVIS_PUBLIC_URL", "https://macmini.example.ts.net/")
    assert _redirect_uri(client, "gcalendar") == (
        "https://macmini.example.ts.net/v1/connectors/gcalendar/oauth/callback"
    )


def test_oauth_redirect_defaults_to_request_base(
    router_and_client, google_client_env, monkeypatch
):
    _, client = router_and_client
    monkeypatch.delenv("OPENJARVIS_PUBLIC_URL", raising=False)
    assert _redirect_uri(client, "gcalendar") == (
        "http://testserver/v1/connectors/gcalendar/oauth/callback"
    )


def test_google_scopes_are_read_only():
    from openjarvis.connectors.oauth import GOOGLE_ALL_SCOPES

    assert "https://www.googleapis.com/auth/gmail.readonly" in GOOGLE_ALL_SCOPES
    assert "https://www.googleapis.com/auth/calendar.readonly" in GOOGLE_ALL_SCOPES
    # events only (two-step add); never full calendar or mail modify
    assert "https://www.googleapis.com/auth/calendar.events" in GOOGLE_ALL_SCOPES
    assert not any(s.endswith(("gmail.modify", "/calendar")) for s in GOOGLE_ALL_SCOPES)


def _write_settings(tmp_path, monkeypatch, text: Optional[str]):
    monkeypatch.setenv("OPENJARVIS_HOME", str(tmp_path))
    if text is not None:
        (tmp_path / "auto-sync.toml").write_text(text, encoding="utf-8")


def test_auto_sync_disabled_without_file(tmp_path, monkeypatch):
    from openjarvis.server.connectors_router import load_auto_sync_settings

    _write_settings(tmp_path, monkeypatch, None)
    assert load_auto_sync_settings() is None


def test_auto_sync_settings_parsed(tmp_path, monkeypatch):
    from openjarvis.server.connectors_router import load_auto_sync_settings

    _write_settings(
        tmp_path,
        monkeypatch,
        'interval_minutes = 15\nconnectors = ["gcalendar", "gmail"]\n',
    )
    assert load_auto_sync_settings() == (900.0, ("gcalendar", "gmail"))


@pytest.mark.parametrize(
    "text",
    ["connectors = []\n", 'interval_minutes = 0\nconnectors = ["gmail"]\n', "x = ["],
)
def test_auto_sync_disabled_when_empty_or_invalid(tmp_path, monkeypatch, text):
    from openjarvis.server.connectors_router import load_auto_sync_settings

    _write_settings(tmp_path, monkeypatch, text)
    assert load_auto_sync_settings() is None


def test_auto_sync_only_syncs_allowlisted_connected(router_and_client, monkeypatch):
    from openjarvis.core.registry import ConnectorRegistry
    from openjarvis.server import connectors_router as cr

    synced: dict[str, threading.Event] = {}

    def make(cid: str, connected: bool):
        synced[cid] = threading.Event()

        class _Fake(BaseConnector):
            connector_id = cid
            display_name = cid
            auth_type = "local"

            def is_connected(self) -> bool:
                return connected

            def disconnect(self) -> None:
                pass

            def sync(
                self,
                *,
                since: Optional[datetime] = None,
                cursor: Optional[str] = None,
            ) -> Iterator[Document]:
                synced[cid].set()
                return iter(())

            def sync_status(self) -> SyncStatus:
                return SyncStatus()

        ConnectorRegistry.register_value(cid, _Fake)

    # Registry state is restored by the autouse fixture in tests/conftest.py.
    monkeypatch.setattr(cr, "_ensure_connectors_registered", lambda: None)
    make("fake_listed", True)
    make("fake_offline", False)
    make("fake_unlisted", True)

    router, _ = router_and_client
    router.auto_sync_once(("fake_listed", "fake_offline", "missing_connector"))

    assert synced["fake_listed"].wait(5)
    assert not synced["fake_offline"].is_set()
    assert not synced["fake_unlisted"].is_set()
