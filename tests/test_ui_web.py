"""The browser app `ui/web/` (step 6b): its committed bundle is current, its types come from the UI server's
OpenAPI file, its packaging is reproducible, and its own Vitest suite passes.

The bundle is committed so running the UI needs no Node (CLAUDE.md §9.10 6b). The build writes a hash of the
sources into ``dist/source-hash.txt``; this file recomputes it without Node, so a source edit without a rebuild
fails here. The hash, both here and in ``ui/web/vite.config.ts``: every file under ``ui/web/`` except ``dist/``,
``node_modules/``, ``DOCS.md``, ``vitest.config.ts``, ``src/test/`` and ``*.test.ts(x)``, plus every ``.css``
under ``ui/theme/``; each as ``<path from ui/>\\0<sha256 of its bytes>\\n``, sorted by path, the whole hashed
with SHA-256 and written ``sha256:<hex>``."""
from __future__ import annotations

import hashlib
import json
import os
import re
import shutil
import subprocess
from pathlib import Path

import pytest

UI = Path(__file__).resolve().parents[1] / "ui"
WEB = UI / "web"
SKIP_DIRS = {"dist", "node_modules"}
SKIP_NAMES = {"DOCS.md", "vitest.config.ts"}
FORBIDDEN_PACKAGES = {"ai-elements", "dagre", "@xyflow/react-ui"}


def _bundle_sources() -> list[Path]:
    files = []
    for path in WEB.rglob("*"):
        rel = path.relative_to(WEB)
        if not path.is_file() or rel.parts[0] in SKIP_DIRS or rel.name in SKIP_NAMES:
            continue
        if rel.parts[:2] == ("src", "test") or re.search(r"\.test\.tsx?$", rel.name):
            continue
        files.append(path)
    files += [p for p in (UI / "theme").rglob("*.css") if p.is_file()]
    return sorted(files, key=lambda p: p.relative_to(UI).as_posix())


def source_hash() -> str:
    lines = "".join(f"{p.relative_to(UI).as_posix()}\0{hashlib.sha256(p.read_bytes()).hexdigest()}\n"
                    for p in _bundle_sources())
    return "sha256:" + hashlib.sha256(lines.encode()).hexdigest()


def test_the_committed_bundle_is_built_from_the_current_sources():
    written = (WEB / "dist" / "source-hash.txt").read_text().strip()
    assert written == source_hash(), "ui/web/dist is older than its sources: run `npm run build` in ui/web"
    assert (WEB / "dist" / "index.html").is_file()


def test_every_file_the_bundle_loads_is_committed():
    """2026-12-08: a branch rebuilt `dist/` and committed `index.html` but not the new asset files, so a checkout
    loaded no script or stylesheet; the files on the builder's disk hid it. Every asset `index.html` names, and
    every chunk a committed script imports, must be tracked by git."""
    if shutil.which("git") is None or not (UI.parent / ".git").exists():
        pytest.skip("not a git checkout: the tracked files cannot be read")
    listed = subprocess.run(["git", "-C", str(UI.parent), "ls-files", "ui/web/dist"], capture_output=True,
                            text=True, check=True).stdout.split()
    tracked = {Path(p).name for p in listed}
    wanted = set(re.findall(r"assets/([\w.-]+)", (WEB / "dist" / "index.html").read_text()))
    for name in [n for n in tracked if n.endswith(".js")]:
        path = WEB / "dist" / "assets" / name
        if path.is_file():
            wanted |= set(re.findall(r"\./([\w.-]+\.(?:js|css))", path.read_text(errors="replace")))
    missing = sorted(wanted - tracked)
    assert not missing, f"ui/web/dist loads files git does not track: {missing} (git add them after `npm run build`)"


def test_the_app_takes_its_colours_from_the_theme():
    """The theme is the only source of colour: the app's stylesheet imports `ui/theme/theme.css` and the
    stand-in it used before the theme landed is gone."""
    assert '@import "../../theme/theme.css"' in (WEB / "src" / "index.css").read_text()
    assert not (WEB / "src" / "theme-fallback.css").exists()


def test_the_types_come_from_the_ui_servers_openapi_file():
    """`src/types/api.ts` names the server's `ui/server/openapi.json` as its source and that file's hash; no
    hand-kept OpenAPI fixture remains beside it (one source of the contract's types)."""
    header = (WEB / "src" / "types" / "api.ts").read_text().splitlines()[1]
    match = re.fullmatch(r"// source: (\S+) sha256:([0-9a-f]{64})", header)
    assert match, header
    server = UI / "server" / "openapi.json"
    assert match[1] == server.relative_to(UI).as_posix(), "regenerate: `npm run types` in ui/web"
    assert match[2] == hashlib.sha256(server.read_bytes()).hexdigest(), "regenerate: `npm run types` in ui/web"
    assert not (WEB / "src" / "test" / "openapi.fixture.json").exists(), "the hand-kept fixture is retired"


def test_each_contract_model_is_one_generated_type():
    """Guard (row E1): `src/types/api.ts` exports exactly the OpenAPI's component schemas, each under its own name
    (beside the generator's root `ApiSchemas`): a field holding a model refers to its type, never to a copy
    (`TopologyCaps1`) the compiler makes of a `$ref` with a description beside it."""
    exported = set(re.findall(r"^export (?:interface|type) (\w+)", (WEB / "src" / "types" / "api.ts").read_text(), re.M))
    components = set(json.loads((UI / "server" / "openapi.json").read_text())["components"]["schemas"])
    assert exported - {"ApiSchemas"} == components


def test_the_packaging_is_reproducible_and_runs_no_install_scripts():
    """Guard: install scripts off, the lockfile committed, Node's major pinned once (`.nvmrc` = `engines`), and no
    package main ruled out."""
    assert "ignore-scripts=true" in (WEB / ".npmrc").read_text().split()
    assert (WEB / "package-lock.json").is_file()
    package = json.loads((WEB / "package.json").read_text())
    major = (WEB / ".nvmrc").read_text().strip()
    assert package["engines"]["node"] == f">={major} <{int(major) + 1}"
    lock = json.loads((WEB / "package-lock.json").read_text())
    installed = {key.rsplit("node_modules/", 1)[-1] for key in lock["packages"] if key}
    assert not FORBIDDEN_PACKAGES & installed


@pytest.mark.slow
def test_the_web_apps_own_suite_passes():
    """Runs Vitest (jsdom, the server mocked at the network edge); skipped, naming why, without Node or the
    installed packages."""
    npx = shutil.which("npx")
    if npx is None:
        pytest.skip("Node is not on PATH (the UI's Vitest suite needs it; running the UI does not)")
    if not (WEB / "node_modules").is_dir():
        pytest.skip("ui/web/node_modules is absent: run `npm ci` in ui/web")
    env = {k: v for k, v in os.environ.items() if k != "XFAIL_OFF"}
    done = subprocess.run([npx, "vitest", "run"], cwd=WEB, env=env, capture_output=True, text=True, timeout=600)
    assert done.returncode == 0, done.stdout[-4000:] + done.stderr[-4000:]


@pytest.mark.slow
def test_the_web_app_type_checks():
    """Guard (row E1): TypeScript accepts the app and its tests against the generated types (`tsc --noEmit`,
    the build's own first step); skipped, naming why, without Node or the installed packages."""
    npx = shutil.which("npx")
    if npx is None:
        pytest.skip("Node is not on PATH (the type check needs it; running the UI does not)")
    if not (WEB / "node_modules").is_dir():
        pytest.skip("ui/web/node_modules is absent: run `npm ci` in ui/web")
    done = subprocess.run([npx, "tsc", "--noEmit", "-p", "tsconfig.json"], cwd=WEB, capture_output=True, text=True,
                          timeout=600)
    assert done.returncode == 0, done.stdout[-4000:] + done.stderr[-4000:]
