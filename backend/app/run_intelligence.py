"""Executa só a parte pesada (treino, previsões e liquidação) uma vez e termina.

Pensado para correr fora da API (ex.: GitHub Actions), onde há memória de sobra.
A sincronização de jogos continua a ser feita pela API.

Termina com código != 0 se alguma etapa falhar (antes uma etapa FAILED deixava o job verde).
"""
import logging
import os
import sys
import time
from datetime import datetime, timezone

from app.core.config import get_settings
from app.db.fingerprint import database_fingerprint
from app.db.session import SessionLocal
from app.intelligence.engine import IntelligenceEngine
from app.models.intelligence import EngineRunStatus
from app.intelligence.run_summary import format_run_summary

logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s: %(message)s")
logger = logging.getLogger("marbet.run_intelligence")


def collect_errors(stages: dict) -> tuple[list[str], bool]:
    """(descrições dos erros, houve etapa FAILED?). PARTIAL e error_count > 0 também contam como erro."""
    errors: list[str] = []
    failed = False
    for name, run in stages.items():
        status = getattr(run.status, "value", run.status)
        if status == EngineRunStatus.FAILED.value:
            failed = True
        if status in (EngineRunStatus.FAILED.value, EngineRunStatus.PARTIAL.value) or (run.error_count or 0) > 0:
            errors.append(f"{name}: estado={status}; {run.error_message or 'sem mensagem'}")
    return errors, failed


def emit_summary(text: str) -> None:
    for line in text.splitlines():
        logger.info(line)
    path = os.getenv("GITHUB_STEP_SUMMARY")
    if path:
        try:
            with open(path, "a", encoding="utf-8") as handle:
                handle.write("### Resumo da execução MarBet\n\n```\n" + text + "\n```\n")
        except OSError:
            logger.warning("Não foi possível escrever o resumo no GITHUB_STEP_SUMMARY")


def main() -> int:
    started = time.perf_counter()
    executed_at = datetime.now(timezone.utc)
    settings = get_settings()
    database = database_fingerprint(settings.database_url)
    db = SessionLocal()
    try:
        logger.info("A iniciar motor MarBet... base de dados: %s fingerprint=%s", database["dialect"], database["fingerprint"])
        engine = IntelligenceEngine(db)

        stage_started = time.perf_counter()
        training = engine.train_and_backtest()
        logger.info("Treino/backtest concluído em %.2f segundos; estado=%s", time.perf_counter() - stage_started, training.status.value)

        logger.info("A carregar histórico...")
        stage_started = time.perf_counter()
        logger.info("A selecionar jogos futuros...")
        generation = engine.generate_predictions()
        logger.info("Seleção concluída em %.2f segundos; estado=%s", time.perf_counter() - stage_started, generation.status.value)
        generation_metadata = generation.metadata_json or {}
        logger.info("Histórico carregado: %s jogos.", generation_metadata.get("finished_matches", 0))
        logger.info("Jogos agendados na janela: %s.", generation_metadata.get("eligible_fixtures", generation.records_processed))
        logger.info("Jogos recusados: %s.", generation_metadata.get("insufficient_or_refused", 0))
        logger.info("Palpites novos publicados: %s (já publicados e mantidos: %s).",
                    generation_metadata.get("published_new", 0), generation_metadata.get("published_kept", 0))

        stage_started = time.perf_counter()
        settlement = engine.settle_predictions()
        logger.info("Liquidação concluída em %.2f segundos; estado=%s", time.perf_counter() - stage_started, settlement.status.value)

        errors, failed = collect_errors({"treino": training, "geração": generation, "liquidação": settlement})
        emit_summary(format_run_summary(generation_metadata, errors, executed_at=executed_at,
                                        timezone_name=settings.timezone, database=database))
        logger.info("Execução concluída%s.", " COM ERROS" if errors else "")
        logger.info("Tempo total: %.2f segundos", time.perf_counter() - started)
        return 1 if failed else 0
    except Exception as exc:
        logger.exception("Falhou")
        emit_summary(format_run_summary({}, [f"{type(exc).__name__}: {exc}"], executed_at=executed_at,
                                        timezone_name=settings.timezone, database=database))
        return 1
    finally:
        db.close()


if __name__ == "__main__":
    sys.exit(main())
