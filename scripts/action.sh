#!/usr/bin/env bash
# The main step of action.yml. Settings come from environment variables.
set -uo pipefail

python -m venv "$REPORT-env" && "$REPORT-env/bin/pip" install --quiet "$ACTION_PATH" || exit 2

args=(--top "$TOP" --python "$PYTHON" --test-timeout "$TEST_TIMEOUT" --workers "$WORKERS" --out "$REPORT")
[ -n "$BASELINE" ] && args+=(--baseline "$BASELINE")
[ -n "$DEPENDENTS" ] && args+=(--dependents "$DEPENDENTS")

"$REPORT-env/bin/ripple" check "${args[@]}" -- "$SOURCE"
code=$?

if [ -f "$REPORT/report.md" ]; then
  cat "$REPORT/report.md" >> "$GITHUB_STEP_SUMMARY"
  broken=$(python -c 'import json, sys; print(sum(r["status"] == "broken" for r in json.load(open(sys.argv[1], encoding="utf-8"))["results"]))' "$REPORT/report.json")
  echo "broken=$broken" >> "$GITHUB_OUTPUT"
fi

# 0: nothing broke. 1: something broke. 2: Ripple could not do its job, which always fails.
if [ "$code" -eq 1 ] && [ "$FAIL_ON_BREAK" != "true" ]; then
  exit 0
fi
exit "$code"
