"""Impressão digital NÃO secreta da base de dados em uso.

Serve para provar que o Worker (GitHub Actions) e a API (Render) falam com a MESMA base de dados,
sem imprimir o URL, utilizador, palavra-passe nem o nome do servidor.
"""
from __future__ import annotations

import hashlib

from sqlalchemy.engine import make_url


def database_fingerprint(database_url: str) -> dict:
    """Devolve {dialect, fingerprint}. O fingerprint é o SHA-256 (10 hex) de 'servidor:porta/base'."""
    url = database_url
    if url.startswith("postgres://"):
        url = url.replace("postgres://", "postgresql://", 1)
    try:
        parsed = make_url(url)
    except Exception:
        return {"dialect": "desconhecido", "fingerprint": "invalido"}
    dialect = parsed.get_backend_name()
    if dialect == "sqlite":
        return {"dialect": "sqlite", "fingerprint": "sqlite-local"}
    port = parsed.port or (5432 if dialect.startswith("postgres") else "")
    identity = f"{(parsed.host or '').lower()}:{port}/{parsed.database or ''}"
    return {"dialect": dialect, "fingerprint": hashlib.sha256(identity.encode()).hexdigest()[:10]}
