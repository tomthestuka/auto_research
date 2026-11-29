"""Row RC1: typed blocks hold JSON lines, validated at every write and edit.

A block code reads field by field (a brief's records, checks, arguments, returns and dependencies)
holds one JSON object per line, parsed by Python's ``json`` and validated by the block's model when
``write_report``/``edit_report`` saves the brief; a bad line is refused at once, naming the block,
the line, the field and an example of what to write. The worker's ``tool_request`` and the lead's
tool brief use the same types. Driven through the production report tools of a worker and of a
lead's cycle (``author_chain`` included); nothing is faked.
"""

from __future__ import annotations

import asyncio
import json
from typing import get_args

from auto_research.agents.react import (
    AUTHOR_CHAIN_TOOL,
    LEAD_REPORT_FIELDS,
    LEAD_STATUS_VALUES,
    WRITE_REPORT_TOOL,
    LeadCycle,
    ReadOnlyToolProvider,
    ReportWorkspace,
    author_chain_tool_def,
)
from auto_research.provenance.inputs import ARG_KINDS
from auto_research.schemas import AnalystReport
from auto_research.schemas.toolspec import ArgumentKind
from tests.report_composition import with_report_tools
from tests.test_chain_advance import _link
from tests.test_report_diagnostics import _worker

RECORD = {"store": "db", "bucket": "raw", "key": "obs/1 2/evt|a.fits", "version_id": "v3"}
REQUEST = (
    "# proposed_tool_name\nfold_curve\n# science_context\nfolding is missing\n"
    "# expected_behavior\nfolds a light curve on a period\n"
)
#: The signature and returns every tool brief states (user ruling 1), when a test writes none of its own.
SIGNATURE = {"# arguments": '# arguments\n{"name": "period_s", "kind": "parameter"}\n',
             "# returns": '# returns\n{"key": "folded"}\n'}


def _run(coro):
    return asyncio.run(coro)


def _lead(tmp_path):
    from tests.chain_stub import holder_source

    holder, cycle = holder_source()
    provider = with_report_tools(holder)
    provider.report_workspace = ReportWorkspace(
        report_path=tmp_path / "r.jsonl", report_model=AnalystReport, catalog={},
        prose_fields=LEAD_REPORT_FIELDS, status_values=LEAD_STATUS_VALUES, briefs=cycle.briefs,
    )
    return provider, cycle


def _request(provider, body: str):
    body += "".join(block for header, block in SIGNATURE.items() if header not in body)
    return _run(provider.execute(WRITE_REPORT_TOOL, {"report": "tool_request", "content": REQUEST + body}))


def test_the_argument_kinds_are_the_toolkit_contracts():
    """One list of argument kinds: the brief's type names exactly the kinds a manifest may declare."""
    assert get_args(ArgumentKind) == ARG_KINDS


def test_a_worker_files_typed_blocks_and_may_leave_the_records_to_the_lead(tmp_path):
    provider, ws = _worker(tmp_path)
    ws.brief_ids = ("tool_request",)
    out = _request(provider, (
        '# arguments\n{"name": "period_s", "kind": "parameter", "type": "float", "default": 1.5}\n'
        '{"name": "events", "kind": "record"}\n'
        '# returns\n{"key": "profile", "type": "list[float]"}\n'
    ))
    assert not out.is_error, out.text
    request = ws.briefs["tool_request"].value
    assert request.validation_data == []  # the lead completes them from the catalog
    assert [(a.name, a.kind, a.default) for a in request.arguments] == [
        ("period_s", "parameter", 1.5), ("events", "record", None)]
    assert [r.key for r in request.returns] == ["profile"]
    # The stored brief renders the same lines, unset fields left out.
    document = ws.briefs["tool_request"].document()
    assert '{"name": "events", "kind": "record"}' in document.split("\n")


def test_a_bad_line_is_refused_by_block_line_and_field_and_nothing_is_saved(tmp_path):
    provider, ws = _worker(tmp_path)
    ws.brief_ids = ("tool_request",)
    assert not _request(provider, f"# validation_data\n{json.dumps(RECORD)}\n").is_error
    cases = {
        # Prose holding three '|' was once filed as a store record (RC notes).
        "IXPE 01002901 | Cyg X-1 | 2-8 keV | soft": ("# validation_data line 1:", "is not JSON"),
        '{"store": "db", "bucket": "raw", "key": "k"}': ("# validation_data line 1:", "field 'version_id' is missing"),
        '{"store": "db", "bucket": "", "key": "k", "version_id": "v"}': ("line 1:", "field 'bucket' is empty"),
        '{"store": "db", "bucket": "b", "key": "k", "version_id": "v", "obsid": "0100"}': (
            "line 1:", "field 'obsid' is not one of its fields (store, bucket, key, version_id)"),
        '["db", "raw", "k", "v"]': ("line 1:", "is not a JSON object"),
    }
    for line, (where, why) in cases.items():
        out = _request(provider, f"# validation_data\n{line}\n")
        assert out.is_error and where in out.text and why in out.text, (line, out.text)
        assert 'e.g. {"store": "db", "bucket": "raw"' in out.text  # what to write instead
        assert ws.briefs["tool_request"].value.validation_data[0].key == RECORD["key"]  # unchanged
    out = _request(provider, '# arguments\n{"name": "a", "kind": "data"}\n{"name": "b", "kind": "input"}\n')
    assert out.is_error and "# arguments line 2: field 'kind' reads \"input\"" in out.text
    assert "'data', 'parameter', 'path', 'setting', 'output' or 'record'" in out.text
    out = _request(provider, '# arguments\n{"name": "a", "kind": "data"}\n{"name": "a", "kind": "path"}\n')
    assert out.is_error and "# arguments line 2: name 'a' is on line 1 too" in out.text
    out = _request(provider, '# returns\n- {"key": "k"}\n')
    assert out.is_error and "# returns line 1:" in out.text and "starting with '{'" in out.text


def test_the_lead_keeps_at_least_one_record_and_names_dependencies_on_earlier_links(tmp_path):
    provider, cycle = _lead(tmp_path)
    second = {**_link(1), "depends_on": [{"link": "spec1"}, {"tool": "fit_powerlaw"}],
              "arguments": [{"name": "spectrum", "kind": "data", "description": "spec1's product"}],
              "returns": [{"key": "pd", "type": "float"}]}
    # A link may name only an earlier link of its chain: spec1 cannot build on spec2.
    later = _run(provider.execute(AUTHOR_CHAIN_TOOL, {
        "first_link": {**_link(0), "depends_on": [{"link": "spec2"}]}, "additional_links": [second]}))
    assert later.is_error and "first_link: # depends_on line 1: 'spec2' is not an earlier link" in later.text
    assert not cycle.briefs, "nothing was filed"
    filed = _run(provider.execute(AUTHOR_CHAIN_TOOL, {"first_link": _link(0), "additional_links": [second]}))
    assert not filed.is_error, filed.text
    spec2 = cycle.briefs["spec2"].value
    assert [(d.link, d.tool) for d in spec2.depends_on] == [("spec1", None), (None, "fit_powerlaw")]
    assert spec2.arguments[0].kind == "data" and spec2.returns[0].key == "pd"
    # The document the coder, the CI pipeline and the co-lead read carries the typed lines.
    document = cycle.briefs["spec2"].document()
    assert '{"link": "spec1"}' in document and '{"key": "pd", "type": "float"}' in document

    def edit(report, old, new):
        return _run(provider.execute("edit_report", {"report": report, "old_string": old, "new_string": new}))

    out = edit("spec2", '{"link": "spec1"}', '{"link": "spec3"}')
    assert out.is_error and "# depends_on line 1: 'spec3' is not an earlier link of this chain (its earlier " \
                            "links: spec1)" in out.text
    out = edit("spec1", "# depends_on\n", '# depends_on\n{"link": "spec1"}\n')
    assert out.is_error and "its earlier links: none" in out.text
    out = edit("spec2", '{"link": "spec1"}', '{"link": "spec1", "tool": "x"}')
    assert out.is_error and "# depends_on line 1: name exactly one target" in out.text
    # The lead's brief keeps at least one record: the CI pipeline copies them into its store.
    record = json.dumps(spec2.validation_data[0].model_dump(mode="json"))
    out = edit("spec2", record + "\n", "")
    assert out.is_error and "# validation_data is empty; this brief needs it" in out.text
    assert cycle.briefs["spec2"].value == spec2  # every refusal changed nothing


def test_author_chain_offers_the_typed_fields_under_strict_mode():
    link = author_chain_tool_def()["input_schema"]["properties"]["first_link"]
    for name, keys in (("arguments", ["name", "kind", "type", "default", "description"]),
                       ("returns", ["key", "type", "description", "role"]), ("depends_on", ["link", "tool"])):
        items = link["properties"][name]["items"]
        assert items["required"] == keys and items["additionalProperties"] is False, name
    assert link["properties"]["arguments"]["items"]["properties"]["kind"]["enum"] == list(ARG_KINDS)


def test_the_coders_seed_carries_the_typed_fields():
    """The coding session's opening message holds the brief whole, its signature included."""
    from auto_research.sandbox.merge_flow import _initial_message
    from auto_research.schemas import ToolSpec

    spec = ToolSpec.model_validate({**_link(1), "depends_on": [{"link": "spec1"}],
                                    "arguments": [{"name": "spectrum", "kind": "data"}],
                                    "returns": [{"key": "pd", "type": "float"}]})
    seed = json.loads(_initial_message(spec, "").split("```json\n", 1)[1].split("\n```", 1)[0])
    assert seed["arguments"][0]["kind"] == "data" and seed["returns"][0]["key"] == "pd"
    assert seed["depends_on"] == [{"link": "spec1"}]  # a field never written is left out


def test_one_typed_block_is_checked_on_its_own():
    """The parse check of a typed block stands alone (the report pipeline's parse job wraps it)."""
    from auto_research.agents.report_edit import TOOLSPEC_BLOCKS, parse_jsonl

    returns = next(b for b in TOOLSPEC_BLOCKS if b.field == "returns")
    items, problems = parse_jsonl(returns, ['{"key": "pd"}', "", '{"key": "pd"}', '{"type": "float"}'])
    assert items == [{"key": "pd"}]
    # A line is named by its place below the header, blank lines counted.
    assert problems == [
        "# returns line 3: key 'pd' is on line 1 too; write each key once.",
        "# returns line 4: field 'key' is missing; write one JSON object per line, starting with '{', "
        f"e.g. {returns.example}.",
    ]


def test_a_default_written_null_is_kept_apart_from_no_default(tmp_path):
    """Review 1: "default": null is a default of None; an argument without the field has none. Both
    survive the stored document, an edit, the coder's seed and the co-lead's view (model JSON)."""
    provider, cycle = _lead(tmp_path)
    link = {**_link(0), "arguments": [
        {"name": "version_id", "kind": "setting", "type": "str | None", "default": None, "description": None},
        {"name": "band", "kind": "parameter", "type": None, "default": [2, 8], "description": None}]}
    assert not _run(provider.execute(AUTHOR_CHAIN_TOOL, {"first_link": link, "additional_links": []})).is_error
    # Under strict mode every key is filled, so a null there reads as not written.
    assert '{"name": "version_id", "kind": "setting", "type": "str | None"}' in cycle.briefs["spec1"].document()
    edited = _run(provider.execute("edit_report", {
        "report": "spec1", "old_string": '"type": "str | None"}',
        "new_string": '"type": "str | None", "default": null}'}))
    assert not edited.is_error and "unchanged" not in edited.text, edited.text
    spec = cycle.briefs["spec1"].value
    line = '{"name": "version_id", "kind": "setting", "type": "str | None", "default": null}'
    assert line in cycle.briefs["spec1"].document()
    for view in (json.loads(spec.model_dump_json()), spec.model_dump(mode="json")):
        assert view["arguments"][0]["default"] is None and "default" in view["arguments"][0]
        assert view["arguments"][1] == {"name": "band", "kind": "parameter", "default": [2, 8]}
    from auto_research.schemas import ToolSpec
    assert ToolSpec.model_validate_json(spec.model_dump_json()) == spec  # a saved version reloads as written


def test_a_line_is_held_to_strict_json_and_to_written_values(tmp_path):
    """Review 2-6: blank optional text reads as not written; NaN, Infinity and overflow, a key twice
    and blank names or record parts are refused; names compare stripped."""
    from auto_research.agents.report_edit import TOOLSPEC_BLOCKS, parse_jsonl

    block = {b.field: b for b in TOOLSPEC_BLOCKS}
    items, problems = parse_jsonl(block["depends_on"], ['{"link": "", "tool": "fit_x"}', '{"link": "spec1", "tool": " "}'])
    assert problems == [] and items == [{"tool": "fit_x"}, {"link": "spec1"}]
    cases = {
        ("proposed_checks", '{"kind": "k", "description": "d", "tolerance": NaN}'): "NaN is not a JSON number",
        ("proposed_checks", '{"kind": "k", "description": "d", "tolerance": -Infinity}'): "-Infinity is not a JSON number",
        ("arguments", '{"name": "a", "kind": "parameter", "default": 1e400}'): "1e400 is beyond the numbers",
        ("returns", '{"key": "a", "description": "x", "description": "y"}'): "field 'description' is written twice",
        ("arguments", '{"name": "  ", "kind": "data"}'): "field 'name' is empty",
        ("validation_data", '{"store": " ", "bucket": "b", "key": "k", "version_id": "v"}'): "field 'store' reads \" \": it is blank",
    }
    for (field, line), why in cases.items():
        items, problems = parse_jsonl(block[field], [line])
        assert items == [] and len(problems) == 1 and problems[0].startswith(f"# {field} line 1: "), problems
        assert why in problems[0], problems[0]
    _, problems = parse_jsonl(block["arguments"], ['{"name": "a", "kind": "data"}', '{"name": " a ", "kind": "path"}'])
    assert problems == ["# arguments line 2: name 'a' is on line 1 too; write each name once."]
    # A record's key keeps its spaces: it names an object exactly.
    items, problems = parse_jsonl(block["validation_data"], [json.dumps({**RECORD, "key": " a b "})])
    assert problems == [] and items[0]["key"] == " a b "
