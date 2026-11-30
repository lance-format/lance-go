# Releasing the Go SDK

A release consists of one PR with the final source and dependency pins, followed
by one authorized run of **Release Go SDK** on `main`. The workflow publishes
the companion bytes tested by that PR, verifies their public availability and
checksums, tags the tested merge, publishes its notes, and installs the exact
public SDK to run the bundled quickstart.

## Prepare the release PR

Choose the root tag and the official `lance-c` release before preparing the PR.
The root module path supports `v0` and `v1` tags. Companion module versions at
`go.lance.org/liblance/<target>` are independent of the root tag. Reuse the
published versions when they carry the same C pin and native bytes. A new
native payload needs a new companion version.

Include the following in the PR.

- The `lance-c` pin in `internal/ffi/upstream.go`, including the official
  release, its peeled commit, and the header identity. If the pin changes,
  verify the official archive and header provenance against that tag. Use
  `upstreamArchiveFormat = "tar.zst"` for a full Zstandard SDK. The default
  `tar.xz` format requires a `.sha256` sidecar, and `tar.zst` also requires
  `.sha512`. Each sidecar names the exact archive basename.
- The final five companion requirements and both Go checksums per module in
  `go.mod` and `go.sum`. Commit the matching generated selectors under
  `internal/bundled` whenever they change. The companion ZIPs include the
  generated `artifact.go` metadata and payload for each target.
- A new `releases/<tag>.json` descriptor, `releases/<tag>.md` with the final
  GitHub release notes, and the matching dated `CHANGELOG.md` entry. Include
  migration notes for caller-visible changes. Use evergreen install and Go API
  links in README and the developer docs.

For a release using the same companions, use `{}` as the descriptor. When
publishing new companions, record the version, UTC `.info` time, and SHA-256
of the generated origin manifest. See [Prepare and test the origin](scripts/go-module-origin/README.md#prepare-and-test-the-origin)
for the generation commands and descriptor format. The PR pins the manifest
and module checksums. CI retains the generated ZIPs as the publication input.

The `CI` workflow exercises the PR merge tree with the normal root `go.mod`
and `go.sum`. A release with new companions supplies an in-run file GOPROXY
for those versions and the public proxy for other modules. Native PR jobs
check matching C archives and ABI, cover Windows DLL dependency closure, and
exercise the bundled loader, namespace, RTree and raw Blob v2 on the five
native runners. See [Native packages](docs/native-packages.md#validation-lanes).

Use the repository's required status checks and normal protected merge. Bring
the release PR up to date with `main` before merging so the squash commit has
the tree tested by CI. Merge that checked PR head. Keep the other required
reviews and checks in GitHub branch protection. The release workflow uses the
merged PR and compares its tree with the successful CI run, including after
the topic branch is deleted.

### Validate a lance-c candidate

Dispatch **Unix native** or **Windows native** with `candidate_run` set to the
`lance-format/lance-c` branch **Release** run ID and
`candidate_artifact_sha256` set to the lower-case SHA-256 of the target's
Actions artifact ZIP. Supply `candidate_identity` with the C producer's
independently checked identities for that upload. The JSON object uses these
fields:

- `c_run`, `artifact_id`, and `zip_bytes` are positive integers.
- `c_head` is the full C commit SHA, `zip_sha256` is the ZIP digest, `target` is
  `linux/amd64` or `windows/amd64`, and `release` is the tag used in the asset name.
- `library_bytes` and `library_sha256` identify the shared library.
  `library_format` and `library_machine` specify `ELF64` and `x86-64` for Linux,
  or `PE32+` and `x86-64` for Windows.
- `header_count` counts the Go C headers. `header_bytes` and `header_sha256`
  identify the LF-normalized `lance.h`. `header_archive_sha256` hashes its raw
  bytes, and `header_identity_sha256` hashes the sorted LF-normalized
  `HEADER-MANIFEST`.
- `import_library_bytes` and `import_library_sha256` identify the Windows
  import library and are required for Windows only.

Use lowercase hexadecimal digests and JSON integers for counts and sizes. The
amd64 job times the pinned public SDK with its Go companion check and verifies
the uploaded SDK against the producer identity. The evidence includes both
acquisitions, artifact transfer and verification times, and the Windows MSVC
consumer link and run when applicable. The release PR uses the official SDK
through the pinned-release path.

### API compatibility review

When a minor release carries reviewed incompatible API changes, record them in
`apidiff/<base-tag>.txt` and document the migration in the release notes. A
patch release must remain compatible. CI compares against the latest stable
tag. To choose an earlier base when checking a change, run:

```sh
./scripts/check-api-compat.sh "$BASE_TAG"
```

## Publish after merge

With authorization for the selected release, dispatch **Release Go SDK** from
`main` and enter its merged PR number. Approve its protected `go-module-origin`
environment job. For a stable release, obtain the maintainer's stable release
decision before dispatch. Complete one release operation before starting the
next stable release so the latter's `@latest` check has a single expected tag.

The workflow selects the exact merged commit on `main` and discovers the
matching successful PR run and artifact ID. It checks the origin digest from
the merged descriptor, publishes immutable objects to R2, and verifies all
five versions and checksums through the public Go proxy and checksum database.
It creates an annotated tag on that merge commit and publishes the reviewed
notes. Finally, the root version and `@latest` are resolved through the public
registry and the bundled roundtrip runs on Linux amd64. `@latest` must identify
the highest stable version, including when a preview or maintenance release
ships below an existing stable version.

## Retry a stage

Use **Re-run failed jobs** on the same Actions run. The successful jobs and
their pinned outputs supply the next attempt. Artifacts are retained for 30
days. Resolve CI failures before merge through the original PR checks. A
changed release input needs a matching CI result before it can be published.

- A failed origin publish checks existing bytes and creates the missing
  objects. Version-list updates use conditional writes and preserve existing
  versions. An immutable conflict requires investigation of that version.
- When the public proxy or checksum database still returns an error after
  origin publication, retry the failed verification job after propagation.
- A failed tag or notes job resumes an existing exact annotated tag or release
  with matching metadata. A conflict on a tag or release must be resolved
  under the repository's existing protections.
- A failed public-root check reruns only public-root verification and the
  bundled quickstart against the same published tag.

The workflow uses the protected `go-module-origin` environment for R2
credentials and repository permissions for tag and release creation. Keep the
environment restricted to `main` and the repository's tag protections in force.
The release workflow requires permission to create the release ref through
those protections.
