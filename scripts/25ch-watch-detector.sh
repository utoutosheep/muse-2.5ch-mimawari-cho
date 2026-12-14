#!/usr/bin/env bash
# Prerequisites: jq, and HATCH_HOOK_RUNTIME set by the hook runtime
# (it provides log/wake/silent). The detector body defaults to
# $HOME/hooks/scripts/25ch-watch-detector.py; if you place it elsewhere,
# set MIMAWARI_DETECTOR_SCRIPT to that path (this file does not follow a
# move on its own).
#
# Environment: MIMAWARI_DETECTOR_SCRIPT is read by this file itself.
# Everything the detector reads -- MIMAWARI_STATE / MIMAWARI_TZ /
# MIMAWARI_DETECTOR_STATE / MIMAWARI_DETECTOR_DRY_STATE /
# MIMAWARI_DETECTOR_STAGE_SECONDS / HATCH_HOOK_DRY_RUN -- is simply
# inherited by the python3 child, so it must be set (exported) by the
# hook definition or the hook's environment; this script sets none of
# it and cannot invent values the hook did not pass. If the hook system
# has no environment field, set them in a small wrapper or at the top
# of your installed copy of this file, keeping cron and hook identical.
#
# Errors: a detector configuration mistake exits 2 with JSON on stderr
# and nothing on stdout, and under a bare `set -e` that used to kill
# this script with no log, no wake and no silent -- a poll that vanished
# without a trace. Now any nonzero detector exit, and any stdout that
# is not a decision object, is logged and ends in silent (exit 0):
# silent rather than wake, so a standing misconfiguration does not wake
# the AI on every poll, while the hook log keeps the exact error. The
# one failure that still cannot be logged is HATCH_HOOK_RUNTIME itself
# being unset, because log/silent come from it.
set -euo pipefail
: "${HATCH_HOOK_RUNTIME:?HATCH_HOOK_RUNTIME is not set (hook runtime required)}"
source "$HATCH_HOOK_RUNTIME"

fail_silent() {
  # $1 = reason, $2 = payload JSON. Always a real terminal: log, silent.
  log "25ch detector error" "$2"
  silent "$1" "$2"
  exit 0
}

if ! command -v jq >/dev/null; then
  fail_silent "25ch detector: jq is required" \
    '{"ok":false,"error":"jq is required"}'
fi

err_file="$(mktemp)"
trap 'rm -f "$err_file"' EXIT

if result="$(python3 "${MIMAWARI_DETECTOR_SCRIPT:-$HOME/hooks/scripts/25ch-watch-detector.py}" 2>"$err_file")"; then
  rc=0
else
  rc=$?
fi

if [ "$rc" -ne 0 ]; then
  # stderr is the detector's {"ok": false, ...} for a configuration
  # mistake, or a traceback for anything else; keep it verbatim (capped)
  # as a string so the payload is valid JSON either way.
  err="$(cat "$err_file")"
  payload="$(jq -cn --arg error "${err:0:2000}" --argjson exit_code "$rc" \
    '{ok:false, exit_code:$exit_code, error:$error}')"
  fail_silent "25ch detector failed (exit $rc); see hook log" "$payload"
fi

if ! jq -e 'type == "object"
            and (.decision == "wake" or .decision == "silent")
            and (.reason | type == "string")
            and (.payload | type == "object")' >/dev/null <<<"$result"; then
  payload="$(jq -cn --arg output "${result:0:2000}" \
    '{ok:false, error:"detector output was not a decision object", output:$output}')"
  fail_silent "25ch detector output was not a decision object; see hook log" "$payload"
fi

decision="$(jq -r '.decision' <<<"$result")"
reason="$(jq -r '.reason' <<<"$result")"
payload="$(jq -c '.payload' <<<"$result")"
log "25ch detector" "$payload"
if [ "$decision" = "wake" ]; then
  wake "$reason" "$payload"
else
  silent "$reason" "$payload"
fi
