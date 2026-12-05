"""Liquidação dos prognósticos PUBLICADOS: sem modelos, sem numpy/scipy/sklearn.

Só atualiza prognósticos publicados e ainda PENDENTES, e só com o resultado oficial do jogo
(estado FINISHED + golos). Adiado/cancelado/suspenso/interrompido -> VOID. Mercado desconhecido -> continua
pendente. É idempotente: o que já foi liquidado não volta a ser tocado.

Usada pelo motor (engine.settle_predictions) e pelo ciclo de sincronização da API, para que os resultados
não esperem pela execução externa do motor.
"""
from __future__ import annotations

from datetime import datetime, timezone

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.intelligence import immutability  # noqa: F401  (regista a proteção dos palpites publicados)
from app.models.intelligence import Prediction, PredictionStatus
from app.models.sports import Fixture
from intelligence.markets import PUSH, actual_outcome, settle_selection, settlement_state


def settle_published(db: Session) -> dict:
    settled = voided = unrecognized = 0
    predictions = [
        p for p in db.scalars(select(Prediction).where(Prediction.status == PredictionStatus.PENDING)).all()
        if (p.rationale or {}).get("published_pick")
    ]
    for prediction in predictions:
        fixture = db.get(Fixture, prediction.fixture_id)
        if fixture is None:
            continue
        state = settlement_state(fixture.status, fixture.home_score, fixture.away_score)
        if state == "VOID":
            prediction.status = PredictionStatus.VOID
            prediction.actual_outcome = "VOID"
            prediction.is_correct = None
            prediction.settled_at = None
            voided += 1
            continue
        if state != "READY":
            continue
        verdict = settle_selection(prediction.market, prediction.selection, fixture.home_score, fixture.away_score)
        if verdict is None:
            unrecognized += 1
            continue
        prediction.actual_outcome = actual_outcome(prediction.market, prediction.selection, fixture.home_score, fixture.away_score)
        prediction.settled_at = datetime.now(timezone.utc)
        if verdict == PUSH:
            prediction.status = PredictionStatus.VOID
            prediction.is_correct = None
        else:
            prediction.status = PredictionStatus.SETTLED
            prediction.is_correct = verdict == "WIN"
            settled += 1
    db.commit()
    return {"settled": settled, "voided": voided, "unrecognized": unrecognized, "examined": len(predictions)}
