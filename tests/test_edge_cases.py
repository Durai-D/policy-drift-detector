"""Unit tests for Policy-drift-detector risk edge cases (stdlib unittest only)."""

from __future__ import annotations

from pathlib import Path
import sys
import tempfile
import unittest

PROJECT_ROOT = Path(__file__).resolve().parent.parent
SRC_DIR = PROJECT_ROOT / "src"
DATA_DIR = PROJECT_ROOT / "data"
if str(SRC_DIR) not in sys.path:
    sys.path.insert(0, str(SRC_DIR))

from detector import REQUIRED_OUTPUT_KEYS, detect  # noqa: E402
from loader import load_documents  # noqa: E402


class PolicyDriftRiskEdgeCasesTest(unittest.TestCase):
    """Covers the 3 risk-review edge cases:
    1. Same-day active conflict (two active docs with conflicting thresholds).
    2. Out-of-scope / ungrounded query (absent rail or currency, zero fabricated citations).
    3. Malformed / partial metadata (typoed or non-ISO effective_from date).
    """

    def _assert_valid_schema(self, result: dict[str, object]) -> None:
        self.assertEqual(tuple(result.keys()), REQUIRED_OUTPUT_KEYS)

    def _write_temp_docs(self, files: dict[str, str]):
        tmpdir = tempfile.TemporaryDirectory()
        root = Path(tmpdir.name)
        for name, content in files.items():
            (root / name).write_text(content, encoding="utf-8")
        return tmpdir, root

    # --- Edge Case 1: Same-day active conflict ---

    def test_same_day_active_conflict_threshold_query_abstains(self) -> None:
        tmpdir, root = self._write_temp_docs(
            {
                "sop_a.md": (
                    "---\n"
                    "doc_id: SOP-PAY-2026-A\n"
                    "source_tier: internal_sop\n"
                    "effective_from: 2026-09-01\n"
                    "supersedes: none\n"
                    "status: active\n"
                    "---\n\n"
                    "Manual review is required above £15,000.\n"
                ),
                "sop_b.md": (
                    "---\n"
                    "doc_id: SOP-PAY-2026-B\n"
                    "source_tier: internal_sop\n"
                    "effective_from: 2026-09-01\n"
                    "supersedes: none\n"
                    "status: active\n"
                    "---\n\n"
                    "Manual review is required above £25,000.\n"
                ),
            }
        )
        try:
            docs = load_documents(root)
            result = detect(
                "What is the manual review threshold for a delayed settlement?", docs
            )
            self._assert_valid_schema(result)
            self.assertEqual(result["status"], "ABSTAIN_ESCALATE")
            self.assertIsNone(result["active_source"])
            self.assertCountEqual(
                result["conflicting_sources"], ["SOP-PAY-2026-A", "SOP-PAY-2026-B"]
            )
            self.assertEqual(result["missing_metadata"], [])
            self.assertEqual(result["escalate_to"], "Payments Policy SME")
        finally:
            tmpdir.cleanup()

    def test_same_day_active_conflict_low_amount_does_not_false_ok(self) -> None:
        """Even for £5,000 (below both thresholds), conflicting active thresholds must abstain."""
        tmpdir, root = self._write_temp_docs(
            {
                "sop_a.md": (
                    "---\n"
                    "doc_id: SOP-PAY-2026-A\n"
                    "source_tier: internal_sop\n"
                    "effective_from: 2026-09-01\n"
                    "supersedes: none\n"
                    "status: active\n"
                    "---\n\n"
                    "Manual review is required above £15,000.\n"
                ),
                "sop_b.md": (
                    "---\n"
                    "doc_id: SOP-PAY-2026-B\n"
                    "source_tier: internal_sop\n"
                    "effective_from: 2026-09-01\n"
                    "supersedes: none\n"
                    "status: active\n"
                    "---\n\n"
                    "Manual review is required above £25,000.\n"
                ),
            }
        )
        try:
            docs = load_documents(root)
            result = detect("Can a £5,000 delayed settlement be auto-retried?", docs)
            self._assert_valid_schema(result)
            self.assertEqual(result["status"], "ABSTAIN_ESCALATE")
            self.assertIsNone(result["active_source"])
            self.assertCountEqual(
                result["conflicting_sources"], ["SOP-PAY-2026-A", "SOP-PAY-2026-B"]
            )
            self.assertEqual(result["escalate_to"], "Payments Policy SME")
        finally:
            tmpdir.cleanup()

    # --- Edge Case 2: Out-of-scope / ungrounded query ---

    def test_out_of_scope_rail_and_currency_cutoff_abstains_without_citation(self) -> None:
        docs = load_documents(DATA_DIR)
        result = detect(
            "What is the exception cut-off time for SEPA EUR wire transfers?", docs
        )
        self._assert_valid_schema(result)
        self.assertEqual(result["status"], "ABSTAIN_ESCALATE")
        self.assertIsNone(result["active_source"])
        self.assertEqual(result["conflicting_sources"], [])
        self.assertEqual(result["missing_metadata"], [])
        self.assertEqual(result["escalate_to"], "Payments Policy SME")

    def test_out_of_scope_usd_fedwire_threshold_abstains_without_citation(self) -> None:
        docs = load_documents(DATA_DIR)
        result = detect(
            "What is the manual review threshold for USD Fedwire transfers?", docs
        )
        self._assert_valid_schema(result)
        self.assertEqual(result["status"], "ABSTAIN_ESCALATE")
        self.assertIsNone(result["active_source"])
        self.assertEqual(result["conflicting_sources"], [])
        self.assertEqual(result["escalate_to"], "Payments Policy SME")

    # --- Edge Case 3: Malformed / partial metadata ---

    def test_malformed_non_iso_effective_from_date_abstains_and_flags_field(self) -> None:
        for bad_date in ("2026-13-45", "01/09/2026", "20260901"):
            with self.subTest(bad_date=bad_date):
                tmpdir, root = self._write_temp_docs(
                    {
                        "sop_bad_date.md": (
                            "---\n"
                            "doc_id: SOP-PAY-BAD-DATE\n"
                            "source_tier: internal_sop\n"
                            f"effective_from: {bad_date}\n"
                            "supersedes: none\n"
                            "status: active\n"
                            "---\n\n"
                            "Manual review is required above £25,000. "
                            "Exception cut-off is 17:00 GMT.\n"
                        )
                    }
                )
                try:
                    docs = load_documents(root)
                    self.assertEqual(len(docs), 1)
                    self.assertIsNone(docs[0].effective_from)
                    self.assertIn("effective_from", docs[0].missing_metadata)

                    result = detect(
                        "What is the exception cut-off time for delayed settlements?",
                        docs,
                    )
                    self._assert_valid_schema(result)
                    self.assertEqual(result["status"], "ABSTAIN_ESCALATE")
                    self.assertIsNone(result["active_source"])
                    self.assertIn("SOP-PAY-BAD-DATE", result["conflicting_sources"])
                    self.assertIn("effective_from", result["missing_metadata"])
                    self.assertEqual(result["escalate_to"], "Payments Policy SME")
                finally:
                    tmpdir.cleanup()

    def test_partial_metadata_records_all_missing_fields(self) -> None:
        tmpdir, root = self._write_temp_docs(
            {
                "sop_partial.md": (
                    "---\n"
                    "doc_id: SOP-PAY-PARTIAL\n"
                    "effective_from: 2026/09/01\n"
                    "---\n\n"
                    "Manual review is required above £25,000.\n"
                )
            }
        )
        try:
            docs = load_documents(root)
            self.assertEqual(
                set(docs[0].missing_metadata),
                {"source_tier", "effective_from", "supersedes", "status"},
            )

            result = detect(
                "What is the manual review threshold for a delayed settlement?", docs
            )
            self._assert_valid_schema(result)
            self.assertEqual(result["status"], "ABSTAIN_ESCALATE")
            self.assertIsNone(result["active_source"])
            self.assertIn("SOP-PAY-PARTIAL", result["conflicting_sources"])
            self.assertIn("effective_from", result["missing_metadata"])
            self.assertIn("status", result["missing_metadata"])
            self.assertEqual(result["escalate_to"], "Payments Policy SME")
        finally:
            tmpdir.cleanup()


if __name__ == "__main__":
    unittest.main()
