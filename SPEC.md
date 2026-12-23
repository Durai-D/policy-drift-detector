# Policy-Drift & Contradiction Detector — Spec v0.1

## Goal
Detect temporal drift, numeric/threshold contradictions, and missing metadata across synthetic payment policy documents before returning any answer.

## Inputs (`data/*.md`)
Each Markdown file may contain frontmatter fields:
- `doc_id`: string
- `source_tier`: `regulator_circular` | `internal_sop` | `team_faq`
- `effective_from`: `YYYY-MM-DD` (may be missing)
- `supersedes`: `doc_id` or `none`
- `status`: `active` | `superseded` | `draft` | `unknown`

## Required Output (JSON)
```json
{
  "query": "string",
  "status": "OK | CONFLICT | STALE | ABSTAIN_ESCALATE",
  "summary": "string",
  "active_source": "doc_id or null",
  "conflicting_sources": ["doc_id"],
  "missing_metadata": ["field_name"],
  "escalate_to": "Payments Policy SME or null"
}
```
