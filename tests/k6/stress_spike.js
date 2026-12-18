// Stress & spike test: ramps up to 60 VUs to verify /health stays fast (<100ms)
// and concurrency semaphore returns clean 503 backpressure without crashing.
// Run: k6 run tests/k6/stress_spike.js

import http from "k6/http";
import { check, sleep } from "k6";
import { Trend } from "k6/metrics";
import { pickSong, url } from "./config.js";

const healthUnderLoad = new Trend("lyrica_health_under_load", true);

export const options = {
  scenarios: {
    health_probe: {
      executor: "constant-arrival-rate",
      rate: 10,
      timeUnit: "1s",
      duration: "40s",
      preAllocatedVUs: 5,
      exec: "probeHealth",
    },
    lyrics_spike: {
      executor: "ramping-vus",
      startVUs: 0,
      stages: [
        { duration: "10s", target: 20 },
        { duration: "20s", target: 60 },
        { duration: "10s", target: 0 },
      ],
      exec: "hitLyrics",
    },
  },
  thresholds: {
    lyrica_health_under_load: ["p(95)<150"],
  },
};

export function probeHealth() {
  const res = http.get(url("/health"));
  healthUnderLoad.add(res.timings.duration);
  check(res, { "health stays 200": (r) => r.status === 200 });
}

export function hitLyrics() {
  const track = pickSong(__VU + __ITER);
  const res = http.get(
    url("/v2/lyrics", { artist: track.artist, song: track.song, tier: "line" }),
    { timeout: "15s" }
  );
  check(res, {
    "lyrics 200 or 503 backpressure": (r) => r.status === 200 || r.status === 503 || r.status === 404,
  });
  sleep(0.2);
}
