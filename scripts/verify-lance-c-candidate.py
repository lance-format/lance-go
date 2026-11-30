#!/usr/bin/env python3
"""Compare a lance-c Release workflow SDK with the pinned public SDK."""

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
    "linux/amd64": "x86_64-unknown-linux-gnu",
    "windows/amd64": "x86_64-pc-windows-msvc",
}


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


def candidate_artifact(run_id, triple, digest):
    with github_request(f"runs/{run_id}") as response:
        run = json.load(response)
    if (
        run["id"] != run_id
        or run["path"] != ".github/workflows/release.yml"
        or run["event"] != "workflow_dispatch"
        or run["head_repository"]["full_name"] != C_REPO
    ):
        raise ValueError("expected a branch Release run in lance-format/lance-c")
    with github_request(f"runs/{run_id}/artifacts?name={triple}") as response:
        artifacts = json.load(response)["artifacts"]
    matches = [asset for asset in artifacts if asset["name"] == triple and not asset["expired"]]
    if len(matches) != 1:
        raise ValueError(f"expected one live artifact named {triple} in run {run_id}")
    artifact = matches[0]
    if artifact["digest"] != f"sha256:{digest}" or artifact["workflow_run"]["head_sha"] != run["head_sha"]:
        raise ValueError("artifact ZIP digest or candidate commit does not match")
    return artifact


def acquire(reader, target, out, extra=()):
    start = time.monotonic()
    subprocess.run([reader, "-target", target, "-out", out, *extra], check=True)
    data = (out / "acquisition.txt").read_text()
    return dict(line.split("=", 1) for line in data.splitlines()), time.monotonic() - start


def compare_payloads(baseline, candidate, target):
    fields = ["header_count", "header_sha256", "header_archive_sha256", "library_bytes", "library_sha256", "library_format", "library_machine"]
    if "header_identity_sha256" in baseline:
        fields.append("header_identity_sha256")
    if target == "windows/amd64":
        fields.extend(("import_library_bytes", "import_library_sha256"))
    for field in fields:
        if baseline[field] != candidate[field]:
            raise ValueError(f"candidate {field} is {candidate[field]}, pinned release has {baseline[field]}")
    return {field: candidate[field] for field in fields}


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

    started = time.monotonic()
    artifact = candidate_artifact(int(run_id), TARGETS[args.target], expected_digest)
    metadata_seconds = time.monotonic() - started
    args.evidence.mkdir(parents=True, exist_ok=True)
    (args.evidence / "candidate-artifact.json").write_text(json.dumps(artifact, indent=2) + "\n")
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
        baseline, baseline_seconds = acquire(reader, args.target, baseline_out)
        shutil.copyfile(baseline_out / "acquisition.txt", args.evidence / "baseline-acquisition.txt")

        transfer = time.monotonic()
        artifact_zip = work / "candidate.zip"
        with github_request(f"artifacts/{artifact['id']}/zip") as response, artifact_zip.open("wb") as output:
            shutil.copyfileobj(response, output)
        zip_transfer_seconds = time.monotonic() - transfer

        unwrap = time.monotonic()
        with artifact_zip.open("rb") as source:
            archive_digest = hashlib.file_digest(source, "sha256").hexdigest()
        if archive_digest != expected_digest or artifact_zip.stat().st_size != artifact["size_in_bytes"]:
            raise ValueError("downloaded artifact ZIP differs from its expected SHA-256 or byte count")
        asset = baseline["archive_name"].rsplit(".", 1)[0] + ".zst"
        members = [asset, asset + ".sha256", asset + ".sha512"]
        assets_dir = work / "assets"
        with zipfile.ZipFile(artifact_zip) as archive:
            if sorted(archive.namelist()) != sorted(members):
                raise ValueError(f"candidate ZIP must contain exactly {', '.join(members)}")
            archive.extractall(assets_dir, members)
        zip_verify_and_extract_seconds = time.monotonic() - unwrap

        pin = (root / "internal/ffi/upstream.go").read_text()
        pin, replaced = re.subn(r'(?m)^(\s*(?:const\s+)?upstreamArchiveFormat\s*=\s*)"tar\.(?:xz|zst)"', r'\1"tar.zst"', pin)
        if not replaced:
            pin += '\nconst upstreamArchiveFormat = "tar.zst"\n'
        candidate_pin = work / "candidate-pin.go"
        candidate_pin.write_text(pin)
        candidate, candidate_seconds = acquire(
            reader, args.target, args.out, ["-pin", candidate_pin, "-candidate-assets", assets_dir]
        )
        shutil.copyfile(args.out / "acquisition.txt", args.evidence / "candidate-acquisition.txt")
        # Keep the downloaded asset provenance after the scratch directory is removed.
        for name in members[1:]:
            shutil.copyfile(assets_dir / name, args.evidence / name)
        compared = compare_payloads(baseline, candidate, args.target)
        result = {
            "target": args.target,
            "artifact_id": artifact["id"],
            "c_run": int(run_id),
            "c_head": artifact["workflow_run"]["head_sha"],
            "zip_sha256": archive_digest,
            "zip_bytes": artifact["size_in_bytes"],
            "baseline_archive_bytes": int(baseline["archive_size"]),
            "candidate_archive_bytes": int(candidate["archive_size"]),
            "setup_seconds": setup_seconds,
            "baseline_acquisition_seconds": baseline_seconds,
            "candidate_metadata_seconds": metadata_seconds,
            "candidate_zip_transfer_seconds": zip_transfer_seconds,
            "candidate_zip_verify_and_extract_seconds": zip_verify_and_extract_seconds,
            "candidate_sdk_acquisition_seconds": candidate_seconds,
            "candidate_end_to_end_seconds": metadata_seconds + zip_transfer_seconds + zip_verify_and_extract_seconds + candidate_seconds,
            "matching_payload": compared,
        }
        summary = json.dumps(result, indent=2) + "\n"
        (args.evidence / "candidate-timing.json").write_text(summary)
        print(summary)


if __name__ == "__main__":
    main()
