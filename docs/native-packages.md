# Native packages

The SDK ships its native library as five immutable data-only Go modules, one per
supported target. This page describes the module design, target and runtime
scope, and validation lanes. The checkout-specific versions, bytes and hashes
live in the sources of truth linked below; this page does not duplicate them.
Publication mechanics live in
[RELEASING.md](https://github.com/lance-format/lance-go/blob/main/RELEASING.md) and
[scripts/go-module-origin/README.md](https://github.com/lance-format/lance-go/blob/main/scripts/go-module-origin/README.md).

## Modules

Each module contains `artifact.go`, `go.mod`, `LICENSE`, and one zstd-compressed
payload. `artifact.go` declares the target, library name, payload and library
sizes and SHA-256 values, the native repository and commit, and the canonical
header hash; the payload decompresses byte-for-byte to the shared library in the
matching official `lance-c` release archive.

The modules are served as ordinary Go proxy objects from a static origin. The
root module requires all five, and each published version is immutable. A
release PR can resolve new versions through a file proxy until publication.

| Target | Module | Library |
| --- | --- | --- |
| `linux/amd64` | `go.lance.org/liblance/linux-amd64` | `liblance_c.so` |
| `linux/arm64` | `go.lance.org/liblance/linux-arm64` | `liblance_c.so` |
| `darwin/arm64` | `go.lance.org/liblance/darwin-arm64` | `liblance_c.dylib` |
| `windows/amd64` | `go.lance.org/liblance/windows-amd64` | `lance_c.dll` |
| `windows/arm64` | `go.lance.org/liblance/windows-arm64` | `lance_c.dll` |

## Where the values live

- Companion module versions required by this checkout: [`go.mod`](https://github.com/lance-format/lance-go/blob/main/go.mod).
- Native repository, release, commit and canonical header hash:
  [`internal/ffi/upstream.go`](https://github.com/lance-format/lance-go/blob/main/internal/ffi/upstream.go).
- Payload and library sizes, SHA-256 values, commit and header: the generated
  `artifact.go` in each companion module.
- Publication inputs and Go checksums: `releases/<root-tag>.json` and `go.sum`.
  Older publications keep their records in
  `scripts/go-module-origin/<artifact-version>.identity.json`.
- Published chain and evidence: the immutable GitHub release notes and the
  tag-pinned `CHANGELOG.md`.

## Payload identity

The public C header identity covers the flat `*.h` files directly under
`include/lance`. The C++ `lance.hpp`, the `detail/` implementation tree and
other non-`.h` files are outside it; a split release still has one composite
identity from the sorted header manifest.

The payload sizes and hashes are the values `artifact.go` declares and the loader
verifies. They are not maintained as a second copy in this page.

`lance-c` reports its binding release through `lance_c_version()`, but that
string does not identify the Git commit, the header or the built bytes. The
commit and header hash in `artifact.go` are packaging claims made by the release
pipeline; the Go package does not bind or check them at runtime. What is
verifiable is that the payload decompresses to those bytes, that the module
version resolves through the public proxy and checksum database, and that the
bytes match the official release archive:

- `fetch-lance-c-release` in the `internal/tools` module acquires the full SDK
  selected by the native pin. It verifies the required per-asset checksums
  before extraction and checks the canonical header set. It then compares the
  extracted shared library with the resolved artifact module that this target's
  generated selector imports. A legacy
  archive keeps the single-file `upstreamHeaderSHA256` check; a split archive
  extracts every public `include/lance/*.h` (excluding `lance.hpp`) and verifies
  the sorted manifest against an independent composite identity. The record
  keeps `header=` for file consumers and adds `abi_header=` for the ABI
  checker; `scripts/abi-checker-input.sh` selects the directory for split
  layouts and the validated file for legacy layouts. Release CI requires the
  acquired library to match the final selected Go companion. Initial module
  generation can acquire the official archive before the companion exists.
- `scripts/check-native-library.sh` validates the acquired library against the
  pinned header, object format and architecture, dependency closure, libc or
  macOS deployment floor, and every symbol the Go bindings bind.
- `check-abi-symbols` in the `internal/tools` module verifies that each bound
  symbol is declared by the header with compatible arity and pointer/integer
  classes. It accepts a single legacy header or a verified `include/lance`
  directory; the directory form checks the manifest and parses the union,
  including type-only headers.

The ABI check reports the bound subset of `lance_*` exports declared by the
pinned header; the exact counts are generated from the pin at verification time
and are not maintained here. The ABI check does not establish runtime coverage
of every export.

## Platform and runtime scope

| Target | Native object | Runtime floor | Accepted hosts |
| --- | --- | --- | --- |
| `linux/amd64`, `linux/arm64` | 64-bit ELF shared object | glibc 2.28 | Ubuntu 24.04 |
| `darwin/arm64` | thin 64-bit arm64 dylib | macOS 11.0 deployment target | macOS 15.x |
| `windows/amd64`, `windows/arm64` | 64-bit PE DLL, OS-only import closure | Windows Server 2022 / Windows 11 | hosted Windows runners |

Older glibc and macOS releases, musl, non-Apple-silicon macOS and other
architectures are not supported. The Windows DLLs must not require a
redistributable CRT: the release build uses the static CRT, and the acceptance
lane rejects `vcruntime*`, `msvcp<digit>*`, `concrt*`, `mfc*`, `vcomp*` and
`ucrtbased*` modules while accepting the operating system's `msvcrt.dll`,
`msvcp_win.dll` and `ucrtbase.dll`.

## Validation lanes

The release PR tests its final companion requirements and checksums at their
production paths. Newly generated modules resolve through an in-run file proxy.
Other dependencies use the ordinary Go proxy and checksum database.

- The SDK CI tests the supported Go versions, runs the API comparison and cross
  builds, and runs the acquired Linux amd64 library under Go's race detector.
- The native Unix and Windows jobs exercise the bundle, the namespace package,
  RTree queries and historical raw Blob v2 fixtures on each supported target.
  They check the pinned C ABI and the platform dependency rules. Windows also
  runs the MSVC consumer and checks its loaded CRT libraries. The native race
  checks run on targets supported by the Go race detector.
- The authorized release operation publishes the PR's tested companion ZIPs
  and checks public Go registry resolution for the exact root, `@latest` and
  the five companions. It runs the bundled quickstart once from the exact
  published root on Linux amd64.

See [RELEASING.md](../RELEASING.md) for the release steps and retry behavior.

## Loading and cache

The loader verifies the payload, extracts the library to
`<cache-root>/lance-go/<uncompressed-sha256>/<libraryName>`, verifies the
extracted bytes, and loads them under a cross-process lock. `LANCE_LIB_PATH`
bypasses the bundle and the cache. See
[the loader description](development.md#how-loading-works) for the full
resolution order, build tags and cache properties.
