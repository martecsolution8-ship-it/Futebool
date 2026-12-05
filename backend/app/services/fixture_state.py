"""Regras puras para atualizar um jogo sem perder um resultado final já registado."""
from __future__ import annotations

# Estados que uma resposta atrasada/antiga nunca pode repor depois de o jogo ter terminado com resultado.
_REGRESSIVE = {"SCHEDULED", "LIVE", "INTERVAL", "UNKNOWN"}


def resolve_fixture_update(
    existing_status: str, existing_home: int | None, existing_away: int | None,
    new_status: str, new_home: int | None, new_away: int | None,
) -> tuple[str, int | None, int | None, bool]:
    """Devolve (estado, golos casa, golos fora, protegido).

    - Um jogo FINISHED com resultado não volta a SCHEDULED/LIVE/INTERVAL/UNKNOWN por uma resposta antiga.
    - Um resultado final não é substituído por "sem resultado".
    - Decisões oficiais (adiado, cancelado, suspenso, interrompido) continuam a ser aceites: o fornecedor manda.
    """
    has_final = existing_status == "FINISHED" and existing_home is not None and existing_away is not None
    if has_final and new_status in _REGRESSIVE:
        return existing_status, existing_home, existing_away, True
    if has_final and new_status == "FINISHED" and (new_home is None or new_away is None):
        return existing_status, existing_home, existing_away, True
    return new_status, new_home, new_away, False
