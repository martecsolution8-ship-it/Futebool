"""Testes das correções da auditoria. Só usam módulos puros (sem base de dados nem rede)."""
from datetime import datetime, timedelta, timezone
from types import SimpleNamespace as NS

from app.services.fixture_state import resolve_fixture_update
from app.services.sports_adapters import ApiFootballAdapter
from intelligence.diagnosis import diagnose_picks
from intelligence.markets import analysis_eligibility, evaluation_state, settlement_state
from intelligence.value import assess_best_market_offer, classify_published_offer

NOW = datetime(2026, 12, 5, 12, 0, tzinfo=timezone.utc)


def _h2h(age_minutes):
    t = NOW - timedelta(minutes=age_minutes)
    return [NS(market="h2h", selection=s, price=p, line_key="", line=None, bookmaker_key="bk",
               captured_at=t, provider_event_id="e1") for s, p in (("HOME", 2.30), ("DRAW", 3.40), ("AWAY", 3.30))]


# ---- palpites publicados não desaparecem por causa da idade das odds
def test_fresh_odds_confirm_a_published_pick():
    offer = assess_best_market_offer(0.52, "1X2", "HOME", _h2h(5), NOW, 1800, 0.03, 0.03)
    assert classify_published_offer(offer) == ("CONFIRMED", True)


def test_old_odds_do_not_hide_a_published_pick_by_default():
    offer = assess_best_market_offer(0.52, "1X2", "HOME", _h2h(40), NOW, 1800, 0.03, 0.03)
    assert offer["assessed"] is False                       # odds com 40 min já não são "atuais"...
    assert classify_published_offer(offer) == ("UNCONFIRMED", True)   # ...mas o palpite publicado continua visível


def test_old_behaviour_available_behind_the_flag():
    offer = assess_best_market_offer(0.52, "1X2", "HOME", _h2h(40), NOW, 1800, 0.03, 0.03)
    assert classify_published_offer(offer, hide_unconfirmed=True) == ("UNCONFIRMED", False)


def test_moved_odds_are_flagged_not_silently_confirmed():
    offer = assess_best_market_offer(0.40, "1X2", "HOME", _h2h(5), NOW, 1800, 0.03, 0.03)  # p baixa: sem valor
    assert offer["assessed"] and not offer["has_value"]
    assert classify_published_offer(offer) == ("MOVED", True)
    assert classify_published_offer(offer, hide_unconfirmed=True) == ("MOVED", False)


# ---- estado de avaliação
def test_evaluation_states():
    assert evaluation_state("PENDING", None, "SCHEDULED") == "PENDING"
    assert evaluation_state("PENDING", None, "LIVE") == "PENDING"
    assert evaluation_state("PENDING", None, "FINISHED") == "NOT_EVALUATED"   # terminou, ainda sem veredicto
    assert evaluation_state("SETTLED", True, "FINISHED") == "HIT"
    assert evaluation_state("SETTLED", False, "FINISHED") == "MISS"
    assert evaluation_state("SETTLED", None, "FINISHED") == "NOT_EVALUATED"
    assert evaluation_state("VOID", None, "POSTPONED") == "VOID"


# ---- estados oficiais dos jogos
def _normalize(code):
    item = {"fixture": {"id": 1, "date": "2026-12-05T20:00:00Z", "status": {"short": code}},
            "league": {"id": 39, "season": 2026},
            "teams": {"home": {"id": 10, "name": "H"}, "away": {"id": 20, "name": "A"}},
            "goals": {"home": None, "away": None}, "score": {"halftime": {"home": None, "away": None}}}
    return ApiFootballAdapter._normalize_fixture(item)["status"]


def test_official_status_codes():
    assert _normalize("NS") == "SCHEDULED"
    assert _normalize("1H") == "LIVE" and _normalize("2H") == "LIVE"
    assert _normalize("HT") == "INTERVAL"
    assert _normalize("INT") == "INTERRUPTED"      # "Match Interrupted" não é o intervalo
    assert _normalize("ABD") == "INTERRUPTED"
    assert _normalize("SUSP") == "SUSPENDED"
    assert _normalize("PST") == "POSTPONED"
    assert _normalize("CANC") == "CANCELLED"
    assert _normalize("FT") == "FINISHED" and _normalize("AET") == "FINISHED" and _normalize("PEN") == "FINISHED"
    assert _normalize("SOMETHING_NEW") == "UNKNOWN"


def test_interrupted_is_void_and_not_analysable():
    assert settlement_state("INTERRUPTED", 1, 0) == "VOID"
    assert analysis_eligibility("INTERRUPTED", NOW + timedelta(days=1), NOW) == (False, "JOGO_INTERROMPIDO")


# ---- um resultado final não é regredido por uma resposta antiga
def test_final_result_is_not_overwritten_by_stale_response():
    assert resolve_fixture_update("FINISHED", 2, 1, "LIVE", 1, 1) == ("FINISHED", 2, 1, True)
    assert resolve_fixture_update("FINISHED", 2, 1, "SCHEDULED", None, None) == ("FINISHED", 2, 1, True)
    assert resolve_fixture_update("FINISHED", 2, 1, "FINISHED", None, None) == ("FINISHED", 2, 1, True)


def test_normal_and_official_updates_still_apply():
    assert resolve_fixture_update("LIVE", 1, 0, "FINISHED", 2, 0) == ("FINISHED", 2, 0, False)
    assert resolve_fixture_update("SCHEDULED", None, None, "LIVE", 0, 0) == ("LIVE", 0, 0, False)
    assert resolve_fixture_update("LIVE", 1, 0, "LIVE", 1, 1) == ("LIVE", 1, 1, False)
    # decisão oficial posterior ao fim do jogo (ex.: anulado) é aceite
    assert resolve_fixture_update("FINISHED", 2, 1, "CANCELLED", None, None) == ("CANCELLED", None, None, False)
    # correção do resultado final pelo fornecedor é aceite
    assert resolve_fixture_update("FINISHED", 2, 1, "FINISHED", 3, 1) == ("FINISHED", 3, 1, False)


# ---- diagnóstico: cada causa é identificável
def _diag(**kw):
    base = dict(last_generation={"status": "SUCCESS", "completed_at": NOW - timedelta(hours=1)},
                generation_meta={}, published_active=0, validated_markets=["1X2"], now=NOW)
    base.update(kw)
    return diagnose_picks(**base)


def test_diagnosis_codes():
    assert _diag(last_generation=None)["code"] == "ENGINE_NEVER_RUN"
    assert _diag(last_generation={"status": "FAILED", "error_message": "x", "completed_at": NOW})["code"] == "ENGINE_RUN_FAILED"
    assert _diag(last_generation={"status": "PARTIAL", "error_message": "Insufficient historical matches: 3 available",
                                  "completed_at": NOW}, generation_meta={"finished_matches": 3})["code"] == "INSUFFICIENT_HISTORY"
    assert _diag(validated_markets=[])["code"] == "NO_VALIDATED_MARKET"
    assert _diag(generation_meta={"eligible_fixtures": 0})["code"] == "NO_ELIGIBLE_FIXTURES"
    assert _diag(generation_meta={"eligible_fixtures": 5, "analyzed": 0, "insufficient_or_refused": 5})["code"] == "ALL_FIXTURES_LACK_DATA"
    assert _diag(generation_meta={"eligible_fixtures": 5, "analyzed": 5, "predictions_calculated": 60,
                                  "fixtures_with_fresh_odds": 0})["code"] == "NO_CURRENT_ODDS"
    d = _diag(generation_meta={"eligible_fixtures": 5, "analyzed": 5, "predictions_calculated": 60, "fixtures_with_fresh_odds": 5,
                               "reject_counts": {"EDGE_ABAIXO_MINIMO": 40, "PROBABILIDADE_BAIXA": 20}})
    assert d["code"] == "FILTERS_REJECTED_ALL" and d["details"]["top_rejections"]["EDGE_ABAIXO_MINIMO"] == 40
    assert _diag(published_active=3)["code"] == "GENERATION_OK"


def test_diagnosis_flags_a_motor_that_stopped_running():
    d = _diag(last_generation={"status": "SUCCESS", "completed_at": NOW - timedelta(days=3)}, published_active=2)
    assert d["code"] == "GENERATION_OK" and d["stale"] is True
    assert _diag(published_active=2)["stale"] is False


# ---- Elo: a vantagem de casa soma-se à equipa da casa (antes P(casa) era sempre igual a P(fora))
def test_elo_discriminates_home_and_away():
    from intelligence.models.statistical_models import EloTable
    elo = EloTable()
    elo.ratings = {"H": 1700.0, "A": 1300.0}
    home, draw, away = elo.probability("H", "A")
    assert home > 0.70 and away < 0.10 and abs(home + draw + away - 1) < 1e-9
    elo.ratings = {"H": 1300.0, "A": 1700.0}
    home, draw, away = elo.probability("H", "A")
    assert away > 0.60 and home < 0.15
    elo.ratings = {"H": 1500.0, "A": 1500.0}
    home, _, away = elo.probability("H", "A")
    assert home > away                                   # vantagem de casa entre equipas iguais


def test_elo_update_expects_home_advantage():
    from intelligence.models.statistical_models import EloTable
    elo = EloTable()
    elo.update("H", "A", 1, 0)                           # vitória "esperada" da casa rende menos que 15 pontos
    assert 1500.0 < elo.rating("H") < 1512.0
    assert abs(elo.rating("H") + elo.rating("A") - 3000.0) < 1e-9
