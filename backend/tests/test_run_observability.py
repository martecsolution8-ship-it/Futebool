"""Observabilidade do motor: o resumo tem de explicar de forma inequívoca 0 palpites novos vs palpites activos.

Os dados são sintéticos e vivem só numa base SQLite de teste; nada disto é publicado em produção.
"""
from datetime import datetime, timedelta, timezone

from sqlalchemy import select

from app.intelligence.engine import IntelligenceEngine
from app.intelligence.run_summary import format_run_summary
from app.models.intelligence import EngineRun, EngineRunStatus, Prediction, PredictionStatus
from app.models.sports import Fixture
from app.run_intelligence import collect_errors
from test_strength_engine import _league


def _published(db):
    return [p for p in db.scalars(select(Prediction).where(Prediction.status == PredictionStatus.PENDING)).all()
            if (p.rationale or {}).get("published_pick")]


def _force_publish_one(db, engine):
    """Marca UMA previsão calculada como já publicada, como se uma execução anterior a tivesse publicado."""
    pred = db.scalars(select(Prediction).where(Prediction.status == PredictionStatus.PENDING)).first()
    published_at = (datetime.now(timezone.utc) - timedelta(hours=7)).isoformat()
    pred.rationale = {**(pred.rationale or {}), "published_pick": True, "published_at": published_at,
                      "published_snapshot": {"published_at": published_at}}
    db.commit()
    return pred


def test_funnel_identity_and_no_new_picks_reasons(db):
    _league(db)
    engine = IntelligenceEngine(db)
    engine.train_and_backtest()
    run = engine.generate_predictions()
    meta = run.metadata_json
    assert meta["predictions_calculated"] > 0
    # calculadas = rejeitadas por critério + elegíveis
    assert meta["predictions_calculated"] == sum(meta["reject_counts"].values()) + meta["predictions_eligible"]
    # sem odds na BD de teste: nada pode ser publicado e o motivo tem de estar quantificado
    assert meta["published_new"] == 0
    assert meta["fixtures_with_fresh_odds"] == 0
    assert meta["fixtures_without_odds"] == meta["analyzed"]
    text = format_run_summary(meta, [], executed_at=datetime.now(timezone.utc))
    for label in ("EXECUÇÃO:", "JOGOS PROCESSADOS:", "ODDS CORRESPONDIDAS:", "PREVISÕES CALCULADAS:",
                  "PREVISÕES REJEITADAS:", "PALPITES PUBLICADOS:", "ERROS:"):
        assert label in text
    assert "NENHUM PALPITE NOVO PUBLICADO" in text
    assert f"PREVISÕES CALCULADAS: {meta['predictions_calculated']}" in text


def test_summary_reports_exact_stage_and_rejection_counts():
    text = format_run_summary({
        "eligible_fixtures": 5,
        "duplicates_removed": 2,
        "analyzed": 4,
        "predictions_calculated": 10,
        "predictions_eligible": 2,
        "reject_counts": {"EDGE_ABAIXO_MINIMO": 3, "EV_ABAIXO_MINIMO": 2, "ODDS_INDISPONIVEIS": 3},
        "odds_unavailable_breakdown": {"ODDS_DESACTUALIZADAS": 1},
        "published_new": 0,
        "published_kept": 2,
        "published_active_after_run": 2,
    })

    assert "JOGOS RECEBIDOS: 7" in text
    assert "JOGOS ELEGÍVEIS: 5" in text
    assert "JOGOS PROCESSADOS: 4" in text
    assert "PREVISÕES REJEITADAS: 8" in text
    assert "por Edge abaixo do mínimo: 3" in text
    assert "por EV abaixo do mínimo: 2" in text
    assert "por odds desactualizadas: 1" in text
    assert "novos nesta execução: 0" in text
    assert "mantidos, imutáveis): 2" in text
    assert "activos na base de dados após a execução: 2" in text


def test_already_published_pick_is_kept_not_new_and_still_served(client, db):
    """Reproduz a inconsistência: Worker diz 0 novos, a página continua a ter o palpite antigo."""
    _league(db)
    engine = IntelligenceEngine(db)
    engine.train_and_backtest()
    engine.generate_predictions()
    old = _force_publish_one(db, engine)
    old_id, old_fixture = old.id, old.fixture_id
    old_published_at = old.rationale["published_at"]

    run = engine.generate_predictions()
    meta = run.metadata_json
    assert meta["published_new"] == 0                       # o que o log antigo mostrava
    assert meta["published_kept"] == 1                      # o que o log antigo escondia
    assert str(old_fixture) in meta["published_kept_fixture_ids"]
    assert meta["published_active_after_run"] == 1          # é isto que a BD tem activo
    kept = db.get(Prediction, old_id)
    assert kept.rationale["published_at"] == old_published_at   # data de publicação antiga: não foi republicado
    text = format_run_summary(meta, [])
    assert "novos nesta execução: 0" in text
    assert "mantidos, imutáveis): 1" in text
    assert "activos na base de dados após a execução: 1" in text
    assert "ATENÇÃO: 1 jogo(s) já tinham palpite publicado" in text


def test_stale_odds_are_distinguished_from_missing_odds(db):
    from app.models.sports import OddsSnapshot
    upcoming = _league(db)
    engine = IntelligenceEngine(db)
    engine.train_and_backtest()
    fixture = db.get(Fixture, upcoming[0].id)
    old = datetime.now(timezone.utc) - timedelta(hours=3)
    db.add(OddsSnapshot(fixture_id=fixture.id, provider_event_id="e1", bookmaker_key="b", market="h2h",
                        selection="HOME", price=2.0, captured_at=old))
    db.commit()
    meta = engine.generate_predictions().metadata_json
    assert meta["fixtures_with_stale_odds"] == 1
    assert meta["fixtures_with_fresh_odds"] == 0
    assert meta["odds_unavailable_breakdown"].get("ODDS_DESACTUALIZADAS", 0) > 0
    assert meta["odds_unavailable_breakdown"].get("SEM_ODDS_CORRESPONDIDAS", 0) > 0


def test_failed_stage_makes_the_job_fail_and_is_listed():
    class Stage:
        def __init__(self, status, error_count=0, message=None):
            self.status, self.error_count, self.error_message = status, error_count, message

    errors, failed = collect_errors({"geração": Stage(EngineRunStatus.FAILED, 1, "IntegrityError: UNIQUE"),
                                     "liquidação": Stage(EngineRunStatus.SUCCESS)})
    assert failed is True and len(errors) == 1 and "IntegrityError" in errors[0]
    errors, failed = collect_errors({"geração": Stage(EngineRunStatus.SUCCESS), "treino": Stage(EngineRunStatus.SUCCESS)})
    assert errors == [] and failed is False
    text = format_run_summary({}, ["geração: estado=FAILED; IntegrityError: UNIQUE"])
    assert "ERROS: 1 — geração" in text
