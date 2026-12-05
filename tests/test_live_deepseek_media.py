"""Row DS live probe: what ``deepseek-flash`` takes through the Responses dialect (2026-12-02).

An image and a PDF go through production's ``ModelHandle`` (the PDF as the local parse, the sanitiser's
route for a member whose capability entry says ``documents: false``), and one raw Responses request
carries the PDF inline as ``input_file``: DeepSeek's document-parsing guide says a document "can be
referenced only by file_id", so the inline form is expected refused. Costs cents.
"""

from __future__ import annotations

import asyncio
import base64
import hashlib
import os
from datetime import UTC, datetime

import httpx
import pytest

from auto_research.models import media_probe
from auto_research.models.providers import provider_for
from auto_research.models.types import ModelHandle, RoleModelConfig
from auto_research.schemas import DocumentRef, FigureRef

pytestmark = pytest.mark.live


def _flash_handle() -> ModelHandle:
    config = RoleModelConfig(name="m", provider="deepseek", model="deepseek-flash")
    return ModelHandle(role="analyst", config=config, provider=provider_for("deepseek"))


def test_flash_takes_an_image_and_a_parsed_pdf_and_refuses_an_inline_pdf(tmp_path):
    if not os.environ.get("DEEPSEEK_API_KEY"):
        pytest.skip("DEEPSEEK_API_KEY not set")
    png = media_probe._tiny_png(tmp_path / "a.png")
    pdf = media_probe._tiny_pdf(tmp_path / "a.pdf")
    now = datetime.now(UTC)
    figure = FigureRef(path=png, caption="c", mime_type="image/png", produced_by="p", created_at=now,
                       sha256=hashlib.sha256(png.read_bytes()).hexdigest())
    document = DocumentRef(path=pdf, title="t", mime_type="application/pdf", created_at=now,
                           sha256=hashlib.sha256(pdf.read_bytes()).hexdigest())
    handle = _flash_handle()
    assert asyncio.run(media_probe._probe(handle, "an image", figure)) is None
    assert asyncio.run(media_probe._probe(handle, "a PDF", document)) is None
    body = {"model": "deepseek-flash", "max_output_tokens": 50, "input": [{"role": "user", "content": [
        {"type": "input_file", "filename": "a.pdf",
         "file_data": "data:application/pdf;base64," + base64.b64encode(pdf.read_bytes()).decode()},
        {"type": "input_text", "text": "Reply OK"}]}]}
    reply = httpx.post("https://api.deepseek.com/responses", json=body, timeout=60,
                       headers={"Authorization": "Bearer " + os.environ["DEEPSEEK_API_KEY"]})
    print("inline input_file ->", reply.status_code, reply.text[:300])
    if reply.status_code in (401, 429) or reply.status_code >= 500:
        pytest.skip(f"inconclusive: HTTP {reply.status_code}")
    assert reply.status_code == 400 and "Files API" in reply.text
