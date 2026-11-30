#!/usr/bin/env bash
# Verify the checkout's quickstart and explicit-library read-only deployment,
# or run the quickstart of one exact published release.
set -euo pipefail

repo=$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)
source_dir=${LANCE_GO_QUICKSTART_SOURCE_DIR:-$repo}
version=${LANCE_GO_QUICKSTART_VERSION:-}
root_module=github.com/lance-format/lance-go

work=$(mktemp -d)
trap 'chmod -R u+rwX "$work"; rm -rf "$work"' EXIT
unset LANCE_LIB_PATH
export GOWORK=off CGO_ENABLED=0 LANCE_CACHE_DIR="$work/runtime"
expected='Created, reopened and scanned 3 rows: [10 20 30]'

if [[ -n $version ]]; then
  if [[ ! $version =~ ^v[01]\.[0-9]+\.[0-9]+(-[0-9A-Za-z.-]+)?$ ]]; then
    echo "verify-quickstart: expected a release tag, got $version" >&2
    exit 1
  fi
  (cd "$work" && go run "$root_module/examples/roundtrip@$version") | tee "$work/roundtrip.log"
else
  go -C "$source_dir" build -mod=readonly -o "$work/roundtrip" ./examples/roundtrip
  (cd "$work" && ./roundtrip) | tee "$work/roundtrip.log"
fi
grep -Fxq "$expected" "$work/roundtrip.log"

test -d "$LANCE_CACHE_DIR"
mapfile -t libraries < <(find "$LANCE_CACHE_DIR" -type f -name liblance_c.so -print)
if [[ ${#libraries[@]} -ne 1 ]]; then
  echo "verify-quickstart: bundled liblance_c.so did not extract exactly once" >&2
  exit 1
fi
printf 'bundled runtime SHA-256: '
sha256sum "${libraries[0]}"

if [[ -z $version ]]; then
  mkdir "$work/read-only"
  chmod 0555 "$work/read-only"
  LANCE_LIB_PATH="${libraries[0]}" LANCE_CACHE_DIR="$work/read-only/cache" "$work/roundtrip" |
    tee "$work/read-only.log"
  grep -Fxq "$expected" "$work/read-only.log"
  test ! -e "$work/read-only/cache"
fi
