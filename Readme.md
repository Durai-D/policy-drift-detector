# Policy-Drift & Contradiction Detector (v0.2 Control Note)

## Scope & Data Boundary
- Synthetic payment-policy fixtures only (`data/*.md`); no live customer PII, internal bank exports, or sibling-folder edits.
- Standard-library Python CLI (`src/loader.py`, `src/detector.py`, `src/eval_runner.py`) with `utf-8-sig` BOM handling for Windows files.

## What v0.2 Fixes
- Strict `YYYY-MM-DD` validation on `effective_from` (blocks permissive ISO variants).
- Draft/unknown `status` excluded from `supersedes` -> `superseded_by` links.
- Out-of-scope rail/currency abstention (`active_source: null`, `conflicting_sources: []`).
- Active-threshold conflict check before low-value retry queries and word-boundary routing.

## Known Limitations & Residual Risks
- Regex-based threshold extraction can miss non-standard phrasing or contradicting FAQs.
- `is_active` does not yet gate future-dated `effective_from` values against a valuation/business date.
- `eval_runner.py` tracks the 5 baseline `TC-01`–`TC-05` cases; adversarial edge cases live in `tests/test_edge_cases.py`.

## Verification Commands (PowerShell)
- `python Policy-drift-detector\src\eval_runner.py`
- `python -m unittest discover -s Policy-drift-detector\tests -v`