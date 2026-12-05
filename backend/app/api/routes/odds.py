import re
import uuid
from datetime import datetime, timezone

from fastapi import APIRouter, Body, Depends, HTTPException, Query
from sqlalchemy import func, select
from sqlalchemy.orm import Session

from app.api.dependencies import require_roles
from app.core.config import get_settings
from app.db.session import get_db
from app.models.intelligence import Prediction, PredictionStatus
from app.models.sports import ApiUsage, Fixture, OddsSnapshot, SyncRun, SyncStatus
from app.models.user import UserRole
from app.services.odds_service import OddsApiError, OddsService

router = APIRouter(prefix="/odds", tags=["odds"])
ADMIN_ROLES = (UserRole.ADMIN, UserRole.SUPERADMIN)
ANALYST_ROLES = (*ADMIN_ROLES, UserRole.ANALYST)


def _validate_sport_key(sport_key: str) -> str:
    if not re.fullmatch(r"[a-zA-Z0-9_]+", sport_key):
        raise HTTPException(status_code=400, detail="Invalid sport key")
    return sport_key


def _validate_event_id(event_id: str) -> str:
    if not re.fullmatch(r"[a-zA-Z0-9_-]+", event_id):
        raise HTTPException(status_code=400, detail="Invalid event id")
    return event_id


@router.get("/admin/status")
def odds_admin_status(
    db: Session = Depends(get_db),
    _: object = Depends(require_roles(*ANALYST_ROLES)),
):
    settings = get_settings()
    last_request = db.scalar(select(ApiUsage).where(ApiUsage.provider == "the-odds-api")
                              .order_by(ApiUsage.request_at.desc()).limit(1))
    last_sync = db.scalar(select(SyncRun).where(SyncRun.provider == "the-odds-api", SyncRun.operation == "odds")
                          .order_by(SyncRun.started_at.desc()).limit(1))
    today = datetime.now(timezone.utc).replace(hour=0, minute=0, second=0, microsecond=0)
    daily_usage = db.scalar(select(func.sum(ApiUsage.credits_used)).where(
        ApiUsage.provider == "the-odds-api", ApiUsage.request_at >= today,
    )) or 0
    stored = db.scalar(select(func.count(OddsSnapshot.id))) or 0
    matched = db.scalar(select(func.count(func.distinct(OddsSnapshot.fixture_id))).where(
        OddsSnapshot.fixture_id.is_not(None),
    )) or 0
    unmatched = db.scalar(select(func.count(func.distinct(OddsSnapshot.provider_event_id))).where(
        OddsSnapshot.fixture_id.is_(None),
    )) or 0
    odds_block_reasons = {"ODDS_INDISPONIVEIS", "EDGE_ABAIXO_MINIMO", "EV_ABAIXO_MINIMO"}
    blocked_predictions = sum(
        1 for prediction in db.scalars(select(Prediction).where(Prediction.status == PredictionStatus.PENDING)).all()
        if (prediction.rationale or {}).get("pick_block") in odds_block_reasons
    )
    errors = [{"status": run.status.value, "sport_key": (run.metadata_json or {}).get("sport_key"),
               "error": run.error_message, "started_at": run.started_at}
              for run in db.scalars(select(SyncRun).where(
                  SyncRun.provider == "the-odds-api", SyncRun.status == SyncStatus.FAILED,
              ).order_by(SyncRun.started_at.desc()).limit(10)).all()]
    return {
        "configured": bool(settings.the_odds_api_key),
        "sports": [key.strip() for key in settings.the_odds_api_sports.split(",") if key.strip()],
        "last_request": None if last_request is None else {
            "at": last_request.request_at,
            "status": last_request.http_status,
            "credits_used": last_request.credits_used,
            "credits_used_total": last_request.credits_used_total,
            "credits_remaining": last_request.credits_remaining,
            "quota_alert": last_request.quota_alert,
        },
        "daily_credits_used": daily_usage,
        "last_sync": None if last_sync is None else {
            "status": last_sync.status.value,
            "started_at": last_sync.started_at,
            "completed_at": last_sync.completed_at,
            "events_received": last_sync.records_received,
            "odds_stored": last_sync.records_written,
            "events_matched": (last_sync.metadata_json or {}).get("events_matched", 0),
        },
        "stored_snapshots": stored,
        "matched_fixtures": matched,
        "unmatched_events": unmatched,
        "predictions_blocked_by_odds_or_value": blocked_predictions,
        "errors": errors,
    }


@router.get("/admin/sports")
async def list_odds_sports(
    all_sports: bool = False,
    db: Session = Depends(get_db),
    _: object = Depends(require_roles(*ADMIN_ROLES)),
):
    try:
        return await OddsService(db).get_sports(all_sports)
    except OddsApiError as exc:
        raise HTTPException(status_code=502, detail=str(exc)) from exc


@router.get("/admin/sports/{sport_key}/events")
async def list_odds_events(
    sport_key: str,
    db: Session = Depends(get_db),
    _: object = Depends(require_roles(*ADMIN_ROLES)),
):
    try:
        return await OddsService(db).get_events(_validate_sport_key(sport_key))
    except OddsApiError as exc:
        raise HTTPException(status_code=502, detail=str(exc)) from exc


@router.get("/admin/sports/{sport_key}/events/{event_id}/markets")
async def list_odds_markets(
    sport_key: str,
    event_id: str,
    db: Session = Depends(get_db),
    _: object = Depends(require_roles(*ADMIN_ROLES)),
):
    try:
        return await OddsService(db).get_markets(_validate_sport_key(sport_key), _validate_event_id(event_id))
    except OddsApiError as exc:
        raise HTTPException(status_code=502, detail=str(exc)) from exc


@router.post("/admin/sync/{sport_key}", status_code=202)
async def sync_odds(
    sport_key: str,
    db: Session = Depends(get_db),
    _: object = Depends(require_roles(*ADMIN_ROLES)),
):
    run = await OddsService(db).sync_sport(_validate_sport_key(sport_key))
    if run.status == SyncStatus.FAILED:
        raise HTTPException(status_code=502, detail=run.error_message)
    return run


@router.get("/admin/unmatched")
def unmatched_odds(
    limit: int = Query(default=100, ge=1, le=500),
    db: Session = Depends(get_db),
    _: object = Depends(require_roles(*ANALYST_ROLES)),
):
    rows = db.scalars(select(OddsSnapshot).where(
        OddsSnapshot.provider == "the-odds-api", OddsSnapshot.fixture_id.is_(None),
    )
                      .order_by(OddsSnapshot.captured_at.desc()).limit(limit * 20)).all()
    events: dict[str, dict] = {}
    for row in rows:
        if row.provider_event_id in events:
            continue
        raw = row.raw_payload or {}
        event = raw.get("event") or {}
        events[row.provider_event_id] = {
            "provider_event_id": row.provider_event_id,
            "home_team": event.get("home_team"),
            "away_team": event.get("away_team"),
            "commence_time": event.get("commence_time"),
            "match_status": raw.get("match_status"),
            "match_reason": raw.get("match_reason"),
            "candidate_fixture_ids": raw.get("candidates", []),
        }
        if len(events) >= limit:
            break
    return list(events.values())


@router.get("/admin/movements")
def odds_movements(
    fixture_id: uuid.UUID | None = None,
    limit: int = Query(default=100, ge=1, le=500),
    db: Session = Depends(get_db),
    _: object = Depends(require_roles(*ANALYST_ROLES)),
):
    query = select(OddsSnapshot).where(OddsSnapshot.provider == "the-odds-api")
    if fixture_id:
        query = query.where(OddsSnapshot.fixture_id == fixture_id)
    snapshots = db.scalars(query.order_by(OddsSnapshot.captured_at.desc()).limit(min(limit * 50, 10000))).all()
    grouped: dict[tuple, list[OddsSnapshot]] = {}
    for snapshot in snapshots:
        key = (snapshot.fixture_id, snapshot.provider_event_id, snapshot.bookmaker_key,
               snapshot.market, snapshot.selection, snapshot.line_key)
        grouped.setdefault(key, []).append(snapshot)

    movements = []
    for key, rows in grouped.items():
        rows.sort(key=lambda item: item.captured_at, reverse=True)
        if len(rows) < 2 or rows[0].price == rows[1].price:
            continue
        current, previous = rows[0], rows[1]
        movements.append({
            "fixture_id": key[0],
            "provider_event_id": key[1],
            "bookmaker_key": key[2],
            "market": key[3],
            "selection": key[4],
            "line": current.line,
            "previous_price": previous.price,
            "current_price": current.price,
            "change_pct": (current.price / previous.price - 1.0) * 100.0,
            "captured_at": current.captured_at,
        })
    movements.sort(key=lambda item: item["captured_at"], reverse=True)
    return movements[:limit]


@router.post("/admin/match/{provider_event_id}")
def manually_match_event(
    provider_event_id: str,
    fixture_id: uuid.UUID = Body(..., embed=True),
    db: Session = Depends(get_db),
    _: object = Depends(require_roles(*ADMIN_ROLES)),
):
    fixture = db.get(Fixture, fixture_id)
    if fixture is None:
        raise HTTPException(status_code=404, detail="Fixture not found")
    rows = db.scalars(select(OddsSnapshot).where(
        OddsSnapshot.provider == "the-odds-api",
        OddsSnapshot.provider_event_id == provider_event_id,
    )).all()
    if not rows:
        raise HTTPException(status_code=404, detail="Odds event not found")
    existing_fixtures = {row.fixture_id for row in rows if row.fixture_id is not None}
    if existing_fixtures and existing_fixtures != {fixture_id}:
        raise HTTPException(status_code=409, detail="Event is already matched to another fixture")
    for row in rows:
        row.fixture_id = fixture_id
    db.commit()
    return {"provider_event_id": provider_event_id, "fixture_id": fixture_id, "matched_snapshots": len(rows)}