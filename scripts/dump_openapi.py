"""Dump FastAPI OpenAPI schema to openapi.json."""

from __future__ import annotations

import json
import os
import sys

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if ROOT not in sys.path:
    sys.path.insert(0, ROOT)

from src.asgi import create_app


def main() -> None:
    app = create_app()
    spec = app.openapi()
    out_path = os.path.join(ROOT, "openapi.json")
    with open(out_path, "w", encoding="utf-8") as f:
        json.dump(spec, f, indent=2)
        f.write("\n")
    print(f"Wrote {out_path}")


if __name__ == "__main__":
    main()
