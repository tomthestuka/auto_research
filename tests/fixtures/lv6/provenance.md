# LV6 briefs: where they come from

Both links come from the Faraday run's archived ledger (32814459eaa5f38a748ae2b879da0569, 2026-10-17/18,
`ar_runtime/archive/x/ledgers/32814459…/32814459…/monitor.jsonl`, not on any agent's reach). Each one is
the `first_link` of an `author_chain` call by `analyst_lead` (event `analyst_lead.run_cycle.tool_call`):

| file | ledger line | brief id then | tool | landed then as |
|---|---|---|---|---|
| `analysis_link.json` | 3479 | toolspec-720803d2089c | extract_pol_energy_bins | b48b98bd (reached by no branch today) |
| `sympy_link.json` | 5785 | toolspec-7b11e05d27af | faraday_rotativity_grid | 36954feb (reached by no branch today) |

Each file's `source` block names its line; the cell hands an agent only the `link` block.

The edits, as main ruled on 2026-11-29 (rulings 1, 2 a–c, 4). The text is otherwise the lead's:
- **Both links:** today's typed blocks were added: `arguments` (kinds), `returns` (with roles),
  `depends_on: []`. `validation_data` now holds store records, which the cell resolves at run time from
  `{"$store_product": {bucket, subject, kind}}`. Each link is `new_package` in its own package, since a
  package names one environment.
- **Analysis link** (`polarimetry_utils`, env `analysis`): the input is the acquire result's `record`
  (kind record, one or a list), worked from the level-2 event lists. The method is the coder's choice:
  no tool for it is named. These were cut: the already-committed downstream fitter and plotter and the
  contract they expect, the `/data/fzhou` paths, the on-disk PCUBE products and their columns, the
  hand-made comparison CSV and its differential check, the end-to-end check against the downstream
  tools, and the notes (all facts of that run). `csv_path` became an optional `output` argument. Its validation is
  01002901 alone (main's ruling (a), 2026-11-29): one acquired observation is about 34 GiB stored, so
  01250101 and 02008401, which the original also named, were not acquired.
- **Sympy link** (`plasma_theory_utils`, sympy in a new built env the coder names after its stack; the
  numeric fallback kept as written): the constants now come from scipy.constants. The differential
  against `faraday_rm_limits` became a check against the receipted anchors K0(5)/K2(5) and
  K0(100)/K2(100) plus an inline `scipy.special.kv` ratio. References to `pol_energy.py` and
  `xspec_utils` were cut. Of its two validation ObsIDs, 01002901 is kept (02008301 was not acquired).
