#!/usr/bin/env bash
# Exercise the SDK bundle and native format regressions on the current CI target.
set -euo pipefail

work=$(mktemp -d)
trap 'rm -rf "$work"' EXIT
cache="$work/cache"
if [[ ${RUNNER_OS:-} == Windows ]]; then
  cache=$(cygpath -am "$cache")
fi
unset LANCE_LIB_PATH
export CGO_ENABLED=0 LANCE_CACHE_DIR="$cache"

tests='^(TestCreateReopenMetadataAndScan|TestNativeDirectoryNamespaceLifecycle|TestRTree|TestRawBlobV2|TestWindowsLoadedLibraryPath)'
required=(TestCreateReopenMetadataAndScan TestNativeDirectoryNamespaceLifecycle
  TestRTreeScalarIndexGeometryQueriesAndLifecycle TestRawBlobV2ReleasedFixtureSchemaAndValues
  TestRawBlobV2StreamOutlivesReader)
library=liblance_c.so
case $(go env GOOS) in
  darwin) library=liblance_c.dylib ;;
  windows)
    library=lance_c.dll
    required+=(TestWindowsLoadedLibraryPath)
    ;;
esac

go test -tags lance_rtree_native -run "$tests" -p 1 -count=1 -v . ./file ./namespace | tee "$work/runtime.log"
for test in "${required[@]}"; do
  if ! grep -Fq -- "--- PASS: $test " "$work/runtime.log"; then
    echo "required bundled test $test did not pass" >&2
    exit 1
  fi
done
if [[ ! -d $work/cache || -z $(find "$work/cache" -type f -name "$library" -print) ]]; then
  echo "bundled runtime did not extract $library" >&2
  exit 1
fi

# Namespace can initialize the bundle by itself. The external build omits the
# artifact package entirely; it is allowed to resolve module graph metadata.
root_module=$(go list -m)
go list -deps ./namespace > "$work/namespace-deps"
if grep -Fxq "$root_module" "$work/namespace-deps"; then
  echo "namespace unexpectedly depends on the root package" >&2
  exit 1
fi
go list -deps -tags lance_external_lib . ./namespace > "$work/external-deps"
if grep -q '^go.lance.org/liblance/' "$work/external-deps"; then
  echo "external build unexpectedly links a companion" >&2
  exit 1
fi
