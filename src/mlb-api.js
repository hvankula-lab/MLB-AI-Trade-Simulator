// Centralized client for MLB Stats API (public JSON endpoints; no API key).
export const MLB_API_BASE = "https://statsapi.mlb.com/api/v1";
export const MLB_SEASON = new Date().getFullYear();

const cache = new Map();
const CACHE_MS = 30_000;

export async function mlbGet(path, { cacheMs = CACHE_MS } = {}) {
  const url = new URL(path.startsWith("http") ? path : MLB_API_BASE + (path.startsWith("/") ? path : "/" + path));
  if (url.hostname !== "statsapi.mlb.com" || !url.pathname.startsWith("/api/")) {
    throw new Error("Blocked request: only MLB Stats API endpoints are allowed.");
  }
  const key = url.toString();
  const cached = cache.get(key);
  if (cached && Date.now() - cached.time < cacheMs) return cached.data;

  const controller = new AbortController();
  const timeout = setTimeout(() => controller.abort(), 15_000);
  try {
    const response = await fetch(url, {
      method: "GET",
      headers: { Accept: "application/json" },
      signal: controller.signal
    });
    if (!response.ok) throw new Error("MLB Stats API returned HTTP " + response.status + " for " + url.pathname);
    const data = await response.json();
    cache.set(key, { time: Date.now(), data });
    return data;
  } catch (error) {
    if (error.name === "AbortError") throw new Error("MLB Stats API request timed out. Try again.");
    throw error;
  } finally {
    clearTimeout(timeout);
  }
}

export async function getTeams(season = MLB_SEASON) {
  const data = await mlbGet("/teams?sportId=1&season=" + season + "&activeStatus=Y");
  return data.teams || [];
}

export async function getTeamRoster(teamId, season = MLB_SEASON, rosterType = "active") {
  return mlbGet("/teams/" + encodeURIComponent(teamId) + "/roster?rosterType=" + encodeURIComponent(rosterType) + "&season=" + season);
}

export async function searchPeople(name) {
  return mlbGet("/people/search?names=" + encodeURIComponent(name) + "&sportIds=1");
}

export async function getPlayerStats(playerId, group, season = MLB_SEASON) {
  return mlbGet("/people/" + encodeURIComponent(playerId) + "/stats?stats=yearByYear&group=" + encodeURIComponent(group) + "&season=" + season);
}

export async function getStandings(season = MLB_SEASON) {
  return mlbGet("/standings?leagueId=103,104&season=" + season + "&standingsTypes=regularSeason&hydrate=team");
}

export async function getSchedule(date, teamId) {
  const params = new URLSearchParams({ sportId: "1", date });
  if (teamId) params.set("teamId", teamId);
  return mlbGet("/schedule?" + params.toString());
}
