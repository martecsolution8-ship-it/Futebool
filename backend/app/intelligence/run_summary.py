"""Resumo inequívoco de cada execução do motor (funções puras, sem base de dados).

Todos os números vêm de `EngineRun.metadata_json` da execução `generate_predictions`: nada é estimado aqui.
"""
from __future__ import annotations

from datetime import datetime, timezone
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

REASON_LABELS = {
    "MERCADO_NAO_VALIDADO": "mercado não validado no backtest",
    "DADOS_INSUFICIENTES": "dados históricos insuficientes",
    "PROBABILIDADE_BAIXA": "probabilidade abaixo do mínimo",
    "SEM_VANTAGEM_SOBRE_A_MEDIA": "edge face à média histórica abaixo do mínimo",
    "ODDS_INDISPONIVEIS": "sem odds actuais e completas para o mercado",
    "EDGE_ABAIXO_MINIMO": "edge face ao mercado (Edge) abaixo do mínimo",
    "EV_ABAIXO_MINIMO": "valor esperado (EV) abaixo do mínimo",
}
ODDS_DETAIL_LABELS = {
    "SEM_ODDS_CORRESPONDIDAS": "jogo sem nenhuma odd associada",
    "ODDS_DESACTUALIZADAS": "odds existem mas estão fora do prazo de validade",
    "MERCADO_SEM_ODDS_ACTUAIS": "há odds actuais noutros mercados, mas não neste (ou incompletas)",
}


def _int(value) -> int:
    try:
        return int(value or 0)
    except (TypeError, ValueError):
        return 0


def _when(executed_at: datetime | None, timezone_name: str) -> str:
    moment = executed_at or datetime.now(timezone.utc)
    if moment.tzinfo is None:
        moment = moment.replace(tzinfo=timezone.utc)
    utc = moment.astimezone(timezone.utc)
    text = utc.strftime("%Y-%m-%d %H:%M:%S UTC")
    try:
        local = utc.astimezone(ZoneInfo(timezone_name))
        return f"{text} ({local.strftime('%H:%M:%S')} {timezone_name})"
    except (ZoneInfoNotFoundError, ValueError):
        return text


def format_run_summary(metadata: dict | None, errors: list[str] | None = None, *,
                       executed_at: datetime | None = None, timezone_name: str = "Africa/Luanda",
                       database: dict | None = None) -> str:
    """Bloco de texto final de uma execução. Se não houver palpites novos, lista os motivos com quantidades."""
    meta = metadata or {}
    errors = [e for e in (errors or []) if e]
    reject_counts: dict = meta.get("reject_counts") or {}
    rejected = sum(_int(v) for v in reject_counts.values())
    calculated = _int(meta.get("predictions_calculated"))
    eligible = _int(meta.get("predictions_eligible"))
    published_new = _int(meta.get("published_new"))
    published_kept = _int(meta.get("published_kept"))
    processed = _int(meta.get("analyzed"))
    refused = _int(meta.get("insufficient_or_refused"))
    in_window = _int(meta.get("eligible_fixtures"))
    fresh = _int(meta.get("fixtures_with_fresh_odds"))
    stale = _int(meta.get("fixtures_with_stale_odds"))
    no_odds = _int(meta.get("fixtures_without_odds"))
    odds_breakdown: dict = meta.get("odds_unavailable_breakdown") or {}
    received = in_window + _int(meta.get("duplicates_removed"))

    lines = [
        f"EXECUÇÃO: {_when(executed_at, timezone_name)}",
        f"JOGOS RECEBIDOS: {received}",
        f"JOGOS ELEGÍVEIS: {in_window}",
        f"JOGOS PROCESSADOS: {processed}",
        f"ODDS CORRESPONDIDAS: {fresh}",
        f"PREVISÕES CALCULADAS: {calculated}",
        f"PREVISÕES REJEITADAS: {rejected}",
        f"  por Edge abaixo do mínimo: {_int(reject_counts.get('EDGE_ABAIXO_MINIMO'))}",
        f"  por EV abaixo do mínimo: {_int(reject_counts.get('EV_ABAIXO_MINIMO'))}",
        f"  por odds desactualizadas: {_int(odds_breakdown.get('ODDS_DESACTUALIZADAS'))}",
        f"PALPITES PUBLICADOS: {published_new}",
        f"  novos nesta execução: {published_new}",
        f"  jogos já publicados antes (mantidos, imutáveis): {published_kept}",
    ]
    if meta.get("published_active_after_run") is not None:
        lines.append(f"  activos na base de dados após a execução: {_int(meta.get('published_active_after_run'))}")
    lines.append(f"ERROS: {len(errors)}" + ("" if not errors else " — " + " | ".join(errors)))

    lines.append("")
    lines.append("FUNIL")
    lines.append(f"  jogos agendados na janela ({_int(meta.get('future_window_days'))} dias): {in_window}"
                 f" (duplicados de fornecedores removidos: {_int(meta.get('duplicates_removed'))})")
    lines.append(f"  jogos recusados antes da análise: {refused}")
    lines.append(f"  jogos analisados: {processed}")
    lines.append(f"  jogos com odds actuais correspondidas: {fresh} | só com odds desactualizadas: {stale} | sem odds: {no_odds}")
    lines.append(f"  previsões calculadas: {calculated} = rejeitadas {rejected} + elegíveis {eligible}")
    lines.append(f"  previsões gravadas na BD: {_int(meta.get('predictions_created'))} novas, {_int(meta.get('predictions_updated'))} actualizadas")

    if published_new == 0:
        lines.append("")
        lines.append("NENHUM PALPITE NOVO PUBLICADO. Motivos (primeiro critério que cada previsão falhou):")
        if reject_counts:
            for reason, count in sorted(reject_counts.items(), key=lambda item: -_int(item[1])):
                lines.append(f"  {REASON_LABELS.get(reason, reason)}: {_int(count)}  [{reason}]")
        elif calculated == 0:
            lines.append("  nenhuma previsão foi calculada")
        if odds_breakdown:
            lines.append("  detalhe das previsões sem odds utilizáveis:")
            for key, count in sorted(odds_breakdown.items(), key=lambda item: -_int(item[1])):
                lines.append(f"    {ODDS_DETAIL_LABELS.get(key, key)}: {_int(count)}")
        better = _int(meta.get("eligible_not_chosen_other_market"))
        locked_eligible = _int(meta.get("eligible_on_locked_fixtures"))
        if eligible:
            lines.append(f"  elegíveis mas não publicadas: {eligible} (jogo já com palpite publicado: {locked_eligible};"
                         f" outro mercado do mesmo jogo era melhor: {better})")
        if published_kept:
            lines.append(f"  ATENÇÃO: {published_kept} jogo(s) já tinham palpite publicado numa execução anterior;"
                         " não são republicados nem contados como novos.")
    if database:
        lines.append("")
        lines.append(f"BASE DE DADOS: {database.get('dialect')} fingerprint={database.get('fingerprint')}")
    return "\n".join(lines)
