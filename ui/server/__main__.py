"""``python -m ui.server [--port N]`` (step 6b, row S0; ``ui/server/DOCS.md``): a fresh token, the
sign-in URL printed, uvicorn on 127.0.0.1 alone; ``--openapi`` writes ``ui/server/openapi.json`` (the
web's TypeScript source) and exits."""

from __future__ import annotations

import argparse
import json
import secrets
from pathlib import Path
from typing import Any

import uvicorn

from ui.server.app import create_app

#: The port served when none is given (main's ruling 8).
DEFAULT_PORT = 8765
HERE = Path(__file__).resolve().parent
#: The built web bundle.
DIST = HERE.parent / "web" / "dist"
#: The committed OpenAPI document.
OPENAPI = HERE / "openapi.json"


def openapi_document() -> dict[str, Any]:
    """The app's OpenAPI as JSON reads it back (an app built with a placeholder token and the default port)."""
    app = create_app(token="placeholder", port=DEFAULT_PORT, dist=DIST)
    return json.loads(json.dumps(app.openapi()))


def main(argv: list[str] | None = None) -> None:
    parser = argparse.ArgumentParser(prog="python -m ui.server", description="The agent map's UI server.")
    parser.add_argument("--port", type=int, default=DEFAULT_PORT, help="the port on 127.0.0.1")
    parser.add_argument("--openapi", action="store_true", help=f"write {OPENAPI.name} and exit")
    args = parser.parse_args(argv)
    if args.openapi:
        OPENAPI.write_text(json.dumps(openapi_document(), sort_keys=True, indent=2) + "\n", encoding="utf-8")
        return
    token = secrets.token_urlsafe(32)
    print(f"sign in: http://127.0.0.1:{args.port}/auth?token={token}", flush=True)
    uvicorn.run(create_app(token=token, port=args.port, dist=DIST), host="127.0.0.1", port=args.port,
                proxy_headers=False)


if __name__ == "__main__":
    main()
