"use strict";

const config = window.MARBET_CONFIG || {};
const API_BASE = (config.apiBaseUrl || localStorage.getItem("marbet_api_base_url") || "").replace(/\/$/, "");

const NAV_ITEMS = [
  { id: "inicio", label: "Início", icon: "layout-dashboard" },
  { id: "jogos", label: "Jogos", icon: "calendar-days" },
  { id: "prognosticos", label: "Palpites", icon: "chart-no-axes-combined" },
  { id: "resultados", label: "Resultados", icon: "history" },
  { id: "perfil", label: "Perfil", icon: "circle-user-round" },
];

const state = {
  route: "inicio",
  teams: [],
  fixtures: [],
  competitions: [],
  predictions: [],
  picks: [],
  performance: null,
  detail: {},
  history: [],
  user: null,
  selectedFixtureId: null,
  dataError: null,
  dataLoaded: false,
};

const root = document.getElementById("viewRoot");
const apiState = document.getElementById("apiState");
const pageTitle = document.getElementById("pageTitle");
document.getElementById("todayLabel").textContent = new Intl.DateTimeFormat("pt-AO", {
  weekday: "long",
  day: "numeric",
  month: "long",
  timeZone: "Africa/Luanda",
}).format(new Date());

function escapeHtml(value) {
  return String(value ?? "").replace(/[&<>'"]/g, char => ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", "'": "&#39;", '"': "&quot;" })[char]);
}

// Nomes de métodos/modelos nunca são mostrados ao utilizador: tudo é apresentado como "Profissionais".
const TECHNICAL_TERMS = [
  [/\(\s*Dixon[\s-]*Coles\s*(?:e|and|\+|\/)\s*Elo\s*\)/gi, "(Profissionais)"],
  [/Dixon[\s-]*Coles(?:\s+regulari[sz]ado)?(?:\s*\([^)]*\))?/gi, "Profissionais"],
  [/\bElo\b(?:\s+rating)?/gi, "Profissionais"],
  [/\bPoisson\b(?:\s+(?:bivariado|ponderado))?/gi, "Profissionais"],
  [/\(\s*Log[\s-]*Loss\s*\)/gi, ""],
  [/\b(?:Log[\s-]*Loss|Brier(?:\s+score)?)\b/gi, "fiabilidade"],
  [/\b(?:strength-dc|poisson-elo)\b(?:\s+\d+(?:\.\d+)*)?/gi, "Profissionais"],
];

function publicText(value) {
  let text = String(value ?? "");
  TECHNICAL_TERMS.forEach(([pattern, replacement]) => { text = text.replace(pattern, replacement); });
  return text
    .replace(/Profissionais(?:\s*(?:,|e|\+|\/|com)\s*Profissionais)+/gi, "Profissionais")
    .replace(/\s{2,}/g, " ")
    .replace(/\s+([.,;])/g, "$1")
    .trim();
}

function formatDate(value) {
  if (!value) return "Data não disponível";
  const date = new Date(value);
  if (Number.isNaN(date.getTime())) return "Data indisponível";
  return new Intl.DateTimeFormat("pt-AO", { day: "2-digit", month: "short", hour: "2-digit", minute: "2-digit", timeZone: "Africa/Luanda" }).format(date);
}

function formatProbability(value) {
  const number = Number(value);
  return Number.isFinite(number) ? `${Math.round(number * 100)}%` : "—";
}

function confidenceLabel(confidence, level) {
  // O nível vem do motor (critérios objetivos: dados, validação do mercado, calibração, concordância de modelos).
  if (level === "HIGH") return "Confiança elevada";
  if (level === "MODERATE") return "Confiança moderada";
  if (level === "LOW") return "Confiança baixa";
  const number = Number(confidence);
  if (number >= 0.75) return "Confiança alta";
  if (number >= 0.55) return "Confiança média";
  return "Confiança limitada";
}

function planLabel(plan) {
  return { FREE: "Gratuito", VIP: "VIP", ELITE: "Elite" }[plan] || "Gratuito";
}

const PROVIDER_FIXTURE_STATUSES = {
  NS: "SCHEDULED",
  TBD: "SCHEDULED",
  TIMED: "SCHEDULED",
  "1H": "LIVE",
  "2H": "LIVE",
  ET: "LIVE",
  P: "LIVE",
  BT: "LIVE",
  LIVE: "LIVE",
  IN_PLAY: "LIVE",
  HT: "INTERVAL",
  INT: "INTERRUPTED",
  HALF_TIME: "INTERVAL",
  PAUSED: "INTERVAL",
  INTERVAL: "INTERVAL",
  FT: "FINISHED",
  AET: "FINISHED",
  PEN: "FINISHED",
  FINISHED: "FINISHED",
  PST: "POSTPONED",
  POSTPONED: "POSTPONED",
  CANC: "CANCELLED",
  ABD: "INTERRUPTED",
  CANCELLED: "CANCELLED",
  SUSP: "SUSPENDED",
  SUSPENDED: "SUSPENDED",
};

const STALE_LIVE_MS = 4 * 60 * 60 * 1000;

// Um jogo "a decorrer" há mais de 4 h sem atualização do fornecedor não é apresentado como ao vivo:
// fica "Por confirmar". Nunca se assume que terminou: só o estado oficial do fornecedor o decide.
function effectiveFixtureStatus(fixture) {
  const status = providerEffectiveFixtureStatus(fixture);
  if ((status === "LIVE" || status === "INTERVAL") && fixture?.kickoff_at) {
    const kickoff = new Date(fixture.kickoff_at).getTime();
    if (Number.isFinite(kickoff) && Date.now() - kickoff > STALE_LIVE_MS) return "UNKNOWN";
  }
  return status;
}

function providerEffectiveFixtureStatus(fixture) {
  const statistics = fixture?.statistics;
  const rawStatus = statistics?.fixture?.status?.short
    ?? statistics?.status;
  const normalizedRaw = String(rawStatus || "").trim().toUpperCase();
  const providerStatus = PROVIDER_FIXTURE_STATUSES[normalizedRaw];

  const persistedStatus = String(fixture?.status || "").trim().toUpperCase();

  if (["FINISHED", "POSTPONED", "CANCELLED", "SUSPENDED", "INTERRUPTED"].includes(persistedStatus)) {
    return persistedStatus;
  }
  if (providerStatus && providerStatus !== "SCHEDULED") return providerStatus;

  return persistedStatus && persistedStatus !== "UNKNOWN"
    ? persistedStatus
    : providerStatus || "SCHEDULED";
}

function statusLabel(status) {
  const normalized = String(status || "").trim().toUpperCase();
  return {
    SCHEDULED: "Agendado",
    LIVE: "A decorrer",
    INTERVAL: "Intervalo",
    HALF_TIME: "Intervalo",
    HT: "Intervalo",
    PAUSED: "Intervalo",
    FINISHED: "Terminado",
    POSTPONED: "Adiado",
    CANCELLED: "Cancelado",
    POSTPONED: "Adiado",
    SUSPENDED: "Suspenso",
    INTERRUPTED: "Interrompido",
    UNKNOWN: "Por confirmar",
  }[normalized] || "Por confirmar";
}

function marketLabel(market) {
  return { "1X2": "Resultado final", DOUBLE_CHANCE: "Dupla possibilidade", DRAW_NO_BET: "Empate anula aposta", TOTAL_GOALS: "Golos", BTTS: "Ambas marcam", TEAM_GOALS_HOME: "Golos da equipa da casa", TEAM_GOALS_AWAY: "Golos da equipa visitante" }[market] || market;
}

function selectionLabel(selection) {
  return {
    HOME: "Vitória da equipa da casa",
    DRAW: "Empate",
    AWAY: "Vitória da equipa visitante",
    "1X": "Casa ou empate",
    X2: "Empate ou visitante",
    "12": "Casa ou visitante",
    "OVER_0.5": "Mais de 0,5 golos",
    "OVER_1.5": "Mais de 1,5 golos",
    "OVER_2.5": "Mais de 2,5 golos",
    "OVER_3.5": "Mais de 3,5 golos",
    "UNDER_2.5": "Menos de 2,5 golos",
    "UNDER_3.5": "Menos de 3,5 golos",
    YES: "Sim",
    NO: "Não",
  }[selection] || selection;
}

function localDateKey(value) {
  if (!value) return "";
  const date = new Date(value);
  if (Number.isNaN(date.getTime())) return "";
  return new Intl.DateTimeFormat("sv-SE", { timeZone: "Africa/Luanda", year: "numeric", month: "2-digit", day: "2-digit" }).format(date);
}

function uniqueFixtures(fixtures) {
  const seen = new Set();
  return fixtures.filter(fixture => {
    const key = String(fixture.id ?? fixture.provider_fixture_id ?? "");
    if (!key || seen.has(key)) return false;
    seen.add(key);
    return true;
  });
}

function teamBadge(teamId) {
  const team = state.teams.find(item => item.id === teamId);
  const crest = team?.crest_url;
  if (!crest || !/^https:\/\//i.test(crest)) return "";
  return `<img class="team-crest" src="${escapeHtml(crest)}" alt="" loading="lazy" decoding="async">`;
}

function gameCard(fixture, showAnalysis = true) {
  const status = effectiveFixtureStatus(fixture);
  const analysisButton = showAnalysis
    ? `<button class="text-button analysis-button" type="button" data-analysis="${escapeHtml(fixture.id)}">Ver análise</button>`
    : "";
  const score = status === "FINISHED" && fixture.home_score != null && fixture.away_score != null
    ? `<strong class="game-score">${fixture.home_score} – ${fixture.away_score}</strong>`
    : "";
  return `
    <article class="fixture-card">
      <div class="card-top"><span class="competition">${escapeHtml(competitionName(fixture.competition_id))}</span><span class="risk">${statusLabel(status)}</span></div>
      <div class="teams">
        <span class="team-name">${teamBadge(fixture.home_team_id)}${escapeHtml(teamName(fixture.home_team_id))}</span>
        ${score || `<span class="vs">VS</span>`}
        <span class="team-name">${teamBadge(fixture.away_team_id)}${escapeHtml(teamName(fixture.away_team_id))}</span>
      </div>
      <div class="market-row"><span>${formatDate(fixture.kickoff_at)}</span>${analysisButton}</div>
    </article>
  `;
}

function getToken() {
  return localStorage.getItem(config.tokenStorageKey || "marbet_access_token");
}

async function apiRequest(path, options = {}) {
  const retryAuth = options.retryAuth !== false;
  const requestOptions = { ...options };
  delete requestOptions.retryAuth;
  const headers = { "Accept": "application/json", ...(options.headers || {}) };
  const token = getToken();
  if (token) headers.Authorization = `Bearer ${token}`;
  if (options.body) headers["Content-Type"] = "application/json";

  let response;
  try {
    response = await fetch(`${API_BASE}${path}`, { ...requestOptions, headers });
  } catch (_) {
    throw new Error("Não foi possível ligar ao servidor. Tente novamente.");
  }
  if (response.status === 401 && !/\/auth\/(login|register|refresh)$/.test(path) && retryAuth) {
    const refreshToken = localStorage.getItem(config.refreshStorageKey || "marbet_refresh_token");
    if (refreshToken) {
      try {
        const renewed = await fetch(`${API_BASE}/api/v1/auth/refresh`, {
          method: "POST",
          headers: { "Accept": "application/json", "Content-Type": "application/json" },
          body: JSON.stringify({ refresh_token: refreshToken }),
        });
        if (renewed.ok) {
          const tokens = await renewed.json();
          localStorage.setItem(config.tokenStorageKey || "marbet_access_token", tokens.access_token);
          localStorage.setItem(config.refreshStorageKey || "marbet_refresh_token", tokens.refresh_token);
          return apiRequest(path, { ...options, retryAuth: false });
        }
      } catch (_) {}
      localStorage.removeItem(config.tokenStorageKey || "marbet_access_token");
      localStorage.removeItem(config.refreshStorageKey || "marbet_refresh_token");
      state.user = null;
    }
  }
  if (!response.ok) {
    let detail = response.status === 401
      ? path.endsWith("/auth/login") ? "Email ou palavra-passe incorretos." : "A sessão terminou. Entre novamente."
      : "Não foi possível concluir o pedido. Tente novamente.";
    try {
      const payload = await response.json();
      if (response.status === 409) detail = "Este email já tem uma conta.";
      else if (response.status === 422) detail = "Verifique os dados introduzidos.";
      else if (response.status >= 500) detail = "O servidor está temporariamente indisponível.";
      else if (response.status === 403) detail = "Esta área não está disponível para a sua conta.";
    } catch (_) {}
    const error = new Error(detail);
    error.status = response.status;
    throw error;
  }
  if (response.status === 204) return null;
  const contentType = response.headers.get("content-type") || "";
  if (!contentType.includes("application/json")) {
    throw new Error("O servidor está temporariamente indisponível. Tente novamente.");
  }
  return response.json();
}

function setApiState(status, text) {
  apiState.className = `api-state ${status}`;
  if (status === "loading" && text === "A carregar jogos e resultados...") {
    apiState.classList.add("is-fetching");
    apiState.innerHTML = '<span class="visually-hidden">A carregar jogos e resultados...</span><span class="loading-ball" aria-hidden="true">⚽</span>';
    return;
  }
  apiState.innerHTML = `<i data-lucide="${status === "online" ? "wifi" : status === "offline" ? "wifi-off" : "radio-tower"}"></i><span>${escapeHtml(text)}</span>`;
  refreshIcons();
}

function refreshIcons() {
  if (!window.lucide?.createIcons) return;
  window.lucide.createIcons({
    attrs: { "aria-hidden": "true" },
  });
}

function buildNavigation() {
  const html = NAV_ITEMS.map(item => `
    <button class="nav-item ${state.route === item.id ? "active" : ""}" type="button" data-route="${item.id}" aria-label="${item.label}" title="${item.label}">
      <i data-lucide="${item.icon}"></i><span>${item.label}</span>
    </button>
  `).join("");
  document.getElementById("desktopNav").innerHTML = html;
  document.getElementById("mobileNav").innerHTML = html;
  document.querySelectorAll("[data-route]").forEach(button => {
    button.addEventListener("click", () => navigate(button.dataset.route));
  });
}

function navigate(route) {
  state.route = route;
  const item = NAV_ITEMS.find(entry => entry.id === route) || NAV_ITEMS[0];
  pageTitle.textContent = {
    inicio: "Início",
    jogos: "Jogos",
    prognosticos: "Palpites",
    resultados: "Resultados",
    perfil: "Perfil",
  }[route];
  buildNavigation();
  location.hash = route;
  render();
}

function emptyState(title, text, icon = "database") {
  return `<section class="empty-state"><div><i data-lucide="${icon}"></i><h3>${escapeHtml(title)}</h3><p>${escapeHtml(text)}</p></div></section>`;
}

function teamName(teamId) {
  const team = state.teams.find(item => item.id === teamId);
  return team?.name || "Equipa por sincronizar";
}

function competitionName(competitionId) {
  const competition = state.competitions.find(item => item.id === competitionId);
  return competition?.name || "Competição por sincronizar";
}

function predictionFixture(prediction) {
  return state.fixtures.find(item => item.id === prediction.fixture_id);
}

function pct(value) {
  const number = Number(value);
  return Number.isFinite(number) ? `${Math.round(number * 100)}%` : null;
}

function num(value, digits = 1) {
  const number = Number(value);
  return Number.isFinite(number) ? number.toFixed(digits).replace(".", ",") : null;
}

function formLine(label, rationale, side) {
  const form = rationale.form || {};
  const matches = Number(form[`${side}_matches`]);
  if (!Number.isFinite(matches) || matches <= 0) return `<li>${escapeHtml(label)}: forma recente não disponível.</li>`;
  const scored = num(form[`${side}_goals_for_avg`]);
  const conceded = num(form[`${side}_goals_against_avg`]);
  return `<li>${escapeHtml(label)}: nos últimos ${matches} jogos, ${form[`${side}_wins`]}V ${form[`${side}_draws`]}E ${form[`${side}_losses`]}D, ${scored} golos marcados e ${conceded} sofridos por jogo.</li>`;
}

function riskNotes(prediction) {
  const r = prediction.rationale || {};
  if (Array.isArray(r.risks) && r.risks.length) return r.risks;
  const notes = [];
  const fewest = Math.min(Number(r.home_matches) || 0, Number(r.away_matches) || 0);
  if (fewest > 0 && fewest < 8) notes.push(`Uma das equipas tem apenas ${fewest} jogos no histórico, por isso a estimativa é menos estável.`);
  if (Number(prediction.confidence) < 0.55) notes.push("Confiança limitada: poucos dados ou análise ainda pouco validada.");
  if (Number.isFinite(Number(r.edge)) && Number(r.edge) < 0.06) notes.push("A vantagem sobre a média histórica é pequena.");
  if (r.calibrated === false) notes.push("As probabilidades ainda não foram calibradas com resultados suficientes.");
  notes.push("O futebol tem muita variância: mesmo uma probabilidade alta falha com frequência.");
  return notes;
}

function analysisDetails(prediction, home, away) {
  const r = prediction.rationale || {};
  const lines = [];
  const gh = num(r.expected_goals_home, 2);
  const ga = num(r.expected_goals_away, 2);
  if (gh !== null && ga !== null) {
    lines.push(`<li>Golos esperados pelos Profissionais: ${escapeHtml(home)} ${gh} – ${ga} ${escapeHtml(away)}${r.most_likely_score ? ` (resultado mais provável: ${escapeHtml(r.most_likely_score)})` : ""}.</li>`);
  }
  const base = pct(r.base_rate);
  if (base !== null) lines.push(`<li>Média histórica deste resultado nesta competição: ${base}. Estimativa Profissionais: ${pct(prediction.probability)}.</li>`);
  lines.push(formLine(home, r, "home"));
  lines.push(formLine(away, r, "away"));
  const h2hMatches = Number(r.form?.h2h_matches ?? r.h2h_matches);
  if (Number.isFinite(h2hMatches) && h2hMatches > 0) {
    lines.push(`<li>Confrontos diretos disponíveis: ${h2hMatches} jogo(s).</li>`);
  }
  if (Number.isFinite(Number(r.finished_matches)) && Number(r.finished_matches) > 0) {
    lines.push(`<li>Calculado com ${r.finished_matches} jogos terminados (${r.home_matches ?? "?"} da equipa da casa e ${r.away_matches ?? "?"} da visitante).</li>`);
  }
  (Array.isArray(r.factors_for) ? r.factors_for : []).forEach(text => lines.push(`<li>${escapeHtml(publicText(text))}</li>`));
  if (r.analysed_at) lines.push(`<li>Análise feita em ${escapeHtml(formatDate(r.analysed_at))} com a análise Profissionais${Array.isArray(r.data_sources) && r.data_sources.length ? `; dados de ${escapeHtml(r.data_sources.join(", "))}` : ""}.</li>`);
  const odds = r.odds || {};
  if (odds.assessed) {
    lines.push(`<li>Melhor odd observada: ${Number(odds.price).toFixed(2)} (${escapeHtml(odds.bookmaker_key)}); probabilidade justa ${pct(odds.fair_probability)}, edge ${pct(odds.edge)}, EV ${pct(odds.expected_value)}. Capturada em ${escapeHtml(formatDate(odds.captured_at))}.</li>`);
  } else {
    lines.push("<li>Sem odds atuais e completas correspondidas a este jogo; não é apresentada oportunidade de aposta.</li>");
  }
  if (!lines.length) return "<p>Ainda não há dados suficientes para apresentar uma explicação.</p>";
  return `<ul class="analysis-list">${lines.join("")}</ul><p class="analysis-title">Principais riscos</p><ul class="analysis-list">${riskNotes(prediction).map(note => `<li>${escapeHtml(publicText(note))}</li>`).join("")}</ul>`;
}

function predictionCard(prediction, highlight = false) {
  const fixture = predictionFixture(prediction);
  if (!fixture) return "";
  const home = teamName(fixture.home_team_id);
  const away = teamName(fixture.away_team_id);
  const competition = competitionName(fixture.competition_id);
  const probability = formatProbability(prediction.probability);
  const percentageValue = Math.min(100, Math.max(0, Math.round(Number(prediction.probability || 0) * 100)));
  const percentage = `${percentageValue}%`;
  const date = formatDate(fixture.kickoff_at);
  const odds = prediction.rationale?.odds;
  const oddsLabel = odds?.assessed ? `Odd ${Number(odds.price).toFixed(2)} · ${escapeHtml(odds.bookmaker_key)}` : "Odds indisponíveis";

  return `
    <article class="prediction-card ${highlight ? "highlight" : ""}">
      <div class="card-top"><span class="competition">${escapeHtml(competition)}</span><span class="risk">${confidenceLabel(prediction.confidence, prediction.rationale?.confidence_level)}</span></div>
      <div class="teams"><span class="team-name">${teamBadge(fixture.home_team_id)}${escapeHtml(home)}</span><span class="vs">VS</span><span class="team-name">${teamBadge(fixture.away_team_id)}${escapeHtml(away)}</span></div>
      <div class="market-row">
        <div class="prediction-data">
          <small>Probabilidade estimada</small>
          <small>${escapeHtml(marketLabel(prediction.market))} · ${escapeHtml(selectionLabel(prediction.selection))}</small>
          <small>${oddsLabel}</small>
          <span class="prediction-date">${escapeHtml(date)}</span>
        </div>
        <div class="probability-ring" style="--probability: ${percentage}" role="img" aria-label="Probabilidade estimada: ${escapeHtml(probability)}"><span>${probability}</span></div>
      </div>
      <details class="analysis-details"><summary>Ver análise completa</summary>${analysisDetails(prediction, home, away)}</details>
      <button class="text-button analysis-button" type="button" data-analysis="${escapeHtml(fixture.id)}">Todas as estimativas deste jogo</button>
    </article>
  `;
}

function upcomingPicks() {
  const now = Date.now();
  return state.picks
    .filter(item => {
      const fixture = predictionFixture(item);
      return fixture && effectiveFixtureStatus(fixture) === "SCHEDULED" && new Date(fixture.kickoff_at).getTime() > now;
    })
    .sort((a, b) => new Date(predictionFixture(a).kickoff_at) - new Date(predictionFixture(b).kickoff_at));
}

function ensureDetail(fixtureId) {
  if (state.detail[fixtureId]) return;
  state.detail[fixtureId] = "loading";
  apiRequest(`/api/v1/intelligence/fixtures/${encodeURIComponent(fixtureId)}/probabilities`)
    .then(data => { state.detail[fixtureId] = data.predictions || []; })
    .catch(() => { state.detail[fixtureId] = "error"; })
    .finally(() => { if (state.route === "prognosticos") render(); });
}

function marketTable(fixtureId) {
  const fixture = state.fixtures.find(item => item.id === fixtureId);
  if (fixture && effectiveFixtureStatus(fixture) === "FINISHED") {
    return `<article class="panel market-table"><h3>Estimativas indisponíveis</h3><p class="prediction-disclaimer">Este jogo já terminou. O MarBet não apresenta estimativas como previsão futura. A análise histórica é usada apenas para avaliar palpites publicados antes do início.</p></article>`;
  }
  const data = state.detail[fixtureId];
  if (data === "loading" || !data) return `<p class="prediction-disclaimer">A carregar as estimativas deste jogo...</p>`;
  if (data === "error") return `<p class="prediction-disclaimer">Não foi possível carregar as estimativas deste jogo.</p>`;
  if (!data.length) return `<p class="prediction-disclaimer">Sem estimativas para este jogo: não há dados suficientes das duas equipas.</p>`;
  const rows = data.filter(item => item.status !== "VOID").map(item => {
    const published = item.rationale?.published_pick ? ` <small class="published-tag">palpite publicado</small>` : "";
    return `<div class="row"><span>${escapeHtml(marketLabel(item.market))} · ${escapeHtml(selectionLabel(item.selection))}${published}</span><strong>${formatProbability(item.probability)}</strong></div>`;
  }).join("");
  return `<article class="panel market-table"><h3>Estimativas Profissionais para este jogo</h3>${rows}<p class="prediction-disclaimer">Só se publica uma oportunidade por jogo quando existem odds atuais correspondidas e os critérios de edge e EV são cumpridos.</p></article>`;
}

function renderInicio() {
  if (state.dataError) return emptyState("Dados indisponíveis", "Não foi possível carregar jogos e resultados. Tente novamente.", "wifi-off");
  const today = localDateKey(new Date());
  const now = Date.now();
  const allToday = uniqueFixtures(state.fixtures
    .filter(item => localDateKey(item.kickoff_at) === today)
    .sort((a, b) => new Date(a.kickoff_at) - new Date(b.kickoff_at)));
  const todayGames = allToday;
  const todayIds = new Set(todayGames.map(item => String(item.id)));
  const upcoming = uniqueFixtures(state.fixtures
    .filter(item => ["SCHEDULED", "LIVE", "INTERVAL"].includes(effectiveFixtureStatus(item)))
    .filter(item => localDateKey(item.kickoff_at) > today)
    .filter(item => new Date(item.kickoff_at).getTime() > now)
    .filter(item => !todayIds.has(String(item.id)))
    .sort((a, b) => new Date(a.kickoff_at) - new Date(b.kickoff_at)));
  const picks = upcomingPicks();
  const best = picks
    .sort((a, b) => Number(b.rationale?.edge || 0) - Number(a.rationale?.edge || 0))
    .slice(0, 3);
  const recentResults = uniqueFixtures(state.fixtures
    .filter(item => effectiveFixtureStatus(item) === "FINISHED")
    .filter(item => item.home_score != null && item.away_score != null)
    .sort((a, b) => new Date(b.kickoff_at) - new Date(a.kickoff_at)));
  const recent = recentResults.slice(0, 3);
  const featuredFixture = todayGames[0] || upcoming[0] || null;
  const greeting = new Date().getHours() < 12 ? "Bom dia" : new Date().getHours() < 18 ? "Boa tarde" : "Boa noite";
  return `
    <section class="home-hero">
      <div class="home-hero-copy"><p class="eyebrow">${escapeHtml(greeting)} · INTELIGÊNCIA DESPORTIVA</p><span class="hero-index">MARBET / MATCH INTELLIGENCE</span><h2>O jogo começa muito antes do apito.</h2><p class="welcome-note">Leitura precisa de partidas, probabilidades e desempenho.</p><div class="hero-actions"><button class="primary-button" type="button" data-route="jogos">Explorar jogos <i data-lucide="arrow-up-right"></i></button><button class="secondary-button" type="button" data-route="prognosticos">Ver prognósticos</button></div></div>
      <article class="hero-match ${featuredFixture ? "has-fixture" : "no-fixture"}">
        ${featuredFixture ? `<div class="hero-match-top"><span>JOGO EM DESTAQUE</span><span class="fixture-status">${statusLabel(effectiveFixtureStatus(featuredFixture))}</span></div><div class="hero-match-teams"><div class="hero-team">${teamBadge(featuredFixture.home_team_id)}<strong>${escapeHtml(teamName(featuredFixture.home_team_id))}</strong></div><span class="hero-match-vs">VS</span><div class="hero-team">${teamBadge(featuredFixture.away_team_id)}<strong>${escapeHtml(teamName(featuredFixture.away_team_id))}</strong></div></div><div class="hero-match-foot"><span>${escapeHtml(competitionName(featuredFixture.competition_id))}</span><strong>${escapeHtml(formatDate(featuredFixture.kickoff_at))}</strong></div>` : `<div class="hero-pitch" aria-hidden="true"><span></span></div><div class="hero-empty-copy"><span>CAMPO / 01</span><strong>À espera do próximo jogo.</strong><small>Os jogos confirmados aparecem aqui.</small></div>`}
      </article>
    </section>
    ${state.dataLoaded ? `<section class="dashboard-metrics" aria-label="Resumo de atividade"><article><i data-lucide="calendar-days" aria-hidden="true"></i><div><span>Jogos hoje</span><strong>${todayGames.length}</strong></div></article><article><i data-lucide="chart-no-axes-combined" aria-hidden="true"></i><div><span>Palpites disponíveis</span><strong>${picks.length}</strong></div></article><article><i data-lucide="history" aria-hidden="true"></i><div><span>Resultados recentes</span><strong>${recentResults.length}</strong></div></article></section>` : ""}
    <div class="home-feed-grid">
      <section class="home-today"><div class="section-head"><div><p class="eyebrow">AGENDA / 01</p><h2>Jogos de hoje</h2></div><button class="text-link" type="button" data-route="jogos">Calendário completo <i data-lucide="arrow-up-right"></i></button></div>${todayGames.length ? `<div class="fixture-stack">${todayGames.slice(0, 4).map(item => gameCard(item)).join("")}</div>` : emptyState("Sem jogos para hoje", "Os jogos confirmados para hoje aparecerão aqui.", "calendar-days")}</section>
      <div class="home-insight-column"><section class="home-picks"><div class="section-head"><div><p class="eyebrow">ANÁLISE / 02</p><h2>Oportunidades em foco</h2></div><button class="icon-link" type="button" data-route="prognosticos" aria-label="Ver todos os prognósticos" title="Ver todos os prognósticos"><i data-lucide="arrow-up-right"></i></button></div>${best.length ? `<div class="prediction-stack">${best.slice(0, 2).map((item, index) => predictionCard(item, index === 0)).join("")}</div>` : emptyState("Sem oportunidades", "Os prognósticos surgem quando há dados suficientes.", "chart-no-axes-combined")}</section><section class="home-recent"><div class="section-head"><div><p class="eyebrow">HISTÓRICO / 03</p><h2>Resultados recentes</h2></div><button class="icon-link" type="button" data-route="resultados" aria-label="Ver resultados" title="Ver resultados"><i data-lucide="arrow-up-right"></i></button></div>${recent.length ? `<div class="fixture-stack compact">${recent.slice(0, 2).map(item => gameCard(item, false)).join("")}</div>` : emptyState("Sem resultados recentes", "Os resultados oficiais aparecerão depois dos jogos.", "history")}</section></div>
    </div>
    <section class="upcoming-section"><div class="section-head"><div><p class="eyebrow">AGENDA / 04</p><h2>Próximos jogos</h2></div></div>${upcoming.length ? `<div class="fixture-grid">${upcoming.slice(0, 3).map(item => gameCard(item)).join("")}</div>` : emptyState("Sem próximos jogos", "Os próximos jogos aparecerão quando forem atualizados.", "calendar-days")}</section>
  `;
}

function renderJogos() {
  if (state.dataError) return emptyState("Jogos indisponíveis", "Não foi possível carregar os jogos. Tente novamente.", "wifi-off");
  if (!state.fixtures.length) return emptyState("Ainda não há jogos", "Quando os dados desportivos forem atualizados, os jogos reais aparecerão aqui.", "calendar-days");
  const groups = new Map();
  state.fixtures.slice(0, 60).forEach(fixture => {
    const key = String(fixture.competition_id ?? "unknown");
    if (!groups.has(key)) groups.set(key, []);
    groups.get(key).push(fixture);
  });
  return `<section class="view-intro"><p class="eyebrow">CENTRO DE PARTIDAS</p><h2>Calendário de jogos</h2><p>${Math.min(state.fixtures.length, 60)} partidas disponíveis na agenda.</p></section><div class="competition-groups">${Array.from(groups.entries()).map(([competitionId, fixtures], index) => `<section class="competition-group"><header><span class="competition-index">${String(index + 1).padStart(2, "0")}</span><h3>${escapeHtml(competitionName(competitionId))}</h3><span class="competition-count">${fixtures.length} jogos</span></header><div class="fixture-list">${fixtures.map(item => gameCard(item)).join("")}</div></section>`).join("")}</div>`;
}

function renderPrognosticos() {
  if (state.dataError) return emptyState("Análises indisponíveis", "Não foi possível carregar os palpites. Tente novamente.", "wifi-off");
  const picks = upcomingPicks();
  const selected = state.selectedFixtureId;
  const visible = selected ? picks.filter(item => item.fixture_id === selected) : picks;
  if (!selected && !visible.length) return emptyState("Sem palpites disponíveis", "Sem oportunidade publicada: são necessárias odds atuais correspondidas e critérios de edge e EV cumpridos.", "chart-no-axes-combined");
  const fixture = selected ? state.fixtures.find(item => item.id === selected) : null;
  const clear = selected ? `<button class="filter-button" type="button" data-clear-selection>Ver todos os palpites</button>` : "";
  if (selected) ensureDetail(selected);
  const empty = selected && !visible.length
    ? `${fixture ? gameCard(fixture, false) : ""}<p class="prediction-disclaimer">Este jogo foi analisado, mas não existe uma oportunidade que cumpra os critérios estatísticos e de odds atuais. As probabilidades são apenas estimativas do modelo, não recomendações de aposta.</p>`
    : "";
  return `
    ${selected ? `<div class="section-head selection-head"><div><p class="eyebrow">DOSSIÊ DE PARTIDA</p><h2>Análise do jogo</h2></div>${clear}</div>` : `<section class="view-intro"><p class="eyebrow">INTELIGÊNCIA / PROBABILIDADES</p><h2>Prognósticos e valor</h2><p>Estimativas calculadas com os dados disponíveis. Não garantem resultados.</p></section>`}
    <p class="prediction-disclaimer">As probabilidades são estimativas e não garantem resultados.</p>
    ${empty}
    ${visible.length ? `<div class="prediction-grid">${visible.slice(0, 40).map((item, index) => predictionCard(item, index === 0)).join("")}</div>` : ""}
    ${selected ? marketTable(selected) : ""}
  `;
}

function renderResultados() {
  if (state.dataError) return emptyState("Resultados indisponíveis", "Não foi possível carregar os resultados. Tente novamente.", "wifi-off");
  const correct = state.history.filter(item => item.status === "SETTLED" && item.is_correct === true).length;
  const incorrect = state.history.filter(item => item.status === "SETTLED" && item.is_correct === false).length;
  const pending = state.history.filter(item => item.status === "PENDING").length;
  const total = correct + incorrect;
  const perf = state.performance?.markets || {};
  const perfRows = Object.entries(perf).sort(([a], [b]) => (a === "TOTAL" ? -1 : b === "TOTAL" ? 1 : a.localeCompare(b))).map(([key, m]) => {
    const rawRate = Number(m.hit_rate);
    const rate = Number.isFinite(rawRate) ? Math.min(100, Math.max(0, Math.round(rawRate * 100))) : null;
    const market = key === "TOTAL" ? "Todos os mercados" : escapeHtml(marketLabel(key));
    return `<div class="market-performance-row"><div class="market-performance-head"><div><strong>${market}</strong><small>${Number(m.samples) || 0} amostras</small></div><strong>${rate === null ? "—" : `Acerto ${rate}%`}</strong></div><div class="market-performance-track"><span style="width:${rate ?? 0}%"></span></div></div>`;
  }).join("");
  const accuracy = total ? `${Math.round(correct / total * 100)}%` : "—";
  const errorRate = total ? `${Math.round(incorrect / total * 100)}%` : "—";
  const accuracyValue = total ? Math.round(correct / total * 100) : 0;
  const correctNoun = correct === 1 ? "acerto" : "acertos";
  const evaluatedNoun = total === 1 ? "resultado concluído" : "resultados concluídos";
  if (!state.history.length) return emptyState("Ainda não há resultados", "Os palpites publicados e os respetivos resultados confirmados aparecerão aqui.", "history");
  const historyCard = item => {
    const fixture = predictionFixture(item);
    const settled = item.status === "SETTLED";
    const resultLabel = !settled ? "PENDENTE" : item.is_correct ? "ACERTO" : "ERRO";
    const resultClass = !settled ? "" : item.is_correct ? "result-hit" : "result-miss";
    const score = fixture && fixture.home_score != null && fixture.away_score != null ? `${fixture.home_score} – ${fixture.away_score}` : "Resultado por confirmar";
    const probability = item.rationale?.first_probability != null ? formatProbability(item.rationale.first_probability) : formatProbability(item.probability);
    return `<article class="history-row"><div><strong>${escapeHtml(fixture ? `${teamName(fixture.home_team_id)} – ${teamName(fixture.away_team_id)}` : "Jogo")}</strong><small>${escapeHtml(fixture ? competitionName(fixture.competition_id) : "Competição")}</small><small>${escapeHtml(formatDate(fixture?.kickoff_at))}</small><small>Palpite: ${escapeHtml(marketLabel(item.market))} · ${escapeHtml(selectionLabel(item.selection))}</small><small>Probabilidade publicada: ${probability}</small><small>Resultado final: ${escapeHtml(score)}</small></div><strong class="${resultClass}">${resultLabel}</strong></article>`;
  };
  const hits = state.history.filter(item => item.status === "SETTLED" && item.is_correct === true);
  const misses = state.history.filter(item => item.status === "SETTLED" && item.is_correct === false);
  const pendingItems = state.history.filter(item => item.status === "PENDING");
  return `
    <section class="view-intro"><p class="eyebrow">DESEMPENHO / HISTÓRICO</p><h2>Resultados e consistência</h2><p>Indicadores calculados a partir dos palpites publicados e avaliados.</p></section>
    <section class="results-overview" aria-label="Resumo de desempenho">
      <article class="accuracy-panel"><div class="accuracy-ring" style="--accuracy:${accuracyValue}%" role="img" aria-label="Taxa de acerto: ${accuracy}"><span>${accuracy}</span><small>acerto</small></div><div><p class="eyebrow">Desempenho confirmado</p><h2>Palpites avaliados</h2><p>${correct} ${correctNoun} em ${total} ${evaluatedNoun}</p></div></article>
      <div class="result-summary" aria-label="Indicadores de resultados"><article><span>Total avaliados</span><strong>${total}</strong></article><article><span>Acertos</span><strong>${correct}</strong></article><article><span>Erros</span><strong>${incorrect}</strong></article><article><span>Taxa de erro</span><strong>${errorRate}</strong></article><article><span>Pendentes</span><strong>${pending}</strong></article></div>
    </section>
    ${perfRows ? `<article class="panel market-table"><h3>Desempenho por mercado</h3>${perfRows}<p class="prediction-disclaimer">Amostras pequenas variam muito.</p></article>` : ""}
    <div class="section-head"><div><h2>Palpites acertados</h2></div></div>
    ${hits.length ? hits.map(historyCard).join("") : emptyState("Sem acertos avaliados", "Os acertos aparecerão quando houver histórico terminado confirmado.", "circle-check")}
    <div class="section-head"><div><h2>Palpites errados</h2></div></div>
    ${misses.length ? misses.map(historyCard).join("") : emptyState("Sem erros avaliados", "Os erros aparecerão quando houver histórico terminado confirmado.", "circle-x")}
    <div class="section-head"><div><h2>Palpites pendentes</h2></div></div>
    ${pendingItems.length ? pendingItems.map(historyCard).join("") : emptyState("Sem palpites pendentes", "Não existem palpites publicados aguardando um resultado confirmado.", "clock")}
    <div class="section-head"><div><h2>Histórico completo</h2></div></div>
    ${state.history.map(historyCard).join("")}
  `;
}

function renderPerfil() {
  return `
    <section class="view-intro"><p class="eyebrow">ESPAÇO PESSOAL</p><h2>Perfil e conta</h2><p>Gerencie seu acesso e consulte os dados disponíveis.</p></section>
    <div class="profile-layout"><article class="profile-card"><div class="profile-card-top"><span>MARBET MEMBER</span><i data-lucide="shield-check" aria-hidden="true"></i></div><div class="avatar">${state.user ? escapeHtml(state.user.display_name?.[0]?.toUpperCase()) : "M"}</div><h2>${state.user ? escapeHtml(state.user.display_name) : "Visitante"}</h2><p class="eyebrow">${state.user ? planLabel(state.user.plan) : "Plano gratuito"}</p><button class="primary-button" id="profileAuthButton" type="button">${state.user ? "Terminar sessão" : "Entrar ou criar conta"}</button></article><article class="profile-details"><div class="section-head"><div><p class="eyebrow">CONTA / DADOS</p><h2>Informações da conta</h2></div></div><div class="row"><span>Email</span><strong>${state.user ? escapeHtml(state.user.email) : "Não autenticado"}</strong></div><div class="row"><span>Validade do plano</span><strong>Não indicada</strong></div><div class="row"><span>Favoritos</span><strong>Não configurados</strong></div><div class="row"><span>Notificações</span><strong>Não configuradas</strong></div></article></div>
  `;
}

function render() {
  if (state.route === "inicio") root.innerHTML = renderInicio();
  if (state.route === "jogos") root.innerHTML = renderJogos();
  if (state.route === "prognosticos") root.innerHTML = renderPrognosticos();
  if (state.route === "resultados") root.innerHTML = renderResultados();
  if (state.route === "perfil") root.innerHTML = renderPerfil();
  root.querySelectorAll("[data-route]").forEach(button => button.addEventListener("click", () => navigate(button.dataset.route)));
  root.querySelectorAll("[data-analysis]").forEach(button => button.addEventListener("click", () => {
    state.selectedFixtureId = button.dataset.analysis;
    navigate("prognosticos");
  }));
  root.querySelectorAll("[data-clear-selection]").forEach(button => button.addEventListener("click", () => {
    state.selectedFixtureId = null;
    render();
  }));
  const profileButton = document.getElementById("profileAuthButton");
  if (profileButton) profileButton.addEventListener("click", state.user ? logout : openAuth);
  const accountName = state.user ? state.user.display_name : "Conta MarBet";
  document.querySelector("#profileMini strong").textContent = accountName;
  document.querySelector("#profileMini small").textContent = state.user ? planLabel(state.user.plan) : "Entrar";
  refreshIcons();
}

async function loadData() {
  if (!API_BASE) {
    state.dataError = "API não configurada";
    setApiState("offline", "Não foi possível ligar ao servidor. Tente novamente.");
    render();
    return;
  }

  state.dataError = null;
  setApiState("loading", "A carregar jogos e resultados...");
  try {
    await apiRequest("/health/live");

    const [teams, fixtures, competitions, picks, performance, history, providers] = await Promise.all([
      apiRequest("/api/v1/data/teams?limit=500"),
      loadFixtures(),
      apiRequest("/api/v1/data/competitions"),
      apiRequest("/api/v1/intelligence/picks?limit=60"),
      apiRequest("/api/v1/intelligence/performance"),
      apiRequest("/api/v1/intelligence/history?limit=500"),
      apiRequest("/api/v1/data/providers/status"),
    ]);

    state.teams = teams;
    state.fixtures = fixtures;
    state.competitions = competitions;
    state.picks = picks;
    state.performance = performance;
    state.detail = {};
    state.history = history;
    if (state.selectedFixtureId && !fixtures.some(item => item.id === state.selectedFixtureId)) {
      state.selectedFixtureId = null;
    }

    if (getToken()) {
      try {
        state.user = await apiRequest("/api/v1/auth/me");
      } catch (error) {
        state.user = null;
        if (error.status !== 401) showToast(error.message);
      }
    }

    const statuses = Object.values(providers);
    const hasSuccessfulSync = statuses.some(item => item.latest_sync?.status === "SUCCESS");
    const hasFailedSync = statuses.some(item => item.latest_sync?.status === "FAILED");
    const hasConfiguredProvider = statuses.some(item => item.configured);
    if (hasSuccessfulSync && fixtures.length) setApiState("online", "Dados desportivos atualizados");
    else if (hasFailedSync && !fixtures.length) setApiState("offline", "Não foi possível atualizar os jogos. Tente novamente mais tarde.");
    else if (fixtures.length) setApiState("online", hasFailedSync ? "Dados disponíveis; algumas competições não foram atualizadas" : "Dados desportivos disponíveis");
    else if (hasSuccessfulSync) setApiState("loading", "Fontes consultadas; ainda não há jogos disponíveis");
    else if (hasConfiguredProvider) setApiState("loading", "Sistema de dados configurado; à espera da primeira atualização");
    else setApiState("offline", "Os dados desportivos ainda não estão configurados");
  } catch (error) {
    state.dataError = error.message;
    setApiState("offline", error.message);
  } finally {
    state.dataLoaded = true;
    render();
  }
}

function luandaDayRange() {
  const key = localDateKey(new Date());
  const start = new Date(`${key}T00:00:00+01:00`);
  const end = new Date(start.getTime() + 24 * 60 * 60 * 1000);
  return { start: start.toISOString(), end: end.toISOString() };
}

// Pedidos separados: jogos de hoje, próximos e resultados recentes.
// Um único pedido com limite fazia com que os jogos agendados (muitos) empurrassem hoje e os resultados para fora.
function loadFixtures() {
  const { start, end } = luandaDayRange();
  const q = params => new URLSearchParams(params).toString();
  const open = ["SCHEDULED", "LIVE", "INTERVAL"].map(s => `status=${s}`).join("&");
  return Promise.all([
    apiRequest(`/api/v1/data/fixtures?${q({ date_from: start, date_to: end, order: "asc", limit: 500 })}`),
    apiRequest(`/api/v1/data/fixtures?${open}&${q({ date_from: end, order: "asc", limit: 500 })}`),
    apiRequest(`/api/v1/data/fixtures?${q({ status: "FINISHED", order: "desc", limit: 500 })}`),
  ]).then(groups => uniqueFixtures(groups.flat()));
}

function showToast(message) {
  const toast = document.getElementById("toast");
  toast.textContent = message;
  toast.classList.add("visible");
  window.setTimeout(() => toast.classList.remove("visible"), 2800);
}

const authDialog = document.getElementById("authDialog");
const authForm = document.getElementById("authForm");
let registerMode = false;

document.getElementById("authCloseButton").addEventListener("click", () => authDialog.close());

function openAuth() {
  registerMode = false;
  document.getElementById("authTitle").textContent = "Entrar";
  document.getElementById("authSubmit").textContent = "Entrar";
  document.getElementById("displayNameField").hidden = true;
  document.getElementById("displayName").required = false;
  document.getElementById("authError").textContent = "";
  authDialog.showModal();
}

function logout() {
  localStorage.removeItem(config.tokenStorageKey || "marbet_access_token");
  localStorage.removeItem(config.refreshStorageKey || "marbet_refresh_token");
  state.user = null;
  showToast("Sessão terminada");
  render();
}

document.getElementById("authModeButton").addEventListener("click", () => {
  registerMode = !registerMode;
  document.getElementById("authTitle").textContent = registerMode ? "Criar conta" : "Entrar";
  document.getElementById("authSubmit").textContent = registerMode ? "Criar conta" : "Entrar";
  document.getElementById("displayNameField").hidden = !registerMode;
  document.getElementById("displayName").required = registerMode;
  document.getElementById("password").autocomplete = registerMode ? "new-password" : "current-password";
  document.getElementById("authError").textContent = "";
});

authForm.addEventListener("submit", async event => {
  event.preventDefault();

  const email = document.getElementById("email").value.trim();
  const password = document.getElementById("password").value;
  const displayName = document.getElementById("displayName").value.trim();
  const errorElement = document.getElementById("authError");
  errorElement.textContent = "";

  try {
    if (registerMode) {
      await apiRequest("/api/v1/auth/register", { method: "POST", body: JSON.stringify({ email, display_name: displayName, password }) });
      showToast("Conta criada. Entre com as credenciais.");
      registerMode = false;
      document.getElementById("authTitle").textContent = "Entrar";
      document.getElementById("authSubmit").textContent = "Entrar";
      document.getElementById("displayNameField").hidden = true;
      document.getElementById("displayName").required = false;
      document.getElementById("displayName").value = "";
      return;
    }

    const tokens = await apiRequest("/api/v1/auth/login", { method: "POST", body: JSON.stringify({ email, password }) });
    localStorage.setItem(config.tokenStorageKey || "marbet_access_token", tokens.access_token);
    localStorage.setItem(config.refreshStorageKey || "marbet_refresh_token", tokens.refresh_token);
    state.user = await apiRequest("/api/v1/auth/me");
    authDialog.close();
    showToast("Sessão iniciada");
    render();
  } catch (error) {
    errorElement.textContent = error.message;
  }
});

document.getElementById("profileMini").addEventListener("click", () => state.user ? navigate("perfil") : openAuth());
document.getElementById("refreshButton").addEventListener("click", loadData);

const initialRoute = location.hash.replace("#", "");
const initialItem = NAV_ITEMS.find(item => item.id === initialRoute);
if (initialItem) {
  state.route = initialItem.id;
  pageTitle.textContent = initialItem.label;
}

buildNavigation();
render();
loadData();
window.addEventListener("load", refreshIcons);

if ("serviceWorker" in navigator) {
  window.addEventListener("load", () => navigator.serviceWorker.register("/sw.js").catch(() => {}));
}
