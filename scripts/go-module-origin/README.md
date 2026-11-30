# Static Go module origin

The root module is `github.com/lance-format/lance-go`. The five companion
modules are served as immutable Go proxy objects under `go.lance.org`.

```text
liblance/<target>                                      # go-import HTML
modules/go.lance.org/liblance/<target>/@v/list
modules/go.lance.org/liblance/<target>/@v/<version>.info
modules/go.lance.org/liblance/<target>/@v/<version>.mod
modules/go.lance.org/liblance/<target>/@v/<version>.zip
```

The discovery object advertises the `mod` endpoint
`https://go.lance.org/modules`. The generator adds `LICENSE`, a Go module file,
generated metadata and a verified zstd payload to each ZIP. The manifest pins
the origin bytes, native release and commit, and Go checksums. The tested SDK
Git tree is recorded by CI after checkout, so preparing the manifests and
lockfiles does not depend on the hash of the eventual release PR or merge.

## Prepare and test the origin

From the intended release checkout on Linux, use the Go version in `go.mod`.
Set `VERSION` to the final companion version, `RELEASE_TIME` to the final UTC
`.info` timestamp, and `OUT_DIR` to the absolute path to a new directory.

```sh
export VERSION RELEASE_TIME OUT_DIR
scripts/build-go-module-origin.sh
```

The script uses `fetch-lance-c-release` with the checkout's `lance-c` pin and
`scripts/sync-lance-c.sh` to generate the companions. To reuse the official
archives already acquired for this pin, set `LANCE_C_ARCHIVE_DIR` to their
absolute directory with the published checksum sidecars. XZ requires
`.sha256`. A full Zstandard SDK also requires `.sha512`. The acquisition tool
checks their checksums, header and target identity. If changing the generator
or selectors, `sync-lance-c.sh` emits the generated selector for each target.
The local origin script can accept previously generated `<target>/module`
directories with `CANDIDATES_DIR`. PR CI generates and tests the ZIPs from the
pinned official archives.

Use the generated file proxy to compute the real module requirements and
checksums. Keep the public checksum database for other dependencies.

```sh
export GOPROXY="file://$OUT_DIR/modules,https://proxy.golang.org"
export GONOSUMDB='go.lance.org/liblance/*'
export GOWORK=off
for target in darwin-arm64 linux-amd64 linux-arm64 windows-amd64 windows-arm64; do
  go mod edit -require="go.lance.org/liblance/$target@$VERSION"
done
go mod tidy
sha256sum "$OUT_DIR/manifest.json"
```

Commit the resulting `go.mod`, `go.sum` and release inputs described in
[RELEASING.md](../../RELEASING.md). In `releases/<root-tag>.json`, set the three
origin fields to the values used above:

```json
{
  "origin": {
    "version": "<companion-version>",
    "time": "<UTC RFC3339 timestamp>",
    "manifest_sha256": "<SHA-256 of manifest.json>"
  }
}
```

The origin directory and ZIPs stay outside Git. The PR verifies the manifest
hash and tests the real module paths and versions without Go replacements.
The published identity files for older releases remain in this directory.

## Publisher

The protected release workflow loads the CI origin artifact by ID and checks
the manifest SHA-256 against the merged release descriptor. The publisher
checks the size and SHA-256 of every local object before writing. It uses
create-only `If-None-Match: *` for immutable objects and verifies every write.
It accepts an existing object only when its bytes match. `@v/list` merges
versions through conditional updates using the exact quoted ETag from R2.

A credential-free local invocation can validate an existing staging artifact:

```sh
scripts/publish-go-module-origin.sh --manifest "$OUT_DIR/manifest.json" \
  --bucket unused --endpoint https://example.invalid --dry-run
```

The generator tests and the release selection and publisher fixtures run on
changes to the release tooling. The publisher fixture exercises partial
publication recovery and ETag-guarded version-list updates on loopback.
