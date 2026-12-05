import re
import unicodedata
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from difflib import SequenceMatcher

from sqlalchemy import select
from sqlalchemy.orm import Session, aliased

from app.models.sports import Fixture, OddsSnapshot, Team


@dataclass(frozen=True)
class FixtureMatch:
    fixture: Fixture | None
    status: str
    reason: str
    candidate_ids: tuple[str, ...] = ()


def normalize_team_name(value: str) -> str:
    decomposed = unicodedata.normalize("NFKD", value).encode("ascii", "ignore").decode("ascii")
    return " ".join(re.findall(r"[a-z0-9]+", decomposed.lower()))


# Designações de clube que os fornecedores acrescentam ou omitem ("Hull City AFC" vs "Hull City") e a
# conjunção de "Brighton & Hove Albion" vs "Brighton and Hove Albion". Só estes tokens são ignorados.
_IGNORED_TOKENS = {"fc", "afc", "and"}


def canonical_team_key(value: str) -> str:
    """Chave de comparação EXACTA: nome normalizado sem os tokens de _IGNORED_TOKENS."""
    tokens = [token for token in normalize_team_name(value).split() if token not in _IGNORED_TOKENS]
    return " ".join(tokens) or normalize_team_name(value)


def _as_utc(value: datetime) -> datetime:
    return value.replace(tzinfo=timezone.utc) if value.tzinfo is None else value.astimezone(timezone.utc)


class FixtureMatcher:
    """Auto-associa apenas IDs ou equipas exatas com hora próxima; fuzzy exige revisão."""

    def __init__(self, db: Session, time_tolerance: timedelta = timedelta(hours=3)):
        self.db = db
        self.time_tolerance = time_tolerance

    def match(self, event: dict) -> FixtureMatch:
        event_id = str(event.get("id") or "")
        if event_id:
            direct = self.db.scalars(select(Fixture).where(
                Fixture.provider == "the-odds-api",
                Fixture.provider_fixture_id == event_id,
            )).all()
            if len(direct) == 1:
                return FixtureMatch(direct[0], "matched", "provider_event_id")
            known = self.db.scalars(select(OddsSnapshot.fixture_id).where(
                OddsSnapshot.provider == "the-odds-api",
                OddsSnapshot.provider_event_id == event_id,
                OddsSnapshot.fixture_id.is_not(None),
            ).distinct()).all()
            if len(known) == 1:
                fixture = self.db.get(Fixture, known[0])
                if fixture is not None:
                    return FixtureMatch(fixture, "matched", "previous_provider_event_id")
            if len(known) > 1 or len(direct) > 1:
                return FixtureMatch(None, "ambiguous", "provider_event_id_not_unique")

        try:
            kickoff = datetime.fromisoformat(str(event.get("commence_time", "")).replace("Z", "+00:00"))
            kickoff = _as_utc(kickoff)
        except ValueError:
            return FixtureMatch(None, "unmatched", "invalid_kickoff")

        home_name = normalize_team_name(str(event.get("home_team") or ""))
        away_name = normalize_team_name(str(event.get("away_team") or ""))
        if not home_name or not away_name:
            return FixtureMatch(None, "unmatched", "missing_team_names")

        home_team = aliased(Team)
        away_team = aliased(Team)
        rows = self.db.execute(
            select(Fixture, home_team.name, home_team.short_name, away_team.name, away_team.short_name)
            .join(home_team, home_team.id == Fixture.home_team_id)
            .join(away_team, away_team.id == Fixture.away_team_id)
            .where(
                Fixture.kickoff_at >= kickoff - self.time_tolerance,
                Fixture.kickoff_at <= kickoff + self.time_tolerance,
            )
        ).all()

        exact = []
        approximate = []
        for fixture, home_full, home_short, away_full, away_short in rows:
            fixture_home_names = {normalize_team_name(name) for name in (home_full, home_short) if name}
            fixture_away_names = {normalize_team_name(name) for name in (away_full, away_short) if name}
            fixture_home_keys = {canonical_team_key(name) for name in (home_full, home_short) if name}
            fixture_away_keys = {canonical_team_key(name) for name in (away_full, away_short) if name}
            fixture_kickoff = _as_utc(fixture.kickoff_at)
            if abs(fixture_kickoff - kickoff) > self.time_tolerance:
                continue
            if (home_name in fixture_home_names and away_name in fixture_away_names) or (
                canonical_team_key(home_name) in fixture_home_keys and canonical_team_key(away_name) in fixture_away_keys
            ):
                exact.append(fixture)
                continue
            home_similarity = max((SequenceMatcher(None, home_name, name).ratio() for name in fixture_home_names), default=0)
            away_similarity = max((SequenceMatcher(None, away_name, name).ratio() for name in fixture_away_names), default=0)
            if home_similarity >= 0.94 and away_similarity >= 0.94:
                approximate.append(fixture)

        if len(exact) == 1:
            return FixtureMatch(exact[0], "matched", "exact_teams_and_kickoff")
        if len(exact) > 1:
            return FixtureMatch(None, "ambiguous", "multiple_exact_fixtures", tuple(str(item.id) for item in exact))
        if approximate:
            return FixtureMatch(None, "needs_review", "approximate_team_names",
                                tuple(str(item.id) for item in approximate))
        return FixtureMatch(None, "unmatched", "no_safe_fixture_match")
