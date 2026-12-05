"""Auditoria SÓ DE LEITURA dos palpites publicados (nada é inserido, alterado ou apagado).

Uso:  python -m app.audit_picks            (no GitHub Actions: workflow "MarBet audit (read-only)")

Responde, com dados reais da base de dados apontada por DATABASE_URL:
  1. Que base de dados é esta (fingerprint comparável com o da API e do Worker).
  2. Que palpites publicados existem, quando foram criados/publicados, se estão activos, expirados ou duplicados.
  3. Se cada palpite é da última execução do motor ou de uma anterior.
  4. O que cada uma das últimas execuções do motor fez (funil completo, erros).
  5. Frescura das odds.
  6. O que o endpoint /intelligence/picks devolve neste momento (é o que a página Palpites mostra).
"""
from __future__ import annotations

import sys
from datetime import datetime, timedelta, timezone

from sqlalchemy import func, select, text

from app.api.routes.intelligence import picks as api_picks
from app.core.config import get_settings
from app.db.fingerprint import database_fingerprint
from app.db.session import SessionLocal
from app.models.intelligence import EngineRun, ModelVersion, Prediction
from app.models.sports import Fixture, OddsSnapshot, Team
from intelligence.picks import dedupe_matches


def _aware(value):
    if value is None:
        return None
    return value if value.tzinfo else value.replace(tzinfo=timezone.utc)


def _fmt(value) -> str:
    value = _aware(value)
    return value.strftime("%Y-%m-%d %H:%M:%S UTC") if value else "-"


def _team(db, team_id) -> str:
    team = db.get(Team, team_id)
    return team.name if team else str(team_id)


def main() -> int:
    settings = get_settings()
    db = SessionLocal()
    out: list[str] = []
    say = out.append
    try:
        if db.bind.dialect.name == "postgresql":
            db.execute(text("SET TRANSACTION READ ONLY"))   # a base de dados recusa qualquer escrita nesta sessão
        now = datetime.now(timezone.utc)
        fp = database_fingerprint(settings.database_url)
        say(f"AUDITORIA (só leitura) — {_fmt(now)}")
        say(f"BASE DE DADOS: {fp['dialect']} fingerprint={fp['fingerprint']}")
        say(f"Hora do servidor da BD: {_fmt(db.scalar(select(func.now())))}")

        runs = db.scalars(select(EngineRun).where(EngineRun.operation == "generate_predictions")
                          .order_by(EngineRun.started_at.desc()).limit(10)).all()
        last_run = runs[0] if runs else None

        say("\n== 1/2. PALPITES PUBLICADOS (qualquer estado) ==")
        rows = db.execute(select(Prediction, Fixture).join(Fixture, Fixture.id == Prediction.fixture_id)
                          .order_by(Fixture.kickoff_at.desc())).all()
        published = [(p, f) for p, f in rows if (p.rationale or {}).get("published_pick")]
        say(f"Total de palpites publicados na BD: {len(published)}")
        active = 0
        for p, f in published:
            r = p.rationale or {}
            model = db.get(ModelVersion, p.model_version_id)
            kickoff = _aware(f.kickoff_at)
            is_active = p.status.value == "PENDING" and f.status.value == "SCHEDULED" and kickoff > now
            if is_active:
                estado = "ACTIVO"
                active += 1
            elif p.status.value == "PENDING":
                estado = "EXPIRADO (pendente, mas o jogo já começou ou não está agendado)"
            else:
                estado = p.status.value
            published_at = r.get("published_at")
            from_last_run = "?"
            if last_run is not None and published_at:
                published_dt = _aware(datetime.fromisoformat(published_at))
                from_last_run = "SIM (última execução)" if published_dt >= _aware(last_run.started_at) else "NÃO (execução anterior)"
            say(f"- {_team(db, f.home_team_id)} vs {_team(db, f.away_team_id)} | kickoff {_fmt(kickoff)} | fixture {f.id} "
                f"(fornecedor {f.provider}, estado do jogo {f.status.value})\n"
                f"    palpite {p.id}: {p.market}/{p.selection} p={p.probability:.3f} | estado={estado}\n"
                f"    criado (generated_at) {_fmt(p.generated_at)} | publicado (published_at) {published_at or '-'} | "
                f"primeira publicação {r.get('first_published_at', '-')}\n"
                f"    modelo {model.code + ' ' + model.version if model else p.model_version_id} | gerado na última execução? {from_last_run}")
        say(f"Activos agora: {active}")

        say("\n== Duplicados ==")
        per_fixture: dict = {}
        for p, f in published:
            per_fixture.setdefault(f.id, []).append(p.id)
        multi = {k: v for k, v in per_fixture.items() if len(v) > 1}
        say(f"Jogos (mesmo fixture_id) com mais de um palpite publicado: {len(multi)}")
        for fid, ids in multi.items():
            say(f"  fixture {fid}: palpites {', '.join(str(i) for i in ids)}")
        pairs = [(p, f) for p, f in published if p.status.value == "PENDING"]
        unique = dedupe_matches(pairs, home=lambda r: r[1].home_team_id, away=lambda r: r[1].away_team_id,
                                kickoff=lambda r: _aware(r[1].kickoff_at))
        say(f"Palpites pendentes: {len(pairs)}; jogos distintos (mesmo jogo de dois fornecedores conta 1): {len(unique)}")

        say("\n== 4. ÚLTIMAS EXECUÇÕES DO MOTOR (generate_predictions) ==")
        if not runs:
            say("Sem execuções registadas.")
        for run in runs:
            m = run.metadata_json or {}
            say(f"- {_fmt(run.started_at)} → {_fmt(run.completed_at)} estado={run.status.value} erros={run.error_count}"
                f"{' (' + run.error_message[:300] + ')' if run.error_message else ''}\n"
                f"    janela={m.get('eligible_fixtures')} analisados={m.get('analyzed')} recusados={m.get('insufficient_or_refused')} "
                f"com odds actuais={m.get('fixtures_with_fresh_odds', 'n/d')} só odds velhas={m.get('fixtures_with_stale_odds', 'n/d')} "
                f"sem odds={m.get('fixtures_without_odds', 'n/d')}\n"
                f"    previsões calculadas={m.get('predictions_calculated', 'n/d')} elegíveis={m.get('predictions_eligible', 'n/d')} "
                f"rejeições={m.get('reject_counts', m.get('pick_blocks', 'n/d'))}\n"
                f"    publicados novos={m.get('published_new')} mantidos={m.get('published_kept')} "
                f"activos após execução={m.get('published_active_after_run', 'n/d')} BD do worker={m.get('db', 'n/d')}")
        failed = db.scalars(select(EngineRun).where(EngineRun.status.in_(("FAILED", "PARTIAL")))
                            .order_by(EngineRun.started_at.desc()).limit(10)).all()
        say(f"Execuções FAILED/PARTIAL recentes: {len(failed)}")
        for run in failed:
            say(f"  {_fmt(run.started_at)} {run.operation} {run.status.value}: {(run.error_message or '')[:300]}")

        say("\n== 5. ODDS ==")
        cutoff = now - timedelta(minutes=settings.the_odds_api_max_odds_age_minutes)
        newest = db.scalar(select(func.max(OddsSnapshot.captured_at)))
        fresh_fixtures = db.scalar(select(func.count(func.distinct(OddsSnapshot.fixture_id))).where(OddsSnapshot.captured_at >= cutoff))
        say(f"Odds mais recentes: {_fmt(newest)} | validade configurada: {settings.the_odds_api_max_odds_age_minutes} min | "
            f"jogos com odds dentro da validade agora: {fresh_fixtures}")

        say("\n== 6. O QUE A PÁGINA PALPITES RECEBE AGORA (GET /intelligence/picks) ==")
        served = api_picks(limit=60, db=db)
        say(f"Palpites devolvidos pelo endpoint: {len(served)}")
        for item in served:
            say(f"- fixture {item['fixture_id']} {item['market']}/{item['selection']} p={item['probability']:.3f} "
                f"odd={((item['rationale'] or {}).get('odds') or {}).get('price')} "
                f"casa={((item['rationale'] or {}).get('odds') or {}).get('bookmaker_key')} gerado {_fmt(item['generated_at'])}")
        say("\nNota: o endpoint só devolve palpites publicados + pendentes + jogo futuro + odds ainda válidas e com valor.")
        db.rollback()
    finally:
        db.close()
    print("\n".join(out))
    return 0


if __name__ == "__main__":
    sys.exit(main())
