// Shared configuration and helpers for Grafana k6 tests against Lyrica.

export const BASE_URL = (__ENV.BASE_URL || "http://127.0.0.1:5002").replace(/\/+$/, "");
export const ADMIN_KEY = __ENV.ADMIN_KEY || "";

export const SONGS = [
  { artist: "Coldplay", song: "Yellow", duration: 266 },
  { artist: "Queen", song: "Bohemian Rhapsody", duration: 354 },
  { artist: "Adele", song: "Hello", duration: 295 },
  { artist: "The Weeknd", song: "Blinding Lights", duration: 200 },
  { artist: "Ed Sheeran", song: "Shape of You", duration: 233 },
];

export function pickSong(iter) {
  return SONGS[iter % SONGS.length];
}

export function qs(params) {
  return Object.entries(params)
    .filter(([, v]) => v !== undefined && v !== null && v !== "")
    .map(([k, v]) => `${encodeURIComponent(k)}=${encodeURIComponent(String(v))}`)
    .join("&");
}

export function url(path, params = {}) {
  const query = qs(params);
  return query ? `${BASE_URL}${path}?${query}` : `${BASE_URL}${path}`;
}
