#!/bin/bash

# Wait until the BrowserStack App Automate plan has a free parallel session.
# The plan's parallel-session limit is shared by every workflow run in the
# repository (all branches and PRs), so a device job that triggers a build while
# all sessions are busy fails with all parallels in use. Waiting here avoids that.

set -uo pipefail

CREDENTIALS="${BROWSERSTACK_CREDENTIALS:-}"
TIMEOUT="${BROWSERSTACK_SEAT_WAIT_TIMEOUT:-10800}"
POLL_INTERVAL="${BROWSERSTACK_SEAT_POLL_INTERVAL:-30}"
# Overridable so the script can be tested against a file:// URL.
PLAN_URL="${BROWSERSTACK_PLAN_URL:-https://api-cloud.browserstack.com/app-automate/plan.json}"
MAX_INVALID_READINGS=10
STATUS_EVERY_POLLS=10

if [[ -z "$CREDENTIALS" ]]; then
  echo "Error: Environment variable BROWSERSTACK_CREDENTIALS must be set in the format 'user_name:access_key'." >&2
  exit 1
fi
if [[ ! "$TIMEOUT" =~ ^[0-9]+$ ]]; then
  echo "Error: BROWSERSTACK_SEAT_WAIT_TIMEOUT must be a non-negative integer (seconds), got '$TIMEOUT'." >&2
  exit 1
fi
if [[ ! "$POLL_INTERVAL" =~ ^[0-9]+$ ]] || (( 10#$POLL_INTERVAL < 1 )); then
  echo "Error: BROWSERSTACK_SEAT_POLL_INTERVAL must be an integer of at least 1 (seconds), got '$POLL_INTERVAL'." >&2
  exit 1
fi
TIMEOUT=$(( 10#$TIMEOUT ))
POLL_INTERVAL=$(( 10#$POLL_INTERVAL ))

running=""
queued=""
limit=""
state=""
invalid_count=0

# Take one reading of the plan and set state to free, busy or invalid.
take_reading() {
  local body values curl_status jq_status
  # -f makes an HTTP error status a curl failure.
  body=$(curl -sf --max-time 30 -u "$CREDENTIALS" "$PLAN_URL")
  curl_status=$?
  # jq exits non-zero on a body that is not entirely valid JSON, such as a plan
  # object followed by trailing garbage.
  values=$(jq -r '[.parallel_sessions_running, .queued_sessions, .parallel_sessions_max_allowed]
    | map(if type == "number" then tostring else "invalid" end) | join(" ")' <<< "$body" 2>/dev/null)
  jq_status=$?
  read -r running queued limit <<< "$values"
  if (( curl_status == 0 && jq_status == 0 )) \
    && [[ "$running" =~ ^[0-9]+$ && "$queued" =~ ^[0-9]+$ && "$limit" =~ ^[0-9]+$ ]] \
    && (( 10#$limit > 0 )); then
    invalid_count=0
    if (( 10#$running + 10#$queued < 10#$limit )); then
      state="free"
    else
      state="busy"
    fi
  else
    state="invalid"
  fi
}

busy_polls=0
last_printed=""
while true; do
  take_reading
  if [[ "$state" == "free" ]]; then
    # Confirm after a random delay, so that two waiting jobs are less likely to
    # grab the same free session.
    sleep "$(( RANDOM % 10 + 1 ))"
    take_reading
    if [[ "$state" == "free" ]]; then
      echo "A BrowserStack session is free (running=$running, queued=$queued, limit=$limit)."
      exit 0
    fi
  fi

  if [[ "$state" == "invalid" ]]; then
    invalid_count=$(( invalid_count + 1 ))
    busy_polls=0
    if (( invalid_count >= MAX_INVALID_READINGS )); then
      echo "Warning: could not read the BrowserStack plan $MAX_INVALID_READINGS times in a row. Continuing without waiting."
      exit 0
    fi
  else
    busy_polls=$(( busy_polls + 1 ))
    if [[ "$running,$queued" != "$last_printed" ]] || (( busy_polls % STATUS_EVERY_POLLS == 0 )); then
      echo "Waiting for a free BrowserStack session: running=$running, queued=$queued, limit=$limit, waited ${SECONDS}s."
      last_printed="$running,$queued"
    fi
  fi

  if (( SECONDS >= TIMEOUT )); then
    echo "Error: no BrowserStack session became free within ${TIMEOUT}s." >&2
    exit 1
  fi
  # Never sleep past the deadline, so the last reading comes at about the timeout.
  remaining=$(( TIMEOUT - SECONDS ))
  if (( remaining < 1 )); then
    remaining=1
  fi
  sleep "$(( remaining < POLL_INTERVAL ? remaining : POLL_INTERVAL ))"
done
