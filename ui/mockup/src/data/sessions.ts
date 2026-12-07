// Fixtures for an agent's session (GET /api/runs/{id}/units/{instance}/session in contract C).
import type { Session, SessionItem, Turn, Unit } from "./types";

const t = (hm: string, s = "00") => `2026-12-07T${hm}:${s}Z`;

const POL_ENERGY: Session = {
  instance: "pol_energy",
  turns: [
    {
      key: "brief/1", started: t("14:06"), ended: t("14:39"), cost: 1.12, tokens: 61_400,
      items: [
        { kind: "brief", ts: t("14:06"), from: "analyst_lead", version: 1, text: "Measure the polarization angle of Cyg X-1 in two bands, **2–4 keV** and **4–8 keV**, from the 2023 IXPE observation. Use the toolkit's `pcube` products; cite every angle from a tool's return. Report the change between bands with its error." },
        { kind: "model_text", ts: t("14:06", "20"), text: "I'll find the 2023 observation's level-2 events in the store, build polarization cubes in the two bands, and read the angles from the cube tool's return." },
        { kind: "tool_call", ts: t("14:06", "31"), tool: "research_toolkit.ixpe_utils.data_catalog", evidence: false, args: { source: "Cyg X-1", mission: "ixpe" }, result: "3 records\n  ixpe/l2_events/01250101/8c1e2a  (2023-05-24)\n  ixpe/l2_events/02001901/31b7f0  (2024-03-11)\n  ixpe/l2_events/01002901/77ad10  (2022-05-15, calib v12)", duration_s: 1.8 },
        { kind: "tool_call", ts: t("14:07", "02"), tool: "research_toolkit.ixpe_utils.pcube", evidence: true, receipt: "pol_energy:r3", args: { record: { store: "db", bucket: "ixpe", key: "l2_events/01250101/8c1e2a" }, emin: { value: 2.0, reason: "band edge from the brief" }, emax: { value: 8.0, reason: "band edge from the brief" }, n_bins: "(default 2)" }, result: '{\n  "pa_deg": [-20.42, -22.91],\n  "pa_err_deg": [0.61, 1.34],\n  "pd_pct": [4.01, 4.38],\n  "counts": [812431, 301877]\n}', duration_s: 48.2 },
        { kind: "model_text", ts: t("14:08", "15"), text: "The cube gives ⟦evidence -20.4 pol_energy:r3#/pa_deg/0⟧° in 2–4 keV and ⟦evidence -22.9 pol_energy:r3#/pa_deg/1⟧° in 4–8 keV. The errors are ⟦evidence 0.61 pol_energy:r3#/pa_err_deg/0⟧° and ⟦evidence 1.34 pol_energy:r3#/pa_err_deg/1⟧°, so the change is under 2σ. I'll ask the lead whether a spectral fit of Q and U should confirm it." },
        { kind: "message", ts: t("14:09"), direction: "out", peer: "analyst_lead", text: "Cube angles in hand (pol_energy:r3). Should I also fit Q/U spectra per band, or is the cube enough for your report?" },
        { kind: "message", ts: t("14:14"), direction: "in", peer: "analyst_lead", text: "Fit them. The reviewer will ask for the spectral fit; bin from 2 keV as before." },
        { kind: "tool_call", ts: t("14:14", "40"), tool: "research_toolkit.xspec_utils.load_data", evidence: true, receipt: "pol_energy:r5", args: { record: { store: "db", bucket: "ixpe", key: "l2_events/01250101/8c1e2a" }, stokes: ["I", "Q", "U"] }, result: '{ "indices": [1, 2, 3], "exposure_s": 194300.0 }', duration_s: 12.6 },
        { kind: "compaction", ts: t("14:31"), before: 148_200, after: 31_900, cost: 0.19, trigger: "media pressure" },
        { kind: "tool_call", ts: t("14:32", "10"), tool: "research_toolkit.xspec_utils.run_fit", evidence: true, receipt: "pol_energy:r7", args: { indices: { $ref: "pol_energy:r5#/indices" }, model: { value: "tbabs*polconst*powerlaw", reason: "the lead's choice" }, emin: { value: 2.0, reason: "band edge" } }, result: '{\n  "pa_deg": [-20.38, -22.87],\n  "pa_err_deg": [0.58, 1.29],\n  "chi2_red": 1.04\n}', duration_s: 381.0 },
        { kind: "report", ts: t("14:39"), report_class: "analyst_report", status: "succeeded", to: "analyst_lead", summary: "The angle is ⟦evidence -20.4 pol_energy:r7#/pa_deg/0⟧° in 2–4 keV and ⟦evidence -22.9 pol_energy:r7#/pa_deg/1⟧° in 4–8 keV (fit from ⟦choice 2.0 pol_energy:r7#/$args/emin⟧ keV, reduced χ² ⟦evidence 1.04 pol_energy:r7#/chi2_red⟧). The cube (pol_energy:r3) and the fit agree; the change between bands is under 2σ." },
      ],
    },
    {
      key: "brief/2", started: t("15:06"), cost: 1.19, tokens: 44_800,
      items: [
        { kind: "brief", ts: t("15:06"), from: "analyst_lead", version: 2, text: "bkg_region found the high band sensitive to the background annulus (bkg_region:r4). Refit **4–8 keV** with the annulus from 150″ to 300″ and report the angle again." },
        { kind: "model_text", ts: t("15:06", "30"), text: "Refitting the high band with the wider annulus bkg_region chose; I'll reuse my loaded spectra by reference." },
        { kind: "steer", ts: t("15:08"), text: "Keep the 2–4 keV fit as it is; only the high band changes." },
        { kind: "tool_call", ts: t("15:10"), tool: "research_toolkit.xspec_utils.run_fit", evidence: true, running: true, args: { indices: { $ref: "pol_energy:r5#/indices" }, emin: { value: 4.0, reason: "high band" }, bkg_annulus_arcsec: { $ref: "bkg_region:r4#/$args/annulus" } } },
      ],
    },
  ],
};

const ANALYST_LEAD: Session = {
  instance: "analyst_lead",
  turns: [
    {
      key: "brief/1", started: t("14:02"), cost: 7.46, tokens: 92_300,
      items: [
        { kind: "brief", ts: t("14:02"), from: "reviewer", version: 1, text: "Answer: is the polarization angle of Cyg X-1 energy dependent between 2 and 8 keV? Use the 2023 and 2024 IXPE observations. The librarian's report (lib) lists the published angles." },
        { kind: "model_text", ts: t("14:03"), text: "I'll cut this into four tasks: the band angles (pol_energy), a spectral fit of the continuum (spectral_fit), the background's effect (bkg_region) and a comparison with the archival 2022 data (archival_cmp). A scan tool over many bands would help; I'll brief one." },
        { kind: "spawn", ts: t("14:04"), child: "pol_energy", definition: "analyst", model: "claude-sonnet-5", verdict: "approved" },
        { kind: "spawn", ts: t("14:04", "20"), child: "spectral_fit", definition: "analyst", model: "gpt-5.6-terra", verdict: "approved" },
        { kind: "spawn", ts: t("14:05"), child: "bkg_region", definition: "analyst", model: "claude-sonnet-5", verdict: "approved" },
        { kind: "spawn", ts: t("14:05", "30"), child: "nicer_xcheck", definition: "analyst", model: "gpt-5.6-terra", verdict: "rejected", reason: "The brief overlaps pol_energy's band task; cut a task that adds new work (e.g. a NICER timing check) or leave it to pol_energy." },
        { kind: "spawn", ts: t("14:07"), child: "nicer_xcheck", definition: "analyst", model: "gpt-5.6-terra", verdict: "approved" },
        { kind: "spawn", ts: t("14:08"), child: "archival_cmp", definition: "analyst", model: "claude-sonnet-5", verdict: "approved" },
        { kind: "tool_call", ts: t("14:10"), tool: "author_chain", evidence: false, args: { links: [{ tool: "ixpe_utils.pa_energy_scan", summary: "Polarization angle in N energy bands from one cube call" }] }, result: "link analyst_lead_l1 opened · coder deepseek-flash (openai-codex) · co-lead gpt-5.6-sol", duration_s: 2.1 },
        { kind: "message", ts: t("14:28"), direction: "out", peer: "nicer_xcheck", text: "Stop: NICER has no polarimetry; the cross-check cannot answer the brief." },
        { kind: "tool_call", ts: t("14:31"), tool: "stop", evidence: false, args: { child: "nicer_xcheck", confirm: true }, result: "nicer_xcheck stopped · nothing filed · 1 failed turn toward the restart limit", duration_s: 3.4 },
        { kind: "message", ts: t("14:44"), direction: "in", peer: "archival_cmp", text: "(failed) Ran out of turns before filing: the 2022 data needed a calibration I could not find in the toolkit." },
        { kind: "message", ts: t("14:58"), direction: "in", peer: "spectral_fit", text: "Which absorption model should I fix: tbabs with N_H from the librarian's paper, or free?" },
        { kind: "model_text", ts: t("15:05"), text: "bkg_region's report changes the picture: the 4–8 keV angle moves by ⟦evidence 1.1 bkg_region:r4#/delta_pa_deg⟧° with a wider annulus. I'm re-briefing pol_energy and will answer spectral_fit once that lands." },
      ],
    },
  ],
};

const REVIEWER: Session = {
  instance: "reviewer",
  turns: [
    {
      key: "route@1", started: t("13:58"), ended: t("14:46"), cost: 2.61, tokens: 70_100,
      items: [
        { kind: "brief", ts: t("13:58"), from: "you", version: 1, text: "Is the IXPE polarization angle of Cyg X-1 energy dependent between 2 and 8 keV?" },
        { kind: "model_text", ts: t("13:59"), text: "I'll brief the librarian for published angles and the lead for the measurement." },
        { kind: "tool_call", ts: t("14:00"), tool: "rebrief", evidence: false, args: { child: "librarian_io" }, result: "brief/1 sent to librarian_io", duration_s: 0.4 },
        { kind: "tool_call", ts: t("14:02"), tool: "rebrief", evidence: false, args: { child: "analyst_lead" }, result: "brief/1 sent to analyst_lead", duration_s: 0.4 },
        { kind: "message", ts: t("14:39"), direction: "in", peer: "analyst_lead", text: "(report) Preliminary band angles from pol_energy, background check pending." },
        { kind: "report", ts: t("14:46"), report_class: "reviewer_report", status: "succeeded", to: "you", summary: "Report v1: the angle is ⟦evidence -20.4 pol_energy:r7#/pa_deg/0⟧° in 2–4 keV and ⟦evidence -22.9 pol_energy:r7#/pa_deg/1⟧° in 4–8 keV; published ⟦paper \"−20.7 ± 0.3°\" lib:p4 Table 2⟧." },
      ],
    },
    {
      key: "route@2", started: t("14:52"), cost: 1.51, tokens: 38_000,
      items: [
        { kind: "brief", ts: t("14:52"), from: "you", version: 2, text: "Good start. Check whether the background region changes the high-band angle before you go further." },
        { kind: "tool_call", ts: t("14:53"), tool: "rebrief", evidence: false, args: { child: "analyst_lead" }, result: "brief/2 sent to analyst_lead", duration_s: 0.4 },
        { kind: "message", ts: t("15:09"), direction: "out", peer: "you", text: "The 2022 observation was processed with an earlier calibration. Should I include it?" },
      ],
    },
  ],
};

const LINK: Session = {
  instance: "analyst_lead_l1",
  turns: [
    {
      key: "link/1", started: t("14:10"), cost: 0.94, tokens: 52_600,
      items: [
        { kind: "brief", ts: t("14:10"), from: "analyst_lead", version: 1, text: "**spec1 · ixpe_utils.pa_energy_scan**: the polarization angle in N energy bands from one cube call. Arguments: `record` (a level-2 events record), `edges_kev` (band edges). Returns `/pa_deg/*` and `/pa_err_deg/*` measured. Validation: Cyg X-1 2023, two bands, equal to `pcube` within 0.1°." },
        { kind: "model_text", ts: t("14:11"), text: "Coder (deepseek-flash): adding `pa_energy_scan` beside `pcube`, reusing its cube builder; manifest entry with `returns` roles, a test against the 2023 record." },
        { kind: "tool_call", ts: t("14:24"), tool: "run_ci", evidence: false, args: { jobs: ["tests", "structural", "minting"] }, result: "7 jobs · 6 passed · structural.return_roles failed: /edges_kev echoed but declared measured", duration_s: 96 },
        { kind: "model_text", ts: t("14:26"), text: "Coder: declared `/edges_kev` as an echo of `edges_kev`; re-ran CI." },
        { kind: "tool_call", ts: t("14:31"), tool: "submit_for_review", evidence: false, args: { submission: 1 }, result: "CI passed (7 of 7, tests twice) · co-lead gpt-5.6-sol: changes requested", duration_s: 412 },
        { kind: "message", ts: t("14:39"), direction: "in", peer: "co-lead", text: "The validation compares only the 2–4 keV band; add the 4–8 keV band and test an empty band edge list (refused)." },
        { kind: "tool_call", ts: t("15:01"), tool: "run_ci", evidence: false, args: { jobs: ["tests"] }, result: "tests passed (14) twice", duration_s: 88 },
        { kind: "tool_call", ts: t("15:07"), tool: "submit_for_review", evidence: false, running: true, args: { submission: 2 } },
      ],
    },
  ],
};

const OVERSEER: Session = {
  instance: "overseer",
  turns: [
    {
      key: "review/4", started: t("14:05", "30"), ended: t("14:06", "10"), cost: 0.17, tokens: 21_000,
      items: [
        { kind: "brief", ts: t("14:05", "30"), from: "analyst_lead", version: 1, text: "**spawn** nicer_xcheck (analyst · gpt-5.6-terra): cross-check the band angles with NICER." },
        { kind: "report", ts: t("14:06", "10"), report_class: "overseer_verdict", status: "failed", to: "analyst_lead", summary: "Rejected. The brief overlaps pol_energy's band task; cut a task that adds new work (e.g. a NICER timing check) or leave it to pol_energy." },
      ],
    },
    {
      key: "review/5", started: t("14:06", "50"), ended: t("14:07"), cost: 0.12, tokens: 23_400,
      items: [
        { kind: "brief", ts: t("14:06", "50"), from: "analyst_lead", version: 2, text: "**spawn** nicer_xcheck (analyst · gpt-5.6-terra): check the NICER light curve for variability during the IXPE window." },
        { kind: "report", ts: t("14:07"), report_class: "overseer_verdict", status: "succeeded", to: "analyst_lead", summary: "Approved: new work, one finishable task, sized to one analyst." },
      ],
    },
  ],
};

/** A plausible session for any other unit, shaped by its status. */
function generic(u: Unit): Session {
  const items: SessionItem[] = [
    { kind: "brief", ts: u.since, from: u.parent ?? "you", version: 1, text: `Task for **${u.instance}** from ${u.parent ?? "you"}.` },
    { kind: "model_text", ts: u.since, text: "Reading the brief and finding the data in the store." },
    { kind: "tool_call", ts: u.since, tool: "research_toolkit.ixpe_utils.data_catalog", evidence: false, args: { source: "Cyg X-1" }, result: "3 records", duration_s: 1.2 },
  ];
  if (u.instance === "bkg_region")
    items.push(
      { kind: "tool_call", ts: u.since, tool: "research_toolkit.ixpe_utils.pcube", evidence: true, receipt: "bkg_region:r4", args: { annulus: { value: [150, 300], reason: "wider than the default" } }, result: '{ "delta_pa_deg": 1.12, "pa_deg": [-20.5, -24.0] }', duration_s: 51 },
      { kind: "report", ts: u.since, report_class: "analyst_report", status: "succeeded", to: "analyst_lead", summary: "A wider background annulus (⟦choice 150 bkg_region:r4#/$args/annulus/0⟧″–⟦choice 300 bkg_region:r4#/$args/annulus/1⟧″) moves the 4–8 keV angle by ⟦evidence 1.1 bkg_region:r4#/delta_pa_deg⟧°; 2–4 keV is unchanged." },
    );
  if (u.status === "failed")
    items.push({ kind: "end", ts: u.since, tone: "error", reason: u.instance === "archival_cmp" ? "Out of turns before filing (react_loop_cap 60 + grace). Recorded failure, delivered to analyst_lead." : "The run failed: run incident." });
  if (u.status === "stopped")
    items.push({ kind: "end", ts: u.since, tone: "stopped", reason: `Stopped by ${u.stopped_by}. Nothing was filed; its receipts stay viewable.` });
  if (u.status === "waiting")
    items.push({ kind: "message", ts: u.since, direction: "out", peer: u.parent ?? "you", text: "Which absorption model should I fix: tbabs with N_H from the librarian's paper, or free?" }, { kind: "tool_call", ts: u.since, tool: "wait_for_reply", evidence: false, running: true, args: { timeout_s: 1800 } });
  if (u.status === "filed" && u.instance !== "bkg_region")
    items.push({ kind: "report", ts: u.since, report_class: u.definition === "librarian_io" ? "literature_report" : "analyst_report", status: "succeeded", to: u.parent ?? "you", summary: u.definition === "librarian_io" ? "Six papers read in full; the published 2–8 keV angle is ⟦paper \"−20.7 ± 0.3°\" lib:p4 Table 2⟧ and the degree ⟦paper \"4.0 ± 0.2 %\" lib:p4 Table 2⟧." : "Filed. See the report's receipts." });
  if (u.status === "working")
    items.push({ kind: "tool_call", ts: u.since, tool: "research_toolkit.ixpe_utils.phase_resolve", evidence: true, running: true, args: { n_phase: { value: 8, reason: "brief" } } });
  const turn: Turn = { key: "brief/1", started: u.since, cost: u.cost, tokens: 40_000, items };
  return { instance: u.instance, turns: u.status === "not_started" ? [] : [turn] };
}

export function sessionFor(runId: string, u: Unit): Session {
  if (runId === "a3f9c2e1") {
    if (u.instance === "pol_energy") return POL_ENERGY;
    if (u.instance === "analyst_lead") return ANALYST_LEAD;
    if (u.instance === "reviewer") return REVIEWER;
    if (u.instance === "analyst_lead_l1") return LINK;
    if (u.instance === "overseer") return OVERSEER;
  }
  return generic(u);
}
