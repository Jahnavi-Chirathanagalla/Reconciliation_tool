# Data Quality & Reconciliation Tool

A command-line tool that cleans two CSV files, checks data quality, reconciles
records by one or more keys, stores detailed results in SQLite, and writes a
JSON summary report.

## Setup

```bash
python -m pip install -r requirements.txt
```

## Run

```bash
python reconciliation.py \
  --source-a accounts.csv \
  --source-b accounts_export.csv \
  --keys account_id \
  --date-columns opened_at \
  --numeric-columns balance \
  --range balance:0:1000000 \
  --database reconciliation.db \
  --report quality_report.json
```

Use multiple key columns by listing them after `--keys` (for example,
`--keys account_id region`). Date and numeric checks are opt-in because the
expected formats depend on the input data. A range uses
`COLUMN:MIN:MAX`; leave one bound blank for an open-ended range, such as
`--range age:0:`. Values are trimmed and blank strings are treated as missing.

Records with duplicate keys are paired in their original file order and
reported as quality issues. Rows with missing keys are treated as unmatched.
Reconciliation compares shared non-key columns as cleaned strings.

The SQLite database contains `reconciliation_results`, `quality_issues`, and
`run_summaries` tables. Runs are appended and can be distinguished by `run_id`.
The JSON report includes record totals, reconciliation status counts, and
quality-issue counts by source.

## Tests

```bash
python -m unittest discover -s tests -v
```
