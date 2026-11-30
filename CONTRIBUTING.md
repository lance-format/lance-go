# Contributing

This repository ships the Go SDK and its prebuilt `lance-c` native bundles.
Default builds and the bundled test paths use `CGO_ENABLED=0` and need no C
toolchain, Rust toolchain or system Lance installation. The
[development reference](docs/development.md) covers the loader, build tags,
native ABI checks and the full test matrix; [RELEASING.md](RELEASING.md) covers
artifact publication and the public registry and runtime checks.

## Where to look

| Topic | Start here |
| --- | --- |
| Install, quickstart and supported targets | [README.md](README.md) |
| API usage and runnable examples | [docs/api-guide.md](docs/api-guide.md) |
| Build, test, ABI, loader and Go version policy | [docs/development.md](docs/development.md) |
| Native module design, scope and validation lanes | [docs/native-packages.md](docs/native-packages.md) |
| Release preparation and publication | [RELEASING.md](RELEASING.md) |

## Build and test

Use a Go toolchain that satisfies the `go` directive in [`go.mod`](go.mod). The
baseline checks are:

```sh
gofmt -l .
go mod tidy -diff
go vet ./...
CGO_ENABLED=0 go build ./...
CGO_ENABLED=0 go test ./...
CGO_ENABLED=0 go build -tags lance_external_lib ./...
CGO_ENABLED=0 go test -tags lance_external_lib ./...
```

The default build supplies the Go companion on each supported target. Run the
external-tag suite with a matching library at an absolute `LANCE_LIB_PATH`.
The race lane uses `CGO_ENABLED=1` to run the Go race detector against that
library. The [testing reference](docs/development.md#testing) lists the native
and RTree test commands.

## Compatibility checks

Go API compatibility is compared with the latest stable tag by
[`scripts/check-api-compat.sh`](scripts/check-api-compat.sh). The script needs a
full clone with tags; pass a tag as its first argument to choose another base.
An incompatible change passes only through the reviewed `apidiff/<base-tag>.txt`
allowlist and migration notes for an approved minor release. See
[API compatibility review](RELEASING.md#api-compatibility-review).

The native ABI is pinned in
[`internal/ffi/upstream.go`](internal/ffi/upstream.go). The native workflows run
the library and header checks; a published or source-built library can be
checked locally with:

```sh
./scripts/check-native-library.sh --library /path/to/liblance_c.so \
  --header /path/to/include/lance/lance.h --target linux/amd64
LANCE_C_HEADER=/path/to/include/lance \
  go -C internal/tools run ./check-abi-symbols
```

`check-native-library.sh` accepts Linux amd64/arm64 and macOS arm64 targets.
`check-abi-symbols` accepts a legacy single header or the split `include/lance`
directory; the composite identity defaults to the pin when it records one. See
[Pinned ABI and verification](docs/development.md#pinned-abi-and-verification).
A pin change requires the full companion release sequence in
[RELEASING.md](RELEASING.md).

## Consumer verification

The loader makes no network calls. Go resolves the pinned module during the
build, and the executable can extract and load its library at runtime.

Run the Linux amd64 quickstart from your checkout. It tests the bundled
library and the explicit `LANCE_LIB_PATH` path with a read-only cache location.

```sh
./scripts/verify-quickstart.sh
```

Build an external consumer with `-tags lance_external_lib` and set an
absolute `LANCE_LIB_PATH` to the library from the same SDK release. The
[release workflow](RELEASING.md#publish-after-merge) verifies the exact
published version through the public Go proxy.

## Pull requests and release handoff

Keep a pull request focused and describe the behavior change, the commands you
ran, and any platform or native coverage you could not exercise. GitHub branch
protection defines the required status checks.

Version-specific release notes and `CHANGELOG.md` entries are written during
release handoff. A change that needs a new native chain, a reviewed API
migration or a release must follow [RELEASING.md](RELEASING.md) end to end. Do
not create release tags or publish artifact modules from a pull request.
