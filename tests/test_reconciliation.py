import json
import sqlite3
import tempfile
import unittest
from pathlib import Path

import pandas as pd

from reconciliation import reconcile_frames, save_results, validate_frame


class ReconciliationTests(unittest.TestCase):
    def test_quality_checks_missing_duplicate_format_and_range(self):
        frame = pd.DataFrame(
            {
                "id": pd.Series(["1", "1", "3"], dtype="string"),
                "amount": pd.Series(["12", "bad", "150"], dtype="string"),
                "date": pd.Series(["2026-01-01", "not-a-date", pd.NA], dtype="string"),
            }
        )
        issues = validate_frame(
            frame,
            "A",
            ["id"],
            ["date"],
            ["amount"],
            {"amount": (0, 100)},
        )

        checks = [issue["check"] for issue in issues]
        self.assertIn("duplicate_key", checks)
        self.assertIn("invalid_format", checks)
        self.assertIn("missing_value", checks)
        self.assertIn("out_of_range", checks)

    def test_range_also_validates_numeric_format_and_ignores_missing_keys_for_duplicates(self):
        frame = pd.DataFrame(
            {
                "id": pd.Series([pd.NA, pd.NA, "3"], dtype="string"),
                "amount": pd.Series(["not-a-number", "5", "150"], dtype="string"),
            }
        )

        issues = validate_frame(frame, "A", ["id"], [], [], {"amount": (0, 100)})

        checks = [issue["check"] for issue in issues]
        self.assertIn("invalid_format", checks)
        self.assertIn("out_of_range", checks)
        self.assertNotIn("duplicate_key", checks)

    def test_reconciles_matches_mismatches_and_unmatched_rows(self):
        frame_a = pd.DataFrame(
            {"id": ["1", "2", "3"], "amount": ["10", "20", "30"]}
        )
        frame_b = pd.DataFrame(
            {"id": ["1", "2", "4"], "amount": ["10", "25", "40"]}
        )

        results = reconcile_frames(frame_a, frame_b, ["id"])

        self.assertEqual(
            [row["status"] for row in results],
            ["matched", "mismatch", "only_in_a", "only_in_b"],
        )
        self.assertEqual(json.loads(results[1]["mismatched_columns"]), ["amount"])

    def test_duplicate_keys_pair_in_file_order_and_missing_keys_do_not_match(self):
        frame_a = pd.DataFrame({"id": ["1", "1", None], "value": ["a", "b", "c"]})
        frame_b = pd.DataFrame({"id": ["1", "1", None], "value": ["a", "changed", "c"]})

        results = reconcile_frames(frame_a, frame_b, ["id"])

        self.assertEqual(
            [row["status"] for row in results],
            ["matched", "mismatch", "only_in_a", "only_in_b"],
        )

    def test_save_results_persists_run_data(self):
        with tempfile.TemporaryDirectory() as directory:
            database = Path(directory) / "results.sqlite"
            summary = {"reconciliation": {"matched": 1}}
            save_results(
                database,
                "run-1",
                [
                    {
                        "key_values": '{"id": "1"}',
                        "source_a_row": 2,
                        "source_b_row": 2,
                        "status": "matched",
                        "mismatched_columns": "[]",
                        "source_a_record": '{"id": "1"}',
                        "source_b_record": '{"id": "1"}',
                    }
                ],
                [],
                summary,
            )

            with sqlite3.connect(database) as connection:
                result_count = connection.execute(
                    "SELECT COUNT(*) FROM reconciliation_results WHERE run_id = 'run-1'"
                ).fetchone()[0]
                saved_summary = connection.execute(
                    "SELECT summary_json FROM run_summaries WHERE run_id = 'run-1'"
                ).fetchone()[0]

            self.assertEqual(result_count, 1)
            self.assertEqual(json.loads(saved_summary), summary)


if __name__ == "__main__":
    unittest.main()
