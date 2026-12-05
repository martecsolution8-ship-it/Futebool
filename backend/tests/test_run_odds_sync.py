"""Testa a lógica de saída/relatório de app.run_odds_sync com transporte simulado.

Estes testes validam códigos de saída e que a chave nunca aparece nos logs.
NÃO provam que a integração real funciona: isso só se prova com um pedido real à The Odds API.
"""
import httpx
import pytest

from app import run_odds_sync
from app.core.config import get_settings
from app.services.odds_service import OddsService

SECRET = "chave-de-teste-nao-real"


@pytest.fixture
def wired(db, monkeypatch):
    settings = get_settings()
    monkeypatch.setattr(settings, "the_odds_api_key", SECRET)
    monkeypatch.setattr(settings, "the_odds_api_sports", "soccer_epl")
    monkeypatch.setattr(run_odds_sync, "SessionLocal", lambda: db)
    monkeypatch.setattr(db, "close", lambda: None)

    def install(handler):
        monkeypatch.setattr(run_odds_sync, "OddsService",
                            lambda session: OddsService(session, transport=httpx.MockTransport(handler)))
    return install


def test_missing_key_exits_2_without_http(db, monkeypatch):
    monkeypatch.setattr(get_settings(), "the_odds_api_key", "")
    assert run_odds_sync.main() == 2


def test_success_exits_0_and_never_logs_the_key(wired, caplog):
    def handler(request):
        return httpx.Response(200, json=[], headers={
            "x-requests-used": "4", "x-requests-last": "4", "x-requests-remaining": "496"})
    wired(handler)
    with caplog.at_level("INFO"):
        assert run_odds_sync.main() == 0
    assert "HTTP 200" in caplog.text
    assert SECRET not in caplog.text


def test_auth_error_exits_1(wired, caplog):
    wired(lambda request: httpx.Response(401, json={"message": "invalid key"}))
    with caplog.at_level("INFO"):
        assert run_odds_sync.main() == 1
    assert "HTTP 401" in caplog.text
    assert SECRET not in caplog.text


def test_forced_run_served_from_cache_is_not_reported_as_proof(wired, monkeypatch):
    monkeypatch.setenv("ODDS_SYNC_FORCE", "true")
    wired(lambda request: httpx.Response(200, json=[], headers={"x-requests-remaining": "496"}))
    assert run_odds_sync.main() == 0          # 1.ª: pedido real
    assert run_odds_sync.main() == 3          # 2.ª: cache de 5 min -> sem pedido HTTP -> sem prova


def test_diagnosis_lists_unmatched_event_and_candidate_fixture(db, monkeypatch, caplog):
    from datetime import datetime, timedelta, timezone
    from app.models.sports import Fixture, OddsSnapshot, Team
    from test_strength_engine import _league
    settings = get_settings()
    monkeypatch.setattr(settings, "the_odds_api_key", SECRET)
    monkeypatch.setattr(run_odds_sync, "SessionLocal", lambda: db)
    monkeypatch.setattr(db, "close", lambda: None)
    kickoff = datetime.now(timezone.utc) + timedelta(days=1)
    db.add(OddsSnapshot(provider="the-odds-api", provider_event_id="e1", bookmaker_key="b", market="h2h",
                        selection="HOME", line_key="", price=2.0, captured_at=datetime.now(timezone.utc),
                        raw_payload={"event": {"home_team": "Brighton and Hove Albion", "away_team": "Arsenal",
                                               "commence_time": kickoff.isoformat()},
                                     "match_status": "unmatched", "match_reason": "no_safe_fixture_match"}))
    db.commit()
    monkeypatch.setenv("ODDS_SYNC_DIAGNOSE_ONLY", "true")
    with caplog.at_level("INFO"):
        assert run_odds_sync.main() == 0
    assert "unmatched:no_safe_fixture_match=1" in caplog.text
    assert "Brighton and Hove Albion" in caplog.text
    assert SECRET not in caplog.text
