"""Coding pipelines: the coder processes that write toolkit code (CLAUDE.md §9.7 kind B).

:mod:`backend` is the contract every pipeline implements (``CodingPipeline``, ``PipelineServices``);
one pipeline drives one model, named together on the ``coder`` role in ``config/models.yaml``.
:mod:`harness` holds which pairings exist, which implementation a member's ``harness:`` selects
(``PIPELINES``) and the launch checks over them; the implementations live beside it.
"""

from auto_research.sandbox.coder.harness import (
    HARNESS_ENDPOINTS,
    check_coder_harness_available,
    check_coder_harness_supported,
    check_pipeline_conformance,
    coder_member,
)

__all__ = [
    "HARNESS_ENDPOINTS",
    "check_coder_harness_available",
    "check_coder_harness_supported",
    "check_pipeline_conformance",
    "coder_member",
]
