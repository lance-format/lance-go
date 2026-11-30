import hashlib
import importlib.util
import io
import json
import tempfile
import unittest
import zipfile
from pathlib import Path
from unittest.mock import patch

spec = importlib.util.spec_from_file_location(
    "candidate_harness", Path(__file__).with_name("verify-lance-c-candidate.py")
)
candidate_harness = importlib.util.module_from_spec(spec)
spec.loader.exec_module(candidate_harness)


def windows_identity():
    return {
        "c_run": 12345,
        "c_head": "a" * 40,
        "artifact_id": 67890,
        "zip_bytes": 493,
        "zip_sha256": "1" * 64,
        "target": "windows/amd64",
        "release": "v0.2.1",
        "header_count": 9,
        "header_bytes": 28,
        "header_sha256": "2" * 64,
        "header_archive_sha256": "3" * 64,
        "header_identity_sha256": "4" * 64,
        "library_bytes": 987,
        "library_sha256": "5" * 64,
        "library_format": "PE32+",
        "library_machine": "x86-64",
        "import_library_bytes": 42,
        "import_library_sha256": "6" * 64,
    }


class CandidateIdentityTest(unittest.TestCase):
    def read_identity(self, text):
        return candidate_harness.read_candidate_identity(text, "windows/amd64", 12345, "1" * 64)

    def test_identity_is_bound_to_the_dispatch(self):
        identity = windows_identity()
        self.assertEqual(self.read_identity(json.dumps(identity)), identity)
        for field, value in (
            ("c_run", 12346),
            ("target", "linux/amd64"),
            ("zip_sha256", "2" * 64),
            ("library_format", "PE32"),
            ("library_machine", "ARM64"),
        ):
            with self.subTest(field=field):
                with self.assertRaisesRegex(ValueError, "differs from the dispatch|library identity must be"):
                    self.read_identity(json.dumps({**identity, field: value}))

    def test_incomplete_or_malformed_identity_is_rejected(self):
        identity = windows_identity()
        missing_import = dict(identity)
        del missing_import["import_library_bytes"]
        missing_composite = dict(identity)
        del missing_composite["header_identity_sha256"]
        cases = (
            ("", "at most 4096 bytes"),
            (" " * 4097, "at most 4096 bytes"),
            ("[]", "must be a JSON object"),
            (json.dumps(identity)[:-1] + ', "artifact_id": 67890}', "duplicate.*artifact_id"),
            (json.dumps({**identity, "url": "https://example.invalid"}), "unknown fields.*url"),
            (json.dumps(missing_import), "missing fields.*import_library_bytes"),
            (json.dumps(missing_composite), "missing fields.*header_identity_sha256"),
            (json.dumps({**identity, "library_bytes": True}), "library_bytes must be a positive integer"),
            (json.dumps({**identity, "header_sha256": "g" * 64}), "header_sha256 has an invalid value"),
            (json.dumps({**identity, "release": "v0/2"}), "release has an invalid value"),
        )
        for data, message in cases:
            with self.subTest(message=message):
                with self.assertRaisesRegex(ValueError, message):
                    self.read_identity(data)

    def test_linux_identity_excludes_windows_import_library(self):
        identity = windows_identity()
        identity.update(target="linux/amd64", library_format="ELF64")
        with self.assertRaisesRegex(ValueError, "unknown fields.*import_library"):
            candidate_harness.read_candidate_identity(json.dumps(identity), "linux/amd64", 12345, "1" * 64)
        del identity["import_library_bytes"], identity["import_library_sha256"]
        self.assertEqual(
            candidate_harness.read_candidate_identity(json.dumps(identity), "linux/amd64", 12345, "1" * 64),
            identity,
        )

    def test_only_the_requested_producer_artifact_is_accepted(self):
        identity = windows_identity()
        run = {
            "id": identity["c_run"],
            "head_sha": identity["c_head"],
            "path": ".github/workflows/release.yml",
            "event": "workflow_dispatch",
            "head_repository": {"full_name": "lance-format/lance-c"},
        }
        asset = {
            "id": identity["artifact_id"],
            "name": "x86_64-pc-windows-msvc",
            "expired": False,
            "size_in_bytes": identity["zip_bytes"],
            "digest": "sha256:" + identity["zip_sha256"],
            "workflow_run": {"id": run["id"], "head_sha": run["head_sha"]},
        }

        def request(resource):
            response = {
                "runs/12345": run,
                "runs/12345/artifacts?name=x86_64-pc-windows-msvc": {"artifacts": [asset]},
            }[resource]
            return io.BytesIO(json.dumps(response).encode())

        with patch.object(candidate_harness, "github_request", side_effect=request):
            self.assertEqual(candidate_harness.candidate_artifact(identity), asset)
            for field, value, message in (
                ("c_head", "b" * 40, "C run head differs"),
                ("artifact_id", 67891, "artifact ID, ZIP size"),
                ("zip_bytes", 494, "artifact ID, ZIP size"),
                ("zip_sha256", "7" * 64, "artifact ID, ZIP size"),
            ):
                with self.subTest(field=field):
                    with self.assertRaisesRegex(ValueError, message):
                        candidate_harness.candidate_artifact({**identity, field: value})

    def test_checks_the_downloaded_zip_before_unpacking(self):
        identity = windows_identity()
        archive = "lance-c-v0.2.1-x86_64-pc-windows-msvc.tar.zst"
        members = [archive, archive + ".sha256", archive + ".sha512"]
        with tempfile.TemporaryDirectory() as scratch:
            root = Path(scratch)
            artifact = root / "artifact.zip"
            out = root / "assets"
            for case, contents, expected in (
                ("wrong size", members, "ZIP byte count"),
                ("wrong digest", members, "ZIP SHA-256"),
                ("missing sidecar", members[:-1], "must contain exactly"),
                ("extra archive", members + [archive.replace(".zst", ".xz")], "must contain exactly"),
                ("verified", members, ""),
            ):
                with self.subTest(case=case):
                    with zipfile.ZipFile(artifact, "w") as zip_file:
                        for name in contents:
                            zip_file.writestr(name, name)
                    sizes_match = case != "wrong size"
                    digests_match = case != "wrong digest"
                    identity["zip_bytes"] = artifact.stat().st_size + (0 if sizes_match else 1)
                    identity["zip_sha256"] = hashlib.sha256(artifact.read_bytes()).hexdigest() if digests_match else "7" * 64
                    if expected:
                        with self.assertRaisesRegex(ValueError, expected):
                            candidate_harness.extract_candidate_sdk(artifact, out, identity)
                        self.assertFalse(out.exists())
                    else:
                        self.assertEqual(candidate_harness.extract_candidate_sdk(artifact, out, identity), members)
                        self.assertEqual(sorted(path.name for path in out.iterdir()), sorted(members))

    def test_payload_checks_the_producer_identity_before_handoff(self):
        identity = windows_identity()
        payload = {
            "header_count": "9",
            "header_sha256": "2" * 64,
            "header_archive_sha256": "3" * 64,
            "header_identity_sha256": "4" * 64,
            "library_bytes": "987",
            "library_sha256": "5" * 64,
            "library_format": "PE32+",
            "library_machine": "x86-64",
            "import_library_bytes": "42",
            "import_library_sha256": "6" * 64,
            "target": "windows/amd64",
            "upstream_repo": "https://github.com/lance-format/lance-c",
            "upstream_release": "v0.2.1",
            "upstream_commit": "a" * 40,
            "archive_source": "local-candidate",
            "independent_identity_status": "inactive",
            "fetch_lance_c_release": "ok",
        }
        with tempfile.TemporaryDirectory() as scratch:
            out = Path(scratch) / "acquired"
            umbrella = out / "include/lance/lance.h"
            umbrella.parent.mkdir(parents=True)
            umbrella.write_bytes(b"a" * 28)
            checks = candidate_harness.verify_candidate_payload(payload, out, identity)
            self.assertEqual(checks["library_sha256"], "5" * 64)
            for field, value in (
                ("library_bytes", "988"),
                ("library_sha256", "7" * 64),
                ("import_library_bytes", "43"),
                ("import_library_sha256", "7" * 64),
                ("header_sha256", "3" * 64),
                ("header_identity_sha256", "3" * 64),
                ("library_machine", "ARM64"),
                ("independent_identity_status", "verified"),
            ):
                with self.subTest(field=field):
                    with self.assertRaisesRegex(ValueError, f"candidate {field}"):
                        candidate_harness.verify_candidate_payload({**payload, field: value}, out, identity)
            umbrella.write_bytes(b"a" * 29)
            with self.assertRaisesRegex(ValueError, "candidate header_bytes"):
                candidate_harness.verify_candidate_payload(payload, out, identity)


if __name__ == "__main__":
    unittest.main()
