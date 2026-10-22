"""Optional tests against local archives; environment variables select the inputs."""
from pathlib import Path
import importlib.util
import json
import os
import unittest


def load(name, filename):
    spec = importlib.util.spec_from_file_location(name, Path(__file__).with_name(filename))
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


check = load("archive_check", "check synchronized package.py")
sync = load("archive_sync", "package synchronization.py")


@unittest.skipUnless(os.environ.get("DOTAD_SYNC_ARCHIVE") and os.environ.get("DOTAD_SYNC_BASELINE"),
                     "Set DOTAD_SYNC_ARCHIVE and DOTAD_SYNC_BASELINE for archive tests")
class ArchiveTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.baseline = Path(os.environ["DOTAD_SYNC_BASELINE"]).read_bytes()
        cls.outer = check.unzip(Path(os.environ["DOTAD_SYNC_ARCHIVE"]).read_bytes())
        cls.release = check.unzip(cls.outer[check.RELEASE_ZIP])
        cls.meta = check.table(cls.release["metadata/antibody_metadata.tsv"])
        cls.seq = check.table(cls.release["sequences/antibody_sequences.tsv"])

    def mutated(self, path, action):
        release = dict(self.release)
        rows = check.table(release[path])
        action(rows)
        release[path] = sync.tsv(rows)
        return release

    def test_valid_package_and_baseline(self):
        result = check.validate_members(self.outer, self.release, self.baseline, scan=False)
        self.assertEqual(result["approved_corrections"], 65)

    def test_historical_snapshot_is_reproducible(self):
        result = check.verify_snapshot(self.outer, self.release)
        self.assertEqual(result["distinct_pairs"], 8601)
        self.assertEqual(result["output_table_output_record_pairs"], 61851)
        self.assertEqual(result["metadata_comparison"], {
            "named_v1_rows": 963, "identical_shared_fields": 36,
            "changed_shared_fields": 927, "unmatched_v2_rows": 3137})

    def test_snapshot_tampering_is_rejected(self):
        outer = dict(self.outer)
        path = check.SNAPSHOT + "release/sequences/antibody_sequences.tsv"
        outer[path] += b"\n"
        with self.assertRaises(ValueError):
            check.verify_snapshot(outer, self.release)

    def test_changed_field_coverage_is_rejected(self):
        r = self.mutated(check.PROVENANCE + "Field coverage.tsv", lambda rows: rows[0].update(cells="0"))
        with self.assertRaises(ValueError):
            check.verify_provenance(r, self.meta, self.seq)

    def test_approved_correction_tampering_is_rejected(self):
        r = self.mutated(check.PROVENANCE + "Thera corrections.tsv", lambda rows: rows[0].update(new_value="invented"))
        with self.assertRaises(ValueError):
            check.verify_provenance(r, self.meta, self.seq)

    def test_manual_confirmation_cannot_be_relabelled_as_automated(self):
        r = self.mutated(check.PROVENANCE + "Source confirmations.tsv", lambda rows: rows[0].update(status="Source content corroborated"))
        with self.assertRaises(ValueError):
            check.verify_provenance(r, self.meta, self.seq)

    def test_fingerprint_tampering_is_rejected(self):
        r = self.mutated("sequences/sequence_fingerprints.tsv", lambda rows: rows[0].update(pair_sha256="wrong"))
        with self.assertRaises(ValueError):
            check.verify_sequences(r, self.seq, self.meta)

    def test_qc_tampering_is_rejected(self):
        r = self.mutated("sequences/sequence_qc.tsv", lambda rows: rows[0].update(vh_length="0"))
        with self.assertRaises(ValueError):
            check.verify_sequences(r, self.seq, self.meta)

    def test_identity_group_tampering_is_rejected(self):
        r = self.mutated("metadata/identity_mapping_candidates.tsv", lambda rows: rows[0].update(antibody_ids="invented"))
        with self.assertRaises(ValueError):
            check.verify_sequences(r, self.seq, self.meta)

    def test_stale_lineage_input_is_rejected(self):
        def stale(rows):
            next(r for r in rows if r["output_table"] == "antibody_metadata")["input_file_sha256"] = "old"
        r = self.mutated("provenance/record_lineage.tsv", stale)
        with self.assertRaises(ValueError):
            check.verify_lineage(r)

    def test_scientific_edit_outside_approved_cells_is_rejected(self):
        def tamper(rows):
            rows[0]["Species"] = "invented"
            payload = json.loads(rows[0]["source_payload_json"])
            next(v for v in payload if v["header"] == "Species")["value"] = "invented"
            rows[0]["source_payload_json"] = json.dumps(payload)
        r = self.mutated("metadata/antibody_metadata.tsv", tamper)
        with self.assertRaises(ValueError):
            check.compare_baseline(self.outer, r, self.baseline)

    def test_historical_analysis_tampering_is_rejected(self):
        outer = dict(self.outer)
        outer["analysis_derivatives/benchmark_source_stratified/labels.tsv"] += b"\n"
        with self.assertRaises(ValueError):
            check.compare_baseline(outer, self.release, self.baseline)


if __name__ == "__main__":
    unittest.main()
