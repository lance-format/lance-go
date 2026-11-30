import os
from pathlib import Path
import subprocess
import tempfile
import unittest
from unittest.mock import patch

import release


class ReleaseSelectionTest(unittest.TestCase):
    repo = "owner/sdk"
    tag = "v0.4.0"

    def setUp(self):
        scratch = tempfile.TemporaryDirectory()
        self.addCleanup(scratch.cleanup)
        self.addCleanup(os.chdir, os.getcwd())
        os.chdir(scratch.name)
        release.git("init", "-q", "-b", "main")
        release.git("config", "core.hooksPath", os.devnull)
        release.git("config", "commit.gpgsign", "false")
        release.git("config", "user.name", "Release fixture")
        release.git("config", "user.email", "release@example.invalid")
        Path("CHANGELOG.md").touch()
        release.git("add", ".")
        release.git("commit", "-qm", "Initial changelog")
        release.git("switch", "-qc", "release")
        Path("releases").mkdir()
        Path(f"releases/{self.tag}.json").write_text("{}\n")
        Path(f"releases/{self.tag}.md").write_text("Reviewed release notes\n")
        Path("CHANGELOG.md").write_text(f"## [{self.tag}] - 2026-12-01\n")
        release.git("add", ".")
        release.git("commit", "-qm", "Prepare release")
        head = release.git("rev-parse", "HEAD")
        tree = release.git("rev-parse", "HEAD^{tree}")
        release.git("switch", "-q", "main")
        release.git("merge", "--squash", "release")
        release.git("commit", "-qm", "Release merged by PR #42")
        self.commit = release.git("rev-parse", "HEAD")
        self.receipt = {"pr": "42", "head": head, "tree": tree, "origin_artifact": ""}
        self.pr = {"merged": True, "merge_commit_sha": self.commit,
                   "base": {"ref": "main", "repo": {"full_name": self.repo}},
                   "head": {"sha": head, "repo": {"full_name": self.repo}}}
        run = {"head_sha": head, "event": "pull_request", "conclusion": "success"}
        self.runs = {"workflow_runs": [dict(run, id=9, conclusion="failure"), dict(run, id=8), dict(run, id=7)]}

    def github(self, repo, path, *args):
        self.assertEqual(repo, self.repo)
        if path == "pulls/42":
            return self.pr
        if path == f"git/matching-refs/tags/{self.tag}":
            return []
        if path.startswith("actions/workflows/ci.yml/runs?"):
            return self.runs
        self.fail(f"unexpected request: {path}")

    def test_selects_successful_pr_run_of_merged_tree(self):
        # The newer successful run tested a different merge tree. A failed
        # run has no claim on the release even if it uploaded an artifact.
        wrong_tree = dict(self.receipt, tree="a" * 40)
        with patch.object(release, "api", self.github), patch.object(
                release, "tested_source", side_effect=[wrong_tree, self.receipt]) as sources:
            selection = release.select_release(self.repo, 42)
        self.assertEqual(selection["commit"], self.commit)
        self.assertEqual(selection["tag"], self.tag)
        self.assertEqual(selection["run_id"], "7")
        self.assertEqual([call.args for call in sources.call_args_list], [(self.repo, "8"), (self.repo, "7")])

    def test_rejects_mismatched_tree_or_pr(self):
        with patch.object(release, "api", self.github), patch.object(
                release, "tested_source", side_effect=[dict(self.receipt, pr="41"), dict(self.receipt, tree="a" * 40)]):
            with self.assertRaisesRegex(ValueError, "no successful CI run .* supplied the merged tree"):
                release.select_release(self.repo, 42)

    def test_rejects_candidate_commit_outside_main(self):
        self.pr["merge_commit_sha"] = self.pr["head"]["sha"]
        with patch.object(release, "api", self.github):
            with self.assertRaisesRegex(ValueError, "outside the checked-out main history"):
                release.select_release(self.repo, 42)

    def existing_tag(self):
        refs = [{"ref": f"refs/tags/{self.tag}", "object": {"sha": "a" * 40, "type": "tag"}}]
        annotation = {"tag": self.tag, "object": {"sha": self.commit, "type": "commit"}}
        return [refs, annotation]

    def test_retries_exact_annotated_tag_and_rejects_other_commit(self):
        with patch.object(release, "api", side_effect=self.existing_tag()):
            self.assertTrue(release.tag_exists(self.repo, self.tag, self.commit))
        with patch.object(release, "api", side_effect=self.existing_tag()):
            with self.assertRaisesRegex(ValueError, "does not select"):
                release.tag_exists(self.repo, self.tag, self.pr["head"]["sha"])

    def test_retry_creates_missing_notes_without_recreating_tag(self):
        lookup = subprocess.CompletedProcess([], 1, stdout="", stderr="release not found")
        with patch.object(release, "api", side_effect=self.existing_tag()) as api, patch.object(
                release.subprocess, "run", return_value=lookup), patch.object(release, "command") as create:
            create.return_value = "published reviewed notes"
            release.publish_tag(self.repo, self.tag, self.commit, Path.cwd(), self.tag)
        self.assertEqual(api.call_count, 2)
        args = create.call_args.args
        self.assertEqual(args[:4], ("gh", "release", "create", self.tag))
        self.assertIn("--verify-tag", args)
        self.assertEqual(Path(args[args.index("--notes-file") + 1]).read_text(), "Reviewed release notes\n")

    def test_a_preview_or_maintenance_release_keeps_the_newest_stable(self):
        stable_commit = "b" * 40
        for tag in ("v0.5.0-preview.1", "v0.3.5"):
            with self.subTest(tag=tag), patch.object(release, "git", side_effect=[
                    "v0.5.0-preview.1\nv0.4.0\nv0.3.4", stable_commit]):
                self.assertEqual(release.expected_latest(tag, self.commit), ("v0.4.0", stable_commit))


if __name__ == "__main__":
    unittest.main()
