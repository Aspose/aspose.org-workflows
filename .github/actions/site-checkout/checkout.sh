#!/usr/bin/env bash
# Check out Aspose/aspose.org from a copy kept on the self-hosted runner.
#
# The store ($SITE_STORE, shared by every runner on the host) holds the full history. Each run fetches only what
# changed into it, under a lock. The workspace gets its own git directory that borrows the store's objects, so it
# downloads nothing, keeps its own index, and can be wiped at any time.
#
# Env: SPARSE (patterns, one per line), CONE (true|false), REF (commit; default: tip of main),
#      DEST (default "."), KEEP (untracked paths in DEST to leave alone, default "_wf"), TOKEN.
set -euo pipefail

url=${SITE_URL:-https://github.com/Aspose/aspose.org}
store=${SITE_STORE:-$HOME/site-repo-store/aspose.org.git}
dest=${DEST:-.}
cone=${CONE:-true}

# Never wait for a person: a prompt here would hold the lock and stop every runner. Stored credential helpers are
# switched off, and the token goes in through the environment, never on a command line or in a config file.
export GIT_TERMINAL_PROMPT=0
export GIT_CONFIG_COUNT=1 GIT_CONFIG_KEY_0=credential.helper GIT_CONFIG_VALUE_0=
if [ -n "${TOKEN:-}" ]; then
  export GIT_CONFIG_COUNT=2 GIT_CONFIG_KEY_1="http.https://github.com/.extraheader"
  export GIT_CONFIG_VALUE_1="AUTHORIZATION: basic $(printf 'x-access-token:%s' "$TOKEN" | base64 -w0)"
fi

mkdir -p "$(dirname "$store")"
exec 9>"$store.lock"
flock -w 3600 9 || { echo "::error::timed out waiting for the repository store"; exit 1; }

in_store() { git --git-dir="$store" "$@"; }

if ! in_store rev-parse --git-dir >/dev/null 2>&1; then
  git init -q --bare "$store"
fi
in_store config remote.origin.url "$url"
# Workspaces read these objects, so nothing may repack or prune them behind their backs.
in_store config gc.auto 0
in_store config maintenance.auto false
# The lock is held, so any git lock file left here belongs to a run that was cancelled.
find "$store" -name '*.lock' -delete

# The runners' network drops now and then (a name that does not resolve, a broken transfer), so try again.
fetch() {
  local attempt
  for attempt in 1 2 3 4; do
    timeout 3600 git --git-dir="$store" fetch -q --no-tags origin "$1" && return 0
    [ "$attempt" = 4 ] || sleep $((attempt * ${FETCH_WAIT:-15}))
  done
  return 1
}
fetch '+refs/heads/main:refs/heads/main'
ref=${REF:-refs/heads/main}
if ! in_store cat-file -e "$ref^{commit}" 2>/dev/null; then
  fetch "$ref"
fi
sha=$(in_store rev-parse --verify "$ref^{commit}")
# Keep every commit a run has used, even if main is rewritten later.
in_store update-ref "refs/keep/$sha" "$sha"
flock -u 9

mkdir -p "$dest"
cd "$dest"
rm -rf .git
git init -q
echo "$(cd "$store" && pwd)/objects" > .git/objects/info/alternates
git remote add origin "$url"
# Files an earlier job left behind must not reach the build. This has to happen now, while nothing is tracked:
# after the checkout git would treat leftovers outside the patterns as tracked and keep them.
exclude=()
for path in ${KEEP-_wf}; do exclude+=(-e "/$path"); done
git clean -ffdxq "${exclude[@]}"
if [ "$cone" = true ]; then mode=--cone; else mode=--no-cone; fi
printf '%s\n' "${SPARSE:?no sparse patterns given}" | sed '/^[[:space:]]*$/d' | git sparse-checkout set "$mode" --stdin
git -c advice.detachedHead=false checkout -q --force --detach "$sha"

echo "Checked out $sha from $store"
if [ -n "${GITHUB_OUTPUT:-}" ]; then echo "sha=$sha" >> "$GITHUB_OUTPUT"; fi
