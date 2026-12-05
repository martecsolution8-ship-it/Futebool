# The Odds API

## Configuração no Render

No serviço `marbet-api`, configurar `THE_ODDS_API_KEY` como secret (não a incluir no frontend nem em commits). Definir `THE_ODDS_API_SPORTS` com sport keys ativas, separadas por vírgula; a configuração inicial usa `soccer_epl`. `THE_ODDS_API_REGIONS` aceita regiões como `uk,eu`. Os mercados pedidos por omissão são `h2h,totals,btts` e são limitados aos disponíveis para cada sport.

`THE_ODDS_API_SYNC_INTERVAL_MINUTES` controla a recolha (mínimo efetivo de 5 minutos); `THE_ODDS_API_MAX_ODDS_AGE_MINUTES` limita a idade aceite pelo motor; `THE_ODDS_API_QUOTA_WARNING_REMAINING` define o limiar do alerta; `THE_ODDS_API_MIN_CREDITS_RESERVE` protege o saldo remanescente. O worker existente agenda recolhas a cada 30 minutos por omissão e consulta uma competição por vez, respeitando a ordem da lista configurada.

## Endpoints The Odds API v4 usados

- `GET /v4/sports` para desportos.
- `GET /v4/sports/{sport}/events` para eventos (consulta administrativa/cacheada).
- `GET /v4/sports/{sport}/odds` com mercados featured `h2h`/`totals`, `regions`, `oddsFormat=decimal` e `dateFormat=iso` para a recolha agregada.
- `GET /v4/sports/{sport}/events/{eventId}/markets` para descobrir mercados recentemente vistos por bookmaker (cache de uma hora; a lista não é exaustiva).
- `GET /v4/sports/{sport}/events/{eventId}/odds` para mercados não featured confirmados por evento, incluindo `btts` quando listado.

`/sports` e `/events` não consomem créditos segundo a documentação oficial. Os pedidos de odds custam por mercado e região; mercados extra por evento têm um limite configurável `THE_ODDS_API_EVENT_MARKETS_PER_SYNC` (predefinição 2), e os ciclos param antes da reserva estimada.

A chave é enviada pelo backend no header `x-api-key`, como recomendado pela documentação oficial para maior privacidade; endpoints administrativos MarBet exigem `ADMIN`/`SUPERADMIN` (estado e revisão também aceitam `ANALYST`). A integração regista `x-requests-last`, `x-requests-used` e `x-requests-remaining`, aplica cache, retry limitado em `429`/`5xx` e não repete um ciclo concluído antes do intervalo configurado.

## Persistência e correspondência

`odds_snapshots` guarda evento, fixture quando associado, bookmaker, mercado, seleção, linha, preço decimal, captura arredondada a cinco minutos e payload bruto. `is_opening` identifica a primeira captura observada pelo MarBet, não necessariamente a abertura real do mercado; `is_closing` identifica capturas feitas nos últimos dez minutos antes do início. Uma chave única torna reprocessar a mesma janela uma atualização, sem apagar o histórico de janelas anteriores. A migração `0005_odds_snapshots` é aditiva; downgrade remove apenas a tabela e as colunas de quota introduzidas por esta revisão.

O matcher associa primeiro por ID já conhecido e, em seguida, por nomes de equipas normalizados exatamente com início até três horas de diferença. Correspondências difusas ou múltiplas não são ligadas automaticamente; ficam em `/api/v1/odds/admin/unmatched` para revisão. Uma associação manual exige papel administrativo.

## Valor e limitações

O motor só publica oportunidades em mercados com conjunto completo de seleções do mesmo bookmaker e captura recente. Edge é `probabilidade do modelo - probabilidade justa sem margem`; EV é `probabilidade do modelo × odd oferecida - 1`. Exige os limiares configurados para ambos. Double chance, draw-no-bet e golos por equipa não são avaliados até existir suporte de mercado completo e mapeado.

Odds atuais não são odds históricas. CLV só é calculável quando existir uma captura marcada como fecho antes do início; não se inferem fechos nem resultados históricos. Sem `THE_ODDS_API_KEY`, a sincronização é ignorada, as tentativas e picks sem odds são bloqueados, e a integração não deve ser declarada operacional.

## Operações administrativas MarBet

- `GET /api/v1/odds/admin/status`
- `GET /api/v1/odds/admin/sports`
- `GET /api/v1/odds/admin/sports/{sport_key}/events`
- `GET /api/v1/odds/admin/sports/{sport_key}/events/{event_id}/markets`
- `POST /api/v1/odds/admin/sync/{sport_key}`
- `GET /api/v1/odds/admin/unmatched`
- `GET /api/v1/odds/admin/movements?fixture_id=...`
- `POST /api/v1/odds/admin/match/{provider_event_id}` com `{"fixture_id":"..."}`