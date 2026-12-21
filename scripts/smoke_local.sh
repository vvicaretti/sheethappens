#!/usr/bin/env bash
# Fresh-checkout smoke: build the images, boot
# app + worker, upload a sample, wait for the run to succeed, fetch the score.
# Uses the REAL engine on generated audio (~3 s piano-like tones → quick
# inference). The fixture is generated fresh per run;
# the Compose project is UNIQUELY NAMED so this smoke never touches a
# developer's own stack, and Compose cleanup is armed only for our own startup
# attempt — a failure before that (fixture generation, image build) can never
# tear down anything, ours or anyone else's.
set -euo pipefail
cd "$(dirname "$0")/.."

COMPOSE_PROJECT="sheetright-smoke-$$"
compose() { docker compose -p "$COMPOSE_PROJECT" "$@"; }

if [ -n "${SAMPLE:-}" ]; then
  echo "== using provided sample: $SAMPLE"
else
  echo "== generating deterministic smoke audio"
  TMPDIR_SMOKE=$(mktemp -d)
  SAMPLE="$TMPDIR_SMOKE/smoke-audio.wav"
  trap 'rm -rf "$TMPDIR_SMOKE"' EXIT
  uv run --python 3.12 python -m scripts.smoke_audio "$SAMPLE"
fi
BASE=http://127.0.0.1:8000

echo "== building images"
compose build app worker >/dev/null

echo "== booting app + worker (real engine)"
if [ -n "${TMPDIR_SMOKE:-}" ]; then
  trap 'compose down >/dev/null 2>&1 || true; rm -rf "$TMPDIR_SMOKE"' EXIT
else
  trap 'compose down >/dev/null 2>&1 || true' EXIT
fi
compose up -d app worker

for _ in $(seq 1 30); do
  curl -fsS "$BASE/healthz" >/dev/null 2>&1 && break
  sleep 1
done
curl -fsS "$BASE/healthz" >/dev/null

echo "== create project + upload"
PID=$(curl -fsS -X POST "$BASE/api/v1/projects" -H 'Content-Type: application/json' \
  -d '{"title": "smoke"}' | python3 -c 'import json,sys; print(json.load(sys.stdin)["id"])')
AID=$(curl -fsS -X POST "$BASE/api/v1/projects/$PID/assets" \
  -H "X-Filename: sample.wav" --data-binary "@$SAMPLE" \
  | python3 -c 'import json,sys; print(json.load(sys.stdin)["id"])')

echo "== create run (bpm 120) and wait for success"
RID=$(curl -fsS -X POST "$BASE/api/v1/projects/$PID/runs" \
  -H 'Content-Type: application/json' -d '{"bpm": 120}' \
  | python3 -c 'import json,sys; print(json.load(sys.stdin)["id"])')

for _ in $(seq 1 120); do
  STATUS=$(curl -fsS "$BASE/api/v1/runs/$RID" | python3 -c 'import json,sys; print(json.load(sys.stdin)["status"])')
  [ "$STATUS" = "succeeded" ] && break
  [ "$STATUS" = "failed" ] && { echo "run FAILED"; compose logs worker | tail -20; exit 1; }
  sleep 2
done
[ "$STATUS" = "succeeded" ] || { echo "run did not finish in time (last: $STATUS)"; exit 1; }

echo "== fetch + validate artefacts"
curl -fsS "$BASE/api/v1/runs/$RID/artefacts/musicxml" | grep -q "<score-partwise" \
  || { echo "musicxml malformed"; exit 1; }
curl -fsS "$BASE/api/v1/runs/$RID/artefacts/score" | python3 -c 'import json,sys; json.load(sys.stdin)' \
  || { echo "score invalid"; exit 1; }

echo "SMOKE OK — project=$PID run=$RID asset=$AID"
