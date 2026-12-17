#!/usr/bin/env bash
set -euo pipefail

if (( $# < 2 || $# > 3 )) || [[ ${3:-} != "" && ${3:-} != --local-model ]]; then
  echo "Usage: bash deploy/backup-pilot.sh /absolute/path/to/.env.pilot /approved/replica-mount [--local-model]" >&2
  exit 2
fi

env_file=$(realpath -e -- "$1")
replica_mount=$(realpath -e -- "$2")
deploy_dir=$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")" && pwd -P)
if ! mountpoint -q -- "$replica_mount"; then
  echo "The replica destination is not mounted. Backup was not started." >&2
  exit 1
fi
export MADD_BACKUP_REPLICA_MOUNT="$replica_mount"
compose=(docker compose --env-file "$env_file" -f "$deploy_dir/compose.yaml")
if [[ ${3:-} == --local-model ]]; then
  compose+=(-f "$deploy_dir/compose.local-model.yaml")
fi
replicated=("${compose[@]}" -f "$deploy_dir/compose.backup-replica.yaml" --profile ops)

exec 9>"${env_file}.backup.lock"
if ! flock -n 9; then
  echo "Another pilot backup is running." >&2
  exit 1
fi
if [[ -z $("${compose[@]}" ps --status running --quiet app) ]]; then
  echo "The pilot app must be running before the scheduled backup." >&2
  exit 1
fi

restart_app() {
  local result=$?
  trap - EXIT
  if ! "${compose[@]}" up --detach --no-deps --no-build --wait --wait-timeout 120 app; then
    echo "Pilot app failed readiness after backup. Notify the incident owner." >&2
    exit 1
  fi
  exit "$result"
}

# Freeze application writes across both SQLite databases and the document store.
trap restart_app EXIT
"${compose[@]}" stop app
"${replicated[@]}" run --rm --no-deps -T backup
"${replicated[@]}" run --rm --no-deps -T backup madd-pilot-backup verify-latest /replica --maximum-age-hours 26
