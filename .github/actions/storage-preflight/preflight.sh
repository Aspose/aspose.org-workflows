#!/usr/bin/env bash
# One signed, read-only listing of the deploy bucket. The keys go to curl on stdin, never on its command line.
set -u
: "${BUCKET:?}" "${ENDPOINT:?}" "${ACCESS_KEY:?}" "${SECRET_KEY:?}"
# curl reads a quoted config value, so a backslash or double quote in a key must be escaped.
pair="${ACCESS_KEY}:${SECRET_KEY}"
pair=${pair//\\/\\\\}
pair=${pair//\"/\\\"}
code=$(printf 'user = "%s"\n' "$pair" |
  curl -sS -K - --aws-sigv4 "aws:amz:us-east-1:s3" -H "x-amz-content-sha256: UNSIGNED-PAYLOAD" \
    --connect-timeout 15 --max-time 25 --retry 2 --retry-delay 10 --retry-connrefused \
    -o /dev/null -w '%{http_code}' "${ENDPOINT}/${BUCKET}?list-type=2&max-keys=1") || true
if [ "$code" = 200 ]; then
  echo "Storage preflight: ${BUCKET} at ${ENDPOINT} is reachable."
  exit 0
fi
echo "::error title=Storage preflight failed::HTTP ${code:-000} listing ${BUCKET} at ${ENDPOINT}. 000 = no connection, 403 = VPN off or key refused. Nothing was built or uploaded."
exit 1
