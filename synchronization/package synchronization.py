"""Targeted, deterministic local synchronization of the October 9 archive.

The CLI accepts local inputs explicitly and writes only beneath --output.
No network operation is performed. The existing release exporters define
sequence normalization, fingerprints and QC; no scientific values are inferred.
"""
from pathlib import Path, PurePosixPath
from collections import Counter, defaultdict
from zipfile import ZipFile, ZipInfo, ZIP_DEFLATED
from urllib.parse import urlsplit, unquote
import argparse
import copy
import csv
import hashlib
import html
import io
import json
import re
import sys
import unicodedata
import importlib.util

_source_spec = importlib.util.spec_from_file_location("source_updates", Path(__file__).with_name("source updates.py"))
source_updates = importlib.util.module_from_spec(_source_spec)
_source_spec.loader.exec_module(source_updates)

csv.field_size_limit(100_000_000)
BASE_SHA = "6ee233a91dcd034944d9a048964434beacf737d2eae8219ea06fefd777670d7d"
OLD_INPUT_SHA = "22aa38bc5380368c418cf9b29e3942cec1afcde6fa657589f2c84cd90e81642e"
NEW_INPUT_SHA = "c6e8d33334da99675bc4962c16e43b29f7840e285ac162de07d10765abd8edda"
OLD_INPUT = "dotad_antibody_metadata_sequences_v2.0.xlsx"
NEW_INPUT = "DOTAD metadata and sequences.xlsx"
LOCAL_VERSION = "v2.0.0+local-sync.20261022"
ARCHIVE_NAME = "DOTAD2.0 research archive v2.0.0.zip"
RELEASE_ZIP = "release/DOTAD2_scientific_data_release_revision_candidate.zip"
OUTER_ROOT = "DOTAD research archive synchronized"
PROVENANCE = "provenance/Field provenance/"
SNAPSHOT = "analysis_derivatives/historical/validation snapshot/"
REFERENCE_SHA = "0d4df25b1bc20a32a6f8bd937dd9aed80a66df458a070beec53a68302ae83d4b"
COMPARISON_PINS = {
    "dotad1_to_dotad2_metadata_crosswalk.tsv": "973176471cd0f6f0c32d1d7c06f7934a1fdb853e9edaff63f5852234e4057058",
    "dotad2_unmatched_metadata_rows.tsv": "86f3b8a266c4f51410a7e60bdb5dce0cc5561466f7e09c96a3fc074bb4b717b6"}
ALLOWED = {"metadata": {"Target", "Clinical indication", "Highest_Clin_Trial", "hc_subtype", "lc_subtype"},
           "sequences": {"VH", "VL"}}
RESOURCE_COUNTS = {"antibody_entries": 324126, "developability_annotations": 2892561,
                   "nonempty_data_cells": 54952801, "source_records": 4646788}
URL = re.compile(r"https?://[^\s<>\"']+", re.I)
SENSITIVE_KEY = re.compile(r"(?:^|&)(?:signature|token|access_token|x-amz-signature|x-amz-credential|key-pair-id|sig)=", re.I)
LOCAL_PATH = re.compile(r"(?:(?<![A-Za-z0-9])[A-Za-z]:[/\\]+(?=[^/\\\s\"'<>])|file://(?=[A-Za-z/])|/(?:Users|home)/[^/\s]+/)", re.I)
SUPPLEMENTS = ["Field provenance.tsv", "Matching evidence.tsv", "Source registry.tsv",
              "Thera corrections.tsv", "Resolution of 131 fields.tsv", "Unresolved fields.tsv",
              "Source comparison differences.tsv", "Coverage.tsv", "Field coverage.tsv"]


def require(condition, message):
    if not condition:
        raise ValueError(message)


def sha(data):
    return hashlib.sha256(data).hexdigest()


def scalar(value):
    return "" if value is None else str(value).lower() if isinstance(value, bool) else str(value)


def table(data):
    return list(csv.DictReader(io.StringIO(data.decode("utf-8-sig"), newline=""), delimiter="\t"))


def tsv(rows, fields=None):
    rows = list(rows)
    fields = list(fields or rows[0])
    out = io.StringIO(newline="")
    writer = csv.DictWriter(out, fields, delimiter="\t", lineterminator="\n")
    writer.writeheader()
    writer.writerows({k: scalar(r.get(k)) for k in fields} for r in rows)
    return out.getvalue().encode("utf-8")


def json_bytes(value):
    return (json.dumps(value, indent=2, ensure_ascii=False, sort_keys=True) + "\n").encode("utf-8")


def safe_path(name):
    return bool(name) and not name.startswith(("/", "\\")) and "\\" not in name and ":" not in name and ".." not in PurePosixPath(name).parts


def unzip(data):
    with ZipFile(io.BytesIO(data)) as z:
        names = [i.filename for i in z.infolist() if not i.is_dir()]
        require(len(names) == len(set(n.casefold() for n in names)), "Duplicate ZIP member")
        require(all(safe_path(n) for n in names), "Unsafe ZIP path")
        require(z.testzip() is None, "ZIP CRC mismatch")
        require(len({n.split("/", 1)[0] for n in names}) == 1, "Expected one archive root")
        return {n.split("/", 1)[1]: z.read(n) for n in names}


def sanitize_text(value):
    def clean(match):
        url = match.group()
        decoded = unquote(html.unescape(url)).replace("\\u0026", "&")
        if SENSITIVE_KEY.search(urlsplit(decoded).query):
            return url.split("?", 1)[0].split("%3F", 1)[0]
        return url
    return URL.sub(clean, value)


def apply_corrections(metadata, sequences, corrections):
    metadata, sequences = copy.deepcopy(metadata), copy.deepcopy(sequences)
    maps = {"metadata": {r["antibody_id"]: r for r in metadata},
            "sequences": {r["antibody_id"]: r for r in sequences}}
    seen = set()
    for change in corrections:
        layer, aid, field = change["layer"], change["antibody_id"], change["field"]
        require(field in ALLOWED.get(layer, set()), "Field is outside the approved overlay")
        key = (layer, aid, field)
        require(key not in seen, "Duplicate correction")
        seen.add(key)
        require(aid in maps[layer], "Missing corrected antibody")
        row = maps[layer][aid]
        require(row[field] == change["value"], f"Old value mismatch: {layer}/{aid}/{field}")
        payload = json.loads(row["source_payload_json"])
        matches = [x for x in payload if x["header"] == field]
        require(len(matches) == 1 and scalar(matches[0]["value"]) == change["value"], "Source-payload mismatch")
        row[field] = change["new_value"]
        matches[0]["value"] = change["new_value"]
        row["source_payload_json"] = json.dumps(payload, ensure_ascii=False, separators=(",", ":"))
        row["transformation_rule"] = "approved_field_correction_20261020"
    return metadata, sequences


def normalize(value):
    return re.sub(r"\s+", "", unicodedata.normalize("NFKC", value)).upper()


def paired_summary(sequences):
    pairs = Counter((normalize(r["VH"]), normalize(r["VL"])) for r in sequences if normalize(r["VH"]) and normalize(r["VL"]))
    return {"sequence_records": len(sequences), "paired_records": sum(pairs.values()),
            "distinct_pairs": len(pairs), "shared_groups": sum(n > 1 for n in pairs.values()),
            "shared_members": sum(n for n in pairs.values() if n > 1)}


def zip_bytes(files, root):
    require(safe_path(root), "Unsafe ZIP root")
    require(len(files) == len({n.casefold() for n in files}), "Duplicate ZIP member")
    out = io.BytesIO()
    with ZipFile(out, "w", compression=ZIP_DEFLATED, compresslevel=6) as z:
        for name, content in sorted(files.items()):
            require(safe_path(name), "Unsafe ZIP member")
            info = ZipInfo(root + "/" + name, (1980, 1, 1, 0, 0, 0))
            info.create_system = 3
            info.external_attr = 0o100644 << 16
            z.writestr(info, content, compress_type=ZIP_DEFLATED, compresslevel=6)
    return out.getvalue()


def member_diff(before, after, scope):
    return [{"scope": scope, "path": n,
             "change": "ADDED" if n not in before else "REMOVED" if n not in after else "MODIFIED",
             "before_sha256": sha(before[n]) if n in before else "",
             "after_sha256": sha(after[n]) if n in after else "",
             "before_bytes": len(before[n]) if n in before else "",
             "after_bytes": len(after[n]) if n in after else ""}
            for n in sorted(set(before) | set(after)) if before.get(n) != after.get(n)]


def rebind(rows):
    for row in rows:
        for key in ("input_file_sha256", "source_input_sha256"):
            if row.get(key) == OLD_INPUT_SHA:
                row[key] = NEW_INPUT_SHA
        for key in ("input_file", "source_workbook"):
            if row.get(key) == OLD_INPUT:
                row[key] = NEW_INPUT
        if "release_version" in row:
            row["release_version"] = LOCAL_VERSION


def derive(sequences, metadata, engine):
    sys.path.insert(0, str(engine / "scientific_data_release/src"))
    from dotad_release.sequence_export import _fingerprint_rows, _qc_record, classify_sequence
    from dotad_release.identity import _candidate
    for r in sequences:
        r["sequence_class"] = classify_sequence(r)
    fingerprints = _fingerprint_rows(sequences)
    counts = Counter(r["pair_sha256"] for r in fingerprints if r["pair_sha256"])
    qc = [_qc_record(r, counts) for r in sequences]
    names = defaultdict(set)
    for r in metadata + sequences:
        if r.get("antibody_name"):
            names[r["antibody_id"]].add(r["antibody_name"])
    pairs = defaultdict(list)
    for r in fingerprints:
        if r["pair_sha256"]:
            pairs[r["pair_sha256"]].append(r)
    candidates = []
    for pair, group in pairs.items():
        ids = {r["antibody_id"] for r in group}
        if len(ids) > 1:
            candidates.append(_candidate("different_ids_same_pair", ids,
                [r["sequence_record_id"] for r in group], [pair],
                set().union(*(names[i] for i in ids)), pair))
    candidates.sort(key=lambda r: r["candidate_id"])
    return fingerprints, qc, candidates


def refresh_lineage(rows, metadata, sequences, old_fps, new_fps, candidates):
    from dotad_release.ids import stable_content_id
    old_to_new = {old["record_id"]: new["record_id"] for old, new in zip(old_fps, new_fps)}
    require(len(old_fps) == len(new_fps) and all(o["sequence_record_id"] == n["sequence_record_id"] for o, n in zip(old_fps, new_fps)), "Fingerprint row alignment changed")
    changed_ids = {r["record_id"] for r in metadata + sequences if r.get("transformation_rule") == "approved_field_correction_20261020"}
    result = []
    for row in copy.deepcopy(rows):
        if row["output_table"] == "identity_mapping_candidates":
            continue
        if row["input_file_sha256"] == OLD_INPUT_SHA:
            row["input_file"] = NEW_INPUT
            row["input_file_sha256"] = NEW_INPUT_SHA
            if row["output_table"] == "sequence_fingerprints":
                row["output_record_id"] = old_to_new[row["output_record_id"]]
            if row["output_record_id"] in changed_ids:
                row["transformation_rule_id"] = "APPLY_APPROVED_FIELD_CORRECTION"
            row["transformation_script"] = "synchronization/package synchronization.py"
            row["transformation_script_commit"] = "LOCAL_SYNC_2026_10_21"
            row["release_version"] = LOCAL_VERSION
            row["lineage_id"] = stable_content_id("LINEAGE", [row[k] for k in [
                "output_table", "output_record_id", "input_file", "input_sheet", "input_excel_row", "transformation_rule_id"]])
        result.append(row)
    byid = {r["record_id"]: r for r in sequences}
    for candidate in candidates:
        for source_id in candidate["source_record_ids"].split("|"):
            source = byid[source_id]
            row = {"output_table": "identity_mapping_candidates", "output_record_id": candidate["record_id"],
                   "input_file": NEW_INPUT, "input_file_sha256": NEW_INPUT_SHA,
                   "input_sheet": source["source_sheet"], "input_excel_row": source["source_excel_row"],
                   "input_column_or_columns": "VH|VL|antibody_id|antibody_name",
                   "transformation_rule_id": "DERIVE_IDENTITY_REVIEW_CANDIDATE",
                   "transformation_script": "synchronization/package synchronization.py",
                   "transformation_script_commit": "LOCAL_SYNC_2026_10_21", "release_version": LOCAL_VERSION}
            row["lineage_id"] = stable_content_id("LINEAGE", [row[k] for k in [
                "output_table", "output_record_id", "input_file", "input_sheet", "input_excel_row", "transformation_rule_id"]])
            result.append(row)
    require(len({r["lineage_id"] for r in result}) == len(result), "Duplicate lineage")
    return result


def supplement_files(source):
    output, redactions = {}, []
    final_states = {(r["layer"], r["input_cell"]): r["status"] for r in table((source / "Field provenance.tsv").read_bytes())}
    for name in SUPPLEMENTS:
        rows = table((source / name).read_bytes())
        for i, row in enumerate(rows, 2):
            for key, value in list(row.items()):
                cleaned = sanitize_text(value)
                if cleaned != value:
                    redactions.append({"file": name, "tsv_row": i, "field": key,
                                       "action": "signed_query_removed", "original_value_sha256": sha(value.encode()),
                                       "public_value_sha256": sha(cleaned.encode())})
                    row[key] = cleaned
            for key in ["value", "source_value"]:
                if key + "_sha256" in row:
                    row[key + "_sha256"] = sha(row[key].encode())
            if name == "Source registry.tsv":
                row["file"] = PurePosixPath(row["file"].replace("\\", "/")).name
                row["snapshot_distribution"] = "not_bundled"
                row["archive_path"] = ""
            if name == "Resolution of 131 fields.tsv":
                row["pre_resolution_status"] = row.pop("status")
                row["matching_state"] = final_states[(row["layer"], row["input_cell"])]
            require(not any(LOCAL_PATH.search(v) for v in row.values()), f"Local path in {name}:{i}")
        output[PROVENANCE + name] = tsv(rows)
    output[PROVENANCE + "Public redactions.tsv"] = tsv(redactions)
    source_updates.confirm_sources(output, PROVENANCE, table, tsv)
    output[PROVENANCE + "Source notes.md"] = b"""# Field provenance

This supplement links current metadata and sequence fields to their sources.
It combines source comparisons with manual source verification. The 18 final
source confirmations use Thera-SAbDab and were recorded on 22 October 2026.
Source confirmations.tsv identifies these fields and their reviewer.

Field provenance.tsv is the complete cell ledger. Matching evidence.tsv records
one evidence association per row; associations are not additional observations.
Source comparison differences.tsv retains five comparison differences without
changing the corresponding fields.

Resolution of 131 fields.tsv records the original value, disposition, current
value, source and verification method. Source URLs and locators identify the
source records; manual confirmations do not introduce new automated matches.

Source registry.tsv preserves original snapshot hashes and source identifiers.
The file column is a filename, not a machine-specific path. Original source
snapshots are not bundled. The LITERATURE evidence snapshot predates the two HIC
qualifiers; current release literature keeps the later corrected workbook hash
78490247f467c9f572569b3903c0e3581a33001d1eca514f842b1a541f25e67c.

Signed publisher queries are removed from public copies. Public value hashes
refer to sanitized strings; Public redactions.tsv records the hash transition.
Input snapshot hashes still identify the original, unmodified source files.
Clinical indication combines listed approved, active and discontinued conditions;
it is not restricted to approved indications. Historical curation routes and
reconstructed sequence rules remain distinct from field-level source matching.
"""
    schema = []
    descriptions = {
        "status": "Source verification status and method.",
        "matching_state": "Final source verification state from the current field ledger.",
        "source_label": "Source database or publication name.",
        "confirmation_recorded_on": "Date the manual source confirmation was recorded, not a reconstructed review date.",
        "snapshot_distribution": "Whether the original evidence snapshot is bundled.",
        "archive_path": "Relative member path when a snapshot is included; blank otherwise.",
        "file": "Source snapshot filename only; snapshot hash and public identifier are separate.",
        "value_sha256": "SHA-256 of the public UTF-8 value string.",
        "source_value_sha256": "SHA-256 of the public UTF-8 source_value string.",
        "sha256": "SHA-256 of the unmodified source snapshot.",
        "historical_collection": "Whether the original field-level collection route is established.",
        "disposition": "Outcome of the October 20 resolution pass.",
        "evidence_id": "Stable identifier of one evidence association.",
        "source_id": "Source identifier local to this supplement, not the release study-registry key.",
    }
    for name, data in output.items():
        if name.endswith(".tsv"):
            for field in next(csv.reader(io.StringIO(data.decode()), delimiter="\t")):
                schema.append({"file": name.removeprefix(PROVENANCE), "field": field,
                               "definition": descriptions.get(field, field.replace("_", " ") + "; retained from the source ledger.")})
    output[PROVENANCE + "Field schema.tsv"] = tsv(schema)
    return output, redactions


def refresh_manifests(release, outer):
    previous = {r["file_path"]: r for r in table(release["release_manifest.tsv"])}
    rows = []
    for name, data in sorted(release.items()):
        if name in {"release_manifest.tsv", "checksums_sha256.txt"}:
            continue
        row = dict(previous.get(name, {"file_path": name, "file_category": "synchronization_evidence",
            "table_name": "", "row_count": "", "row_definition": "provenance or documentation; not primary observations",
            "primary_key": "", "lineage_required": "false", "sha256": ""}))
        row["sha256"] = sha(data)
        if name.endswith(".tsv"):
            row["row_count"] = str(len(table(data)))
        rows.append(row)
    release["release_manifest.tsv"] = tsv(rows)
    release["checksums_sha256.txt"] = ("\n".join(sha(b) + "  " + n for n, b in sorted(release.items()) if n != "checksums_sha256.txt") + "\n").encode()
    outer[RELEASE_ZIP] = zip_bytes(release, "release_candidate")
    outer["documentation/release_manifest.tsv"] = release["release_manifest.tsv"]
    outer["documentation/checksum_manifest.tsv"] = tsv([
        {"relative_path": n, "size_bytes": len(b), "sha256": sha(b)}
        for n, b in sorted(outer.items()) if n != "documentation/checksum_manifest.tsv"])


def preserve_snapshot(old_outer, old_release, release, reference, comparison):
    import openpyxl

    require(sha(reference.read_bytes()) == REFERENCE_SHA, "Reference metadata snapshot differs")
    files = {}
    resolution = []
    # Preserve replaced bytes; resolve all other original members to their identical current copy.
    always = {"release_manifest.tsv", "checksums_sha256.txt", "repository_metadata.json"}
    for name, data in sorted(old_release.items()):
        if name in source_updates.NOTICE_PATHS:
            resolution.append({"original_release_path": name, "location": "base_archive", "path": name,
                               "size_bytes": len(data), "sha256": sha(data)})
            continue
        retained = name in always or data != release.get(name)
        location = "snapshot" if retained else "current_release"
        path = "release/" + name if retained else name
        if retained:
            files[path] = data
        resolution.append({"original_release_path": name, "location": location, "path": path,
                           "size_bytes": len(data), "sha256": sha(data)})
    files["Original release resolution.tsv"] = tsv(resolution)
    files["Original archive checksum manifest.tsv"] = old_outer["documentation/checksum_manifest.tsv"]
    for name, digest in COMPARISON_PINS.items():
        data = (comparison / name).read_bytes()
        require(sha(data) == digest, "Historical comparison differs: " + name)
        files[name] = data
    workbook = openpyxl.load_workbook(reference, read_only=True, data_only=True)
    sheet = workbook["Sheet1"]
    values = iter(sheet.values)
    headers = next(values)
    fields = ["ID", "INN", "Format", "HC Class", "LC Type", "Highest_Clin_Trial", "Target", "Species"]
    projected = []
    for number, values in enumerate(values, 2):
        if any(v is not None for v in values):
            row = dict(zip(headers, values))
            projected.append({"source_excel_row": number, **{k: row[k] for k in fields}})
    workbook.close()
    files["DOTAD 1 reference comparison fields.tsv"] = tsv(projected)
    scope = {"scope": "Archived analysis/validation snapshot, not the latest corrected release",
             "base_archive_sha256": BASE_SHA, "metadata_sequences_input_sha256": OLD_INPUT_SHA,
             "metadata_records": 4100, "sequence_records": 9751, "paired_records": 8961,
             "distinct_pairs": 8601, "shared_groups": 299, "shared_members": 659,
             "lineage_edges": 118641, "output_table_output_record_pairs": 61851,
             "metadata_comparison": {"named_v1_rows": 963, "identical_shared_fields": 36,
                                     "changed_shared_fields": 927, "unmatched_v2_rows": 3137},
             "reference_workbook": {"filename": reference.name, "sha256": REFERENCE_SHA, "sheet": "Sheet1",
                 "distribution": "Only the eight comparison/identity fields exported as TSV; original workbook not bundled"},
             "original_comparison_sha256": COMPARISON_PINS,
             "unchanged_analysis_paths": ["analysis_derivatives/figure2/", "analysis_derivatives/figure3/",
                 "analysis_derivatives/figure4/", "analysis_derivatives/historical/figure4/",
                 "analysis_derivatives/benchmark_source_stratified/", "analysis_derivatives/historical/benchmark/"]}
    files["Snapshot scope.json"] = json_bytes(scope)
    files["README.md"] = b"""# Archived analysis and validation snapshot

Table 1, Table 2 and Supplementary S2 use this pre-October-20-correction snapshot.
The latest corrected dataset is the archive's nested release, not this directory.
Original affected source-preserving tables, derived tables, lineage, technical
metrics, release manifest, checksums and repository metadata are retained exactly
under release/. Original release resolution.tsv resolves every original member:
snapshot paths are relative to this directory; current_release paths refer to
identical unchanged members inside the nested release. Superseded attribution
documents and companion registries resolve to base_archive, the separately
identified October 9 archive. Scientific inputs are retained here; current
attribution documents are in the nested release.

The original archive checksum manifest is historical evidence, not the active
manifest of this synchronized archive. The active outer manifest also covers
this snapshot. Snapshot files.tsv checks all local snapshot files except itself.

The preserved sequence and lineage tables reproduce 8601 distinct paired VH/VL
fingerprints, 299 groups, 659 members, 118641 lineage edges, and 61851 distinct
(output_table, output_record_id) pairs. The last number is not an assay-comparison
count. Original figure inputs and benchmark bytes remain in their existing
analysis_derivatives locations, listed in Snapshot scope.json.

The DOTAD 1.0 comparison is also a snapshot: 963 unique normalized-name matches,
36 identical and 927 differing rows across six shared fields, and 3137 unmatched
DOTAD 2.0 metadata rows. The original crosswalk and unmatched-row TSVs are retained
byte-for-byte. DOTAD 1 reference comparison fields.tsv exports the eight required
identity/comparison fields with original Excel row numbers; the original workbook
hash and sheet are recorded in Snapshot scope.json. No numeric-ID identity match
or automatic entity merge is used. The source workbook remains unmodified and is
not redistributed; incidental workbook metadata is not needed for the comparison.

Run documentation/check synchronized package.py against the containing archive
to reproduce these counts and verify all resolved original manifest entries.
"""
    files["Snapshot files.tsv"] = tsv([{"path": n, "size_bytes": len(b), "sha256": sha(b)} for n, b in sorted(files.items())])
    return {SNAPSHOT + n: b for n, b in files.items()}


def synchronize(base, source, engine, checker, reference, comparison):
    require(sha(base) == BASE_SHA, "Unexpected archive base")
    require(sha((source / NEW_INPUT).read_bytes()) == NEW_INPUT_SHA, "Unexpected corrected workbook")
    outer = unzip(base)
    release = unzip(outer[RELEASE_ZIP])
    old_outer, old_release = dict(outer), dict(release)
    metadata = table(release["metadata/antibody_metadata.tsv"])
    sequences = table(release["sequences/antibody_sequences.tsv"])
    corrections = table((source / "Thera corrections.tsv").read_bytes())
    require(len(corrections) == 65 and Counter(r["layer"] for r in corrections) == {"metadata": 39, "sequences": 26}, "Correction scope changed")
    canonical = sorted((r["layer"], r["antibody_id"], r["field"], r["value"], r["new_value"]) for r in corrections)
    require(sha(json.dumps(canonical, separators=(",", ":"), ensure_ascii=False).encode()) == "af5e14aa87a702c3cfe75485c5607eede67d1295220e5aa451fbc487338fd507", "Approved correction set differs")
    before = paired_summary(sequences)
    metadata, sequences = apply_corrections(metadata, sequences, corrections)
    after = paired_summary(sequences)
    rebind(metadata)
    rebind(sequences)
    aliases = table(release["metadata/antibody_aliases.tsv"])
    rebind(aliases)
    fps, qc, candidates = derive(sequences, metadata, engine)
    old_fps = table(release["sequences/sequence_fingerprints.tsv"])
    lineage = refresh_lineage(table(release["provenance/record_lineage.tsv"]), metadata, sequences, old_fps, fps, candidates)
    for name, rows in {
        "metadata/antibody_metadata.tsv": metadata, "sequences/antibody_sequences.tsv": sequences,
        "metadata/antibody_aliases.tsv": aliases, "sequences/sequence_fingerprints.tsv": fps,
        "sequences/sequence_qc.tsv": qc, "metadata/identity_mapping_candidates.tsv": candidates,
        "provenance/record_lineage.tsv": lineage}.items():
        fields = list(table(release[name])[0])
        release[name] = tsv(rows, fields)
    coverage = table(release["metadata/identity_coverage_status.tsv"])
    meta_ids = {r["antibody_id"] for r in metadata}
    seq_ids = {r["antibody_id"] for r in sequences}
    require({r["antibody_id"] for r in coverage} == meta_ids | seq_ids, "Identity coverage changed")
    require(all((r["metadata_available"] == "true") == (r["antibody_id"] in meta_ids) and
                (r["sequence_available"] == "true") == (r["antibody_id"] in seq_ids) for r in coverage), "Identity coverage mismatch")
    sequence_only = len(seq_ids - meta_ids)
    nonmerge = table(release["validation/identity_nonmerge_validation.tsv"])
    updates = {"shared_paired_fingerprint_group_count": after["shared_groups"],
               "shared_paired_fingerprint_member_count": after["shared_members"], "sequence_only_id_count": sequence_only}
    for row in nonmerge:
        if row["metric_name"] in updates:
            row["metric_value"] = updates[row["metric_name"]]
    release["validation/identity_nonmerge_validation.tsv"] = tsv(nonmerge)
    origin = release["data_origin_and_transformation_map.tsv"].decode("utf-8-sig")
    release["data_origin_and_transformation_map.tsv"] = origin.replace(OLD_INPUT_SHA, NEW_INPUT_SHA).replace(OLD_INPUT, NEW_INPUT).encode()
    rules = table(release["provenance/transformation_rules.tsv"])
    rules.append({"transformation_rule_id": "APPLY_APPROVED_FIELD_CORRECTION", "rule_name": "Approved field correction",
        "rule_description": "Apply the 65 October 20 corrections; retain source-row identifiers and publisher-query redaction.",
        "inputs": "October 9 release; corrected metadata/sequences snapshot; Thera corrections.tsv",
        "outputs": "Current metadata and sequence rows and dependent fingerprints, QC, identity candidates and lineage",
        "lossless": "false", "code_location": "synchronization/package synchronization.py",
        "notes": "Original values and evidence locators are retained in the field provenance supplement."})
    release["provenance/transformation_rules.tsv"] = tsv(rules)
    supplement, redactions = supplement_files(source)
    release.update(supplement)
    source_updates.concise_attribution(release, outer, table, tsv)
    summary = {"package_status": "LOCAL_SYNCHRONIZED_NOT_UPLOADED", "local_revision": LOCAL_VERSION,
        "prepared_on": "2026-10-22", "base_archive_sha256": BASE_SHA,
        "base_public_record_doi": "10.5281/zenodo.21742780", "corrected_input_sha256": NEW_INPUT_SHA,
        "previous_input_sha256": OLD_INPUT_SHA, "approved_cell_corrections": 65,
        "metadata_corrections": 39, "sequence_corrections": 26, "sequence_corrected_antibodies": 13,
        "before": before, "after": after, "metadata_records": len(metadata),
        "validation_snapshot": {"shared_groups": 299, "shared_members": 659, "distinct_pairs": 8601,
                                "lineage_edges": 118641, "output_table_output_record_pairs": 61851,
                                "snapshot_path": SNAPSHOT.rstrip("/"),
                                "metadata_comparison": {"named_v1_rows": 963, "identical_shared_fields": 36, "changed_shared_fields": 927, "unmatched_v2_rows": 3137},
                                "scope": "Archived analysis/validation snapshot; Table 1, Table 2 and Supplementary S2 inputs unchanged. Pairs are distinct output-table/output-record keys, not assay comparisons."},
        "sequence_only_ids": sequence_only, "lineage_edges": len(lineage),
        "output_table_output_record_pairs": len({(r["output_table"], r["output_record_id"]) for r in lineage}),
        "author_confirmed_full_resource_statistics": RESOURCE_COUNTS,
        "resource_statistics_scope": "Author-confirmed full resource; distinct from rows in this fixed release; not recomputed.",
        "manual_source_confirmations": 18, "source_comparison_differences": 5,
        "benchmark_scientific_bytes_unchanged": True, "historical_analyses_and_figures_unchanged": True,
        "automatic_identity_merges": 0, "public_url_redactions": len(redactions),
        "identity_coverage_unchanged": True}
    release["revision/Synchronization.json"] = json_bytes(summary)
    release["revision/Input snapshots.tsv"] = tsv([
        {"role": "previous metadata/sequences", "file": OLD_INPUT, "sha256": OLD_INPUT_SHA, "status": "historical input"},
        {"role": "current metadata/sequences", "file": NEW_INPUT, "sha256": NEW_INPUT_SHA, "status": "current corrected input; not bundled"},
        {"role": "current literature", "file": "dotad_literature_developability_collection_v2.0.xlsx", "sha256": "78490247f467c9f572569b3903c0e3581a33001d1eca514f842b1a541f25e67c", "status": "unchanged; HIC qualifiers retained"}])
    metrics = table(release["validation/technical_validation_metrics.tsv"])
    values = {"metadata_record_count": len(metadata), "sequence_record_count": len(sequences),
        "paired_vh_vl_record_count": after["paired_records"], "unique_paired_vh_vl_fingerprint_count": after["distinct_pairs"],
        "shared_paired_fingerprint_relationship_group_count": after["shared_groups"],
        "shared_paired_fingerprint_member_count": after["shared_members"],
        "total_lineage_edge_count": len(lineage), "lineage_records_with_input_file_hash": len(lineage),
        "lineage_records_with_source_sheet": len(lineage), "lineage_records_with_source_excel_row": len(lineage)}
    for row in metrics:
        if row["metric_name"] in values:
            row["metric_value"] = scalar(values[row["metric_name"]])
            row["status"] = "RECOMPUTED_LOCAL_SYNC"
            row["source_path"] = "revision/Synchronization.json"
            row["notes"] = "Current synchronized release; historical analysis inputs unchanged."
            if row["metric_name"].startswith("lineage_records_"):
                row["numerator"] = row["denominator"] = str(len(lineage))
    metrics.append({"category": "Local synchronized package", "metric_name": "current_metadata_sequences_input_sha256",
        "metric_value": NEW_INPUT_SHA, "numerator": "", "denominator": "", "unit": "sha256",
        "status": "VERIFIED_LOCAL_SYNC", "source_path": "revision/Input snapshots.tsv",
        "calculation": "SHA-256 of corrected input snapshot", "notes": "Historical build pins above are retained as historical evidence."})
    release["validation/technical_validation_metrics.tsv"] = tsv(metrics)
    metadata_json = json.loads(release["repository_metadata.json"])
    metadata_json.update(version=LOCAL_VERSION, base_version="v2.0.0", prepared_on="2026-10-22",
        publication_status="LOCAL_SYNCHRONIZED_NOT_UPLOADED", doi_scope="Base public archive DOI; synchronized package not uploaded",
        author_confirmed_full_resource_statistics=RESOURCE_COUNTS)
    release["repository_metadata.json"] = json_bytes(metadata_json)
    overview = f"""# DOTAD 2.0 resource overview

This local synchronized package incorporates the 65 approved October 20 metadata
and sequence corrections and the corresponding field provenance. It has not been
uploaded. The base public record is DOI 10.5281/zenodo.21742780; that DOI is not a
claim that this local revision is already deposited.

## Author-confirmed full resource

| Measure | Count |
|---|---:|
| Antibody entries | 324126 |
| Developability annotations | 2892561 |
| Nonempty data cells | 54952801 |
| Source records | 4646788 |

These full-resource statistics are author-confirmed and were not recomputed.
They have a different scope from fixed-release rows and evidence associations.

## Current fixed release

Metadata: 4100 rows. Sequences: 9751 rows, including 8961 paired VH/VL records.
Distinct paired fingerprints: {after['distinct_pairs']}. Shared paired-fingerprint
groups: {after['shared_groups']}, comprising {after['shared_members']} identifiers.
No identifiers were merged or renumbered. The previous values were 8601 distinct
pairs, 299 groups and 659 members. These current-release summaries are supplied
for resource-article consistency; historical figure/table inputs remain unchanged.

Table 1, Table 2 and Supplementary S2 describe the archived analysis/validation
snapshot: 299 groups, 659 members, 118641 lineage edges and 61851 distinct
(output_table, output_record_id) pairs, not assay comparisons. The synchronized
release has {len(lineage)} lineage edges. Original affected tables, manifests and
metadata are retained under {SNAPSHOT} in the outer archive. This also preserves
the DOTAD 1.0 metadata comparison: 963 matches, 36 identical and 927 differing
rows across six shared fields, and 3137 unmatched DOTAD 2.0 rows. Snapshot tables
are not relabelled as current-release metrics.

Experimental and literature measurements, the HIC qualifiers, affinity companion,
source-stratified benchmark labels/coverage/splits and all historical analyses and
figures are preserved. The benchmark remains 9 source/endpoint tasks with 2028 labels.
The October 9 benchmark deployment documentation is retained.

The field provenance supplement records source comparisons and manual source
verification, including the 18 confirmed Thera-SAbDab fields. Read provenance/Field provenance/Source notes.md
inside the nested release and revision/Synchronization.json for machine-readable scope.
""".encode()
    release["Resource overview.md"] = overview
    notice = b"# Local synchronized revision, 22 October 2026\n\nNot uploaded. See Resource overview.md and revision/Synchronization.json for current scope and counts. The original release documentation below describes the base package.\n\n"
    release["README.md"] = notice + release["README.md"]
    release["CITATION.cff"] = ("# Local synchronized package; the existing DOI identifies the base public record.\n" +
        re.sub(r"(?m)^version:.*$", "version: " + LOCAL_VERSION, release["CITATION.cff"].decode("utf-8-sig"))).encode()
    release["data_citation.md"] = b"# Citation scope for the local synchronization\n\nThis package is not uploaded. The citation below identifies the base public resource, not a newly deposited synchronized version.\n\n" + release["data_citation.md"]
    scope = release["CURATION_SOURCE_SCOPE.md"] + b"\n## October 20 field evidence\n\nThe current field ledger and correction evidence are in provenance/Field provenance/. Matching states and author-reported review are separate. Source notes.md defines the snapshot and field-status scope.\n"
    release["CURATION_SOURCE_SCOPE.md"] = scope
    outer["documentation/CURATION_SOURCE_SCOPE.md"] = scope
    outer["documentation/Resource overview.md"] = overview
    outer["documentation/Synchronization.json"] = json_bytes(summary)
    outer["README.md"] = b'# DOTAD 2.0 local synchronized research archive\n\nPrepared 22 October 2026; not uploaded. Start with documentation/Resource overview.md. The nested release is the current corrected dataset; analysis_derivatives/historical/validation snapshot/ preserves original analysis/validation tables and manifests. Author-confirmed full-resource statistics and current fixed-release row counts are reported separately. All existing analyses and figures are preserved.\n\nRun `python "documentation/check synchronized package.py" "ARCHIVE.zip"`.\n'
    outer["documentation/README.md"] = outer["README.md"]
    outer["documentation/check synchronized package.py"] = checker
    outer["documentation/validate_archive.py"] = (engine / "revision_tools/validate_archive.py").read_bytes()
    # This embedded ledger excludes itself and the checksum cascade; the delivery ledger includes every member.
    excluded = {"release_manifest.tsv", "checksums_sha256.txt", "revision/Synchronized member changes.tsv"}
    release["revision/Synchronized member changes.tsv"] = tsv(member_diff(
        {n: b for n, b in old_release.items() if n not in excluded},
        {n: b for n, b in release.items() if n not in excluded}, "release"))
    for row in metrics:
        if row["metric_name"] == "released_table_count":
            row.update(metric_value=str(sum(n.endswith(".tsv") and n != "release_manifest.tsv" for n in release)),
                       status="RECOMPUTED_LOCAL_SYNC", calculation="Number of non-manifest TSV payloads in the nested release",
                       source_path="release_manifest.tsv", notes="Includes evidence tables; not a primary-record count.")
    release["validation/technical_validation_metrics.tsv"] = tsv(metrics)
    # Refresh the ledger after final metric values are known.
    release["revision/Synchronized member changes.tsv"] = tsv(member_diff(
        {n: b for n, b in old_release.items() if n not in excluded},
        {n: b for n, b in release.items() if n not in excluded}, "release"))
    outer.update(preserve_snapshot(old_outer, old_release, release, reference, comparison))
    refresh_manifests(release, outer)
    require(all(outer[n] == b for n, b in old_outer.items() if n.startswith("analysis_derivatives/")), "Historical or benchmark payload changed")
    protected = ("experimental/", "literature/", "companion/", "dictionaries/")
    require(all(release[n] == b for n, b in old_release.items() if n.startswith(protected) and n not in source_updates.NOTICE_PATHS), "Protected measurements or dictionaries changed")
    return outer, release, summary, member_diff(old_release, release, "release"), member_diff(old_outer, outer, "outer")


def main():
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("--base", required=True, type=Path)
    p.add_argument("--provenance", required=True, type=Path)
    p.add_argument("--output", required=True, type=Path)
    p.add_argument("--reference-metadata", required=True, type=Path)
    p.add_argument("--comparison-support", required=True, type=Path)
    args = p.parse_args()
    engine = Path(__file__).resolve().parents[1]
    checker = (engine / "synchronization/check synchronized package.py").read_bytes()
    args.output.mkdir(parents=True, exist_ok=True)
    outer, release, summary, rd, od = synchronize(args.base.read_bytes(), args.provenance, engine, checker,
                                                args.reference_metadata, args.comparison_support)
    target = args.output / ARCHIVE_NAME
    target.write_bytes(zip_bytes(outer, OUTER_ROOT))
    (args.output / "Research member changes.tsv").write_bytes(tsv(rd + od))
    (args.output / "Derived summary changes.json").write_bytes(json_bytes(summary))
    print(json.dumps({"archive": target.name, "sha256": sha(target.read_bytes()), "summary": summary}, indent=2))


if __name__ == "__main__":
    main()
