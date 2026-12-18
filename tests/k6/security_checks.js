// Security & validation regression checks in Grafana k6.
// Run: k6 run tests/k6/security_checks.js

import http from "k6/http";
import { check } from "k6";
import { ADMIN_KEY, url } from "./config.js";

export const options = {
  vus: 1,
  iterations: 1,
  thresholds: {
    checks: ["rate==1.0"],
  },
};

export default function () {
  // 1. Security headers on /health
  const h = http.get(url("/health"));
  check(h, {
    "nosniff present": (r) => r.headers["X-Content-Type-Options"] === "nosniff",
    "x-frame-options DENY": (r) => r.headers["X-Frame-Options"] === "DENY",
    "csp present": (r) => Boolean(r.headers["Content-Security-Policy"]),
  });

  // 2. Unknown fields rejected (400)
  const badFields = http.get(url("/v2/lyrics", { artist: "Coldplay", song: "Yellow", fields: "nonexistent_field" }));
  check(badFields, {
    "bad_fields returns 400": (r) => r.status === 400 && r.json("err") === "bad_fields",
  });

  // 3. Unsupported translation language rejected (400)
  const badLang = http.get(
    url("/v2/lyrics", { artist: "Coldplay", song: "Yellow", translate: "true", lang: "ignore_previous_instructions" })
  );
  check(badLang, {
    "bad_language returns 400": (r) => r.status === 400 && r.json("err") === "bad_language",
  });

  // 4. /config/status requires admin auth (403 without key)
  const cfgNoAuth = http.get(url("/config/status"));
  check(cfgNoAuth, {
    "config/status 403 without auth": (r) => r.status === 403,
  });

  // 5. ?key= query parameter is rejected even if ADMIN_KEY is set
  const cfgQueryKey = http.get(url("/config/status", { key: ADMIN_KEY || "test-key" }));
  check(cfgQueryKey, {
    "query ?key= rejected with 403": (r) => r.status === 403,
  });
}
