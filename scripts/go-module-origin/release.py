#!/usr/bin/env python3
"""Select a tested release and check the identities Go resolves for it."""

import argparse
from concurrent.futures import ThreadPoolExecutor
import hashlib
import json
import os
from pathlib import Path
import re
import subprocess
import sys
import tempfile
from datetime import datetime


ROOT_MODULE = "github.com/lance-format/lance-go"
COMPANION_PREFIX = "go.lance.org/liblance/"
TARGETS = ("darwin-arm64", "linux-amd64", "linux-arm64", "windows-amd64", "windows-arm64")
STABLE = r"v[01]\.(?:0|[1-9][0-9]*)\.(?:0|[1-9][0-9]*)"
VERSION = re.compile(STABLE + r"(?:-[0-9A-Za-z-]+(?:\.[0-9A-Za-z-]+)*)?")
SHA = re.compile(r"[0-9a-f]{40}")
DIGEST = re.compile(r"[0-9a-f]{64}")
SUM = re.compile(r"h1:[A-Za-z0-9+/]{43}=")


def require(condition, message):
    if not condition:
        raise ValueError(message)


def command(*args, cwd=None):
    return subprocess.check_output(args, cwd=cwd, text=True).strip()


def git(*args):
    return command("git", *args)


def file_at(commit, path):
    return subprocess.check_output(["git", "show", f"{commit}:{path}"])


def read_release(version, commit="HEAD"):
    require(VERSION.fullmatch(version), f"invalid release version: {version}")
    require(not re.search(r"[0-9]{14}-[0-9a-f]{12}$", version), "a release needs an explicit tag")
    data = json.loads(file_at(commit, f"releases/{version}.json"))
    require(data.keys() <= {"origin"}, "unknown release descriptor fields")
    notes = file_at(commit, f"releases/{version}.md")
    require(notes.strip(), "release notes are empty")
    require(
        re.search(rb"^## \[" + re.escape(version.encode()) + rb"\] - \d{4}-\d{2}-\d{2}$",
                  file_at(commit, "CHANGELOG.md"), re.M),
        f"CHANGELOG.md needs an entry for {version}",
    )
    origin = data.get("origin")
    if origin is None:
        return {"tag": version, "origin_version": "", "origin_time": "", "manifest_sha256": ""}
    require(origin.keys() == {"version", "time", "manifest_sha256"}, "invalid origin descriptor fields")
    require(VERSION.fullmatch(origin["version"]), "invalid companion module version")
    timestamp = origin["time"]
    require(re.fullmatch(r"\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}Z", timestamp), "invalid origin UTC time")
    datetime.strptime(timestamp, "%Y-%m-%dT%H:%M:%SZ")
    require(DIGEST.fullmatch(origin["manifest_sha256"]), "invalid origin manifest SHA-256")
    return {"tag": version, "origin_version": origin["version"], "origin_time": timestamp,
            "manifest_sha256": origin["manifest_sha256"]}


def release_added_by(commit):
    parent = git("rev-parse", f"{commit}^1")
    changed = git("diff", "--name-status", "--no-renames", parent, commit, "--", "releases/*.json")
    if not changed:
        return {}
    match = re.fullmatch(r"A\treleases/([^/\n]+)\.json", changed)
    require(match, "a release change must add one new releases/<tag>.json descriptor")
    return read_release(match[1], commit)


def companions(root):
    mod = json.loads(command("go", "mod", "edit", "-json", str(root / "go.mod")))
    require(mod["Module"]["Path"] == ROOT_MODULE, "unexpected root module")
    require(not mod.get("Replace"), "a release must resolve its pinned Go modules without replacements")
    pins = {entry["Path"]: entry["Version"] for entry in mod["Require"]
            if entry["Path"].startswith(COMPANION_PREFIX)}
    require(set(pins) == {COMPANION_PREFIX + target for target in TARGETS}, "incorrect companion target set")
    sums = {}
    for line in (root / "go.sum").read_text().splitlines():
        name, version, digest = line.split()
        if name in pins and version in {pins[name], pins[name] + "/go.mod"}:
            require((name, version) not in sums and SUM.fullmatch(digest), f"invalid checksum: {line}")
            sums[name, version] = digest
    return [(name, version, sums[name, version], sums[name, version + "/go.mod"])
            for name, version in sorted(pins.items())]


def download(module, version, cwd):
    target = f"{module}@{version}"
    result = subprocess.run(["go", "mod", "download", "-json", target], cwd=cwd,
                            text=True, capture_output=True)
    if result.returncode:
        raise ValueError(f"Go download of {target} failed: {result.stdout.strip()} {result.stderr.strip()}")
    data = json.loads(result.stdout)
    require((data["Path"], data["Version"]) == (module, version), f"incorrect Go module: {target}")
    return data


def verify_companions(tag, root, origin_dir):
    pins = companions(root)
    release = read_release(tag)
    manifest = None
    if origin_dir:
        raw = (origin_dir / "manifest.json").read_bytes()
        require(hashlib.sha256(raw).hexdigest() == release["manifest_sha256"], "origin manifest SHA-256 differs from the release PR")
        manifest = json.loads(raw)
        require((manifest["version"], manifest["time"]) == (release["origin_version"], release["origin_time"]),
                "origin version or time differs from the release PR")
        require({pin[1] for pin in pins} == {manifest["version"]}, "root requirements do not select the staged version")
        zips = {obj["module"]: obj for obj in manifest["objects"] if obj["key"].endswith(".zip")}
        mods = {obj["module"]: obj for obj in manifest["objects"] if obj["key"].endswith(".mod")}

    def verify(pin):
        module, version, zip_sum, mod_sum = pin
        data = download(module, version, cwd)
        require((data["Sum"], data["GoModSum"]) == (zip_sum, mod_sum),
                f"{module}@{version} does not match go.sum")
        if version == release["origin_version"]:
            info = json.loads(Path(data["Info"]).read_text())
            require((info["Version"], info["Time"]) == (version, release["origin_time"]),
                    f"{module}@{version} has different .info identity")
        if manifest:
            require((zips[module]["zip_h1"], mods[module]["gomod_h1"]) == (zip_sum, mod_sum),
                    f"{module}@{version} does not match the staged manifest")
            # Go checks the ZIP contents. Compare the raw archive too so the
            # release tests hand off the very same ZIP to the publisher.
            digest = hashlib.sha256()
            with Path(data["Zip"]).open("rb") as archive:
                for chunk in iter(lambda: archive.read(1024 * 1024), b""):
                    digest.update(chunk)
            require(digest.hexdigest() == zips[module]["sha256"], f"{module}@{version} did not resolve the staged ZIP")
        print(f"{module}@{version} {zip_sum}")

    # Staging uses the checked-in checksums. Public verification runs outside
    # the checkout so Go must authenticate the downloaded modules via sumdb.
    with tempfile.TemporaryDirectory() as scratch:
        cwd = root if manifest else scratch
        with ThreadPoolExecutor(max_workers=len(TARGETS)) as pool:
            list(pool.map(verify, pins))


def verify_root(tag, commit, root, latest_tag, latest_commit):
    with tempfile.TemporaryDirectory() as scratch:
        data = download(ROOT_MODULE, tag, scratch)
        info = json.loads(Path(data["Info"]).read_text())
        origin = info.get("Origin", {})
        require(origin.get("Hash") == commit and origin.get("Ref") == f"refs/tags/{tag}",
                f"public {ROOT_MODULE}@{tag} does not identify the merged commit {commit}")
        require(Path(data["GoMod"]).read_bytes() == (root / "go.mod").read_bytes(), "public go.mod differs")
        require((Path(data["Dir"]) / "go.sum").read_bytes() == (root / "go.sum").read_bytes(), "public go.sum differs")
        latest = json.loads(command("go", "list", "-m", "-json", ROOT_MODULE + "@latest", cwd=scratch))
        require(latest["Version"] == latest_tag,
                f"@latest resolves to {latest['Version']}, expected {latest_tag}")
        # A Go proxy can answer @latest through @v/list. Go then reports
        # the selected version without Origin until resolving the exact .info.
        latest_data = data if latest_tag == tag else download(ROOT_MODULE, latest_tag, scratch)
        latest_info = json.loads(Path(latest_data["Info"]).read_text()).get("Origin", {})
        require(latest_info.get("Hash") == latest_commit and latest_info.get("Ref") == f"refs/tags/{latest_tag}",
                f"@latest does not identify {latest_tag} at {latest_commit}")
    print(f"{ROOT_MODULE}@{tag} {commit} {data['Sum']}; @latest {latest_tag} {latest_commit}")


def expected_latest(tag, commit):
    tags = git("tag", "--list", "--sort=-version:refname").splitlines()
    stable = next((name for name in tags if re.fullmatch(STABLE, name)), None)
    if re.fullmatch(STABLE, tag):
        tag_number = tuple(map(int, tag[1:].split(".")))
        if not stable or tag_number >= tuple(map(int, stable[1:].split("."))):
            return tag, commit
    require(stable, f"no stable tag to remain @latest for {tag}")
    return stable, git("rev-parse", f"refs/tags/{stable}^{{commit}}")


def api(repo, endpoint, *args):
    return json.loads(command("gh", "api", f"repos/{repo}/{endpoint}", *args))


def tag_exists(repo, tag, commit):
    refs = api(repo, f"git/matching-refs/tags/{tag}")
    ref = next((item["object"] for item in refs if item["ref"] == f"refs/tags/{tag}"), None)
    if ref is None:
        return False
    require(ref["type"] == "tag", f"existing {tag} is not an annotated tag")
    annotation = api(repo, f"git/tags/{ref['sha']}")
    require(annotation["tag"] == tag and annotation["object"]["type"] == "commit"
            and annotation["object"]["sha"] == commit, f"existing {tag} does not select {commit}")
    return True


def tested_source(repo, run_id):
    with tempfile.TemporaryDirectory() as directory:
        result = subprocess.run(["gh", "run", "download", run_id, "--repo", repo,
                                 "--name", "release-source", "--dir", directory], stdout=sys.stderr)
        if result.returncode:
            return None
        return json.loads((Path(directory) / "source.json").read_text())


def select_release(repo, number):
    require(number > 0, "a positive PR number is required")
    pr = api(repo, f"pulls/{number}")
    require(pr["merged"] and pr["base"]["ref"] == "main" and pr["base"]["repo"]["full_name"] == repo,
            f"PR #{number} was not merged into {repo}:main")
    require(pr["head"]["repo"] and pr["head"]["repo"]["full_name"] == repo,
            "release PR must come from a branch in the release repository")
    commit, head = pr["merge_commit_sha"], pr["head"]["sha"]
    require(SHA.fullmatch(commit) and SHA.fullmatch(head), "incomplete PR source identity")
    require(subprocess.run(["git", "merge-base", "--is-ancestor", commit, "HEAD"]).returncode == 0,
            f"merged commit {commit} is outside the checked-out main history")
    release = release_added_by(commit)
    require(release, f"PR #{number} did not add a release descriptor")
    tree = git("rev-parse", f"{commit}^{{tree}}")
    tag_exists(repo, release["tag"], commit)
    runs = api(repo, f"actions/workflows/ci.yml/runs?event=pull_request&head_sha={head}&status=success&per_page=100")
    for run in runs["workflow_runs"]:
        if (run["head_sha"], run["event"], run["conclusion"]) != (head, "pull_request", "success"):
            continue
        run_id = str(int(run["id"]))
        receipt = tested_source(repo, run_id)
        if not receipt or (receipt["pr"], receipt["head"], receipt["tree"]) != (str(number), head, tree):
            continue
        artifact = receipt["origin_artifact"]
        require((artifact.isdecimal() if release["origin_version"] else not artifact), "missing or unexpected origin artifact")
        print(f"PR #{number}, CI run {run_id}, tested tree {tree}, merged commit {commit}", file=sys.stderr)
        latest_tag, latest_commit = expected_latest(release["tag"], commit)
        return dict(release, commit=commit, run_id=run_id, origin_artifact=artifact,
                    latest_tag=latest_tag, latest_commit=latest_commit)
    raise ValueError(f"no successful CI run for PR #{number} supplied the merged tree {tree}")


def publish_tag(repo, tag, commit, root, latest_tag):
    if not tag_exists(repo, tag, commit):
        annotation = api(repo, "git/tags", "--method", "POST", "-f", f"tag={tag}",
                         "-f", f"message=release {tag}", "-f", f"object={commit}", "-f", "type=commit")
        api(repo, "git/refs", "--method", "POST", "-f", f"ref=refs/tags/{tag}", "-f", f"sha={annotation['sha']}")
        require(tag_exists(repo, tag, commit), f"could not verify {tag} after creation")
    prerelease = not re.fullmatch(STABLE, tag)
    notes = root / "releases" / f"{tag}.md"
    # After a partial failure the tag or release may already exist. Reuse only
    # the exact tag and reviewed notes, and never edit an existing release.
    lookup = subprocess.run(["gh", "release", "view", tag, "--repo", repo,
                             "--json", "body,isDraft,isPrerelease,tagName"], text=True, capture_output=True)
    if lookup.returncode:
        require("release not found" in lookup.stderr.lower(), lookup.stderr.strip())
        flags = ["--latest"] if tag == latest_tag else ["--latest=false"]
        if prerelease:
            flags.append("--prerelease")
        print(command("gh", "release", "create", tag, "--repo", repo, "--verify-tag",
                      "--title", tag, "--notes-file", str(notes), *flags))
    else:
        release = json.loads(lookup.stdout)
        require(not release["isDraft"] and release["tagName"] == tag and release["isPrerelease"] == prerelease
                and release["body"].rstrip() == notes.read_text().rstrip(), f"existing release {tag} differs from the reviewed release")
        print(f"Release {tag} already exists with matching notes and tag")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    subcommands = parser.add_subparsers(dest="action", required=True)
    subcommands.add_parser("inputs", help="find the release described by HEAD")
    select = subcommands.add_parser("select", help="find the merged release and its tested artifacts")
    select.add_argument("pr", type=int)
    verify = subcommands.add_parser("companions", help="verify resolved companion modules")
    verify.add_argument("tag")
    verify.add_argument("--origin", type=Path)
    for action in ("root", "tag"):
        versioned = subcommands.add_parser(action)
        versioned.add_argument("tag")
        versioned.add_argument("commit")
        versioned.add_argument("latest_tag")
    subcommands.choices["root"].add_argument("latest_commit")
    args = parser.parse_args()
    root = Path(git("rev-parse", "--show-toplevel"))
    os.chdir(root)
    if args.action == "inputs":
        for key, value in release_added_by("HEAD").items():
            print(f"{key}={value}")
    elif args.action == "select":
        for key, value in select_release(os.environ["GITHUB_REPOSITORY"], args.pr).items():
            print(f"{key}={value}")
    elif args.action == "companions":
        verify_companions(args.tag, root, args.origin)
    else:
        require(SHA.fullmatch(args.commit) and git("rev-parse", "HEAD") == args.commit,
                "checkout does not match the selected merged commit")
        read_release(args.tag, args.commit)
        if args.action == "root":
            verify_root(args.tag, args.commit, root, args.latest_tag, args.latest_commit)
        else:
            publish_tag(os.environ["GITHUB_REPOSITORY"], args.tag, args.commit, root, args.latest_tag)


if __name__ == "__main__":
    try:
        main()
    except (ValueError, KeyError, OSError, subprocess.CalledProcessError) as error:
        sys.exit(f"release: {error}")
