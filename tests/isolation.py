"""Process state a test changes, changed only through ``monkeypatch`` (ruled 2026-12-01, row T2).

``monkeypatch.delenv(name, raising=False)`` on an absent variable records nothing, so when the code under
test then sets it (``load_dotenv`` in ``env.check_required_env``), the value survives the test.
:func:`unset_env` records each name first, so the undo removes whatever the test left there.
``tests/conftest.py`` ``_a_process_state_unchanged`` fails a test that leaves ``os.environ`` changed.
"""

from __future__ import annotations

from typing import Any


def unset_env(monkeypatch: Any, *names: str) -> None:
    """Unset ``names`` for this test, recorded so that ``monkeypatch``'s undo puts back what was there
    before (absent stays absent, even when the code under test sets it)."""
    for name in names:
        monkeypatch.setenv(name, "")
        monkeypatch.delenv(name)
