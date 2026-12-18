// Full API load test covering health, capabilities, v2 lyrics tiers, metadata,
// trending, suggestion, analytics, JioSaavn search, and cache stats.
// Note: start the server with LYRICA_RATELIMIT_ENABLED=false for load testing.
// Run: k6 run tests/k6/full_api.js

import http from "k6/http";
import { check, group, sleep } from "k6";
import { Trend, Rate } from "k6/metrics";
import { pickSong, url } from "./config.js";

const healthLatency = new Trend("lyrica_health_duration", true);
const lyricsLatency = new Trend("lyrica_lyrics_duration", true);
const catalogLatency = new Trend("lyrica_catalog_duration", true);
const apiSuccessRate = new Rate("lyrica_api_success");

export const options = {
  stages: [
    { duration: "15s", target: 10 },
    { duration: "30s", target: 25 },
    { duration: "15s", target: 0 },
  ],
  thresholds: {
    lyrica_health_duration: ["p(50)<50", "p(90)<150", "p(95)<250"],
    lyrica_lyrics_duration: ["p(50)<1500", "p(90)<5000", "p(95)<8000"],
    lyrica_api_success: ["rate>0.90"],
  },
};

export default function () {
  const track = pickSong(__ITER);

  group("health_and_meta", () => {
    const r1 = http.get(url("/health"), { tags: { endpoint: "health" } });
    healthLatency.add(r1.timings.duration);
    apiSuccessRate.add(r1.status === 200);
    check(r1, { "health 200": (r) => r.status === 200 });

    const r2 = http.get(url("/health/ready"), { tags: { endpoint: "ready" } });
    apiSuccessRate.add(r2.status === 200);
    check(r2, { "ready 200": (r) => r.status === 200 });

    const r3 = http.get(url("/v2/capabilities"), { tags: { endpoint: "capabilities" } });
    apiSuccessRate.add(r3.status === 200);
    check(r3, { "capabilities 200": (r) => r.status === 200 });

    const r4 = http.get(url("/v2/health"), { tags: { endpoint: "v2_health" } });
    apiSuccessRate.add(r4.status === 200);
    check(r4, { "v2/health 200": (r) => r.status === 200 });
  });

  group("lyrics_v2", () => {
    for (const tier of ["plain", "line", "word"]) {
      const res = http.get(
        url("/v2/lyrics", { artist: track.artist, song: track.song, tier }),
        { tags: { endpoint: `lyrics_${tier}` }, timeout: "15s" }
      );
      lyricsLatency.add(res.timings.duration);
      apiSuccessRate.add(res.status === 200 || res.status === 503);
      check(res, { [`lyrics ${tier} ok`]: (r) => r.status === 200 || r.status === 503 });
    }
  });

  group("catalog_and_analytics", () => {
    const m = http.get(url("/metadata", { artist: track.artist, song: track.song }), { tags: { endpoint: "metadata" } });
    catalogLatency.add(m.timings.duration);
    apiSuccessRate.add(m.status === 200);

    const t = http.get(url("/trending/", { country: "US", limit: 5 }), { tags: { endpoint: "trending" } });
    catalogLatency.add(t.timings.duration);
    apiSuccessRate.add(t.status === 200);

    const s = http.get(url("/suggestion", { q: track.song, limit: 5 }), { tags: { endpoint: "suggestion" } });
    catalogLatency.add(s.timings.duration);
    apiSuccessRate.add(s.status === 200 || s.status === 502 || s.status === 504);

    const a = http.get(url("/analytics/top-queries/", { limit: 10 }), { tags: { endpoint: "analytics" } });
    catalogLatency.add(a.timings.duration);
    apiSuccessRate.add(a.status === 200);

    const j = http.get(url("/api/jiosaavn/search", { q: track.song }), { tags: { endpoint: "jiosaavn_search" } });
    catalogLatency.add(j.timings.duration);
    apiSuccessRate.add(j.status === 200);
  });

  sleep(0.5);
}
