"""The harness: the guard-free agent loop's building blocks (Phase 3 step 1).

Its own source imports only the standard library and ``auto_research.{models, monitor, schemas,
env, config_paths}`` (``tests/test_harness_tools.py`` checks the boundary).
"""

from auto_research.harness.tools import Tool, ToolOutcome, ToolSet

__all__ = ["Tool", "ToolOutcome", "ToolSet"]
