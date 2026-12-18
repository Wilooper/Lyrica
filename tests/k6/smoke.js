// Quick 1-VU smoke test to verify all core Lyrica endpoints are up and healthy.
// Run: k6 run tests/k6/smoke.js

import http from "k6/http";
import { check, sleep } from "k6";
import { url } from "./config.js";

export const options = {
  vus: 1,
  iterations: 3,
  thresholds: {
    http_req_failed: ["rate<0.05"],
    http_req_duration: ["p(95)<3000"],
  },
};

export default function () {
  const health = http.get(url("/health"));
  check(health, {
    "health 200": (r) => r.status === 200,
    "health has nosniff": (r) => r.headers["X-Content-Type-Options"] === "nosniff",
  });

  const ready = http.get(url("/health/ready"));
  check(ready, { "ready 200": (r) => r.status === 200 });

  const caps = http.get(url("/v2/capabilities"));
  check(caps, {
    "capabilities 200": (r) => r.status === 200,
    "capabilities v2": (r) => r.json("v") === 2,
  });

  const lyrics = http.get(url("/v2/lyrics", { artist: "Coldplay", song: "Yellow", tier: "line" }));
  check(lyrics, {
    "lyrics 200 or 503": (r) => r.status === 200 || r.status === 503,
  });

  const stats = http.get(url("/cache/stats"));
  check(stats, { "cache stats 200": (r) => r.status === 200 });

  sleep(1);
}
