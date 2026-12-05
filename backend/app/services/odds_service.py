import asyncio
import hashlib
import json
import logging
from datetime import datetime, timedelta, timezone
from typing import Any

import httpx
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.core.config import get_settings
from app.models.sports import ApiCache, ApiUsage, FixtureStatus, OddsSnapshot, SyncRun, SyncStatus
from app.services.fixture_matcher import FixtureMatcher

logger = logging.getLogger(__name__)


class OddsApiError(RuntimeError):
    def __init__(self, status_code: int | None, message: str):
        super().__init__(message)
        self.status_code = status_code


def _safe_int(value: str | None) -> int | None:
    try:
        return int(value) if value is not None else None
    except (TypeError, ValueError):
        return None


def _line_parts(value: Any) -> tuple[float | None, str]:
    try:
        line = float(value)
    except (TypeError, ValueError):
        return None, ""
    return line, format(line, ".4f").rstrip("0").rstrip(".")


def _normalize_outcome(market: str, outcome_name: str, home_team: str, away_team: str, line: float | None) -> str:
    name = outcome_name.strip()
    folded = name.casefold()
    if market == "h2h":
        if folded == home_team.casefold():
            return "HOME"
        if folded == away_team.casefold():
            return "AWAY"
        if folded in {"draw", "tie"}:
            return "DRAW"
    if market == "btts":
        return "YES" if folded in {"yes", "y", "true"} else "NO" if folded in {"no", "n", "false"} else name.upper()
    if market in {"totals", "alternate_totals"} and line is not None:
        side = "OVER" if folded in {"over", "o"} else "UNDER" if folded in {"under", "u"} else ""
        if side:
            return f"{side}_{line:g}"
    return name.upper()


class OddsService:
    provider = "the-odds-api"
    base_url = "https://api.the-odds-api.com/v4"
    featured_markets = ("h2h", "totals")

    def __init__(self, db: Session, transport: httpx.AsyncBaseTransport | None = None):
        self.db = db
        self.settings = get_settings()
        self.transport = transport

    def _cache_key(self, path: str, params: dict[str, Any]) -> str:
        stable = json.dumps({"path": path, "params": params}, sort_keys=True, separators=(",", ":"))
        return "the-odds-api:" + hashlib.sha256(stable.encode()).hexdigest()

    def _record_usage(self, path: str, response: httpx.Response | None, error: str | None = None) -> None:
        used = _safe_int(response.headers.get("x-requests-last")) if response else None
        used_total = _safe_int(response.headers.get("x-requests-used")) if response else None
        remaining = _safe_int(response.headers.get("x-requests-remaining")) if response else None
        alert = remaining is not None and remaining <= self.settings.the_odds_api_quota_warning_remaining
        if alert:
            logger.warning("The Odds API quota is low: %s requests remain", remaining)
        self.db.add(ApiUsage(
            provider=self.provider,
            endpoint=path,
            request_at=datetime.now(timezone.utc),
            http_status=response.status_code if response else None,
            success=response is not None and response.is_success,
            response_bytes=len(response.content) if response else 0,
            error_message=(error or (
                f"The Odds API responded HTTP {response.status_code}"
                if response and not response.is_success else None
            )),
            credits_used=used,
            credits_used_total=used_total,
            credits_remaining=remaining,
            quota_alert=alert,
        ))
        self.db.commit()

    async def _request(
        self,
        path: str,
        params: dict[str, Any] | None = None,
        *,
        cache_seconds: int = 0,
    ) -> Any:
        if not self.settings.the_odds_api_key:
            raise OddsApiError(None, "THE_ODDS_API_KEY não está configurada")

        params = dict(params or {})
        cache_key = self._cache_key(path, params)
        now = datetime.now(timezone.utc)
        if cache_seconds:
            cached = self.db.scalar(select(ApiCache).where(
                ApiCache.cache_key == cache_key,
                ApiCache.expires_at > now,
            ))
            if cached is not None:
                return cached.payload

        url = f"{self.base_url}{path}"
        for attempt in range(3):
            try:
                async with httpx.AsyncClient(timeout=20.0, transport=self.transport) as client:
                    response = await client.get(url, params=params, headers={"x-api-key": self.settings.the_odds_api_key})
                self._record_usage(path, response)
            except httpx.HTTPError as exc:
                self._record_usage(path, None, f"{type(exc).__name__}: request failed")
                if attempt == 2:
                    raise OddsApiError(None, "Falha de rede ao consultar The Odds API") from exc
                await asyncio.sleep(0.5 * (2 ** attempt))
                continue

            if response.status_code == 429 or response.status_code >= 500:
                if attempt < 2:
                    retry_after = _safe_int(response.headers.get("retry-after")) or 0
                    await asyncio.sleep(min(max(retry_after, 0.5 * (2 ** attempt)), 8.0))
                    continue
            if response.status_code == 403:
                raise OddsApiError(403, "The Odds API recusou o pedido (credencial ou plano/quota)")
            if response.status_code == 429:
                raise OddsApiError(429, "The Odds API limitou o pedido; será tentado no próximo ciclo")
            if response.status_code >= 500:
                raise OddsApiError(response.status_code, f"The Odds API indisponível (HTTP {response.status_code})")
            if not response.is_success:
                raise OddsApiError(response.status_code, f"The Odds API rejeitou o pedido (HTTP {response.status_code})")
            try:
                payload = response.json()
            except ValueError as exc:
                raise OddsApiError(response.status_code, "The Odds API devolveu JSON inválido") from exc

            if cache_seconds:
                cache = self.db.scalar(select(ApiCache).where(ApiCache.cache_key == cache_key))
                if cache is None:
                    cache = ApiCache(cache_key=cache_key, payload=payload, expires_at=now + timedelta(seconds=cache_seconds))
                    self.db.add(cache)
                else:
                    cache.payload = payload
                    cache.expires_at = now + timedelta(seconds=cache_seconds)
                self.db.commit()
            return payload
        raise OddsApiError(None, "The Odds API não respondeu após as tentativas")

    async def get_sports(self, all_sports: bool = False) -> list[dict]:
        payload = await self._request("/sports", {"all": str(all_sports).lower()}, cache_seconds=3600)
        return payload if isinstance(payload, list) else []

    async def get_events(self, sport_key: str) -> list[dict]:
        payload = await self._request(f"/sports/{sport_key}/events", cache_seconds=900)
        return payload if isinstance(payload, list) else []

    async def get_markets(self, sport_key: str, event_id: str) -> dict:
        payload = await self._request(
            f"/sports/{sport_key}/events/{event_id}/markets",
            {"regions": self.settings.the_odds_api_regions, "dateFormat": "iso"},
            cache_seconds=3600,
        )
        return payload if isinstance(payload, dict) else {}

    async def get_odds(self, sport_key: str, markets: list[str] | None = None) -> list[dict]:
        payload = await self._request(
            f"/sports/{sport_key}/odds",
            {
                "regions": self.settings.the_odds_api_regions,
                "markets": ",".join(markets or self.featured_markets),
                "oddsFormat": "decimal",
                "dateFormat": "iso",
            },
            cache_seconds=300,
        )
        return payload if isinstance(payload, list) else []

    async def get_event_odds(self, sport_key: str, event_id: str, markets: list[str]) -> dict:
        payload = await self._request(
            f"/sports/{sport_key}/events/{event_id}/odds",
            {
                "regions": self.settings.the_odds_api_regions,
                "markets": ",".join(markets),
                "oddsFormat": "decimal",
                "dateFormat": "iso",
            },
            cache_seconds=300,
        )
        return payload if isinstance(payload, dict) else {}

    def _available_markets(self, event_payload: dict) -> set[str]:
        available: set[str] = set()
        for bookmaker in event_payload.get("bookmakers") or []:
            for market in bookmaker.get("markets") or []:
                key = market.get("key") or market.get("market_key")
                if key:
                    available.add(str(key))
        return available

    def _store_events(self, events: list[dict]) -> tuple[int, int]:
        matcher = FixtureMatcher(self.db)
        now = datetime.now(timezone.utc)
        captured_at = datetime.fromtimestamp(int(now.timestamp() // 300) * 300, timezone.utc)
        matched_count = 0
        stored_count = 0
        for event in events:
            event_id = str(event.get("id") or "")
            if not event_id:
                continue
            match = matcher.match(event)
            fixture = match.fixture
            if fixture:
                matched_count += 1
            try:
                kickoff = datetime.fromisoformat(str(event.get("commence_time", "")).replace("Z", "+00:00"))
                kickoff = kickoff.replace(tzinfo=timezone.utc) if kickoff.tzinfo is None else kickoff.astimezone(timezone.utc)
            except ValueError:
                kickoff = None

            for bookmaker in event.get("bookmakers") or []:
                bookmaker_key = str(bookmaker.get("key") or "")
                if not bookmaker_key:
                    continue
                for market_data in bookmaker.get("markets") or []:
                    market = str(market_data.get("key") or "")
                    if not market:
                        continue
                    for outcome in market_data.get("outcomes") or []:
                        try:
                            price = float(outcome.get("price"))
                        except (TypeError, ValueError):
                            continue
                        if not (price > 1.0 and price < float("inf")):
                            continue
                        line, line_key = _line_parts(outcome.get("point"))
                        selection = _normalize_outcome(
                            market, str(outcome.get("name") or ""),
                            str(event.get("home_team") or ""), str(event.get("away_team") or ""), line,
                        )
                        existing = self.db.scalar(select(OddsSnapshot).where(
                            OddsSnapshot.provider == self.provider,
                            OddsSnapshot.provider_event_id == event_id,
                            OddsSnapshot.bookmaker_key == bookmaker_key,
                            OddsSnapshot.market == market,
                            OddsSnapshot.selection == selection,
                            OddsSnapshot.line_key == line_key,
                            OddsSnapshot.captured_at == captured_at,
                        ))
                        opening = self.db.scalar(select(OddsSnapshot.id).where(
                            OddsSnapshot.provider == self.provider,
                            OddsSnapshot.provider_event_id == event_id,
                            OddsSnapshot.bookmaker_key == bookmaker_key,
                            OddsSnapshot.market == market,
                            OddsSnapshot.selection == selection,
                            OddsSnapshot.line_key == line_key,
                        ).limit(1)) is None
                        closing = kickoff is not None and timedelta(0) <= kickoff - now <= timedelta(minutes=10)
                        raw = {"event": event, "bookmaker": bookmaker_key, "market": market_data, "match_status": match.status,
                               "match_reason": match.reason, "candidates": match.candidate_ids}
                        if existing is None:
                            self.db.add(OddsSnapshot(
                                fixture_id=fixture.id if fixture else None,
                                provider=self.provider,
                                provider_event_id=event_id,
                                bookmaker_key=bookmaker_key,
                                market=market,
                                selection=selection,
                                line=line,
                                line_key=line_key,
                                price=price,
                                captured_at=captured_at,
                                is_opening=opening,
                                is_closing=closing,
                                raw_payload=raw,
                            ))
                        else:
                            existing.fixture_id = fixture.id if fixture else existing.fixture_id
                            existing.price = price
                            existing.is_closing = existing.is_closing or closing
                            existing.raw_payload = raw
                        stored_count += 1
            self.db.flush()
        self.db.commit()
        return matched_count, stored_count

    async def sync_sport(self, sport_key: str) -> SyncRun:
        run = SyncRun(provider=self.provider, operation="odds", status=SyncStatus.RUNNING,
                      metadata_json={"sport_key": sport_key})
        self.db.add(run)
        self.db.commit()
        try:
            configured = [market.strip() for market in self.settings.the_odds_api_markets.split(",") if market.strip()]
            markets = [market for market in configured if market in self.featured_markets]
            region_count = max(1, len([region for region in self.settings.the_odds_api_regions.split(",") if region.strip()]))
            estimated_featured_cost = len(markets) * region_count
            remaining = self.db.scalar(select(ApiUsage.credits_remaining).where(
                ApiUsage.provider == self.provider, ApiUsage.credits_remaining.is_not(None),
            ).order_by(ApiUsage.request_at.desc()).limit(1))
            if remaining is not None and remaining <= self.settings.the_odds_api_min_credits_reserve + estimated_featured_cost:
                run.status = SyncStatus.PARTIAL
                run.error_message = "Recolha interrompida para preservar a reserva mínima de créditos"
                run.metadata_json = {"sport_key": sport_key, "quota_remaining": remaining, "odds_stored": 0}
                run.completed_at = datetime.now(timezone.utc)
                self.db.commit()
                return run
            odds_events = await self.get_odds(sport_key, markets) if markets else []
            matched, stored = self._store_events(odds_events)
            event_markets_requested = 0
            event_market_checks = 0
            extra_markets = [market for market in configured if market not in self.featured_markets]
            if extra_markets:
                events = await self.get_events(sport_key)
                matcher = FixtureMatcher(self.db)
                candidates = []
                now = datetime.now(timezone.utc)
                for event in events:
                    result = matcher.match(event)
                    if result.fixture is None or result.fixture.status != FixtureStatus.SCHEDULED:
                        continue
                    kickoff = result.fixture.kickoff_at
                    kickoff = kickoff.replace(tzinfo=timezone.utc) if kickoff.tzinfo is None else kickoff.astimezone(timezone.utc)
                    if kickoff > now:
                        candidates.append((kickoff, event))
                candidates.sort(key=lambda item: item[0])
                max_event_requests = max(0, self.settings.the_odds_api_event_markets_per_sync)
                for _, event in candidates:
                    if event_market_checks >= max_event_requests:
                        break
                    remaining = self.db.scalar(select(ApiUsage.credits_remaining).where(
                        ApiUsage.provider == self.provider, ApiUsage.credits_remaining.is_not(None),
                    ).order_by(ApiUsage.request_at.desc()).limit(1))
                    discovery_reserve = region_count * (1 + len(extra_markets))
                    if remaining is not None and remaining <= self.settings.the_odds_api_min_credits_reserve + discovery_reserve:
                        logger.warning("The Odds API reserve reached; skipping event-specific markets")
                        break
                    event_id = str(event.get("id") or "")
                    if not event_id:
                        continue
                    event_market_checks += 1
                    try:
                        available = self._available_markets(await self.get_markets(sport_key, event_id))
                    except OddsApiError as exc:
                        if exc.status_code in (400, 404, 422):
                            logger.info("No current event markets for %s", event_id)
                            continue
                        raise
                    event_markets = [market for market in extra_markets if market in available]
                    if not event_markets:
                        continue
                    remaining = self.db.scalar(select(ApiUsage.credits_remaining).where(
                        ApiUsage.provider == self.provider, ApiUsage.credits_remaining.is_not(None),
                    ).order_by(ApiUsage.request_at.desc()).limit(1))
                    if remaining is not None and remaining <= self.settings.the_odds_api_min_credits_reserve + len(event_markets) * region_count:
                        logger.warning("The Odds API reserve reached; skipping event-specific odds")
                        break
                    event_odds = await self.get_event_odds(sport_key, event_id, event_markets)
                    event_matched, event_stored = self._store_events([event_odds])
                    matched += event_matched
                    stored += event_stored
                    event_markets_requested += 1
            run.records_received = len(odds_events) + event_markets_requested
            run.records_written = stored
            run.status = SyncStatus.SUCCESS
            run.metadata_json = {"sport_key": sport_key, "featured_markets": markets,
                                 "event_markets": extra_markets, "events_matched": matched,
                                 "event_market_checks": event_market_checks if extra_markets else 0,
                                 "event_specific_requests": event_markets_requested, "odds_stored": stored}
        except OddsApiError as exc:
            run.status = SyncStatus.FAILED
            run.error_message = str(exc)
            run.error_count = 1
        except Exception as exc:
            self.db.rollback()
            run = self.db.get(SyncRun, run.id)
            run.status = SyncStatus.FAILED
            run.error_message = f"{type(exc).__name__}: {exc}"[:2000]
            run.error_count = 1
        run.completed_at = datetime.now(timezone.utc)
        self.db.commit()
        return run

    async def sync_configured_sports(self) -> list[SyncRun]:
        if not self.settings.the_odds_api_key:
            logger.warning("Skipping The Odds API: THE_ODDS_API_KEY não configurada")
            return []
        sport_keys = [key.strip() for key in self.settings.the_odds_api_sports.split(",") if key.strip()]
        if not sport_keys:
            logger.warning("Skipping The Odds API: THE_ODDS_API_SPORTS não configurada")
            return []
        interval = timedelta(minutes=max(5, self.settings.the_odds_api_sync_interval_minutes))
        cutoff = datetime.now(timezone.utc) - interval
        runs: list[SyncRun] = []
        recent_runs = self.db.scalars(select(SyncRun).where(
            SyncRun.provider == self.provider,
            SyncRun.operation == "odds",
            SyncRun.status.in_((SyncStatus.SUCCESS, SyncStatus.PARTIAL)),
        ).order_by(SyncRun.started_at.desc())).all()
        last_by_sport = {}
        for item in recent_runs:
            sport = (item.metadata_json or {}).get("sport_key")
            if sport and sport not in last_by_sport:
                last_by_sport[sport] = item
        for sport_key in sport_keys:
            remaining = self.db.scalar(select(ApiUsage.credits_remaining).where(
                ApiUsage.provider == self.provider, ApiUsage.credits_remaining.is_not(None),
            ).order_by(ApiUsage.request_at.desc()).limit(1))
            if remaining is not None and remaining <= self.settings.the_odds_api_min_credits_reserve:
                logger.warning("The Odds API reserve reached; skipping remaining configured sports")
                break
            last = last_by_sport.get(sport_key)
            last_completed = last.completed_at if last else None
            if last_completed:
                last_completed = (last_completed.replace(tzinfo=timezone.utc) if last_completed.tzinfo is None
                                  else last_completed.astimezone(timezone.utc))
            if last_completed and last_completed > cutoff:
                continue
            runs.append(await self.sync_sport(sport_key))
        return runs