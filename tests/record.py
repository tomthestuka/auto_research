"""A test's result record with one writer per name (ruled 2026-12-01, row T2).

A live harness hands one record to its scenario and writes its own facts into it afterwards. When both
pick one name, the later write silently replaces the earlier and the assertion reads the wrong fact
(``test_live_coder_wait.py``'s ``status_after``, 2026-12-01: the scenario's coder state overwritten by the
helper's ``git status``, so the cell could never pass). :class:`Record` refuses a second write to a name
at the write, naming it; :meth:`Record.replace` is the one deliberate overwrite.
"""

from __future__ import annotations

from typing import Any


class Record(dict):
    """A ``dict`` whose every key is written once: ``record[k] = v`` on an existing ``k`` raises
    ``KeyError`` naming it, as do ``update``, ``setdefault`` over an existing key with another value, and
    ``|=``. Reading, ``json.dumps`` and ``{**record}`` behave as a plain dict."""

    def __setitem__(self, key: Any, value: Any) -> None:
        if key in self:
            raise KeyError(f"{key!r} written twice: a test's record has one writer per name "
                           f"(held {self[key]!r}, then given {value!r})")
        super().__setitem__(key, value)

    def update(self, *args: Any, **kwargs: Any) -> None:  # type: ignore[override]
        for key, value in dict(*args, **kwargs).items():
            self[key] = value

    def setdefault(self, key: Any, default: Any = None) -> Any:
        if key not in self:
            self[key] = default
        return self[key]

    def __ior__(self, other: Any) -> "Record":  # type: ignore[override]
        self.update(other)
        return self

    def replace(self, key: Any, value: Any) -> None:
        """Overwrite ``key`` on purpose (a fact the same writer refines)."""
        super().__setitem__(key, value)
