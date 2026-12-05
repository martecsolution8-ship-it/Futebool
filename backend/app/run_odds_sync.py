"""Recolhe odds da The Odds API uma vez e termina (pensado para GitHub Actions).

Reutiliza o OddsService existente, por isso mantém todas as protecções: intervalo mínimo
entre recolhas, reserva mínima de créditos, cache e registo em api_usage / sync_runs.
Não altera nenhum critério de Edge/EV.

Imprime provas verificáveis (códigos HTTP, créditos, eventos, odds gravadas) e NUNCA a chave.
Os logs de Actions em repositórios públicos são públicos: só se escreve aqui o que não é segredo.

Códigos de saída:
  0  consulta feita com sucesso, ou ignorada de forma legítima (intervalo/reserva) fora do modo forçado
  1  falha na consulta à API (HTTP != 2xx, rede, erro ao gravar)
  2  THE_ODDS_API_KEY / THE_ODDS_API_SPORTS não configuradas
  3  modo forçado sem nenhum pedido HTTP real (ex.: resposta servida da cache) — sem prova de consulta
"""
import asyncio
import logging
import os
import sys
from datetime import datetime, timedelta, timezone
from difflib import SequenceMatcher

from sqlalchemy import func, select
from sqlalchemy.orm import aliased

from app.core.config import get_settings
from app.db.session import SessionLocal
from app.models.sports import ApiUsage, Fixture, OddsSnapshot, SyncRun, SyncStatus, Team
from app.services.fixture_matcher import canonical_team_key
from app.services.odds_service import OddsService

logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s: %(message)s")
logger = logging.getLogger("marbet.run_odds_sync")

PROVIDER = "the-odds-api"


def _forced() -> bool:
    return os.getenv("ODDS_SYNC_FORCE", "false").strip().lower() in ("1", "true", "yes")


async def _collect(db, service: OddsService, sport_keys: list[str], force: bool) -> list[SyncRun]:
    if force:
        # Ignora só o intervalo mínimo entre recolhas; a reserva de créditos continua a ser respeitada em sync_sport.
        return [await service.sync_sport(sport_key) for sport_key in sport_keys]
    return await service.sync_configured_sports()


def _diagnose_matching(db, settings, limit: int = 40) -> None:
    """Explica, por evento, porque é que as odds recentes têm (ou não) jogo associado.

    Só lê a base de dados (0 créditos). Imprime nomes de equipas e horas, que são dados públicos.
    """
    cutoff = datetime.now(timezone.utc) - timedelta(minutes=settings.the_odds_api_max_odds_age_minutes)
    event_ids = db.scalars(select(OddsSnapshot.provider_event_id).where(
        OddsSnapshot.provider == PROVIDER, OddsSnapshot.captured_at >= cutoff).distinct().limit(limit)).all()
    if not event_ids:
        logger.info("Diagnóstico de associação: sem odds recentes na base de dados.")
        return
    reasons: dict[str, int] = {}
    detail: list[tuple[dict, str, str]] = []
    for event_id in event_ids:
        snap = db.scalar(select(OddsSnapshot).where(
            OddsSnapshot.provider == PROVIDER, OddsSnapshot.provider_event_id == event_id,
        ).order_by(OddsSnapshot.captured_at.desc()).limit(1))
        raw = snap.raw_payload or {}
        status = "matched" if snap.fixture_id else str(raw.get("match_status") or "unmatched")
        reason = str(raw.get("match_reason") or "n/d")
        reasons[f"{status}:{reason}"] = reasons.get(f"{status}:{reason}", 0) + 1
        if status != "matched":
            detail.append((raw.get("event") or {}, status, reason))
    logger.info("Diagnóstico de associação (%d eventos): %s", len(event_ids),
                ", ".join(f"{k}={v}" for k, v in sorted(reasons.items())))
    home, away = aliased(Team), aliased(Team)
    for event, status, reason in detail[:20]:
        logger.info("  SEM JOGO [%s/%s] Odds API: '%s' vs '%s' @ %s", status, reason,
                    event.get("home_team"), event.get("away_team"), event.get("commence_time"))
        try:
            kickoff = datetime.fromisoformat(str(event.get("commence_time", "")).replace("Z", "+00:00"))
            kickoff = kickoff.replace(tzinfo=timezone.utc) if kickoff.tzinfo is None else kickoff.astimezone(timezone.utc)
        except ValueError:
            continue
        rows = db.execute(
            select(Fixture.kickoff_at, home.name, away.name)
            .join(home, home.id == Fixture.home_team_id).join(away, away.id == Fixture.away_team_id)
            .where(Fixture.kickoff_at >= kickoff - timedelta(hours=3), Fixture.kickoff_at <= kickoff + timedelta(hours=3))
        ).all()
        want_home, want_away = canonical_team_key(str(event.get("home_team") or "")), canonical_team_key(str(event.get("away_team") or ""))
        scored = sorted(((SequenceMatcher(None, want_home, canonical_team_key(h)).ratio()
                          + SequenceMatcher(None, want_away, canonical_team_key(a)).ratio()) / 2, when, h, a)
                        for when, h, a in rows)[::-1]
        close = [item for item in scored if item[0] >= 0.6][:3]
        if not close:
            logger.info("      sem jogo com nomes parecidos na base de dados (%d jogos dentro de ±3 h) -> jogo em falta na BD", len(rows))
        for score, when, home_name, away_name in close:
            logger.info("      BD parecido (%.2f): '%s' vs '%s' @ %s", score, home_name, away_name, when)


def main() -> int:
    settings = get_settings()
    if not settings.the_odds_api_key:
        logger.error("THE_ODDS_API_KEY não está configurada neste ambiente. Nenhuma consulta foi feita.")
        return 2
    sport_keys = [key.strip() for key in settings.the_odds_api_sports.split(",") if key.strip()]
    if not sport_keys:
        logger.error("THE_ODDS_API_SPORTS está vazia. Nenhuma consulta foi feita.")
        return 2

    if os.getenv("ODDS_SYNC_DIAGNOSE_ONLY", "false").strip().lower() in ("1", "true", "yes"):
        db = SessionLocal()
        try:
            logger.info("Modo diagnóstico: nenhum pedido à The Odds API será feito (0 créditos).")
            _diagnose_matching(db, settings)
            return 0
        finally:
            db.close()

    force = _forced()
    started_at = datetime.now(timezone.utc)
    db = SessionLocal()
    try:
        logger.info("A recolher odds (desportos=%s, regiões=%s, mercados=%s, forçado=%s)...",
                    ",".join(sport_keys), settings.the_odds_api_regions, settings.the_odds_api_markets, force)
        service = OddsService(db)
        runs = asyncio.run(_collect(db, service, sport_keys, force))

        # --- Pedidos HTTP realmente feitos nesta execução (api_usage é escrita a cada resposta) ---
        usage = db.scalars(select(ApiUsage).where(
            ApiUsage.provider == PROVIDER, ApiUsage.request_at >= started_at,
        ).order_by(ApiUsage.request_at.asc())).all()
        logger.info("Pedidos HTTP à The Odds API nesta execução: %d", len(usage))
        for item in usage:
            logger.info("  GET %s -> HTTP %s | custo=%s | usados_total=%s | restantes=%s%s",
                        item.endpoint, item.http_status, item.credits_used, item.credits_used_total,
                        item.credits_remaining, f" | erro={item.error_message}" if item.error_message else "")

        # --- Resultado de cada recolha ---
        failed = False
        for run in runs:
            meta = run.metadata_json or {}
            logger.info("Recolha %s: estado=%s | eventos/pedidos recebidos=%s | odds gravadas=%s | eventos com jogo associado=%s%s",
                        meta.get("sport_key"), run.status.value, run.records_received, run.records_written,
                        meta.get("events_matched", "n/d"),
                        f" | erro={run.error_message}" if run.error_message else "")
            if run.status == SyncStatus.FAILED:
                failed = True
        if not runs:
            logger.warning("Nenhuma recolha executada: já existe recolha bem-sucedida dentro do intervalo mínimo (%s min) "
                           "ou a reserva de créditos foi atingida.", max(5, settings.the_odds_api_sync_interval_minutes))

        # --- Dados disponíveis para o motor (mesma janela de frescura que o motor usa) ---
        fresh_cutoff = datetime.now(timezone.utc) - timedelta(minutes=settings.the_odds_api_max_odds_age_minutes)
        fresh_total = db.scalar(select(func.count(OddsSnapshot.id)).where(
            OddsSnapshot.provider == PROVIDER, OddsSnapshot.captured_at >= fresh_cutoff)) or 0
        fresh_matched = db.scalar(select(func.count(OddsSnapshot.id)).where(
            OddsSnapshot.provider == PROVIDER, OddsSnapshot.captured_at >= fresh_cutoff,
            OddsSnapshot.fixture_id.is_not(None))) or 0
        fresh_fixtures = db.scalar(select(func.count(func.distinct(OddsSnapshot.fixture_id))).where(
            OddsSnapshot.provider == PROVIDER, OddsSnapshot.captured_at >= fresh_cutoff,
            OddsSnapshot.fixture_id.is_not(None))) or 0
        logger.info("Odds na base de dados com menos de %d min: %d (com jogo associado: %d, em %d jogos distintos)",
                    settings.the_odds_api_max_odds_age_minutes, fresh_total, fresh_matched, fresh_fixtures)

        if fresh_total and fresh_matched < fresh_total:
            _diagnose_matching(db, settings)

        http_errors = [item for item in usage if item.http_status is None or not (200 <= item.http_status < 300)]
        if failed or http_errors:
            logger.error("FALHA: a consulta à The Odds API não foi bem-sucedida (ver linhas acima).")
            return 1
        if force and not usage:
            logger.error("SEM PROVA DE CONSULTA: modo forçado mas nenhum pedido HTTP foi feito "
                         "(resposta servida da cache de 5 min ou reserva de créditos atingida).")
            return 3
        logger.info("Concluído.")
        return 0
    except Exception:
        logger.exception("Falhou")
        return 1
    finally:
        db.close()


if __name__ == "__main__":
    sys.exit(main())
