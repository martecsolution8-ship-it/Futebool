import asyncio
from datetime import timedelta

import httpx
import pytest
from sqlalchemy import select

from app.core.config import get_settings
from app.models.sports import ApiUsage, Fixture, OddsSnapshot, Team
from app.services.fixture_matcher import FixtureMatcher
from app.services.odds_service import OddsApiError, OddsService
from test_strength_engine import _league


def test_sports_request_uses_server_secret_quota_headers_and_cache(db, monkeypatch):
    settings = get_settings()
    monkeypatch.setattr(settings, "the_odds_api_key", "test-secret")
    requests = []

    def handler(request):
        requests.append(request)
        return httpx.Response(
            200,
            headers={"x-requests-used": "73", "x-requests-last": "2", "x-requests-remaining": "427"},
            json=[{"key": "soccer_epl", "title": "EPL"}],
        )

    service = OddsService(db, transport=httpx.MockTransport(handler))
    first = asyncio.run(service.get_sports())
    second = asyncio.run(service.get_sports())

    assert first == second == [{"key": "soccer_epl", "title": "EPL"}]
    assert len(requests) == 1
    assert requests[0].headers["x-api-key"] == "test-secret"
    assert "test-secret" not in str(requests[0].url)
    usage = db.scalar(select(ApiUsage).where(ApiUsage.provider == "the-odds-api"))
    assert usage.credits_used == 2
    assert usage.credits_used_total == 73
    assert usage.credits_remaining == 427
    assert "test-secret" not in usage.endpoint


def test_market_discovery_uses_the_documented_event_endpoint(db, monkeypatch):
    settings = get_settings()
    monkeypatch.setattr(settings, "the_odds_api_key", "test-secret")
    requests = []

    def handler(request):
        requests.append(request)
        return httpx.Response(200, json={"id": "event-1", "bookmakers": [{
            "key": "book-a", "markets": [{"key": "h2h"}, {"key": "btts"}],
        }]})

    service = OddsService(db, transport=httpx.MockTransport(handler))
    response = asyncio.run(service.get_markets("soccer_epl", "event-1"))

    assert requests[0].url.path == "/v4/sports/soccer_epl/events/event-1/markets"
    assert requests[0].url.params["regions"] == settings.the_odds_api_regions
    assert service._available_markets(response) == {"h2h", "btts"}


def test_rate_limit_retries_and_forbidden_is_not_retried(db, monkeypatch):
    settings = get_settings()
    monkeypatch.setattr(settings, "the_odds_api_key", "test-secret")

    async def no_wait(_seconds):
        return None

    monkeypatch.setattr("app.services.odds_service.asyncio.sleep", no_wait)
    calls = []

    def retry_handler(request):
        calls.append(request)
        if len(calls) == 1:
            return httpx.Response(429, headers={"retry-after": "1"}, json={"message": "quota"})
        return httpx.Response(200, json=[])

    payload = asyncio.run(OddsService(db, transport=httpx.MockTransport(retry_handler)).get_sports())
    assert payload == []
    assert len(calls) == 2

    forbidden_calls = []

    def forbidden_handler(request):
        forbidden_calls.append(request)
        return httpx.Response(403, json={"message": "forbidden"})

    with pytest.raises(OddsApiError) as error:
        asyncio.run(OddsService(db, transport=httpx.MockTransport(forbidden_handler)).get_events("soccer_epl"))
    assert error.value.status_code == 403
    assert len(forbidden_calls) == 1


def test_fixture_matcher_requires_exact_teams_and_close_kickoff(db):
    fixtures = _league(db)
    fixture = fixtures[0]
    home = db.get(Team, fixture.home_team_id)
    away = db.get(Team, fixture.away_team_id)
    matcher = FixtureMatcher(db)

    exact = matcher.match({
        "id": "odds-event-1",
        "home_team": home.name,
        "away_team": away.name,
        "commence_time": (fixture.kickoff_at + timedelta(hours=2)).isoformat(),
    })
    wrong_time = matcher.match({
        "id": "odds-event-2",
        "home_team": home.name,
        "away_team": away.name,
        "commence_time": (fixture.kickoff_at + timedelta(days=1)).isoformat(),
    })

    assert exact.fixture.id == fixture.id
    assert exact.reason == "exact_teams_and_kickoff"
    assert wrong_time.fixture is None
    assert wrong_time.status == "unmatched"


def test_odds_snapshots_update_within_capture_bucket(db):
    fixture = _league(db)[0]
    home = db.get(Team, fixture.home_team_id)
    away = db.get(Team, fixture.away_team_id)
    event = {
        "id": "odds-event-3",
        "home_team": home.name,
        "away_team": away.name,
        "commence_time": fixture.kickoff_at.isoformat(),
        "bookmakers": [{"key": "book-a", "markets": [{"key": "h2h", "outcomes": [
            {"name": home.name, "price": 2.0},
            {"name": "Draw", "price": 3.4},
            {"name": away.name, "price": 4.1},
        ]}]}],
    }
    service = OddsService(db)

    first = service._store_events([event])
    second = service._store_events([event])
    snapshots = db.scalars(select(OddsSnapshot).where(OddsSnapshot.provider_event_id == "odds-event-3")).all()

    assert first == (1, 3)
    assert second == (1, 3)
    assert len(snapshots) == 3
    assert all(snapshot.fixture_id == fixture.id for snapshot in snapshots)

def test_fixture_matcher_ignores_only_club_designators_and_ampersand(db):
    from app.services.fixture_matcher import canonical_team_key
    assert canonical_team_key("Hull City AFC") == canonical_team_key("Hull City")
    assert canonical_team_key("Brighton & Hove Albion FC") == canonical_team_key("Brighton and Hove Albion")
    # equipas diferentes nunca se confundem
    assert canonical_team_key("Manchester City FC") != canonical_team_key("Manchester United FC")
    assert canonical_team_key("Sheffield United") != canonical_team_key("Sheffield Wednesday")

    fixture = _league(db)[0]
    home, away = db.get(Team, fixture.home_team_id), db.get(Team, fixture.away_team_id)
    home.name, home.short_name = f"{home.name} FC", None
    away.name, away.short_name = f"{away.name} AFC", None
    db.commit()
    plain = FixtureMatcher(db).match({
        "id": "x", "home_team": home.name.removesuffix(" FC"), "away_team": away.name.removesuffix(" AFC"),
        "commence_time": fixture.kickoff_at.isoformat(),
    })
    assert plain.fixture is not None and plain.fixture.id == fixture.id
