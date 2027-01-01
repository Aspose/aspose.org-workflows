#!/usr/bin/env bash
# Build, upload, check and record one shard, in its own checkout, so that several can run side by side.
# Usage, from the workspace: shard.sh family/platform
# Env: ENVIRONMENT, PUBLISH, BASE_URL, REF (content commit), STATE (this run's state folder), TOKEN, UPLOADER.
set -euo pipefail
export SHARD=$1
[[ "$SHARD" =~ ^[a-z0-9-]+/[a-z0-9-]+$ ]] || { echo "::error::shard must look like family/platform"; exit 1; }
family=${SHARD%/*}
name=$family--${SHARD#*/}
tools=$(cd "$(dirname "$0")" && pwd)
checkout=$tools/../../.github/actions/site-checkout/checkout.sh
dir=$PWD/shards/$name
state=$STATE/shards/$name
mkdir -p "$state"
cp "$STATE/shards.json" "$state/"
flags=()
[ "$PUBLISH" = true ] && flags=(--publish)
cli() { python -I "$tools/cli.py" "$1" --environment "$ENVIRONMENT" --state "$state" "${flags[@]}"; }
took() { echo "timing: $SHARD $1 ${SECONDS}s"; SECONDS=0; }

SECONDS=0
DEST=$dir CONE=false GITHUB_OUTPUT= SPARSE="configs
layouts
themes/docs
assets
static
data
i18n
content/reference.aspose.org/*/*/_index.md
content/reference.aspose.org/*/*/*/_index.md
content/reference.aspose.org/*/$family/_index*.md
content/reference.aspose.org/*/$SHARD
content/reference.aspose.org/*/ai-agents.md" bash "$checkout"
# English content for the LLM files, in a separate tree
DEST=$dir/llms-src CONE=false GITHUB_OUTPUT= SPARSE="scripts/generator
scripts/pipeline/core
data
content/reference.aspose.org/en/_index.md
content/reference.aspose.org/en/*/_index.md
content/reference.aspose.org/en/*/*/_index.md
content/reference.aspose.org/en/ai-agents.md
content/reference.aspose.org/en/$SHARD" bash "$checkout"
unset TOKEN
cd "$dir"
took checkout

# after a failure: did anything outside the write list change?
trap 'status=$?; [ "$status" = 0 ] || cli audit || true' EXIT
cli resolve
cli prune

# The family page is left to the publish: nothing that lists the shard is public before it is checked.
job=$RUNNER_TEMP/job-$name.toml
cp configs/reference.aspose.org.toml "$job"
printf '\n[[segments.target.includes]]\n  path = "{/%s,/%s,/%s/**}"\n' "${SHARD%/*}" "$SHARD" "$SHARD" >> "$job"
# Every page's footer looks up site.GetPage "/ai-agents"; without it in this segment the lookup is nil.
printf '\n[[segments.target.includes]]\n  path = "/ai-agents"\n' >> "$job"
hugo config --config "$job" --format json | jq -e '.segments.target.includes[0].path' >/dev/null \
  || { echo "::error::segments.target missing after synthesis"; exit 1; }

built=
for attempt in 1 2; do
  if HUGO_ENABLEGITINFO=false hugo --config "$job" \
       --renderSegments "target" \
       -b "$BASE_URL" \
       --cleanDestinationDir --minify \
       --environment "$ENVIRONMENT"; then
    built=1; break
  fi
  echo "::warning title=Build retry::attempt $attempt failed for $SHARD"
  rm -rf public
done
[ -n "$built" ] || exit 1

# Hugo fails open on segment mistakes: never deploy a leak.
rendered=$(find public -name 'index.html' | wc -l)
if [ "$rendered" -lt 2 ] || [ "$rendered" -gt 40000 ]; then
  echo "::error title=Unexpected build::$rendered pages rendered for $SHARD"; exit 1
fi
if find public -name 'sitemap*.xml' | grep -q .; then
  echo "::error title=Aggregate leak::shard job emitted sitemap files"; exit 1
fi
HUGO_PARAMS_SEARCH_ENABLE=false hugo --config "./configs/reference.aspose.org.toml" --renderSegments "sitemap" -b "$BASE_URL" \
     --minify --environment "$ENVIRONMENT" -d public-sitemap
took build

(
  cd llms-src
  # ST-329 (parked): pdf/java class pages have no HTML page, so they stay out of the LLM files
  if [ -d content/reference.aspose.org/en/pdf/java ]; then
    find content/reference.aspose.org/en/pdf/java -maxdepth 1 -type f -name '*.md' ! -name '_index.md' -delete
  fi
  python3 scripts/generator/llms-generator.py \
    --input content \
    --output ../llms-output \
    --subdomain reference.aspose.org \
    --mapping scripts/generator/mapping.json \
    --mode hierarchical \
    --clean-output
)
took llms

cli shard-prepare
# Nothing is ever deleted, by either tool. "own" sends what the shard's inventory (or, without one, a listing of its
# folders) shows as changed; "hugo" lists the whole bucket first and is kept as the fallback.
if [ "$PUBLISH" = true ]; then
  for attempt in 1 2 3; do
    if [ "${UPLOADER:-own}" = hugo ]; then
      hugo deploy --config "$job" \
                  --target "${ENVIRONMENT}_ceph" \
                  --maxDeletes 0 && break
    else
      cli shard-upload && break
    fi
    if [ "$attempt" = 3 ]; then echo "::error title=Upload failed::3 attempts failed"; exit 1; fi
    echo "::warning title=Upload retry::attempt $attempt failed, retrying in $((attempt * 30))s"
    sleep $((attempt * 30))
  done
fi
took upload
cli shard-verify
CONTENT_SHA=$REF cli release
took verify-and-record
