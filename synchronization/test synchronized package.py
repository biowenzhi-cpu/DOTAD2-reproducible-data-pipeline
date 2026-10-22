"""Run with Python directly; fixtures use no private source data."""
from pathlib import Path
import copy
import importlib.util
import io
import json
import unittest
from zipfile import ZipFile

MODULE = Path(__file__).with_name("package synchronization.py")
spec = importlib.util.spec_from_file_location("synchronization", MODULE)
sync = importlib.util.module_from_spec(spec)
spec.loader.exec_module(sync)
check_spec = importlib.util.spec_from_file_location("checker", MODULE.with_name("check synchronized package.py"))
checker = importlib.util.module_from_spec(check_spec)
check_spec.loader.exec_module(checker)


class SynchronizationTests(unittest.TestCase):
    def test_public_https_url_is_not_a_local_drive(self):
        public = "https://doi.org/10.1000/example"
        self.assertIsNone(sync.LOCAL_PATH.search(public))
        checker.check_public_text(public.encode(), "source.tsv")

    def test_checker_source_does_not_trigger_its_own_path_pattern(self):
        checker.check_public_text(MODULE.with_name("check synchronized package.py").read_bytes(), "checker.py")

    def test_regex_source_is_not_a_signed_url(self):
        pattern = r'https://publisher\.example/file\.pdf\?token=[^\s"<>]+'
        checker.check_public_text(pattern.encode(), "old checker.py")

    def test_actual_signed_url_is_rejected(self):
        value = "https://publisher.example/file.pdf?" + "token=" + "private"
        with self.assertRaises(ValueError):
            checker.check_public_text(value.encode(), "notes.md")

    def test_bare_scheme_fragments_are_not_filesystem_paths(self):
        checker.check_public_text(b'("p://", "s://")', "path parser.py")

    def test_real_local_paths_are_rejected(self):
        for value in [chr(67) + ":/" + "Users/example/source.xlsx", "file:" + "///private/source.xlsx"]:
            with self.assertRaises(ValueError):
                checker.check_public_text(value.encode(), "source.tsv")

    def test_signed_query_is_removed_but_public_query_is_preserved(self):
        signed = "https://publisher.example/paper.pdf?" + "Sig" + "nature=secret&expires=1"
        self.assertEqual(sync.sanitize_text(signed), "https://publisher.example/paper.pdf")
        public = "https://example.org/search?q=antibody"
        self.assertEqual(sync.sanitize_text(public), public)

    def test_encoded_signed_query_is_removed(self):
        signed = "https://publisher.example/paper.pdf?expires=1&amp;" + "Sig" + "nature=secret"
        self.assertEqual(sync.sanitize_text(signed), "https://publisher.example/paper.pdf")

    def test_paired_summary_counts_groups_members_and_pairs_separately(self):
        rows = [{"antibody_id": str(i), "VH": h, "VL": l} for i, (h, l) in enumerate([
            ("A C", "D"), ("ac", "D"), ("T", "G"), ("T", "G"), ("F", ""), ("Y", "R")])]
        self.assertEqual(sync.paired_summary(rows), {
            "sequence_records": 6, "paired_records": 5, "distinct_pairs": 3,
            "shared_groups": 2, "shared_members": 4})

    def correction_fixture(self):
        row = {"antibody_id": "DOTAD-001", "Target": "old", "record_id": "META:metadata:2",
               "source_payload_json": json.dumps([{"column_index": 8, "header": "Target", "value": "old"}])}
        change = {"layer": "metadata", "antibody_id": "DOTAD-001", "field": "Target",
                  "value": "old", "new_value": "new", "input_cell": "'metadata'!H2"}
        return row, change

    def test_correction_updates_scalar_and_payload_without_mutating_input(self):
        row, change = self.correction_fixture()
        before = copy.deepcopy(row)
        meta, seq = sync.apply_corrections([row], [], [change])
        self.assertEqual(meta[0]["Target"], "new")
        self.assertEqual(json.loads(meta[0]["source_payload_json"])[0]["value"], "new")
        self.assertEqual(meta[0]["record_id"], row["record_id"])
        self.assertEqual(row, before)
        self.assertEqual(seq, [])

    def test_wrong_old_value_is_rejected(self):
        row, change = self.correction_fixture()
        change["value"] = "wrong"
        with self.assertRaises(ValueError):
            sync.apply_corrections([row], [], [change])

    def test_duplicate_cell_correction_is_rejected(self):
        row, change = self.correction_fixture()
        with self.assertRaises(ValueError):
            sync.apply_corrections([row], [], [change, change])

    def test_nonapproved_field_is_rejected(self):
        row, change = self.correction_fixture()
        change["field"] = "antibody_id"
        with self.assertRaises(ValueError):
            sync.apply_corrections([row], [], [change])

    def test_zip_is_deterministic_and_has_safe_paths(self):
        first = sync.zip_bytes({"b.txt": b"b", "a.txt": b"a"}, "Release")
        second = sync.zip_bytes({"a.txt": b"a", "b.txt": b"b"}, "Release")
        self.assertEqual(first, second)
        with ZipFile(io.BytesIO(first)) as z:
            self.assertEqual(z.namelist(), ["Release/a.txt", "Release/b.txt"])
            self.assertEqual(z.getinfo("Release/a.txt").date_time, (1980, 1, 1, 0, 0, 0))
        with self.assertRaises(ValueError):
            sync.zip_bytes({"../bad": b"bad"}, "Release")

    def test_member_diff_records_exact_member_changes(self):
        rows = sync.member_diff({"a": b"old", "same": b"x"}, {"a": b"new", "same": b"x", "b": b"added"}, "release")
        self.assertEqual([(r["scope"], r["path"], r["change"]) for r in rows],
                         [("release", "a", "MODIFIED"), ("release", "b", "ADDED")])
        self.assertNotEqual(rows[0]["before_sha256"], rows[0]["after_sha256"])


class ManifestTests(unittest.TestCase):
    def fixture(self):
        release = {"data.tsv": b"id\tvalue\na\t1\n", "release_manifest.tsv": sync.tsv([
            {"file_path": "data.tsv", "sha256": sync.sha(b"id\tvalue\na\t1\n"), "row_count": 1, "primary_key": "id"}])}
        release["checksums_sha256.txt"] = ("\n".join(sync.sha(b) + "  " + n for n, b in sorted(release.items())) + "\n").encode()
        outer = {"documentation/release_manifest.tsv": release["release_manifest.tsv"]}
        outer["documentation/checksum_manifest.tsv"] = sync.tsv([
            {"relative_path": n, "size_bytes": len(b), "sha256": sync.sha(b)} for n, b in outer.items()])
        return outer, release

    def test_valid_nested_manifests_pass(self):
        checker.verify_manifests(*self.fixture())

    def test_payload_tampering_fails(self):
        outer, release = self.fixture()
        release["data.tsv"] += b"b\t2\n"
        with self.assertRaises(ValueError):
            checker.verify_manifests(outer, release)

    def test_unmanifested_member_fails(self):
        outer, release = self.fixture()
        release["extra.txt"] = b"unexpected"
        with self.assertRaises(ValueError):
            checker.verify_manifests(outer, release)

    def test_manifest_mirror_mismatch_fails(self):
        outer, release = self.fixture()
        outer["documentation/release_manifest.tsv"] = b"wrong"
        with self.assertRaises(ValueError):
            checker.verify_manifests(outer, release)

    def test_duplicate_manifest_row_fails(self):
        outer, release = self.fixture()
        release["release_manifest.tsv"] += release["release_manifest.tsv"].split(b"\n", 1)[1]
        with self.assertRaises(ValueError):
            checker.verify_manifests(outer, release)


if __name__ == "__main__":
    unittest.main()
