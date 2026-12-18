// Per-source benchmark: queries /v2/capabilities in setup() and tests every
// loaded lyrics provider with tagged metrics so Grafana can graph p25/p50/p90/p95 per source.
// Run: k6 run tests/k6/sources_benchmark.js

import http from "k6/http";
import { check, sleep } from "k6";
import { Trend, Rate } from "k6/metrics";
import { SONGS, url } from "./config.js";

const sourceDuration = new Trend("lyrica_source_duration", true);
const sourceOk = new Rate("lyrica_source_ok");

export const options = {
  vus: 1,
  iterations: 1,
  thresholds: {
    lyrica_source_duration: ["p(50)<8000", "p(95)<15000"],
  },
};

export function setup() {
  const res = http.get(url("/v2/capabilities"));
  check(res, { "capabilities 200": (r) => r.status === 200 });
  const providers = res.json("providers") || [];
  return { providers };
}

export default function (data) {
  for (const provider of data.providers) {
    for (const track of SONGS) {
      const res = http.get(
        url("/v2/lyrics", {
          artist: track.artist,
          song: track.song,
          sequence: provider,
          tier: "line",
          allow_lower: "true",
        }),
        { tags: { source: provider }, timeout: "12s" }
      );
      sourceDuration.add(res.timings.duration, { source: provider });
      sourceOk.add(res.status === 200, { source: provider });
      check(res, {
        [`${provider} responded`]: (r) => r.status === 200 || r.status === 404 || r.status === 503,
      });
    }
    sleep(0.2);
  }
}
