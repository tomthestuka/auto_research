// The value boxes as the runtime draws them for agents (⟦evidence 2.72 h#/k⟧, ⟦paper "1.1 ± 0.1" lib:p4 Table 2⟧),
// turned into <vbox> elements the markdown renderer maps to <ValueBox>.
import type { BoxKind } from "@/data/types";

export const BOX_LETTER: Record<BoxKind, string> = { evidence: "E", choice: "C", fixed: "F", paper: "P" };

// provenance.boxes / report.render BOX_MEANING, word for word.
export const BOX_MEANING: Record<BoxKind, string> = {
  evidence: "a value a toolkit tool computed from data",
  choice: "not from data: a value someone chose (what a call was given, the request's words), or one a tool computed only from choices",
  fixed: "a value fixed by code: a tool's default or constant at its commit, or a commit record",
  paper: "a value attributed to a paper at the stated place, not checked against its text: verify it in the PDF",
};

const BOX_RE = /⟦(evidence|choice|fixed|paper) (?:"([^"]*)"|([^\s⟧]+)) ([^\s⟧]+)(?: ([^⟧]+))?⟧/g;

const esc = (s: string) => s.replace(/&/g, "&amp;").replace(/"/g, "&quot;").replace(/</g, "&lt;").replace(/>/g, "&gt;");

/** Markdown with each box replaced by <vbox kind handle locator>value</vbox>. */
export function boxesToTags(text: string): string {
  return text.replace(BOX_RE, (_m, kind: string, quoted: string | undefined, bare: string | undefined, handle: string, locator?: string) => {
    const value = quoted ?? bare ?? "";
    return `<vbox kind="${kind}" handle="${esc(handle)}" locator="${esc(locator ?? "")}" quoted="${quoted !== undefined ? "1" : ""}">${esc(value)}</vbox>`;
  });
}
