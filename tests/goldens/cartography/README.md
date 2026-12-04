# SCE approved goldens (synthetic only)

Status: **APPROVED — owner visual and technical acceptance ACCEPTED_WITH_LIMITATIONS (2026-12-04)** for style profile
`SCIENTIFIC_ATLAS_V1` 1.0.0. Record: [docs/analysis-lab/cartography/APPROVAL.md](../../../docs/analysis-lab/cartography/APPROVAL.md).
These files pin the approved rendering of the synthetic SCE acceptance set
(`thermalis.analysis.cartography.examples.ACCEPTANCE_SET`); `tests/test_cartography_visual.py` detects visual or
layout changes, and `tests/test_cartography_style_lock.py` checks every file against the SHA-256 in `APPROVED.json`.

- `<map_id>.layout.json` — millimetre boxes of every sheet element, per locale (tolerance
  `visual_regression.layout_box_tolerance_mm` in `qa_rules.json`).
- `<map_id>.en.png` — 240 px wide box-filtered thumbnail of the English screen preview (tolerance
  `visual_regression.png_mean_abs_diff_max`).
- `APPROVED.json` — approved identities, palettes, layouts and SHA-256 per file, plus the style lock.

All inputs are deterministic synthetic fixtures placed in open ocean (no real land, no real observations, no
restricted data). They must never be read as a distribution of any real city. Approval covers presentation only, not
scientific thresholds or normalization ranges.

Regenerating changes the hashes and fails the lock test: a new approved set needs a new style version and a new owner
decision. Never regenerate to hide a defect.

```
$env:THERMALIS_UPDATE_GOLDENS = "1"; pixi run pytest tests/test_cartography_visual.py; Remove-Item Env:THERMALIS_UPDATE_GOLDENS
```

## History (kept unchanged, not read by tests)

- Current files: **approved set**. Owner-authorized presentation change: the four absolute-LST cases use the default
  palette `inferno` (layouts unchanged).
- `history/ce06b_ef7a120/` — the CE06-B composition-correction candidates (head ef7a120) that the owner reviewed.
- `history/ce06b/` — the first CE06-B candidates (head 5c45638).
- `history/ce06a/` — the CE06-A candidates.
- `history/ce05/` — the CE05 candidates.
