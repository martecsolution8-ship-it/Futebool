"""Diagnóstico administrativo: porque é que não há prognósticos visíveis?

Função pura (sem base de dados). Recebe o resumo da última geração e devolve UM motivo identificável, para
distinguir "não há jogos" de "dados insuficientes", "modelos falharam", "filtros rejeitaram tudo", etc.
Nunca é mostrado a utilizadores normais (só no estado administrativo).
"""
from __future__ import annotations

from datetime import datetime, timedelta, timezone

MESSAGES = {
    "GENERATION_OK": "Geração concluída: existem prognósticos publicados e ativos.",
    "ENGINE_NEVER_RUN": "O motor nunca correu. Confirme que o workflow do GitHub Actions está ativo e com os segredos configurados.",
    "ENGINE_RUN_FAILED": "A última execução falhou (erro do motor ou da gravação na base de dados).",
    "INSUFFICIENT_HISTORY": "Não há jogos terminados suficientes para os modelos estatísticos.",
    "NO_VALIDATED_MARKET": "Nenhum mercado tem vantagem validada em backtest: o motor não publica sem validação.",
    "NO_ELIGIBLE_FIXTURES": "Não existem jogos agendados elegíveis na janela de análise.",
    "ALL_FIXTURES_LACK_DATA": "Todos os jogos elegíveis foram recusados por dados insuficientes das equipas.",
    "NO_CURRENT_ODDS": "Há jogos analisados, mas nenhum tem odds atuais e completas correspondidas (sem odds não há edge nem EV).",
    "FILTERS_REJECTED_ALL": "Os modelos calcularam probabilidades, mas os critérios (probabilidade, edge, EV) rejeitaram todos os candidatos.",
    "PICKS_PUBLISHED_NOT_ACTIVE": "Foram publicados prognósticos, mas nenhum está ativo (jogos já iniciados ou terminados).",
}


def _aware(value) -> datetime | None:
    if value is None:
        return None
    if isinstance(value, str):
        try:
            value = datetime.fromisoformat(value.replace("Z", "+00:00"))
        except ValueError:
            return None
    return value if value.tzinfo else value.replace(tzinfo=timezone.utc)


def diagnose_picks(
    *,
    last_generation: dict | None,
    generation_meta: dict | None,
    published_active: int,
    validated_markets: list[str] | None,
    now: datetime | None = None,
    stale_after_hours: float = 12.0,
) -> dict:
    now = now or datetime.now(timezone.utc)
    meta = generation_meta or {}
    last = last_generation or {}
    finished_at = _aware(last.get("completed_at") or last.get("started_at"))
    stale = bool(finished_at is None or now - finished_at > timedelta(hours=stale_after_hours))

    def result(code: str, **details) -> dict:
        return {"code": code, "message": MESSAGES[code], "stale": stale,
                "last_run_at": finished_at.isoformat() if finished_at else None, "details": details}

    if not last_generation:
        return result("ENGINE_NEVER_RUN")
    status = str(getattr(last.get("status"), "value", last.get("status"))).upper()
    if status == "FAILED":
        return result("ENGINE_RUN_FAILED", error=last.get("error_message"))
    if int(published_active or 0) > 0:
        return result("GENERATION_OK", published_active=int(published_active))
    finished = int(meta.get("finished_matches") or 0)
    if status == "PARTIAL" and "insufficient" in str(last.get("error_message") or "").lower():
        return result("INSUFFICIENT_HISTORY", finished_matches=finished)
    if not validated_markets:
        return result("NO_VALIDATED_MARKET")
    scheduled = int(meta.get("eligible_fixtures") or 0)
    analysed = int(meta.get("analyzed") or 0)
    if scheduled == 0:
        return result("NO_ELIGIBLE_FIXTURES", window_days=meta.get("future_window_days"))
    if analysed == 0:
        return result("ALL_FIXTURES_LACK_DATA", fixtures=scheduled, refused=int(meta.get("insufficient_or_refused") or 0))
    calculated = int(meta.get("predictions_calculated") or 0)
    fresh = int(meta.get("fixtures_with_fresh_odds") or 0)
    rejects = dict(meta.get("reject_counts") or {})
    if calculated and fresh == 0:
        return result("NO_CURRENT_ODDS", analysed=analysed, breakdown=meta.get("odds_unavailable_breakdown") or {},
                      fixtures_with_stale_odds=int(meta.get("fixtures_with_stale_odds") or 0),
                      fixtures_without_odds=int(meta.get("fixtures_without_odds") or 0))
    if int(meta.get("published_new") or 0) + int(meta.get("published_kept") or 0) == 0:
        top = dict(sorted(rejects.items(), key=lambda kv: kv[1], reverse=True)[:5])
        return result("FILTERS_REJECTED_ALL", analysed=analysed, predictions_calculated=calculated, top_rejections=top,
                      thresholds=meta.get("thresholds"))
    return result("PICKS_PUBLISHED_NOT_ACTIVE", published_new=int(meta.get("published_new") or 0),
                  published_kept=int(meta.get("published_kept") or 0))
