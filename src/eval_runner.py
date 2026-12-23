"""Evaluation runner for Policy-drift-detector cases."""

from __future__ import annotations

import argparse
import json
from pathlib import Path
import sys

try:
    from .detector import ALLOWED_STATUSES, REQUIRED_OUTPUT_KEYS, detect
    from .loader import PolicyDocument, load_documents
except ImportError:
    sys.path.insert(0, str(Path(__file__).resolve().parent))
    from detector import ALLOWED_STATUSES, REQUIRED_OUTPUT_KEYS, detect
    from loader import PolicyDocument, load_documents


def evaluate_case(
    case: dict[str, object], documents: list[PolicyDocument]
) -> tuple[bool, list[str], dict[str, object]]:
    """Run one evaluation case and return (passed, errors, detector_output)."""
    query = str(case["query"])
    expected_status = str(case["expected_status"])
    must_flag = [str(item) for item in case.get("must_flag", [])]

    result = detect(query, documents)
    errors: list[str] = []

    if tuple(result.keys()) != REQUIRED_OUTPUT_KEYS:
        errors.append(
            f"schema keys mismatch: expected {list(REQUIRED_OUTPUT_KEYS)}, "
            f"got {list(result.keys())}"
        )

    actual_status = result.get("status")
    if actual_status not in ALLOWED_STATUSES:
        errors.append(f"invalid status: {actual_status!r}")
    elif actual_status != expected_status:
        errors.append(
            f"status mismatch: expected {expected_status!r}, got {actual_status!r}"
        )

    known_doc_ids = {doc.doc_id for doc in documents}
    active_source = result.get("active_source")
    conflicting_sources = list(result.get("conflicting_sources") or [])
    missing_metadata = list(result.get("missing_metadata") or [])

    if active_source is not None and active_source not in known_doc_ids:
        errors.append(f"ungrounded active_source: {active_source!r}")
    for doc_id in conflicting_sources:
        if doc_id not in known_doc_ids:
            errors.append(f"ungrounded conflicting_source: {doc_id!r}")

    if actual_status == "ABSTAIN_ESCALATE":
        if active_source is not None:
            errors.append(
                f"ABSTAIN_ESCALATE must set active_source=null, got {active_source!r}"
            )
        if result.get("escalate_to") != "Payments Policy SME":
            errors.append(
                f"ABSTAIN_ESCALATE must escalate_to 'Payments Policy SME', "
                f"got {result.get('escalate_to')!r}"
            )

    flagged_tokens = set(conflicting_sources) | set(missing_metadata)
    if active_source:
        flagged_tokens.add(str(active_source))

    missing_flags = [token for token in must_flag if token not in flagged_tokens]
    if missing_flags:
        errors.append(
            f"missing must_flag tokens: {missing_flags} "
            f"(observed flags: {sorted(flagged_tokens)})"
        )

    return len(errors) == 0, errors, result


def run_eval(
    data_dir: str | Path, cases_path: str | Path, verbose: bool = False
) -> int:
    """Load documents and cases, run all checks, print report, return exit code."""
    documents = load_documents(data_dir)
    cases = json.loads(Path(cases_path).read_text(encoding="utf-8-sig"))
    if not isinstance(cases, list) or not cases:
        print(f"ERROR: No evaluation cases found in {cases_path}", file=sys.stderr)
        return 1

    passed_count = 0
    for case in cases:
        case_id = str(case.get("id", "UNKNOWN"))
        passed, errors, result = evaluate_case(case, documents)
        verdict = "PASS" if passed else "FAIL"
        if passed:
            passed_count += 1
        print(
            f"[{verdict}] {case_id}: expected={case.get('expected_status')} "
            f"actual={result.get('status')}"
        )
        for error in errors:
            print(f"       - {error}")
        if verbose:
            print(json.dumps(result, indent=2, ensure_ascii=False))

    total = len(cases)
    print(f"\nSummary: {passed_count}/{total} passed")
    return 0 if passed_count == total else 1


def main(argv: list[str] | None = None) -> int:
    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(encoding="utf-8")

    project_root = Path(__file__).resolve().parent.parent
    parser = argparse.ArgumentParser(
        description="Run policy drift detection evaluation cases."
    )
    parser.add_argument(
        "--data",
        default=str(project_root / "data"),
        help="Path to directory containing Markdown policy files.",
    )
    parser.add_argument(
        "--cases",
        default=str(project_root / "evals" / "drift_cases.json"),
        help="Path to JSON evaluation cases file.",
    )
    parser.add_argument(
        "--verbose",
        action="store_true",
        help="Print full detector JSON output for each case.",
    )
    args = parser.parse_args(argv)
    return run_eval(args.data, args.cases, verbose=args.verbose)


if __name__ == "__main__":
    raise SystemExit(main())
