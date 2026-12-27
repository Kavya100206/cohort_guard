#!/usr/bin/env bash
set -euo pipefail

PY=".venv/bin/python"
if [ ! -x "$PY" ]; then
  PY="python3"
fi

echo "=== 1. Run pipeline on synthetic bad-input fixture ==="
"$PY" -m clinical run --data tests/fixtures/bad_inputs --out out_demo_fixture --salt-file out_demo_fixture/.demo.salt

echo "=== 2. Reject log (no raw PII) ==="
cat out_demo_fixture/rejects.csv

echo "=== 3. Valid research query on fixture ==="
"$PY" -m clinical query --db out_demo_fixture --spec specs/research_question.json --audit off

echo "=== 4. Single-patient query (refused) ==="
printf '{"filters":[{"type":"diagnosis","code":"99999999"}]}\n' > out_demo_fixture/rare.json
"$PY" -m clinical query --db out_demo_fixture --spec out_demo_fixture/rare.json --audit off || true

rm -rf out_demo_fixture
