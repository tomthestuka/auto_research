"""Receipts: the runtime's record of every artifact a claim can rest on.

A receipt is minted by the runtime, never declared by a tool or a model: the runtime hashes the
bytes it stored, stamps who produced them, and records what they were derived from. Every
artifact kind shares one shape and one handle scheme, ``<source>:<letter><n>``, so a report can
cite a figure, a tool result, a data file, a paper or a human answer the same way.
"""

from datetime import datetime
from pathlib import Path
from typing import Annotated, Literal

from pydantic import Field, model_validator

from auto_research.schemas.base import MessageModel
from auto_research.schemas.figures import FigureRef


NonEmptyStr = Annotated[str, Field(min_length=1)]
Sha256 = Annotated[str, Field(pattern=r"^[0-9a-f]{64}$")]

ArtifactKind = Literal["figure", "result", "data", "paper", "web", "human", "commit"]

#: One letter per kind; the letter is part of every handle, so a handle names its kind.
KIND_LETTER: dict[str, str] = {
    "figure": "f", "result": "r", "data": "d", "paper": "p", "web": "w", "human": "h",
    "commit": "c",
}
LETTER_KIND: dict[str, str] = {letter: kind for kind, letter in KIND_LETTER.items()}

#: ``<source>:<letter><n>``, n from 1. The source is the producing agent's key (``lib``,
#: ``analyst_worker_0``, …); ``self`` is accepted in prose as an alias for the citing agent's own.
HANDLE_PATTERN = r"[A-Za-z][A-Za-z0-9_\-]*:[frdpwhc][1-9][0-9]*"
Handle = Annotated[str, Field(pattern=rf"^{HANDLE_PATTERN}$")]

#: A receipt carrying any flag cannot ground a number in a claim. Every flag propagates to descendants.
#: ``failed``: the producing call failed. ``synthetic``: it read an object in a bucket its store
#: declares synthetic (``store.config``, ``synthetic_buckets``). ``undeclared_write``: it wrote in a
#: store its tool's manifest does not name in ``writes``, wrote what the store's version listing does
#: not show, or removed a version. ``unverified``: the runtime could not establish what it read or
#: wrote in a store (a listing, the access log or a hash failed, or the bytes disagree with the
#: store's own checksum or with the receipt that wrote them), or the toolkit commit a toolkit tool ran at.
ReceiptFlag = Literal["failed", "synthetic", "undeclared_write", "unverified"]

#: The role a toolkit tool's manifest gives its whole output when it is a listing (``returns:
#: "navigation"``), recorded on its receipts as ``{"": NAVIGATION}``: a place to look, never evidence
#: (``provenance.store.is_evidence``).
NAVIGATION = "navigation"

#: One recorded role (``Receipt.returns``): ``measured``, ``constant``, ``log`` (a text output),
#: ``echo:<argument>[,<argument>…]`` (a copy of the call's arguments, or computed from them alone),
#: or ``navigation`` under the key ``""``.
ReturnRole = Annotated[str, Field(pattern=r"^(measured|constant|log|navigation|echo:[^,]+(,[^,]+)*)$")]


class StoreObject(MessageModel):
    """One object version in a store, as the runtime recorded it from the store's own records
    (``store.records``): the bytes hashed by the runtime, never taken from a tool."""

    store: NonEmptyStr = Field(description="The store's name (`stores:` in orchestration.yaml).")
    bucket: NonEmptyStr
    key: NonEmptyStr
    version_id: NonEmptyStr
    size: int = Field(ge=0, description="Bytes, from the store's listing or HEAD.")
    sha256: Sha256 | None = Field(
        default=None,
        description="Computed by the runtime over the version's bytes (GET by version id). None for a "
        "delete marker, or for bytes the runtime could not read (the receipt is then `unverified`).",
    )
    delete_marker: bool = False
    overwrote: NonEmptyStr | None = Field(
        default=None,
        description="For a write: the version that was the key's latest before the call, which this "
        "write superseded (an overwrite). None for a write creating the key or following a delete marker.",
    )
    declared: bool = Field(
        default=True,
        description="For a write: it lies in a store the tool's manifest names in `writes`. False is "
        "an undeclared write (the receipt is flagged `undeclared_write`).",
    )


class InputFile(MessageModel):
    """One input a tool call read: a file or folder (hashed before the call ran), or an object version
    in a store (from the store's access log, hashed by the runtime)."""

    path: Path | None = Field(default=None, description="The file or folder read; None for a store object.")
    object: StoreObject | None = Field(default=None, description="The store object version read.")
    sha256: Sha256
    basis: Literal["content", "listing", "object"] = Field(
        default="content",
        description="'content' hashes the bytes; 'listing' hashes a directory's (name, size, mtime) listing; "
        "'object' is a store object version the call read pinned (`object`), hashed by the runtime.",
    )
    receipt: Handle | None = Field(
        default=None, description="The in-run receipt whose bytes these are (or that wrote this object "
        "version), when one exists."
    )

    @model_validator(mode="after")
    def _one_place(self) -> "InputFile":
        if (self.path is None) == (self.object is None):
            raise ValueError("an input names exactly one of path or object")
        if (self.basis == "object") != (self.object is not None):
            raise ValueError("basis 'object' goes with an object, and only with one")
        if self.object is not None and self.object.sha256 != self.sha256:
            raise ValueError("an object input's sha256 is its object's")
        return self


class Receipt(MessageModel):
    """The runtime's record of one artifact (CLAUDE.md §2b, §7)."""

    handle: Handle
    kind: ArtifactKind
    path: Path = Field(description="Stored bytes. For result/web/paper/human: the text blob a quote is checked against.")
    sha256: Sha256 = Field(description="Computed by the runtime over the bytes at `path`.")
    produced_by: NonEmptyStr = Field(description="Tool kind, 'web_fetch', 'ask_human', 'coder', …")
    created_at: datetime
    call_id: str | None = None
    toolkit: str | None = Field(
        default=None,
        description="The declared name of the toolkit whose tool produced this artifact, recorded when "
        "it was minted (`toolkit_contract.owner`). None for a harness producer, and before 2026-11-22 "
        "(such a receipt is read by its producer's first segment).",
    )
    toolkit_commit: str | None = None
    toolkit_root: Path | None = Field(
        default=None,
        description="The toolkit checkout a toolkit tool ran from, at `toolkit_commit` (the tool is "
        "`<toolkit_root>/<package>.<function>`). None for a harness call (the shell, a read), which "
        "still stamps the checkout's commit, and before 2026-10-17.",
    )
    env: Sha256 | None = Field(
        default=None,
        description="Fingerprint of the software environment the producing call ran in "
        "(`sandbox.envs.fingerprint`; its lock rebuilds it). None for receipts minted before it existed.",
    )
    env_untested: bool = Field(
        default=False,
        description="The producing toolkit call ran in an environment other than its package's tested "
        "one, chosen by the caller (env plan B3b). Still evidence; the environment is in `env`.",
    )
    args_sha256: Sha256 | None = None
    inputs: list[InputFile] = Field(default_factory=list)
    writes: list[StoreObject] = Field(
        default_factory=list,
        description="What the producing call wrote in a store: each new version or delete marker under "
        "the unit's writable prefixes, from the store's version listing before and after the call "
        "(`store.records`). Named on the call's result receipt.",
    )
    parents: list[Handle] = Field(default_factory=list)
    flags: list[ReceiptFlag] = Field(default_factory=list)
    arg_numbers: list[str] = Field(
        default_factory=list,
        description="Legacy (before 2026-09-25): the numbers typed into a shell call. Kept so old stores replay; "
        "the shell grounds nothing now (`provenance.store.is_evidence`).",
    )
    # figure
    caption: str | None = None
    mime_type: str | None = None
    # paper / web
    title: str | None = None
    ids: dict[str, str] = Field(
        default_factory=dict, description="Persistent identifiers: bibcode, arxiv, doi, url."
    )
    source_sha256: Sha256 | None = Field(
        default=None, description="Hash of the original PDF/HTML bytes; `sha256` is the extracted text."
    )
    source_path: Path | None = Field(
        default=None,
        description="The original file (the PDF) whose bytes `source_sha256` hashes; `path` stays the checked text.",
    )
    parser: str | None = Field(default=None, description="Text extractor and version, for paper/web.")
    # commit
    commit_sha: str | None = None
    # result of a toolkit call
    returned_sha256: Sha256 | None = Field(
        default=None,
        description="The JSON blob of the keys a toolkit tool returned beside its stdout, stored by the "
        "runtime; what a `$ref` argument resolves against (provenance.refs).",
    )
    returns: dict[str, ReturnRole] = Field(
        default_factory=dict,
        description="The roles the producing toolkit tool's manifest declares for what it returns, at the "
        "commit it ran at, flattened (`provenance.inputs.flat_returns`): a JSON pointer pattern (a `*` "
        "segment matches any key or index), `$stdout` or `$products` -> its role; `{\"\": \"navigation\"}` "
        "for a tool whose whole output is a listing. Every receipt the call mints carries it. Empty: none "
        "declared (a receipt minted before 2026-11-28, a harness call, a tool that declares none).",
    )
    defaulted: list[str] = Field(
        default_factory=list,
        description="The arguments the manifest's declared default filled because the caller left them "
        "out (the call's `defaults` context minus the arguments the model wrote). Empty before 2026-11-28.",
    )

    @model_validator(mode="after")
    def _kind_matches_handle(self) -> "Receipt":
        letter = self.handle.split(":", 1)[1][0]
        if LETTER_KIND[letter] != self.kind:
            raise ValueError(f"handle {self.handle!r} names kind {LETTER_KIND[letter]!r}, not {self.kind!r}")
        if self.kind == "figure" and not (self.caption and self.mime_type):
            raise ValueError("a figure receipt needs caption and mime_type")
        return self

    @property
    def source(self) -> str:
        return self.handle.split(":", 1)[0]

    def to_figure_ref(self) -> FigureRef:
        """The multimodal-boundary view of a figure receipt (bytes still load only at the call)."""
        if self.kind != "figure":
            raise ValueError(f"{self.handle} is a {self.kind}, not a figure")
        return FigureRef(
            path=self.path, caption=self.caption or "", mime_type=self.mime_type or "",
            produced_by=self.produced_by, created_at=self.created_at, sha256=self.sha256,
            receipt=self.handle,
        )


class PaperAttribution(MessageModel):
    """One value a report attributes to a paper, for the verify-against-the-PDF list.

    Papers are cited, never text-checked (human ruling 2026-09-24), so every paper value a report
    states is recorded here and nothing verifies it but a person. One shape for every role's report;
    the paper's title and identifiers are resolved from its receipt when the list is rendered.
    """

    handle: Handle = Field(description="The paper receipt the value is attributed to.")
    value: NonEmptyStr = Field(description="The value as the report states it.")
    locator: NonEmptyStr = Field(description="Where in the paper: a table, figure, section or page.")

