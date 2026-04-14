#!/bin/bash
# End-to-end pipeline: dump new messages → (optionally) dump Claude sessions →
# incrementally index → (optionally) post a digest.
#
# Typically called by launchd/cron on a schedule (e.g. 3x/day).
set -e

cd "$(dirname "$0")"
LOG=data/run.log
mkdir -p data

{
  echo "==== $(date '+%Y-%m-%d %H:%M:%S') run start ===="
  source .venv/bin/activate

  python3 dump.py --since-last-run
  python3 dump_sessions.py || echo "INFO: dump_sessions skipped"
  python3 index.py --incremental

  # Digest step is optional — remove if you don't want it
  python3 digest.py || echo "WARN: digest step failed (non-fatal)"

  echo "==== $(date '+%Y-%m-%d %H:%M:%S') run end ===="
  echo
} >> "$LOG" 2>&1
