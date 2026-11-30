#!/usr/bin/env bash
# Package the pinned C release into a Go proxy tree. The input archives and
# generated modules can be reused independently of the SDK commit that ships them.
set -euo pipefail

repo_root=$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)
cd "$repo_root"
: "${VERSION:?set the companion module version}"
: "${RELEASE_TIME:?set the RFC3339 module timestamp}"
: "${OUT_DIR:?set the absolute path to a new origin directory}"
if [[ $OUT_DIR != /* || -e $OUT_DIR || -L $OUT_DIR ]]; then
  echo "OUT_DIR must be an absolute path to a new directory: $OUT_DIR" >&2
  exit 1
fi

pin=internal/ffi/upstream.go
native_commit=$(sed -n 's/^[[:space:]]*upstreamCommit[[:space:]]*=[[:space:]]*"\([^"]*\)".*/\1/p' "$pin")
native_release=$(sed -n 's/^[[:space:]]*upstreamRelease[[:space:]]*=[[:space:]]*"\([^"]*\)".*/\1/p' "$pin")

work=$(mktemp -d)
trap 'rm -rf "$work"' EXIT
candidates=${CANDIDATES_DIR:-$work/candidates}

prepare_target() {
  local target=$1 slug=${1//\//-}
  local acquired="$work/$slug" record="$work/$slug/acquisition.txt"
  local filename="lance_bundle_${target//\//_}.go"
  "$work/bin/fetch-lance-c-release" -root "$repo_root" -target "$target" \
    -out "$acquired" -prepare-companion
  scripts/sync-lance-c.sh \
    --library "$(sed -n 's/^library=//p' "$record")" \
    --header "$(sed -n 's/^header=//p' "$record")" \
    --target "$target" --out "$candidates/$slug"
  if [[ -n ${ARCHIVES_OUT:-} ]]; then
    mkdir -p "$ARCHIVES_OUT/$slug"
    local checksum512
    checksum512=$(sed -n 's/^published_checksum_sha512=//p' "$record")
    if [[ -n $checksum512 ]]; then
      cp "$checksum512" "$ARCHIVES_OUT/$slug/"
    fi
    cp "$(sed -n 's/^archive=//p' "$record")" \
      "$(sed -n 's/^published_checksum=//p' "$record")" "$ARCHIVES_OUT/$slug/"
  fi
  cmp "$candidates/$slug/selector/$filename" "internal/bundled/$filename"
}

if [[ -z ${CANDIDATES_DIR:-} ]]; then
  mkdir -p "$work/bin" "$candidates"
  go -C internal/tools build -o "$work/bin/" ./fetch-lance-c-release
  # Limit concurrent extraction and compression to fit hosted runner memory.
  export -f prepare_target
  export work repo_root candidates
  printf '%s\n' linux/amd64 linux/arm64 darwin/arm64 windows/amd64 windows/arm64 |
    xargs -P 2 -n 1 bash -euo pipefail -c 'prepare_target "$1"' _
fi

go -C scripts/go-module-origin/generator run . \
  -candidates "$candidates" -out "$OUT_DIR" -version "$VERSION" \
  -time "$RELEASE_TIME" -license "$repo_root/LICENSE" \
  -native-commit "$native_commit" -native-release "$native_release"
