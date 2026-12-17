#!/usr/bin/env python3
"""Validate two CSV files, reconcile their records, and save results to SQLite."""

from __future__ import annotations

import argparse
import json
import sqlite3
import sys
import uuid
from collections import Counter
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

import pandas as pd


def load_csv(path: str | Path) -> pd.DataFrame:
    """Load CSV values as strings and normalize whitespace and blank cells."""
    frame = pd.read_csv(path, dtype="string")
    for column in frame.columns:
        frame[column] = frame[column].str.strip().replace("", pd.NA)
    return frame


def validate_frame(
    frame: pd.DataFrame,
    source: str,
    keys: list[str],
    date_columns: list[str],
    numeric_columns: list[str],
    ranges: dict[str, tuple[float | None, float | None]],
) -> list[dict[str, Any]]:
    issues: list[dict[str, Any]] = []

    def add_issue(row_index: int, column: str, check: str, value: Any, details: str) -> None:
        issues.append(
            {
                "source": source,
                "row_number": row_index + 2,
                "column": column,
                "check": check,
                "value": None if pd.isna(value) else str(value),
                "details": details,
            }
        )

    for row_index, column in zip(*frame.isna().to_numpy().nonzero()):
        add_issue(row_index, str(frame.columns[column]), "missing_value", None, "Value is empty.")

    duplicated_rows = frame.duplicated(keep=False)
    for row_index in duplicated_rows[duplicated_rows].index:
        add_issue(row_index, "", "duplicate_row", "", "Entire row appears more than once.")

    complete_keys = frame[keys].notna().all(axis=1)
    duplicate_keys = frame.duplicated(subset=keys, keep=False) & complete_keys
    for row_index in duplicate_keys[duplicate_keys].index:
        key_value = {key: frame.at[row_index, key] for key in keys}
        add_issue(
            row_index,
            ",".join(keys),
            "duplicate_key",
            json.dumps({key: None if pd.isna(value) else str(value) for key, value in key_value.items()}),
            "Key appears more than once; duplicate records are paired by file order.",
        )

    for column in date_columns:
        invalid = frame[column].notna() & frame[column].map(
            lambda value: pd.isna(pd.to_datetime(value, errors="coerce"))
        )
        for row_index in frame.index[invalid]:
            add_issue(row_index, column, "invalid_format", frame.at[row_index, column], "Expected a parseable date.")

    for column in dict.fromkeys([*numeric_columns, *ranges]):
        parsed = pd.to_numeric(frame[column], errors="coerce")
        invalid = frame[column].notna() & parsed.isna()
        for row_index in frame.index[invalid]:
            add_issue(
                row_index,
                column,
                "invalid_format",
                frame.at[row_index, column],
                "Expected a numeric value.",
            )

    for column, (minimum, maximum) in ranges.items():
        parsed = pd.to_numeric(frame[column], errors="coerce")
        valid_numbers = parsed.notna()
        out_of_range = valid_numbers.copy()
        if minimum is not None:
            out_of_range &= parsed < minimum
        if maximum is not None:
            out_of_range |= valid_numbers & (parsed > maximum)
        for row_index in frame.index[out_of_range]:
            add_issue(
                row_index,
                column,
                "out_of_range",
                frame.at[row_index, column],
                f"Expected a value between {minimum} and {maximum}.",
            )

    return issues


def _record_key(
    row: pd.Series, row_index: int, source: str, keys: list[str], occurrences: Counter
) -> tuple[Any, ...]:
    values = tuple(row[key] for key in keys)
    if any(pd.isna(value) for value in values):
        return ("missing-key", source, row_index)
    occurrence = occurrences[values]
    occurrences[values] += 1
    return ("key", values, occurrence)


def _json_row(frame: pd.DataFrame, row_index: int) -> str:
    row = frame.iloc[row_index]
    return json.dumps(
        {str(column): None if pd.isna(value) else str(value) for column, value in row.items()},
        ensure_ascii=False,
    )


def reconcile_frames(
    frame_a: pd.DataFrame, frame_b: pd.DataFrame, keys: list[str]
) -> list[dict[str, Any]]:
    common_columns = [column for column in frame_a.columns if column in frame_b.columns and column not in keys]
    occurrences_a: Counter = Counter()
    occurrences_b: Counter = Counter()
    records_a = {
        _record_key(row, i, "A", keys, occurrences_a): i
        for i, (_, row) in enumerate(frame_a.iterrows())
    }
    records_b = {
        _record_key(row, i, "B", keys, occurrences_b): i
        for i, (_, row) in enumerate(frame_b.iterrows())
    }

    ordered_keys = list(records_a)
    ordered_keys.extend(record_key for record_key in records_b if record_key not in records_a)
    results: list[dict[str, Any]] = []

    for record_key in ordered_keys:
        index_a = records_a.get(record_key)
        index_b = records_b.get(record_key)
        if index_a is None:
            status, mismatches = "only_in_b", []
        elif index_b is None:
            status, mismatches = "only_in_a", []
        else:
            row_a, row_b = frame_a.iloc[index_a], frame_b.iloc[index_b]
            mismatches = [
                column
                for column in common_columns
                if not (
                    (pd.isna(row_a[column]) and pd.isna(row_b[column]))
                    or (
                        not pd.isna(row_a[column])
                        and not pd.isna(row_b[column])
                        and row_a[column] == row_b[column]
                    )
                )
            ]
            status = "mismatch" if mismatches else "matched"

        key_values = {}
        selected_frame = frame_a if index_a is not None else frame_b
        selected_index = index_a if index_a is not None else index_b
        if selected_index is not None:
            for key in keys:
                value = selected_frame.iloc[selected_index][key]
                key_values[key] = None if pd.isna(value) else str(value)

        results.append(
            {
                "key_values": json.dumps(key_values, ensure_ascii=False),
                "source_a_row": None if index_a is None else index_a + 2,
                "source_b_row": None if index_b is None else index_b + 2,
                "status": status,
                "mismatched_columns": json.dumps(mismatches),
                "source_a_record": None if index_a is None else _json_row(frame_a, index_a),
                "source_b_record": None if index_b is None else _json_row(frame_b, index_b),
            }
        )
    return results


def save_results(
    database: str | Path,
    run_id: str,
    results: list[dict[str, Any]],
    issues: list[dict[str, Any]],
    summary: dict[str, Any],
) -> None:
    with sqlite3.connect(database) as connection:
        connection.executescript(
            """
            CREATE TABLE IF NOT EXISTS reconciliation_results (
                run_id TEXT NOT NULL,
                key_values TEXT NOT NULL,
                source_a_row INTEGER,
                source_b_row INTEGER,
                status TEXT NOT NULL,
                mismatched_columns TEXT NOT NULL,
                source_a_record TEXT,
                source_b_record TEXT
            );
            CREATE TABLE IF NOT EXISTS quality_issues (
                run_id TEXT NOT NULL,
                source TEXT NOT NULL,
                row_number INTEGER NOT NULL,
                column_name TEXT NOT NULL,
                check_name TEXT NOT NULL,
                value TEXT,
                details TEXT NOT NULL
            );
            CREATE TABLE IF NOT EXISTS run_summaries (
                run_id TEXT PRIMARY KEY,
                created_at TEXT NOT NULL,
                summary_json TEXT NOT NULL
            );
            """
        )
        connection.executemany(
            """INSERT INTO reconciliation_results
               (run_id, key_values, source_a_row, source_b_row, status,
                mismatched_columns, source_a_record, source_b_record)
               VALUES (?, ?, ?, ?, ?, ?, ?, ?)""",
            [
                (
                    run_id,
                    row["key_values"],
                    row["source_a_row"],
                    row["source_b_row"],
                    row["status"],
                    row["mismatched_columns"],
                    row["source_a_record"],
                    row["source_b_record"],
                )
                for row in results
            ],
        )
        connection.executemany(
            """INSERT INTO quality_issues
               (run_id, source, row_number, column_name, check_name, value, details)
               VALUES (?, ?, ?, ?, ?, ?, ?)""",
            [
                (
                    run_id,
                    issue["source"],
                    issue["row_number"],
                    issue["column"],
                    issue["check"],
                    issue["value"],
                    issue["details"],
                )
                for issue in issues
            ],
        )
        connection.execute(
            "INSERT INTO run_summaries (run_id, created_at, summary_json) VALUES (?, ?, ?)",
            (run_id, datetime.now(timezone.utc).isoformat(), json.dumps(summary, indent=2)),
        )


def parse_range(value: str) -> tuple[str, float | None, float | None]:
    try:
        column, minimum_text, maximum_text = value.split(":", 2)
        minimum = None if minimum_text == "" else float(minimum_text)
        maximum = None if maximum_text == "" else float(maximum_text)
        if not column or (minimum is None and maximum is None):
            raise ValueError
        if minimum is not None and maximum is not None and minimum > maximum:
            raise ValueError
        return column, minimum, maximum
    except ValueError as error:
        raise argparse.ArgumentTypeError(
            "Range must be COLUMN:MIN:MAX (leave MIN or MAX blank for an open bound)."
        ) from error


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--source-a", required=True, help="First input CSV file.")
    parser.add_argument("--source-b", required=True, help="Second input CSV file.")
    parser.add_argument("--keys", required=True, nargs="+", help="Column(s) identifying matching records.")
    parser.add_argument("--date-columns", nargs="*", default=[], help="Columns to validate as dates.")
    parser.add_argument("--numeric-columns", nargs="*", default=[], help="Columns to validate as numbers.")
    parser.add_argument(
        "--range",
        dest="ranges",
        action="append",
        type=parse_range,
        default=[],
        metavar="COLUMN:MIN:MAX",
        help="Numeric bounds to check; may be supplied more than once.",
    )
    parser.add_argument("--database", default="reconciliation.db", help="SQLite output path.")
    parser.add_argument("--report", default="quality_report.json", help="JSON summary output path.")
    return parser


def main(argv: list[str] | None = None) -> int:
    parser = build_parser()
    args = parser.parse_args(argv)
    try:
        frame_a, frame_b = load_csv(args.source_a), load_csv(args.source_b)
        for label, frame in (("source A", frame_a), ("source B", frame_b)):
            missing_keys = [key for key in args.keys if key not in frame.columns]
            if missing_keys:
                raise ValueError(f"{label} is missing key column(s): {', '.join(missing_keys)}")
        ranges = {column: (minimum, maximum) for column, minimum, maximum in args.ranges}
        requested_columns = set(args.date_columns) | set(args.numeric_columns) | set(ranges)
        for label, frame in (("source A", frame_a), ("source B", frame_b)):
            missing = sorted(requested_columns - set(frame.columns))
            if missing:
                raise ValueError(f"{label} is missing validation column(s): {', '.join(missing)}")

        issues = validate_frame(
            frame_a, "A", args.keys, args.date_columns, args.numeric_columns, ranges
        ) + validate_frame(frame_b, "B", args.keys, args.date_columns, args.numeric_columns, ranges)
        results = reconcile_frames(frame_a, frame_b, args.keys)
        status_counts = dict(Counter(row["status"] for row in results))
        issue_counts: dict[str, dict[str, int]] = {}
        for source in ("A", "B"):
            issue_counts[source] = dict(Counter(issue["check"] for issue in issues if issue["source"] == source))

        run_id = str(uuid.uuid4())
        summary = {
            "run_id": run_id,
            "source_a": str(args.source_a),
            "source_b": str(args.source_b),
            "keys": args.keys,
            "records": {"source_a": len(frame_a), "source_b": len(frame_b), "reconciled": len(results)},
            "reconciliation": status_counts,
            "quality_issues": {"total": len(issues), "by_source": issue_counts},
        }
        save_results(args.database, run_id, results, issues, summary)
        Path(args.report).write_text(json.dumps(summary, indent=2) + "\n", encoding="utf-8")
        print(json.dumps(summary, indent=2))
        return 0
    except (OSError, sqlite3.Error, ValueError, pd.errors.ParserError) as error:
        print(f"Error: {error}", file=sys.stderr)
        return 2


if __name__ == "__main__":
    raise SystemExit(main())
