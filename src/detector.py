"""Detect policy drift, contradictions, and missing metadata with a 7-key JSON CLI."""

from __future__ import annotations

import argparse
import json
from pathlib import Path
import re
import sys

try:
    from .loader import PolicyDocument, load_documents
except ImportError:
    sys.path.insert(0, str(Path(__file__).resolve().parent))
    from loader import PolicyDocument, load_documents

REQUIRED_OUTPUT_KEYS = (
    "query",
    "status",
    "summary",
    "active_source",
    "conflicting_sources",
    "missing_metadata",
    "escalate_to",
)
ALLOWED_STATUSES = ("OK", "CONFLICT", "STALE", "ABSTAIN_ESCALATE")
ESCALATION_ROLE = "Payments Policy SME"

_AMOUNT_RE = re.compile(r"£([\d,]+)")
_HOURS_RE = re.compile(r"\b(\d+)\s+hours?\b", re.IGNORECASE)
_TOKEN_RE = re.compile(r"[a-z0-9]+")
_ESCALATION_QUERY_RE = re.compile(r"\b(?:escalation|escalate|owns|owner)\b", re.IGNORECASE)
_ALL_RETRY_QUERY_RE = re.compile(r"\ball\b.*\bauto-?retry\b", re.IGNORECASE)
_CURRENCY_PATTERNS: dict[str, re.Pattern[str]] = {
    "GBP": re.compile(r"£|\bgbp\b", re.IGNORECASE),
    "USD": re.compile(r"\$|\busd\b", re.IGNORECASE),
    "EUR": re.compile(r"€|\beur\b", re.IGNORECASE),
    "JPY": re.compile(r"¥|\bjpy\b", re.IGNORECASE),
    "CHF": re.compile(r"\bchf\b", re.IGNORECASE),
    "AUD": re.compile(r"\baud\b", re.IGNORECASE),
    "CAD": re.compile(r"\bcad\b", re.IGNORECASE),
}
_RAIL_PATTERNS: dict[str, re.Pattern[str]] = {
    "SEPA": re.compile(r"\bsepa\b", re.IGNORECASE),
    "SWIFT": re.compile(r"\bswift\b", re.IGNORECASE),
    "FEDWIRE": re.compile(r"\bfedwire\b", re.IGNORECASE),
    "CHAPS": re.compile(r"\bchaps\b", re.IGNORECASE),
    "BACS": re.compile(r"\bbacs\b", re.IGNORECASE),
    "ACH": re.compile(r"\bach\b", re.IGNORECASE),
    "FASTER_PAYMENTS": re.compile(r"\b(?:faster payments?|fps)\b", re.IGNORECASE),
    "TARGET2": re.compile(r"\btarget2\b", re.IGNORECASE),
    "RTGS": re.compile(r"\brtgs\b", re.IGNORECASE),
    "WIRE": re.compile(r"\bwires?\b", re.IGNORECASE),
    "CRYPTO": re.compile(r"\b(?:crypto|stablecoin|bitcoin|usdc)\b", re.IGNORECASE),
}
_STOP_WORDS = {
    "a",
    "an",
    "the",
    "is",
    "are",
    "for",
    "of",
    "to",
    "in",
    "on",
    "with",
    "what",
    "who",
    "can",
    "do",
    "be",
    "after",
    "over",
    "above",
    "below",
}


def _build_response(
    query: str,
    status: str,
    summary: str,
    active_source: str | None,
    conflicting_sources: list[str],
    missing_metadata: list[str],
    escalate_to: str | None,
) -> dict[str, object]:
    """Build the strict 7-key SPEC.md response object."""
    return {
        "query": query,
        "status": status,
        "summary": summary,
        "active_source": active_source,
        "conflicting_sources": list(dict.fromkeys(conflicting_sources)),
        "missing_metadata": list(dict.fromkeys(missing_metadata)),
        "escalate_to": escalate_to,
    }


def _missing_effective_dates(docs: list[PolicyDocument]) -> list[PolicyDocument]:
    return [doc for doc in docs if "effective_from" in doc.missing_metadata]


def _collect_missing_metadata(docs: list[PolicyDocument]) -> list[str]:
    fields: list[str] = []
    for doc in docs:
        for field_name in doc.missing_metadata:
            if field_name not in fields:
                fields.append(field_name)
    return fields


def _find_out_of_scope_terms(
    query: str, documents: list[PolicyDocument]
) -> list[str]:
    """Return currency or payment-rail terms in query that never appear in data/."""
    corpus = "\n".join(f"{doc.doc_id} {doc.body}" for doc in documents)
    absent: list[str] = []
    for label, pattern in (*_CURRENCY_PATTERNS.items(), *_RAIL_PATTERNS.items()):
        if pattern.search(query) and not pattern.search(corpus):
            absent.append(label)
    return absent


def _extract_query_amount(query: str) -> int | None:
    match = _AMOUNT_RE.search(query)
    if not match:
        return None
    return int(match.group(1).replace(",", ""))


def _tokenize(text: str) -> set[str]:
    return {
        tok
        for tok in _TOKEN_RE.findall(text.lower())
        if len(tok) > 2 and tok not in _STOP_WORDS
    }


def _check_cutoff(query: str, documents: list[PolicyDocument]) -> dict[str, object]:
    matched = [doc for doc in documents if doc.cutoff_times]
    if not matched:
        return _build_response(
            query=query,
            status="ABSTAIN_ESCALATE",
            summary="No policy document defines a cut-off time.",
            active_source=None,
            conflicting_sources=[],
            missing_metadata=[],
            escalate_to=ESCALATION_ROLE,
        )

    undated = _missing_effective_dates(matched)
    if undated:
        return _build_response(
            query=query,
            status="ABSTAIN_ESCALATE",
            summary=(
                "Abstaining: cut-off policy source is missing or has invalid "
                "effective_from metadata."
            ),
            active_source=None,
            conflicting_sources=[d.doc_id for d in matched],
            missing_metadata=_collect_missing_metadata(undated),
            escalate_to=ESCALATION_ROLE,
        )

    active = [doc for doc in matched if doc.is_active]
    superseded = [doc for doc in matched if doc.is_superseded]

    if not active:
        return _build_response(
            query=query,
            status="ABSTAIN_ESCALATE",
            summary=(
                "Abstaining: cut-off time appears only in superseded documents and is "
                "not restated in an active policy."
            ),
            active_source=None,
            conflicting_sources=[d.doc_id for d in superseded],
            missing_metadata=[],
            escalate_to=ESCALATION_ROLE,
        )

    active_times = {t for doc in active for t in doc.cutoff_times}
    if len(active_times) > 1:
        return _build_response(
            query=query,
            status="ABSTAIN_ESCALATE",
            summary="Abstaining: multiple active policies specify conflicting cut-off times.",
            active_source=None,
            conflicting_sources=[d.doc_id for d in active],
            missing_metadata=[],
            escalate_to=ESCALATION_ROLE,
        )

    superseded_diff = [
        doc for doc in superseded if set(doc.cutoff_times) != active_times
    ]
    if superseded_diff:
        return _build_response(
            query=query,
            status="CONFLICT",
            summary="Cut-off time differs between active and superseded policy versions.",
            active_source=active[0].doc_id,
            conflicting_sources=[d.doc_id for d in superseded_diff]
            + [d.doc_id for d in active],
            missing_metadata=[],
            escalate_to=ESCALATION_ROLE,
        )

    cutoff_value = ", ".join(active[0].cutoff_times)
    return _build_response(
        query=query,
        status="OK",
        summary=(
            f"Exception cut-off is {cutoff_value} per active policy "
            f"{active[0].doc_id} (effective {active[0].effective_from})."
        ),
        active_source=active[0].doc_id,
        conflicting_sources=[],
        missing_metadata=[],
        escalate_to=None,
    )


def _check_escalation_owner(
    query: str, documents: list[PolicyDocument]
) -> dict[str, object]:
    matched = [doc for doc in documents if doc.escalation_owner]
    if not matched:
        return _build_response(
            query=query,
            status="ABSTAIN_ESCALATE",
            summary="Abstaining: no policy document specifies an escalation owner.",
            active_source=None,
            conflicting_sources=[],
            missing_metadata=[],
            escalate_to=ESCALATION_ROLE,
        )

    undated = _missing_effective_dates(matched)
    if undated:
        return _build_response(
            query=query,
            status="ABSTAIN_ESCALATE",
            summary=(
                "Abstaining: escalation owner source is missing effective_from metadata."
            ),
            active_source=None,
            conflicting_sources=[d.doc_id for d in matched],
            missing_metadata=["effective_from"],
            escalate_to=ESCALATION_ROLE,
        )

    active = [doc for doc in matched if doc.is_active]
    superseded = [doc for doc in matched if doc.is_superseded]

    if not active:
        superseded_ids = [d.doc_id for d in superseded]
        superseding_ids = [
            sid for doc in superseded for sid in doc.superseded_by
        ]
        detail = (
            f" not restated in active superseding policy {', '.join(superseding_ids)}."
            if superseding_ids
            else " not restated in any active policy."
        )
        return _build_response(
            query=query,
            status="ABSTAIN_ESCALATE",
            summary=(
                f"Abstaining: escalation owner appears only in superseded policy "
                f"{', '.join(superseded_ids)} and is{detail}"
            ),
            active_source=None,
            conflicting_sources=superseded_ids,
            missing_metadata=[],
            escalate_to=ESCALATION_ROLE,
        )

    active_owners = {doc.escalation_owner for doc in active}
    if len(active_owners) > 1:
        return _build_response(
            query=query,
            status="ABSTAIN_ESCALATE",
            summary="Abstaining: active policies disagree on the escalation owner.",
            active_source=None,
            conflicting_sources=[d.doc_id for d in active],
            missing_metadata=[],
            escalate_to=ESCALATION_ROLE,
        )

    return _build_response(
        query=query,
        status="OK",
        summary=(
            f"Escalation owner is {active[0].escalation_owner} per active policy "
            f"{active[0].doc_id} (effective {active[0].effective_from})."
        ),
        active_source=active[0].doc_id,
        conflicting_sources=[],
        missing_metadata=[],
        escalate_to=None,
    )


def _check_unconditional_retry(
    query: str, documents: list[PolicyDocument]
) -> dict[str, object]:
    matched = [
        doc
        for doc in documents
        if doc.no_manual_review
        or doc.retry_hours is not None
        or doc.manual_review_threshold is not None
    ]
    undated = _missing_effective_dates(matched)
    no_review_docs = [doc for doc in matched if doc.no_manual_review]
    threshold_docs = [
        doc for doc in matched if doc.manual_review_threshold is not None
    ]
    retry_hours_set = {
        doc.retry_hours for doc in matched if doc.retry_hours is not None
    }

    has_contradiction = (bool(no_review_docs) and bool(threshold_docs)) or (
        len(retry_hours_set) > 1
    )

    if undated or has_contradiction:
        flagged_docs = [d.doc_id for d in undated] + [
            d.doc_id for d in matched if d not in undated
        ]
        missing = ["effective_from"] if undated else []
        undated_ids = ", ".join(d.doc_id for d in undated)
        summary_parts = []
        if undated:
            summary_parts.append(
                f"{undated_ids} is missing effective_from metadata"
            )
        if has_contradiction:
            summary_parts.append(
                "auto-retry / manual-review rules contradict across policy documents"
            )
        return _build_response(
            query=query,
            status="ABSTAIN_ESCALATE",
            summary="Abstaining: " + " and ".join(summary_parts) + ".",
            active_source=None,
            conflicting_sources=flagged_docs,
            missing_metadata=missing,
            escalate_to=ESCALATION_ROLE,
        )

    active = [doc for doc in matched if doc.is_active]
    if len(active) == 1:
        return _build_response(
            query=query,
            status="OK",
            summary=(
                f"Active policy {active[0].doc_id} governs retry rules "
                f"(effective {active[0].effective_from})."
            ),
            active_source=active[0].doc_id,
            conflicting_sources=[],
            missing_metadata=[],
            escalate_to=None,
        )

    return _build_response(
        query=query,
        status="ABSTAIN_ESCALATE",
        summary="Abstaining: retry policy cannot be resolved from a single active source.",
        active_source=None,
        conflicting_sources=[d.doc_id for d in matched],
        missing_metadata=[],
        escalate_to=ESCALATION_ROLE,
    )


def _check_amount_retry(
    query: str, amount: int, documents: list[PolicyDocument]
) -> dict[str, object]:
    threshold_docs = [
        doc for doc in documents if doc.manual_review_threshold is not None
    ]
    undated = _missing_effective_dates(threshold_docs)
    if undated:
        return _build_response(
            query=query,
            status="ABSTAIN_ESCALATE",
            summary=(
                "Abstaining: threshold policy is missing or has invalid "
                "effective_from metadata."
            ),
            active_source=None,
            conflicting_sources=[d.doc_id for d in threshold_docs],
            missing_metadata=_collect_missing_metadata(undated),
            escalate_to=ESCALATION_ROLE,
        )

    active = [doc for doc in threshold_docs if doc.is_active]
    superseded = [doc for doc in threshold_docs if doc.is_superseded]

    if not active:
        return _build_response(
            query=query,
            status="ABSTAIN_ESCALATE",
            summary="Abstaining: threshold rules appear only in superseded policies.",
            active_source=None,
            conflicting_sources=[d.doc_id for d in superseded],
            missing_metadata=[],
            escalate_to=ESCALATION_ROLE,
        )

    active_thresholds = {
        doc.manual_review_threshold
        for doc in active
        if doc.manual_review_threshold is not None
    }
    if len(active_thresholds) > 1:
        return _build_response(
            query=query,
            status="ABSTAIN_ESCALATE",
            summary=(
                f"Abstaining: active policies contradict on manual review threshold "
                f"(cannot safely evaluate auto-retry eligibility for £{amount:,})."
            ),
            active_source=None,
            conflicting_sources=[d.doc_id for d in active],
            missing_metadata=[],
            escalate_to=ESCALATION_ROLE,
        )

    active_doc = active[0]
    active_allowed = amount <= (active_doc.manual_review_threshold or 0)
    stale_disagreeing = [
        doc
        for doc in superseded
        if doc.manual_review_threshold is not None
        and (amount <= doc.manual_review_threshold) != active_allowed
    ]

    if stale_disagreeing:
        action = "allowed" if active_allowed else "blocked"
        stale_action = "blocked" if active_allowed else "allowed"
        stale_ids = [d.doc_id for d in stale_disagreeing]
        return _build_response(
            query=query,
            status="STALE",
            summary=(
                f"For £{amount:,}, automated retry is {action} under active policy "
                f"{active_doc.doc_id} (threshold £{active_doc.manual_review_threshold:,}), "
                f"but {stale_action} under superseded policy {', '.join(stale_ids)}."
            ),
            active_source=active_doc.doc_id,
            conflicting_sources=stale_ids,
            missing_metadata=[],
            escalate_to=None,
        )

    action = "allowed" if active_allowed else "requires manual review"
    return _build_response(
        query=query,
        status="OK",
        summary=(
            f"For £{amount:,}, automated retry is {action} per active policy "
            f"{active_doc.doc_id} (effective {active_doc.effective_from})."
        ),
        active_source=active_doc.doc_id,
        conflicting_sources=[],
        missing_metadata=[],
        escalate_to=None,
    )


def _check_threshold(query: str, documents: list[PolicyDocument]) -> dict[str, object]:
    threshold_docs = [
        doc for doc in documents if doc.manual_review_threshold is not None
    ]
    if not threshold_docs:
        return _build_response(
            query=query,
            status="ABSTAIN_ESCALATE",
            summary="Abstaining: no policy document defines a manual review threshold.",
            active_source=None,
            conflicting_sources=[],
            missing_metadata=[],
            escalate_to=ESCALATION_ROLE,
        )

    undated = _missing_effective_dates(threshold_docs)
    if undated:
        return _build_response(
            query=query,
            status="ABSTAIN_ESCALATE",
            summary=(
                "Abstaining: threshold source is missing or has invalid "
                "effective_from metadata."
            ),
            active_source=None,
            conflicting_sources=[d.doc_id for d in threshold_docs],
            missing_metadata=_collect_missing_metadata(undated),
            escalate_to=ESCALATION_ROLE,
        )

    active = [doc for doc in threshold_docs if doc.is_active]
    superseded = [doc for doc in threshold_docs if doc.is_superseded]

    active_thresholds = {doc.manual_review_threshold for doc in active}
    if len(active_thresholds) > 1:
        return _build_response(
            query=query,
            status="ABSTAIN_ESCALATE",
            summary="Abstaining: two active policies contradict on the manual review threshold.",
            active_source=None,
            conflicting_sources=[d.doc_id for d in active],
            missing_metadata=[],
            escalate_to=ESCALATION_ROLE,
        )

    if not active:
        return _build_response(
            query=query,
            status="ABSTAIN_ESCALATE",
            summary="Abstaining: manual review threshold appears only in superseded policies.",
            active_source=None,
            conflicting_sources=[d.doc_id for d in superseded],
            missing_metadata=[],
            escalate_to=ESCALATION_ROLE,
        )

    active_doc = active[0]
    differing_superseded = [
        doc
        for doc in superseded
        if doc.manual_review_threshold != active_doc.manual_review_threshold
    ]
    if differing_superseded:
        flagged = [d.doc_id for d in differing_superseded] + [active_doc.doc_id]
        old_summary = ", ".join(
            f"{d.doc_id} (£{d.manual_review_threshold:,})" for d in differing_superseded
        )
        return _build_response(
            query=query,
            status="CONFLICT",
            summary=(
                f"Threshold conflict across versions: {old_summary} vs active "
                f"{active_doc.doc_id} (£{active_doc.manual_review_threshold:,}, "
                f"supersedes {active_doc.supersedes})."
            ),
            active_source=active_doc.doc_id,
            conflicting_sources=flagged,
            missing_metadata=[],
            escalate_to=ESCALATION_ROLE,
        )

    return _build_response(
        query=query,
        status="OK",
        summary=(
            f"Manual review threshold is £{active_doc.manual_review_threshold:,} "
            f"per active policy {active_doc.doc_id} (effective {active_doc.effective_from})."
        ),
        active_source=active_doc.doc_id,
        conflicting_sources=[],
        missing_metadata=[],
        escalate_to=None,
    )


def _check_general_fallback(
    query: str, documents: list[PolicyDocument]
) -> dict[str, object]:
    query_tokens = _tokenize(query)
    matched = [
        doc for doc in documents if len(query_tokens & _tokenize(doc.body)) >= 2
    ]
    if not matched:
        return _build_response(
            query=query,
            status="ABSTAIN_ESCALATE",
            summary="Abstaining: no matching policy passages found in data/.",
            active_source=None,
            conflicting_sources=[],
            missing_metadata=[],
            escalate_to=ESCALATION_ROLE,
        )

    undated = _missing_effective_dates(matched)
    if undated:
        return _build_response(
            query=query,
            status="ABSTAIN_ESCALATE",
            summary="Abstaining: matched policy source is missing effective_from metadata.",
            active_source=None,
            conflicting_sources=[d.doc_id for d in matched],
            missing_metadata=["effective_from"],
            escalate_to=ESCALATION_ROLE,
        )

    active = [doc for doc in matched if doc.is_active]
    if len(active) == 1 and len(matched) == 1:
        return _build_response(
            query=query,
            status="OK",
            summary=(
                f"Grounded solely in active policy {active[0].doc_id} "
                f"(effective {active[0].effective_from})."
            ),
            active_source=active[0].doc_id,
            conflicting_sources=[],
            missing_metadata=[],
            escalate_to=None,
        )

    return _build_response(
        query=query,
        status="ABSTAIN_ESCALATE",
        summary="Abstaining: multiple or non-active documents matched without clear resolution.",
        active_source=None,
        conflicting_sources=[d.doc_id for d in matched],
        missing_metadata=[],
        escalate_to=ESCALATION_ROLE,
    )


def detect(query: str, documents: list[PolicyDocument]) -> dict[str, object]:
    """Analyze a query against loaded policy documents and return a 7-key JSON dict."""
    out_of_scope = _find_out_of_scope_terms(query, documents)
    if out_of_scope:
        return _build_response(
            query=query,
            status="ABSTAIN_ESCALATE",
            summary=(
                "Abstaining: query references out-of-scope rail/currency "
                f"({', '.join(out_of_scope)}) not present in data/."
            ),
            active_source=None,
            conflicting_sources=[],
            missing_metadata=[],
            escalate_to=ESCALATION_ROLE,
        )

    q_lower = query.lower()
    query_amount = _extract_query_amount(query)

    asks_cutoff = "cut-off" in q_lower or "cutoff" in q_lower
    asks_escalation = bool(_ESCALATION_QUERY_RE.search(query))
    asks_unconditional_retry = (
        "no manual review" in q_lower
        or bool(_HOURS_RE.search(query))
        or bool(_ALL_RETRY_QUERY_RE.search(query))
    )
    asks_amount_retry = (
        query_amount is not None
        and not asks_escalation
        and any(
            term in q_lower
            for term in ("retry", "retried", "auto-approve", "manual review")
        )
    )
    asks_threshold = "threshold" in q_lower or (
        "manual review" in q_lower and not asks_unconditional_retry
    )

    if asks_cutoff:
        return _check_cutoff(query, documents)
    if asks_escalation:
        return _check_escalation_owner(query, documents)
    if asks_unconditional_retry:
        return _check_unconditional_retry(query, documents)
    if asks_amount_retry and query_amount is not None:
        return _check_amount_retry(query, query_amount, documents)
    if asks_threshold:
        return _check_threshold(query, documents)
    return _check_general_fallback(query, documents)


def main(argv: list[str] | None = None) -> int:
    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(encoding="utf-8")

    parser = argparse.ArgumentParser(
        description="Detect policy drift, contradictions, and missing metadata."
    )
    parser.add_argument(
        "--data",
        default=str(Path(__file__).resolve().parent.parent / "data"),
        help="Path to directory containing Markdown policy files.",
    )
    parser.add_argument("--query", required=True, help="Policy question to evaluate.")
    args = parser.parse_args(argv)

    documents = load_documents(args.data)
    result = detect(args.query, documents)
    print(json.dumps(result, indent=2, ensure_ascii=False))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
