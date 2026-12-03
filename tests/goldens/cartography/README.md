# SCE candidate goldens (synthetic only)

Status: **CANDIDATE — not owner-approved.** These files pin the current rendering of the synthetic SCE
acceptance set (`thermalis.analysis.cartography.examples.ACCEPTANCE_SET`) so that unintended visual or layout
changes are detected by `tests/test_cartography_visual.py`.

- `<map_id>.layout.json` — millimetre boxes of every sheet element, per locale (tolerance
  `visual_regression.layout_box_tolerance_mm` in `qa_rules.json`).
- `<map_id>.en.png` — 240 px wide box-filtered thumbnail of the English screen preview (tolerance
  `visual_regression.png_mean_abs_diff_max`).

All inputs are deterministic synthetic fixtures placed in open ocean (no real land, no real observations, no
restricted data). They must never be read as a distribution of any real city.

Regenerate only after a deliberate, reviewed visual change:

```
$env:THERMALIS_UPDATE_GOLDENS = "1"; pixi run pytest tests/test_cartography_visual.py; Remove-Item Env:THERMALIS_UPDATE_GOLDENS
```

Owner visual acceptance (CE06) may promote these to approved goldens; until then they are regression anchors only.

## History

- Current files: **CE06-B candidates** (STIX Two Text, balanced right panel, source-coverage hatch, em-based scale
  label gap, two-line title fitting, colorbar clearance, atlas 8 pt / journal 6 pt type sizes). Not approved.
- `history/ce06a/` — the CE06-A candidates, kept unchanged for before/after comparison. Not read by tests.
- `history/ce05/` — the CE05 candidates, kept unchanged. Not read by tests.
