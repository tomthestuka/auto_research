"""Is the Qwen (Alibaba Model Studio) account able to make an inference call yet?

Run this after activating Model Studio in the console; it answers in seconds and costs nothing
when the account is still refused.

    python scripts/check_qwen_entitlement.py

Background (measured 2026-08-24): the configured ``sk-ws-`` key authenticates against the
International (Singapore) host and lists 162 models, but every inference call is refused with
``AccessDenied.Unpurchased``. Alibaba's error reference gives that code exactly one meaning —
"Alibaba Cloud Model Studio service has not been activated on your account" — with a four-step
remedy ending in activating Model Studio and agreeing to the service terms. It is not a credit or
purchase gate, and new accounts get 1M free tokens per eligible model on the International
endpoint for 90 days after activation.

The key is region-pinned: it is recognised on ``dashscope-intl`` and rejected as ``InvalidApiKey``
on the Beijing and US hosts, so activation must be done in the **Singapore / International**
region to match it.

The ``/apps/anthropic`` endpoint is deliberately not probed for entitlement here. It answers
``invalid api-key`` for this key under every header shape, which is the documented behaviour of a
plan-exclusive base URL: the Coding and Token plans issue their own keys and require their own
hosts. That is a separate credential, not this one failing.

Prints the exact string to paste back, and never prints any part of the key.
"""

from __future__ import annotations

import json
import os
import sys
import urllib.error
import urllib.request

from dotenv import load_dotenv

#: Every host Model Studio documents, because the key class decides which one accepts it and
#: the prefix is not always documented. Measured 2026-08-24: an `sk-ws-` pay-as-you-go key is
#: valid on `dashscope-intl` alone, while an `sk-mr-` Coding Plan key is valid on `coding-intl`
#: alone -- and on that host `/responses` 404s, so a Coding Plan key can drive neither the Codex
#: coder harness nor the chat adapter, both of which speak the Responses dialect.
HOSTS = (
    ("pay-as-you-go SG", "https://dashscope-intl.aliyuncs.com/compatible-mode/v1"),
    ("pay-as-you-go US", "https://dashscope-us.aliyuncs.com/compatible-mode/v1"),
    ("pay-as-you-go HK", "https://cn-hongkong.dashscope.aliyuncs.com/compatible-mode/v1"),
    ("coding plan", "https://coding-intl.dashscope.aliyuncs.com/v1"),
    ("token plan SG", "https://token-plan.ap-southeast-1.maas.aliyuncs.com/compatible-mode/v1"),
    ("trial SG", "https://trial.ap-southeast-1.maas.aliyuncs.com/compatible-mode/v1"),
)

#: The host our code can actually use: the chat adapter and the Codex harness both speak the
#: Responses dialect, which only the pay-as-you-go hosts serve.
USABLE = "https://dashscope-intl.aliyuncs.com/compatible-mode/v1"

#: One flagship and one cheap model. If activation is the only thing that was missing, both
#: answer; if only some models are eligible, the difference is itself the finding.
MODELS = ("qwen3.8-max", "qwen-flash")


def _auth_probe(base: str, key: str) -> tuple[bool, str]:
    """Cheapest possible check that a key is valid for a host: list models, spend nothing."""
    request = urllib.request.Request(base + "/models", headers={"Authorization": f"Bearer {key}"})
    try:
        with urllib.request.urlopen(request, timeout=45) as response:
            data = json.loads(response.read().decode())
            return True, f"200 OK ({len(data.get('data', []))} models)"
    except urllib.error.HTTPError as exc:
        body = exc.read()[:200].decode(errors="replace")
        try:
            parsed = json.loads(body)
            detail = (
                parsed.get("code")
                or (parsed.get("error") or {}).get("code")
                or parsed.get("message")
            )
        except Exception:  # noqa: BLE001 — a non-JSON body is still a result
            detail = body[:80]
        return False, f"{exc.code} {detail}"
    except Exception as exc:  # noqa: BLE001
        return False, type(exc).__name__


def _infer(base: str, key: str, model: str) -> tuple[bool, str]:
    """A real (tiny) inference call: authentication is not entitlement."""
    body = {"model": model, "messages": [{"role": "user", "content": "say ok"}], "max_tokens": 5}
    request = urllib.request.Request(
        base + "/chat/completions",
        data=json.dumps(body).encode(),
        headers={"Authorization": f"Bearer {key}", "Content-Type": "application/json"},
    )
    try:
        with urllib.request.urlopen(request, timeout=60) as response:
            return True, f"200 OK"
    except urllib.error.HTTPError as exc:
        return False, f"{exc.code} {exc.read()[:160].decode(errors='replace')}"
    except Exception as exc:  # noqa: BLE001
        return False, type(exc).__name__


def main() -> int:
    load_dotenv()
    key = os.environ.get("DASHSCOPE_API_KEY", "")
    if not key:
        print("DASHSCOPE_API_KEY is unset; nothing to check.")
        return 2
    print(f"key: {len(key)} chars, prefix {key[:6]}\n")

    accepted = []
    for label, base in HOSTS:
        ok, detail = _auth_probe(base, key)
        mark = "  <-- key valid here" if ok else ""
        print(f"  {label:18s} {detail}{mark}")
        if ok:
            accepted.append((label, base))

    print()
    if not accepted:
        print("This key is not valid on ANY documented host. Check the region and the key class.")
        return 1

    for label, base in accepted:
        models = json.loads(
            urllib.request.urlopen(
                urllib.request.Request(base + "/models",
                                       headers={"Authorization": f"Bearer {key}"}),
                timeout=45,
            ).read().decode()
        )["data"]
        model = models[0]["id"]
        ok, detail = _infer(base, key, model)
        print(f"  inference on {label} ({model}): {detail}")
        if ok and base == USABLE:
            print("\nENTITLED and on the host our code uses. The Qwen row needs no code change:")
            print("  AUTO_RESEARCH_LIVE_MODEL_TESTS=1 pytest tests/test_live_schema_matrix.py -k dashscope")
            print("  AUTO_RESEARCH_LIVE_CODER_MATRIX=1 pytest tests/test_live_coder_matrix.py -k dashscope")
            return 0
        if ok:
            print(f"\nWorks, but on {label}, not on the pay-as-you-go host our code needs.")
            print("The Coding and Token plans serve Chat Completions only (/responses 404s there),")
            print("while both the chat adapter and the Codex coder harness speak Responses.")
            return 1

    print("\nThe key authenticates but cannot infer.")
    print("AccessDenied.Unpurchased  -> activate Model Studio for this region in the console.")
    print("invalid/expired token     -> the plan behind this key needs renewing or regenerating.")
    return 1


if __name__ == "__main__":
    sys.exit(main())
