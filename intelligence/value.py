"""Probabilidade implícita, margem da casa e valor esperado.

Só funciona com odds REAIS fornecidas de fora. O MarBet não inventa odds: sem odds válidas estas
funções devolvem None e a análise limita-se a probabilidades (sem afirmar que existe "valor").
"""
from __future__ import annotations

import math
from datetime import datetime, timedelta, timezone


def valid_odds(odds) -> float | None:
    """Odds decimais europeias válidas: finitas e > 1.0. Qualquer outra coisa -> None."""
    try:
        value = float(odds)
    except (TypeError, ValueError):
        return None
    return value if math.isfinite(value) and value > 1.0 else None


def implied_probability(odds) -> float | None:
    value = valid_odds(odds)
    return None if value is None else 1.0 / value


def remove_margin(odds_by_selection: dict[str, float]) -> dict[str, float] | None:
    """Probabilidades 'justas' de um mercado completo (todas as seleções mutuamente exclusivas).

    Normalização proporcional: p_i = (1/odd_i) / soma(1/odd_j). A soma original menos 1 é a margem da casa.
    Devolve None se faltar alguma odd válida (um mercado incompleto não permite retirar a margem).
    """
    if not odds_by_selection:
        return None
    implied = {}
    for selection, odds in odds_by_selection.items():
        p = implied_probability(odds)
        if p is None:
            return None
        implied[selection] = p
    total = sum(implied.values())
    return {selection: p / total for selection, p in implied.items()}


def bookmaker_margin(odds_by_selection: dict[str, float]) -> float | None:
    implied = [implied_probability(o) for o in odds_by_selection.values()]
    if not implied or any(p is None for p in implied):
        return None
    return sum(implied) - 1.0


def expected_value(probability: float, odds) -> float | None:
    """EV por unidade apostada: p * odd - 1. Positivo = a odd paga mais do que o risco estimado."""
    value = valid_odds(odds)
    try:
        p = float(probability)
    except (TypeError, ValueError):
        return None
    if value is None or not math.isfinite(p) or not 0.0 <= p <= 1.0:
        return None
    return p * value - 1.0


def assess_value(probability: float, odds, min_ev: float = 0.03) -> dict:
    """Avaliação de valor. Sem odds válidas: `assessed` = False e nenhuma afirmação de valor."""
    ev = expected_value(probability, odds)
    if ev is None:
        return {"assessed": False, "has_value": None, "expected_value": None, "implied_probability": None,
                "note": "Sem odds fiáveis: o MarBet não avalia valor de aposta, apenas probabilidade estimada."}
    implied = implied_probability(odds)
    return {"assessed": True, "has_value": bool(ev >= min_ev), "expected_value": ev,
            "implied_probability": implied, "edge_vs_implied": float(probability) - implied,
            "note": "Valor esperado calculado com as odds fornecidas; não garante resultado."}


def assess_market_value(
    probability: float,
    odds,
    market_odds: dict[str, float],
    selection: str,
    required_selections: set[str] | tuple[str, ...],
    min_edge: float = 0.03,
    min_ev: float = 0.03,
) -> dict:
    """Compara o modelo com probabilidades sem margem e calcula EV à odd oferecida."""
    value = valid_odds(odds)
    try:
        model_probability = float(probability)
    except (TypeError, ValueError):
        model_probability = math.nan
    fair_probabilities = remove_margin(market_odds)
    if (
        value is None
        or not math.isfinite(model_probability)
        or not 0.0 <= model_probability <= 1.0
        or fair_probabilities is None
        or set(market_odds) != set(required_selections)
        or selection not in fair_probabilities
    ):
        return {
            "assessed": False,
            "has_value": None,
            "fair_probability": None,
            "edge": None,
            "expected_value": None,
            "note": "Sem odds atuais e completas para este mercado.",
        }

    fair_probability = fair_probabilities[selection]
    edge = model_probability - fair_probability
    ev = model_probability * value - 1.0
    return {
        "assessed": True,
        "has_value": edge >= min_edge and ev >= min_ev,
        "fair_probability": fair_probability,
        "edge": edge,
        "expected_value": ev,
        "implied_probability": 1.0 / value,
        "market_margin": sum(1.0 / float(price) for price in market_odds.values()) - 1.0,
        "note": "Edge compara probabilidades justas; EV usa a odd oferecida. Não garante resultado.",
    }


def calculate_clv(entry_odds, closing_odds) -> float | None:
    """CLV percentual de preço: odd tomada / odd de fecho - 1."""
    entry = valid_odds(entry_odds)
    closing = valid_odds(closing_odds)
    if entry is None or closing is None:
        return None
    return entry / closing - 1.0


def assess_best_market_offer(
    probability: float,
    market: str,
    selection: str,
    snapshots,
    now: datetime,
    max_age_seconds: int,
    min_edge: float = 0.03,
    min_ev: float = 0.03,
) -> dict:
    """Escolhe a melhor oferta recente entre mercados completos de bookmakers."""
    if market == "1X2":
        provider_market, line_key = "h2h", ""
        required = {"HOME", "DRAW", "AWAY"}
    elif market == "BTTS":
        provider_market, line_key = "btts", ""
        required = {"YES", "NO"}
    elif market == "TOTAL_GOALS" and selection.startswith(("OVER_", "UNDER_")):
        provider_market = "totals"
        try:
            line_key = format(float(selection.split("_", 1)[1]), ".4f").rstrip("0").rstrip(".")
        except ValueError:
            line_key = "invalid"
        required = {f"OVER_{line_key}", f"UNDER_{line_key}"}
    else:
        return {"assessed": False, "has_value": None, "edge": None, "expected_value": None,
                "note": "The Odds API não disponibiliza este mercado para avaliação."}

    current_time = now.replace(tzinfo=timezone.utc) if now.tzinfo is None else now.astimezone(timezone.utc)
    cutoff = current_time - timedelta(seconds=max(1, max_age_seconds))
    grouped: dict[tuple[str, datetime], dict[str, float]] = {}
    metadata: dict[tuple[str, datetime], dict] = {}
    for snapshot in snapshots:
        if snapshot.market != provider_market or (provider_market == "totals" and snapshot.line_key != line_key):
            continue
        captured_at = snapshot.captured_at
        captured_at = captured_at.replace(tzinfo=timezone.utc) if captured_at.tzinfo is None else captured_at.astimezone(timezone.utc)
        if captured_at < cutoff or captured_at > current_time + timedelta(seconds=30):
            continue
        key = (snapshot.bookmaker_key, captured_at)
        grouped.setdefault(key, {})[snapshot.selection] = snapshot.price
        metadata[key] = {
            "provider_event_id": snapshot.provider_event_id,
            "line": snapshot.line,
        }

    latest: dict[str, tuple[datetime, dict[str, float], dict]] = {}
    for (bookmaker, captured_at), prices in grouped.items():
        if bookmaker not in latest or captured_at > latest[bookmaker][0]:
            latest[bookmaker] = (captured_at, prices, metadata[(bookmaker, captured_at)])

    assessments = []
    for bookmaker, (captured_at, prices, details) in latest.items():
        if set(prices) != required or selection not in prices:
            continue
        assessment = assess_market_value(
            probability, prices[selection], prices, selection, required, min_edge, min_ev
        )
        assessments.append({
            **assessment,
            "bookmaker_key": bookmaker,
            "price": prices[selection],
            "captured_at": captured_at.isoformat(),
            "provider_market": provider_market,
            "provider_selection": selection,
            "line_key": line_key,
            **details,
        })

    if assessments:
        return max(assessments, key=lambda item: (item["expected_value"], item["edge"]))
    return {
        "assessed": False,
        "has_value": None,
        "edge": None,
        "expected_value": None,
        "note": "Sem odds atuais e completas, correspondidas a este jogo.",
    }


def classify_published_offer(offer: dict | None, hide_unconfirmed: bool = False) -> tuple[str, bool]:
    """Estado da confirmação das odds ATUAIS de um palpite já publicado e se continua visível.

    CONFIRMED:   as odds atuais ainda cumprem edge e EV.
    MOVED:       há odds atuais completas, mas já não cumprem edge/EV.
    UNCONFIRMED: não há odds atuais completas (nunca foram recolhidas, ou passaram do prazo).

    O palpite publicado é imutável e guarda as odds do momento da publicação; a idade ou o movimento das odds
    NÃO o apagam da lista (a menos que `hide_unconfirmed` seja True): só alteram o estado mostrado.
    """
    offer = offer or {}
    if offer.get("assessed") and offer.get("has_value"):
        return "CONFIRMED", True
    state = "MOVED" if offer.get("assessed") else "UNCONFIRMED"
    return state, not hide_unconfirmed


def summarize_betting_value(rows) -> dict:
    """ROI de stake unitária e CLV médio apenas onde odd/resultados existem."""
    profits = []
    clv_values = []
    for entry_odds, closing_odds, correct in rows:
        entry = valid_odds(entry_odds)
        if entry is None or correct is None:
            continue
        profits.append(entry - 1.0 if correct else -1.0)
        clv = calculate_clv(entry, closing_odds)
        if clv is not None:
            clv_values.append(clv)
    stake_count = len(profits)
    return {
        "roi_pct": 100.0 * sum(profits) / stake_count if stake_count else None,
        "profit_units": sum(profits) if stake_count else None,
        "roi_samples": stake_count,
        "average_clv_pct": 100.0 * sum(clv_values) / len(clv_values) if clv_values else None,
        "clv_samples": len(clv_values),
        "note": "ROI assume stake unitária; CLV só inclui prognósticos com captura de fecho observada.",
    }
