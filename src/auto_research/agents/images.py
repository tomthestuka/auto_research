"""The image budget at a turn boundary (B4, human rulings B3/B6/B8 of 2026-10-18).

Moved into the harness (``auto_research.harness.context``, Phase 3 step 1, B5); re-exported here
under its old names as read-only bindings: a test that patches a value patches
``harness.context``'s own name (``keep_newest`` reads it there). A figure the next turn's transcript leaves out is named by its handle in the
transcript's index lines, and ``view_receipt`` shows it again.
"""

from auto_research.harness.context import (  # noqa: F401 — re-exported under the old names
    IMAGE_BUDGET_COUNT,
    IMAGE_BUDGET_TOKENS,
    IMAGE_LOW_WATER_COUNT,
    IMAGE_LOW_WATER_TOKENS,
    MAX_IMAGE_TOKENS,
    MAX_LONG_EDGE,
    UNREADABLE_IMAGE_TOKENS,
    _cost,
    _tokens_cached,
    image_tokens,
    keep_newest,
)
