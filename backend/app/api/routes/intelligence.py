import uuid
from datetime import datetime, timedelta, timezone

from fastapi import APIRouter, Depends, HTTPException, Query, status
from sqlalchemy import func, select
from sqlalchemy.orm import Session

from app.api.dependencies import require_roles
from app.core.config import get_settings
from app.db.fingerprint import database_fingerprint
from app.db.session import get_db
from app.intelligence.engine import IntelligenceEngine
from app.models.intelligence import BacktestRun, EngineRun, EngineRunStatus, EvaluationMetric, ModelVersion, Prediction, PredictionStatus
from app.models.sports import Competition, Fixture, FixtureStatus, OddsSnapshot, SyncRun, SyncStatus, Team
from app.models.user import UserRole
from intelligence.evaluation import SettledPick, evaluate
from intelligence.diagnosis import diagnose_picks
from intelligence.markets import NO_PICK_MESSAGE, REFUSAL_MESSAGES, analysis_eligibility, evaluation_state, market_label, selection_label
from intelligence.picks import dedupe_matches, summarize_settled
from intelligence.value import assess_best_market_offer, classify_published_offer, summarize_betting_value

router = APIRouter(prefix="/intelligence", tags=["intelligence"])

# Filtro feito na base de dados: evita carregar para a memória todos os palpites não publicados.
PUBLISHED = Prediction.rationale["published_pick"].as_boolean().is_(True)


def _aware(value: datetime | None) -> datetime | None:
    if value is None:
        return None
    return value if value.tzinfo else value.replace(tzinfo=timezone.utc)


def _prediction_dict(p: Prediction) -> dict:
    """Palpite/estimativa para o frontend, com rótulos já em português."""
    return {
        "id": p.id, "fixture_id": p.fixture_id, "model_version_id": p.model_version_id,
        "market": p.market, "selection": p.selection,
        "market_label": market_label(p.market), "selection_label": selection_label(p.market, p.selection),
        "probability": p.probability, "confidence": p.confidence, "data_quality": p.data_quality,
        "status": p.status, "actual_outcome": p.actual_outcome, "is_correct": p.is_correct,
        "generated_at": p.generated_at, "settled_at": p.settled_at,
        "is_official_pick": bool((p.rationale or {}).get("published_pick")),
        "rationale": p.rationale or {},
    }


def _verified_prediction_dicts(db: Session, rows: list[tuple[Prediction, Fixture]], now: datetime | None = None) -> list[dict]:
    if not rows:
        return []
    settings = get_settings()
    now = now or datetime.now(timezone.utc)
    cutoff = now - timedelta(minutes=settings.the_odds_api_max_odds_age_minutes)
    snapshots_by_fixture: dict[uuid.UUID, list[OddsSnapshot]] = {}
    fixture_ids = {fixture.id for _, fixture in rows}
    for snapshot in db.scalars(select(OddsSnapshot).where(
        OddsSnapshot.fixture_id.in_(fixture_ids), OddsSnapshot.captured_at >= cutoff,
    )).all():
        snapshots_by_fixture.setdefault(snapshot.fixture_id, []).append(snapshot)

    result = []
    for prediction, fixture in rows:
        is_future_pending = (
            prediction.status == PredictionStatus.PENDING
            and fixture.status == FixtureStatus.SCHEDULED
            and _aware(fixture.kickoff_at) > now
        )
        odds_check = None
        if is_future_pending:
            offer = assess_best_market_offer(
                prediction.probability, prediction.market, prediction.selection,
                snapshots_by_fixture.get(fixture.id, []), now,
                settings.the_odds_api_max_odds_age_minutes * 60,
                settings.intelligence_pick_min_edge, settings.intelligence_min_ev,
            )
            if _is_pick(prediction):
                # O palpite publicado é imutável e guarda as odds do momento da publicação. A idade ou o movimento
                # das odds atuais mudam apenas o ESTADO mostrado; só escondem o palpite se a opção o pedir.
                state, visible = classify_published_offer(offer, settings.intelligence_hide_unconfirmed_picks)
                odds_check = {"status": state, "checked_at": now.isoformat(),
                              "max_age_minutes": settings.the_odds_api_max_odds_age_minutes}
                if not offer.get("assessed"):
                    frozen = ((prediction.rationale or {}).get("published_snapshot") or {}).get("odds")
                    if frozen and frozen.get("assessed"):
                        offer = {**frozen, "frozen_at_publication": True}
                verified_pick = visible
            else:
                verified_pick = False
        else:
            offer = (prediction.rationale or {}).get("odds") or {"assessed": False, "has_value": None}
            verified_pick = _is_pick(prediction)
        item = _prediction_dict(prediction)
        item["is_official_pick"] = verified_pick
        item["evaluation_state"] = evaluation_state(prediction.status, prediction.is_correct, fixture.status)
        rationale = {**(prediction.rationale or {}), "odds": offer}
        if odds_check is not None:
            rationale["odds_check"] = odds_check
        if _is_pick(prediction):
            rationale["published_pick"] = verified_pick
        item["rationale"] = rationale
        result.append(item)
    return result


def _run_dict(run: EngineRun | None) -> dict | None:
    if run is None:
        return None
    return {"id": run.id, "operation": run.operation, "status": run.status, "records_processed": run.records_processed,
            "records_created": run.records_created, "error_count": run.error_count, "error_message": run.error_message,
            "started_at": run.started_at, "completed_at": run.completed_at, "metadata": run.metadata_json or {}}


def _published_probability(prediction: Prediction) -> float:
    rationale = prediction.rationale or {}
    snapshot = rationale.get("published_snapshot") or {}
    if snapshot.get("probability") is not None:
        return float(snapshot["probability"])
    if rationale.get("first_probability") is not None:
        return float(rationale["first_probability"])
    return float(prediction.probability)


def _settled_picks(db: Session) -> list[SettledPick]:
    """Palpites PUBLICADOS e liquidados (acerto/erro), com a probabilidade ORIGINAL publicada."""
    query = (
        select(Prediction, Competition.name)
        .join(Fixture, Fixture.id == Prediction.fixture_id)
        .join(Competition, Competition.id == Fixture.competition_id)
        .where(Prediction.status == PredictionStatus.SETTLED, PUBLISHED)
    )
    result = []
    for prediction, competition_name in db.execute(query).all():
        rationale = prediction.rationale or {}
        if not rationale.get("published_pick") or prediction.is_correct is None:
            continue
        probability = _published_probability(prediction)
        result.append(SettledPick(prediction.market, competition_name or "Desconhecida", float(probability),
                                  bool(prediction.is_correct), _aware(prediction.settled_at), rationale.get("model")))
    return result


@router.get("/predictions")
def predictions(
    fixture_id: uuid.UUID | None = None,
    market: str | None = None,
    limit: int = Query(default=100, ge=1, le=500),
    db: Session = Depends(get_db),
):
    query = select(Prediction, Fixture).join(Fixture, Fixture.id == Prediction.fixture_id)
    query = query.order_by(Prediction.generated_at.desc()).limit(limit)
    if fixture_id:
        query = query.where(Prediction.fixture_id == fixture_id)
    if market:
        query = query.where(Prediction.market == market)
    rows = db.execute(query).all()
    return _verified_prediction_dicts(db, [(prediction, fixture) for prediction, fixture in rows],
                                      datetime.now(timezone.utc))


def _is_pick(prediction: Prediction) -> bool:
    return bool((prediction.rationale or {}).get("published_pick"))


@router.get("/picks")
def picks(limit: int = Query(default=60, ge=1, le=200), db: Session = Depends(get_db)):
    """Oportunidades publicadas com odds ainda atuais e com valor confirmado no pedido."""
    query = (
        select(Prediction, Fixture)
        .join(Fixture, Fixture.id == Prediction.fixture_id)
        .where(Prediction.status == PredictionStatus.PENDING)
        .where(PUBLISHED)
        .where(Fixture.status == FixtureStatus.SCHEDULED, Fixture.kickoff_at > datetime.now(timezone.utc))
        .order_by(Fixture.kickoff_at.asc())
    )
    rows = [(prediction, fixture) for prediction, fixture in db.execute(query).all()]
    # o mesmo jogo vindo de dois fornecedores aparece uma só vez
    rows = dedupe_matches(
        rows,
        home=lambda r: r[1].home_team_id,
        away=lambda r: r[1].away_team_id,
        kickoff=lambda r: r[1].kickoff_at if r[1].kickoff_at.tzinfo else r[1].kickoff_at.replace(tzinfo=timezone.utc),
    )
    now = datetime.now(timezone.utc)
    verified = _verified_prediction_dicts(db, rows[:limit], now)
    return [item for item in verified if item["is_official_pick"]]


@router.get("/performance")
def performance(db: Session = Depends(get_db)):
    """Desempenho real dos prognósticos PUBLICADOS e já resolvidos."""
    settled = db.scalars(select(Prediction).where(Prediction.status == PredictionStatus.SETTLED, PUBLISHED)).all()
    evaluated = [p for p in settled if _is_pick(p) and p.is_correct is not None]
    rows = [
        (p.market, _published_probability(p), bool(p.is_correct))
        for p in evaluated
    ]
    correct = sum(1 for p in evaluated if p.is_correct)
    total = len(evaluated)
    pending_count = db.scalar(
        select(func.count()).select_from(Prediction).where(Prediction.status == PredictionStatus.PENDING, PUBLISHED)
    ) or 0
    fixture_ids = {prediction.fixture_id for prediction in evaluated}
    closing_rows = db.scalars(select(OddsSnapshot).where(
        OddsSnapshot.fixture_id.in_(fixture_ids), OddsSnapshot.is_closing.is_(True),
    )).all() if fixture_ids else []
    closing_by_key = {}
    for snapshot in closing_rows:
        key = (snapshot.fixture_id, snapshot.bookmaker_key, snapshot.market, snapshot.selection, snapshot.line_key)
        previous = closing_by_key.get(key)
        if previous is None or snapshot.captured_at > previous.captured_at:
            closing_by_key[key] = snapshot
    betting_rows = []
    for prediction in evaluated:
        rationale = prediction.rationale or {}
        published = rationale.get("published_snapshot") or {}
        offer = published.get("odds") or {}
        close = closing_by_key.get((
            prediction.fixture_id, offer.get("bookmaker_key"), offer.get("provider_market"),
            offer.get("provider_selection"), offer.get("line_key", ""),
        ))
        betting_rows.append((offer.get("price"), close.price if close else None, prediction.is_correct))
    return {
        "total_evaluated": total,
        "correct": correct,
        "incorrect": total - correct,
        "accuracy_pct": round(correct / total * 100, 2) if total else None,
        "error_pct": round((total - correct) / total * 100, 2) if total else None,
        "pending": pending_count,
        "markets": summarize_settled(rows),
        "evaluation": evaluate(_settled_picks(db)),
        "betting_value": summarize_betting_value(betting_rows),
        "note": "Só inclui prognósticos publicados e resolvidos. Jogos pendentes, adiados, cancelados e anulados não entram na taxa.",
    }


@router.get("/top8")
def top8(limit: int = Query(default=8, ge=1, le=8), db: Session = Depends(get_db)):
    query = (
        select(Prediction, Fixture)
        .join(Fixture, Fixture.id == Prediction.fixture_id)
        .where(Prediction.status == PredictionStatus.PENDING, PUBLISHED)
        .where(Fixture.status == FixtureStatus.SCHEDULED, Fixture.kickoff_at > datetime.now(timezone.utc))
        .order_by(Prediction.confidence.desc(), Prediction.probability.desc())
        .limit(limit * 4)
    )
    # O TOP 8 é uma lista de recomendações: só entram palpites OFICIAIS (publicados após validação do mercado).
    rows = [(prediction, fixture) for prediction, fixture in db.execute(query).all() if _is_pick(prediction)]
    predictions = _verified_prediction_dicts(db, rows, datetime.now(timezone.utc))
    result = []
    used_fixtures = set()
    for prediction in predictions:
        if not prediction["is_official_pick"]:
            continue
        if len(result) >= limit:
            break
        if prediction["fixture_id"] in used_fixtures:
            continue
        if prediction["data_quality"] < 0.40 or prediction["probability"] < 0.58:
            continue
        used_fixtures.add(prediction["fixture_id"])
        result.append(prediction)
    return result


@router.get("/fixtures/{fixture_id}/probabilities")
def fixture_probabilities(fixture_id: uuid.UUID, db: Session = Depends(get_db)):
    fixture = db.get(Fixture, fixture_id)
    if fixture is None:
        raise HTTPException(status_code=404, detail="Fixture not found")
    predictions = db.scalars(
        select(Prediction).where(Prediction.fixture_id == fixture_id).order_by(Prediction.market, Prediction.selection)
    ).all()
    return {"fixture_id": fixture_id,
            "predictions": _verified_prediction_dicts(db, [(prediction, fixture) for prediction in predictions],
                                                       datetime.now(timezone.utc))}


@router.get("/fixtures/{fixture_id}/analysis")
def fixture_analysis(fixture_id: uuid.UUID, db: Session = Depends(get_db)):
    """Análise de um jogo: probabilidades gerais SEPARADAS da recomendação oficial do MarBet."""
    fixture = db.get(Fixture, fixture_id)
    if fixture is None:
        raise HTTPException(status_code=404, detail="Fixture not found")
    base = {"fixture_id": fixture.id, "fixture_status": fixture.status, "kickoff_at": fixture.kickoff_at}
    allowed, reason = analysis_eligibility(fixture.status, fixture.kickoff_at)
    if not allowed:
        # Jogos terminados, adiados, cancelados, suspensos ou já iniciados não são apresentados como previsão futura.
        return {**base, "analysable": False, "reason": reason, "message": REFUSAL_MESSAGES.get(reason),
                "probabilities": [], "official_pick": None}

    predictions = db.scalars(
        select(Prediction).where(Prediction.fixture_id == fixture_id, Prediction.status == PredictionStatus.PENDING)
        .order_by(Prediction.market, Prediction.selection)
    ).all()
    if not predictions:
        last = db.scalar(select(EngineRun).where(EngineRun.operation == "generate_predictions").order_by(EngineRun.started_at.desc()).limit(1))
        refusal = next((r for r in (last.metadata_json or {}).get("refused", []) if r.get("fixture_id") == str(fixture_id)), None) if last else None
        reason = (refusal or {}).get("reason", "DADOS_INSUFICIENTES")
        return {**base, "analysable": True, "reason": reason,
                "message": "Sem análise: " + REFUSAL_MESSAGES.get(reason, "dados insuficientes para uma análise fiável."),
                "probabilities": [], "official_pick": None}

    verified = _verified_prediction_dicts(db, [(prediction, fixture) for prediction in predictions],
                                          datetime.now(timezone.utc))
    pick = next((prediction for prediction in verified if prediction["is_official_pick"]), None)
    blocks: dict[str, int] = {}
    for p in predictions:
        reason = (p.rationale or {}).get("pick_block")
        if reason:
            blocks[reason] = blocks.get(reason, 0) + 1
    return {
        **base, "analysable": True, "reason": None,
        "official_pick": _prediction_dict(pick) if pick else None,
        "message": None if pick else NO_PICK_MESSAGE,
        "pick_blocks": blocks,
        "probabilities": verified,
        "disclaimer": "Probabilidades são estimativas estatísticas, não garantias. Só o palpite oficial é uma recomendação do MarBet.",
    }


@router.get("/metrics")
def metrics(limit: int = Query(default=100, ge=1, le=500), db: Session = Depends(get_db)):
    return db.scalars(select(EvaluationMetric).order_by(EvaluationMetric.created_at.desc()).limit(limit)).all()


@router.get("/models")
def models(db: Session = Depends(get_db)):
    return db.scalars(select(ModelVersion).order_by(ModelVersion.created_at.desc())).all()


@router.get("/backtests")
def backtests(limit: int = Query(default=100, ge=1, le=500), db: Session = Depends(get_db)):
    return db.scalars(select(BacktestRun).order_by(BacktestRun.created_at.desc()).limit(limit)).all()


@router.get("/history")
def history(
    limit: int = Query(default=100, ge=1, le=500),
    picks_only: bool = Query(default=True),
    db: Session = Depends(get_db),
):
    settled_query = select(Prediction).where(Prediction.status == PredictionStatus.SETTLED)
    if picks_only:
        settled_query = settled_query.where(PUBLISHED)
    items = db.scalars(settled_query.order_by(Prediction.settled_at.desc()).limit(limit)).all()
    if picks_only:
        pending = db.scalars(
            select(Prediction)
            .where(Prediction.status == PredictionStatus.PENDING, PUBLISHED)
            .order_by(Prediction.generated_at.desc())
            .limit(limit)
        ).all()
        items = items + list(pending)
    return items[:limit]


def _exclusive(call):
    """Executa uma operação do motor; se outra já estiver em curso devolve 409 em vez de 500."""
    try:
        return call()
    except RuntimeError as exc:
        if "já está em curso" in str(exc):
            raise HTTPException(status_code=status.HTTP_409_CONFLICT, detail=str(exc)) from exc
        raise


@router.post("/admin/train", status_code=status.HTTP_202_ACCEPTED)
def train(db: Session = Depends(get_db), _: object = Depends(require_roles(UserRole.ADMIN, UserRole.SUPERADMIN))):
    return _exclusive(lambda: IntelligenceEngine(db).train_and_backtest(force=True))


@router.post("/admin/generate", status_code=status.HTTP_202_ACCEPTED)
def generate(db: Session = Depends(get_db), _: object = Depends(require_roles(UserRole.ADMIN, UserRole.SUPERADMIN))):
    return _exclusive(lambda: IntelligenceEngine(db).generate_predictions())


@router.post("/admin/settle", status_code=status.HTTP_202_ACCEPTED)
def settle(db: Session = Depends(get_db), _: object = Depends(require_roles(UserRole.ADMIN, UserRole.SUPERADMIN))):
    return _exclusive(lambda: IntelligenceEngine(db).settle_predictions())


@router.get("/runs")
def runs(limit: int = Query(default=100, ge=1, le=500), db: Session = Depends(get_db), _: object = Depends(require_roles(UserRole.ADMIN, UserRole.SUPERADMIN, UserRole.ANALYST))):
    return db.scalars(select(EngineRun).order_by(EngineRun.started_at.desc()).limit(limit)).all()


@router.get("/admin/status")
def admin_status(db: Session = Depends(get_db), _: object = Depends(require_roles(UserRole.ADMIN, UserRole.SUPERADMIN, UserRole.ANALYST))):
    """Painel de controlo do motor: estado, última execução, jogos analisados/recusados, desempenho e erros."""
    model = db.scalar(select(ModelVersion).where(ModelVersion.code == IntelligenceEngine.model_code,
                                                 ModelVersion.version == IntelligenceEngine.model_label))
    last_runs = {}
    for operation in ("train_backtest", "generate_predictions", "settle_predictions"):
        last_runs[operation] = _run_dict(db.scalar(
            select(EngineRun).where(EngineRun.operation == operation).order_by(EngineRun.started_at.desc()).limit(1)))
    generation = (last_runs["generate_predictions"] or {}).get("metadata", {})

    pending = db.scalars(select(Prediction).where(Prediction.status == PredictionStatus.PENDING)).all()
    published_pending = sum(1 for p in pending if _is_pick(p))
    settled = _settled_picks(db)
    voided = sum(1 for p in db.scalars(select(Prediction).where(Prediction.status == PredictionStatus.VOID)).all() if _is_pick(p))

    errors = [_run_dict(r) for r in db.scalars(
        select(EngineRun).where(EngineRun.status.in_((EngineRunStatus.FAILED, EngineRunStatus.PARTIAL)))
        .order_by(EngineRun.started_at.desc()).limit(20)).all()]
    sync_errors = [{"provider": r.provider, "operation": r.operation, "error_message": r.error_message, "started_at": r.started_at}
                   for r in db.scalars(select(SyncRun).where(SyncRun.status == SyncStatus.FAILED)
                                       .order_by(SyncRun.started_at.desc()).limit(10)).all()]

    if model is None or model.trained_at is None:
        engine_state = "SEM_BACKTEST"
    elif (last_runs["generate_predictions"] or {}).get("status") == EngineRunStatus.FAILED:
        engine_state = "ERRO"
    else:
        engine_state = "OK"
    parameters = (model.parameters or {}) if model else {}
    now = datetime.now(timezone.utc)
    published_active = db.scalar(
        select(func.count()).select_from(Prediction).join(Fixture, Fixture.id == Prediction.fixture_id).where(
            Prediction.status == PredictionStatus.PENDING, PUBLISHED,
            Fixture.status == FixtureStatus.SCHEDULED, Fixture.kickoff_at > now)
    ) or 0
    diagnosis = diagnose_picks(
        last_generation=last_runs["generate_predictions"], generation_meta=generation,
        published_active=published_active,
        validated_markets=[k for k, v in (parameters.get("market_validation") or {}).items() if v.get("validated")],
        now=now,
    )
    return {
        "diagnosis": diagnosis,
        "engine": {
            "state": engine_state,
            "model": None if model is None else {
                "code": model.code, "version": model.version, "status": model.status, "algorithm": model.algorithm,
                "trained_at": model.trained_at, "data_from": model.data_from, "data_to": model.data_to},
        },
        "database": database_fingerprint(get_settings().database_url),
        "last_runs": last_runs,
        "last_generation": {
            "analyzed_games": generation.get("analyzed"),
            "games_without_enough_data": generation.get("insufficient_or_refused"),
            "published_new": generation.get("published_new"),
            "published_kept": generation.get("published_kept"),
            "no_pick_games": generation.get("no_pick"),
            "pick_blocks": generation.get("pick_blocks", {}),
            "executed_at": generation.get("executed_at"),
            "fixtures_with_fresh_odds": generation.get("fixtures_with_fresh_odds"),
            "fixtures_with_stale_odds": generation.get("fixtures_with_stale_odds"),
            "fixtures_without_odds": generation.get("fixtures_without_odds"),
            "predictions_calculated": generation.get("predictions_calculated"),
            "predictions_eligible": generation.get("predictions_eligible"),
            "reject_counts": generation.get("reject_counts", {}),
            "odds_unavailable_breakdown": generation.get("odds_unavailable_breakdown", {}),
            "published_active_after_run": generation.get("published_active_after_run"),
            "worker_database": generation.get("db"),
            "refused_sample": (generation.get("refused") or [])[:50],
            "data_sources": generation.get("data_sources"),
            "data_updated_at": generation.get("data_updated_at"),
        },
        "predictions": {"pending_estimates": len(pending), "published_pending": published_pending,
                        "published_settled": len(settled), "published_voided": voided},
        "market_validation": parameters.get("market_validation", {}),
        "performance": evaluate(settled),
        "errors": errors,
        "sync_errors": sync_errors,
    }


@router.get("/app-notifications")
def app_notifications(
    since: int | None = Query(default=None, ge=0, description="Marca temporal em milissegundos (epoch). Sem valor: só devolve server_time."),
    db: Session = Depends(get_db),
):
    """Feed para as notificações da app Android, derivado dos prognósticos PUBLICADOS (sem tabela nova).

    Eventos: prognóstico novo, prognóstico acertado, prognóstico falhado. Anulados (VOID) nunca notificam.
    Primeira chamada (sem `since`): devolve apenas `server_time`, para a app não notificar o histórico.
    A janela tem 5 min de sobreposição; a app deduplica pelo `id` de cada item.
    """
    now = datetime.now(timezone.utc)
    server_time = int(now.timestamp() * 1000)
    if since is None:
        return {"server_time": server_time, "items": []}
    start = datetime.fromtimestamp(max(since, 0) / 1000, tz=timezone.utc) - timedelta(minutes=5)

    def _ms(value: datetime | None) -> int:
        return int(_aware(value).timestamp() * 1000) if value else server_time

    def _teams(fixture_id) -> tuple[str, str, Fixture | None]:
        fixture = db.get(Fixture, fixture_id)
        if fixture is None:
            return "?", "?", None
        home, away = db.get(Team, fixture.home_team_id), db.get(Team, fixture.away_team_id)
        return (home.name if home else "?"), (away.name if away else "?"), fixture

    items: list[dict] = []
    new_rows = db.scalars(
        select(Prediction).where(Prediction.status == PredictionStatus.PENDING, PUBLISHED, Prediction.generated_at > start)
        .order_by(Prediction.generated_at.asc()).limit(30)
    ).all()
    for p in new_rows:
        home, away, _ = _teams(p.fixture_id)
        items.append({"id": f"pick:{p.id}", "type": "new_pick", "ts": _ms(p.generated_at),
                      "title": "Novo prognóstico",
                      "body": f"{home} x {away}: {selection_label(p.market, p.selection)} ({market_label(p.market)})"})

    done_rows = db.scalars(
        select(Prediction).where(Prediction.status == PredictionStatus.SETTLED, PUBLISHED,
                                Prediction.is_correct.is_not(None), Prediction.settled_at > start)
        .order_by(Prediction.settled_at.asc()).limit(30)
    ).all()
    for p in done_rows:
        home, away, fixture = _teams(p.fixture_id)
        score = f" ({fixture.home_score}-{fixture.away_score})" if fixture and fixture.home_score is not None and fixture.away_score is not None else ""
        items.append({"id": f"result:{p.id}", "type": "pick_won" if p.is_correct else "pick_lost", "ts": _ms(p.settled_at),
                      "title": "Prognóstico acertado" if p.is_correct else "Prognóstico falhado",
                      "body": f"{home} x {away}{score}: {selection_label(p.market, p.selection)}"})

    items.sort(key=lambda i: i["ts"])
    return {"server_time": server_time, "items": items}
