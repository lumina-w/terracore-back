#!/usr/bin/env bash
# Tests deploy/runner/terracore-deploy against throwaway git repositories: bad
# arguments are rejected, a commit that is not on the environment's branch is
# refused, and valid calls reset the checkout and run deploy-stg.sh or
# deploy.sh with the digest, DEPLOY_SHA and the repo path. Needs bash and git.
# Run: bash deploy/tests/runner/terracore-deploy.test.sh
set -euo pipefail

here="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
SCRIPT="${here%/tests/runner}/runner/terracore-deploy"
T="$(mktemp -d "${TMPDIR:-/tmp}/terracore-deploy-test.XXXXXX")"
trap 'rm -rf "$T"' EXIT
export GIT_AUTHOR_NAME=t GIT_AUTHOR_EMAIL=t@example.test GIT_COMMITTER_NAME=t GIT_COMMITTER_EMAIL=t@example.test
DIGEST="sha256:$(printf 'b%.0s' $(seq 64))"
fail() { echo "FAIL: $*" >&2; exit 1; }

git init -q -b stg "$T/origin"
# shellcheck disable=SC2016 # $1 and $(...) belong to the stub script, not to this shell
printf '#!/bin/sh\necho "stg $1 $DEPLOY_SHA $TERRACORE_STG_REPO_PATH $(git rev-parse HEAD)" > "%s/ran"\n' "$T" > "$T/origin/deploy-stg.sh"
# shellcheck disable=SC2016 # $1 and $(...) belong to the stub script, not to this shell
printf '#!/bin/sh\necho "prod $1 $DEPLOY_SHA $TERRACORE_REPO_PATH $(git rev-parse HEAD)" > "%s/ran"\n' "$T" > "$T/origin/deploy.sh"
git -C "$T/origin" add -A && git -C "$T/origin" commit -q -m first
OLD_STG="$(git -C "$T/origin" rev-parse HEAD)"
git -C "$T/origin" commit -q --allow-empty -m second
ON_STG="$(git -C "$T/origin" rev-parse HEAD)"
git -C "$T/origin" branch main "$OLD_STG"
git -C "$T/origin" checkout -q -b feature
git -C "$T/origin" commit -q --allow-empty -m feature
OFF_STG="$(git -C "$T/origin" rev-parse HEAD)"
git -C "$T/origin" checkout -q stg
mkdir -p "$T/root"
git clone -q -b stg "$T/origin" "$T/root/staging"
git -C "$T/root/staging" reset -q --hard "$OLD_STG"
git clone -q -b main "$T/origin" "$T/root/production"

run() { TERRACORE_ROOT="$T/root" bash "$SCRIPT" "$@"; }

run 2>/dev/null && fail "accepted no arguments"
run dev "$ON_STG" "$DIGEST" 2>/dev/null && fail "accepted environment dev"
run stg "${ON_STG:0:7}" "$DIGEST" 2>/dev/null && fail "accepted a short sha"
run stg "$ON_STG" "sha256:abc" 2>/dev/null && fail "accepted a bad digest"
run stg "$ON_STG; rm -rf /" "$DIGEST" 2>/dev/null && fail "accepted shell text in the sha"
run stg "$ON_STG" "$DIGEST" extra 2>/dev/null && fail "accepted an extra argument"

run stg "$OFF_STG" "$DIGEST" 2>/dev/null && fail "deployed a commit that is not on stg"
[ ! -e "$T/ran" ] || fail "deploy-stg.sh ran for a commit off stg"
run prod "$ON_STG" "$DIGEST" 2>/dev/null && fail "deployed a stg-only commit to production"
[ ! -e "$T/ran" ] || fail "deploy.sh ran for a commit off main"

run stg "$ON_STG" "$DIGEST" || fail "refused a commit on stg"
[ "$(cat "$T/ran")" = "stg $DIGEST $ON_STG $T/root/staging $ON_STG" ] \
  || fail "unexpected stg deploy: $(cat "$T/ran")"

run prod "$OLD_STG" "$DIGEST" || fail "refused a commit on main"
[ "$(cat "$T/ran")" = "prod $DIGEST $OLD_STG $T/root/production $OLD_STG" ] \
  || fail "unexpected prod deploy: $(cat "$T/ran")"

echo "terracore-deploy: all tests passed"
