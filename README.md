# MARBET

Plataforma de inteligência desportiva preparada para FastAPI, PostgreSQL e Render.

## Estado atual

A Fase 1 fornece o backend, a autenticação inicial, roles, migrações, health checks, configuração Render e testes de aceitação.

## Executar localmente

```powershell
cd C:\Marbet
python -m venv .venv
.\.venv\Scripts\Activate.ps1
python -m pip install -r requirements.txt
Copy-Item .env.example .env
cd backend
alembic upgrade head
uvicorn app.main:app --reload --host 127.0.0.1 --port 8000
```

API disponível em `http://127.0.0.1:8000/docs`.

## Testes

```powershell
cd C:\Marbet\backend
python -m pytest -q
```

## Variáveis principais

Consulte `.env.example`. `JWT_SECRET_KEY` deve ser gerado aleatoriamente em produção. `DATABASE_URL` deve apontar para PostgreSQL Render em produção. A configuração da The Odds API está em [documentation/THE_ODDS_API.md](documentation/THE_ODDS_API.md); a chave é configurada como secret `THE_ODDS_API_KEY` no serviço `marbet-api` do Render.

## Implantação

O ficheiro `render.yaml` configura o serviço de API; o frontend estático tem configuração própria em `frontend/render.yaml`. A sincronização de dados e odds usa o processo de background já integrado na API. Configura `THE_ODDS_API_KEY` como secret no serviço `marbet-api` antes de ativar recolhas; detalhes e endpoints estão em [documentation/THE_ODDS_API.md](documentation/THE_ODDS_API.md). As migrações correm no arranque do serviço.
