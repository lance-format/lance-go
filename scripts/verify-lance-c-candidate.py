#!/usr/bin/env python3
"""Time a pinned public lance-c SDK and verify a separate producer SDK."""

import argparse
import hashlib
import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
import time
import zipfile
from pathlib import Path
from urllib.error import HTTPError
from urllib.request import Request, urlopen

C_REPO = "lance-format/lance-c"
TARGETS = {
    "linux/amd64": ("x86_64-unknown-linux-gnu", "ELF64", "x86-64"),
    "windows/amd64": ("x86_64-pc-windows-msvc", "PE32+", "x86-64"),
}
ARTIFACT_IDENTITY_FIELDS = {"c_run", "c_head", "artifact_id", "zip_bytes", "zip_sha256", "target", "release"}


def unique_fields(pairs):
    fields = {}
    for name, value in pairs:
        if name in fields:
            raise ValueError(f"duplicate candidate identity field {name!r}")
        fields[name] = value
    return fields


def read_candidate_identity(text, target, run_id, zip_digest):
    """Read the producer identity supplied independently of the candidate ZIP.

    header_bytes and header_sha256 describe the LF-normalized umbrella header.
    header_archive_sha256 describes that header before normalization.
    header_identity_sha256 hashes the normalized Go HEADER-MANIFEST.
    """
    if not text or len(text.encode("utf-8")) > 4096:
        raise ValueError("candidate_identity must contain a JSON object of at most 4096 bytes")
    identity = json.loads(text, object_pairs_hook=unique_fields)
    sizes = {"c_run", "artifact_id", "zip_bytes", "header_count", "header_bytes", "library_bytes"}
    digests = {"zip_sha256", "header_sha256", "header_archive_sha256", "header_identity_sha256", "library_sha256"}
    if target == "windows/amd64":
        sizes.add("import_library_bytes")
        digests.add("import_library_sha256")
    fields = sizes | digests | {"c_head", "target", "release", "library_format", "library_machine"}
    if not isinstance(identity, dict):
        raise ValueError("candidate_identity must be a JSON object")
    if identity.keys() != fields:
        missing = sorted(fields - identity.keys())
        unknown = sorted(identity.keys() - fields)
        raise ValueError(f"candidate_identity has missing fields {missing} and unknown fields {unknown}")
    for field in sorted(sizes):
        if type(identity[field]) is not int or identity[field] <= 0:
            raise ValueError(f"candidate_identity {field} must be a positive integer")
    formats = {field: r"[0-9a-f]{64}" for field in digests}
    formats.update(c_head=r"[0-9a-f]{40}", release=r"[A-Za-z0-9][A-Za-z0-9._-]*")
    for field, pattern in sorted(formats.items()):
        if not isinstance(identity[field], str) or not re.fullmatch(pattern, identity[field]):
            raise ValueError(f"candidate_identity {field} has an invalid value")
    if (identity["target"], identity["c_run"], identity["zip_sha256"]) != (target, run_id, zip_digest):
        raise ValueError("candidate_identity target, C run or ZIP SHA-256 differs from the dispatch input")
    _, expected_format, expected_machine = TARGETS[target]
    if (identity["library_format"], identity["library_machine"]) != (expected_format, expected_machine):
        raise ValueError(f"candidate_identity library identity must be {expected_format}/{expected_machine} for {target}")
    return identity


def github_request(resource):
    request = Request(f"https://api.github.com/repos/{C_REPO}/actions/{resource}")
    request.add_header("Accept", "application/vnd.github+json")
    # GitHub redirects artifact downloads to a signed URL on a storage host.
    request.add_unredirected_header("Authorization", f"Bearer {os.environ['GH_TOKEN']}")
    try:
        return urlopen(request, timeout=120)
    except HTTPError as error:
        with error:
            print(f"{request.full_url}: HTTP {error.code}", file=sys.stderr)
            for header in ("Retry-After", "X-RateLimit-Remaining", "X-RateLimit-Reset"):
                if header in error.headers:
                    print(f"{header}: {error.headers[header]}", file=sys.stderr)
            print(error.read(2048).decode(errors="replace"), file=sys.stderr)
        raise SystemExit(1) from error


def candidate_artifact(identity):
    run_id = identity["c_run"]
    triple, _, _ = TARGETS[identity["target"]]
    with github_request(f"runs/{run_id}") as response:
        run = json.load(response)
    if (
        run["id"] != run_id
        or run["path"] != ".github/workflows/release.yml"
        or run["event"] != "workflow_dispatch"
        or run["head_repository"]["full_name"] != C_REPO
    ):
        raise ValueError("expected a branch Release run in lance-format/lance-c")
    if run["head_sha"] != identity["c_head"]:
        raise ValueError("C run head differs from candidate_identity")
    with github_request(f"runs/{run_id}/artifacts?name={triple}") as response:
        artifacts = json.load(response)["artifacts"]
    matches = [asset for asset in artifacts if asset["name"] == triple and not asset["expired"]]
    if len(matches) != 1:
        raise ValueError(f"expected one live artifact named {triple} in run {run_id}")
    artifact = matches[0]
    if (
        artifact["id"] != identity["artifact_id"]
        or artifact["size_in_bytes"] != identity["zip_bytes"]
        or artifact["digest"] != f"sha256:{identity['zip_sha256']}"
        or artifact["workflow_run"]["id"] != run_id
        or artifact["workflow_run"]["head_sha"] != identity["c_head"]
    ):
        raise ValueError("artifact ID, ZIP size, digest or C run/head differs from candidate_identity")
    return artifact


def extract_candidate_sdk(artifact_zip, assets_dir, identity):
    if artifact_zip.stat().st_size != identity["zip_bytes"]:
        raise ValueError("downloaded candidate ZIP byte count differs from candidate_identity")
    with artifact_zip.open("rb") as source:
        archive_digest = hashlib.file_digest(source, "sha256").hexdigest()
    if archive_digest != identity["zip_sha256"]:
        raise ValueError("downloaded candidate ZIP SHA-256 differs from candidate_identity")
    triple, _, _ = TARGETS[identity["target"]]
    asset = f"lance-c-{identity['release']}-{triple}.tar.zst"
    members = [asset, asset + ".sha256", asset + ".sha512"]
    with zipfile.ZipFile(artifact_zip) as archive:
        if sorted(archive.namelist()) != sorted(members):
            raise ValueError(f"candidate ZIP must contain exactly {', '.join(members)}")
        archive.extractall(assets_dir, members)
    return members


def acquire(reader, target, out, extra=()):
    subprocess.run([reader, "-target", target, "-out", out, *extra], check=True)
    data = (out / "acquisition.txt").read_text()
    return dict(line.split("=", 1) for line in data.splitlines())


def acquire_candidate(reader, out, assets_dir, work, root, identity):
    target = identity["target"]
    candidate_pin = work / "candidate-pin.go"
    candidate_pin.write_text(f'''package ffi

const (
    upstreamRepo = "https://github.com/{C_REPO}"
    upstreamRelease = "{identity['release']}"
    upstreamCommit = "{identity['c_head']}"
    upstreamHeaderSHA256 = "{identity['header_sha256']}"
    upstreamHeaderIdentitySHA256 = "{identity['header_identity_sha256']}"
    upstreamArchiveFormat = "tar.zst"
)
''')
    # The producer SDK has no adopted Go selector. The public baseline uses
    # the real repository root and retains its published companion check.
    shutil.copyfile(root / "go.mod", work / "go.mod")
    candidate = acquire(reader, target, out, ["-root", work, "-pin", candidate_pin, "-candidate-assets", assets_dir])
    try:
        verified = verify_candidate_payload(candidate, out, identity)
    except (OSError, ValueError):
        (out / "acquisition.txt").unlink(missing_ok=True)
        raise
    return candidate, verified


def verify_candidate_payload(candidate, out, identity):
    payload = {field: value for field, value in identity.items() if field not in ARTIFACT_IDENTITY_FIELDS}
    expected = {
        **payload,
        "target": identity["target"],
        "upstream_repo": f"https://github.com/{C_REPO}",
        "upstream_release": identity["release"],
        "upstream_commit": identity["c_head"],
        "archive_source": "local-candidate",
        "independent_identity_status": "inactive",
        "fetch_lance_c_release": "ok",
    }
    observed = {**candidate, "header_bytes": str((out / "include/lance/lance.h").stat().st_size)}
    for field, value in expected.items():
        if observed.get(field) != str(value):
            raise ValueError(f"candidate {field} is {observed.get(field)!r}, producer identity requires {value!r}")
    return payload


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--target", required=True, choices=TARGETS)
    parser.add_argument("--out", required=True, type=Path)
    parser.add_argument("--evidence", required=True, type=Path)
    args = parser.parse_args()
    run_id = os.environ.get("LANCE_C_CANDIDATE_RUN", "")
    expected_digest = os.environ.get("LANCE_C_CANDIDATE_SHA256", "")
    if not re.fullmatch(r"[1-9][0-9]*", run_id) or not re.fullmatch(r"[0-9a-f]{64}", expected_digest):
        parser.error("candidate validation requires a C Release run ID and a lowercase artifact ZIP SHA-256")
    try:
        identity = read_candidate_identity(os.environ.get("LANCE_C_CANDIDATE_IDENTITY", ""), args.target, int(run_id), expected_digest)
    except ValueError as error:
        parser.error(str(error))

    started = time.monotonic()
    artifact = candidate_artifact(identity)
    metadata_seconds = time.monotonic() - started
    args.evidence.mkdir(parents=True, exist_ok=True)
    (args.evidence / "candidate-artifact.json").write_text(json.dumps(artifact, indent=2) + "\n")
    (args.evidence / "candidate-producer-identity.json").write_text(json.dumps(identity, indent=2) + "\n")
    root = Path(__file__).resolve().parents[1]
    os.chdir(root)

    with tempfile.TemporaryDirectory(dir=args.out.parent, prefix="lance-c-candidate-") as scratch:
        work = Path(scratch)
        reader = work / ("fetch-lance-c-release.exe" if os.name == "nt" else "fetch-lance-c-release")
        setup = time.monotonic()
        subprocess.run(["go", "-C", "internal/tools", "build", "-o", reader, "./fetch-lance-c-release"], check=True)
        target_slug = args.target.replace("/", "-")
        subprocess.run(["go", "mod", "download", f"go.lance.org/liblance/{target_slug}"], check=True)
        setup_seconds = time.monotonic() - setup

        baseline_out = work / "baseline"
        baseline_started = time.monotonic()
        baseline = acquire(reader, args.target, baseline_out)
        baseline_seconds = time.monotonic() - baseline_started
        if baseline.get("independent_identity_status") != "verified":
            raise ValueError("the pinned public SDK must match the published Go companion")
        shutil.copyfile(baseline_out / "acquisition.txt", args.evidence / "baseline-acquisition.txt")

        transfer = time.monotonic()
        artifact_zip = work / "candidate.zip"
        with github_request(f"artifacts/{artifact['id']}/zip") as response, artifact_zip.open("wb") as output:
            shutil.copyfileobj(response, output)
        zip_transfer_seconds = time.monotonic() - transfer

        unwrap = time.monotonic()
        assets_dir = work / "assets"
        members = extract_candidate_sdk(artifact_zip, assets_dir, identity)
        zip_verify_and_extract_seconds = time.monotonic() - unwrap

        candidate_started = time.monotonic()
        candidate, verified = acquire_candidate(reader, args.out, assets_dir, work, root, identity)
        candidate_seconds = time.monotonic() - candidate_started
        shutil.copyfile(args.out / "acquisition.txt", args.evidence / "candidate-acquisition.txt")
        # Keep the downloaded asset provenance after the scratch directory is removed.
        for name in members[1:]:
            shutil.copyfile(assets_dir / name, args.evidence / name)
        result = {
            "target": args.target,
            "artifact_id": artifact["id"],
            "c_run": int(run_id),
            "c_head": artifact["workflow_run"]["head_sha"],
            "zip_sha256": identity["zip_sha256"],
            "zip_bytes": identity["zip_bytes"],
            "baseline_archive_bytes": int(baseline["archive_size"]),
            "candidate_archive_bytes": int(candidate["archive_size"]),
            "setup_seconds": setup_seconds,
            "baseline_acquisition_seconds": baseline_seconds,
            "candidate_metadata_seconds": metadata_seconds,
            "candidate_zip_transfer_seconds": zip_transfer_seconds,
            "candidate_zip_verify_and_extract_seconds": zip_verify_and_extract_seconds,
            "candidate_sdk_acquisition_seconds": candidate_seconds,
            "candidate_end_to_end_seconds": metadata_seconds + zip_transfer_seconds + zip_verify_and_extract_seconds + candidate_seconds,
            "verified_candidate_payload": verified,
        }
        summary = json.dumps(result, indent=2) + "\n"
        (args.evidence / "candidate-timing.json").write_text(summary)
        print(summary)


if __name__ == "__main__":
    main()
