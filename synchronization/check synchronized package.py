"""Read-only, standard-library checker for the local October 22 synchronization."""
from pathlib import Path, PurePosixPath
from zipfile import ZipFile
from collections import Counter, defaultdict
from urllib.parse import urlsplit, unquote
import argparse
import csv
import hashlib
import html
import io
import json
import re
import unicodedata

csv.field_size_limit(100_000_000)
RELEASE_ZIP = "release/DOTAD2_scientific_data_release_revision_candidate.zip"
PROVENANCE = "provenance/Field provenance/"
SNAPSHOT = "analysis_derivatives/historical/validation snapshot/"
BASE_SHA = "6ee233a91dcd034944d9a048964434beacf737d2eae8219ea06fefd777670d7d"
INPUT_SHA = "c6e8d33334da99675bc4962c16e43b29f7840e285ac162de07d10765abd8edda"
CORRECTIONS_SHA = "af5e14aa87a702c3cfe75485c5607eede67d1295220e5aa451fbc487338fd507"
RESOURCE_COUNTS = {"antibody_entries": 324126, "developability_annotations": 2892561,
                   "nonempty_data_cells": 54952801, "source_records": 4646788}
NOTICE_PATHS = {"LICENSES.tsv", "THIRD_PARTY_NOTICES.md", "companion/affinity/THIRD_PARTY_NOTICES.md",
    "companion/affinity/affinity_dataset_manifest.tsv", "companion/affinity/affinity_source_registry.tsv",
    "revision/affinity_licence_evidence.tsv", "revision/affinity_registry_field_definitions.tsv"}
MANUAL_STATUS = "Source verified by manual review"
CONFIRMED_CELLS = {("metadata", f"'metadata'!{c}{r}") for r in (59, 726) for c in "BCDEFH"} | {
    ("metadata", "'metadata'!G4018"), ("metadata", "'metadata'!G4019"),
    ("sequences", "'sequences'!B59"), ("sequences", "'sequences'!C59"),
    ("sequences", "'sequences'!D59"), ("sequences", "'sequences'!B726")}
URL = re.compile(r"https?://[^\s<>\"']+", re.I)
SIGNED = re.compile(r"(?:^|&)(?:signature|token|access_token|x-amz-signature|x-amz-credential|key-pair-id|sig)=", re.I)
LOCAL = re.compile(r"(?:(?<![A-Za-z0-9])[A-Za-z]:[/\\]+(?=[^/\\\s\"'<>])|file://(?=[A-Za-z/])|/(?:Users|home)/[^/\s]+/)", re.I)


def require(condition, message):
    if not condition:
        raise ValueError(message)


def sha(data):
    return hashlib.sha256(data).hexdigest()


def text_hash(value):
    return sha(value.encode("utf-8"))


def stable_id(prefix, parts):
    return prefix + ":" + text_hash("\x1f".join(unicodedata.normalize("NFKC", str(p)) for p in parts))[:24]


def norm(value):
    return re.sub(r"\s+", "", unicodedata.normalize("NFKC", value)).upper()


def table(data):
    return list(csv.DictReader(io.StringIO(data.decode("utf-8-sig"), newline=""), delimiter="\t"))


def unzip(data, strip_root=True):
    with ZipFile(io.BytesIO(data)) as z:
        infos = z.infolist()
        names = [i.filename for i in infos]
        require(len(names) == len(set(n.casefold() for n in names)), "Duplicate ZIP paths")
        for info in infos:
            n = info.orig_filename
            require(not n.startswith(("/", "\\")) and "\\" not in n and ":" not in n and ".." not in PurePosixPath(n).parts, "Unsafe ZIP path")
            require((info.external_attr >> 16) & 0o170000 != 0o120000, "Symlink ZIP member")
        require(z.testzip() is None, "ZIP CRC mismatch")
        files = {i.filename: z.read(i.filename) for i in infos if not i.is_dir()}
    if strip_root:
        require(len({n.split("/", 1)[0] for n in files}) == 1, "Expected one root")
        return {n.split("/", 1)[1]: b for n, b in files.items()}
    return files


def unique_rows(rows, key, label):
    require(all(r.get(key) for r in rows), f"Missing key: {label}")
    require(len(rows) == len({r[key] for r in rows}), f"Duplicate key: {label}")


def verify_manifests(outer, release):
    outer_rows = table(outer["documentation/checksum_manifest.tsv"])
    unique_rows(outer_rows, "relative_path", "outer manifest")
    require({r["relative_path"] for r in outer_rows} == set(outer) - {"documentation/checksum_manifest.tsv"}, "Outer manifest coverage")
    for row in outer_rows:
        data = outer[row["relative_path"]]
        require(len(data) == int(row["size_bytes"]) and sha(data) == row["sha256"], "Outer manifest digest")
    rows = table(release["release_manifest.tsv"])
    unique_rows(rows, "file_path", "release manifest")
    require({r["file_path"] for r in rows} == set(release) - {"release_manifest.tsv", "checksums_sha256.txt"}, "Release manifest coverage")
    for row in rows:
        name = row["file_path"]
        require(sha(release[name]) == row["sha256"], "Release manifest digest: " + name)
        if name.endswith(".tsv"):
            data = table(release[name])
            require(len(data) == int(row["row_count"]), "TSV manifest row count: " + name)
            if data and row["primary_key"] in data[0]:
                unique_rows(data, row["primary_key"], name)
    checked = set()
    for line in release["checksums_sha256.txt"].decode().splitlines():
        digest, name = line.split("  ", 1)
        require(name not in checked and sha(release[name]) == digest, "Nested checksum mismatch")
        checked.add(name)
    require(checked == set(release) - {"checksums_sha256.txt"}, "Nested checksum coverage")
    require(outer["documentation/release_manifest.tsv"] == release["release_manifest.tsv"], "Manifest mirror differs")
    return len(outer_rows), len(rows)


def check_public_text(data, name):
    if PurePosixPath(name).suffix.lower() not in {".csv", ".tsv", ".md", ".json", ".txt", ".py", ".r", ".yaml", ".yml", ".xml", ".rels", ".toml", ".cff"}:
        return
    value = data.decode("utf-8", "replace")
    require(not LOCAL.search(value), "Local absolute path in " + name)
    for match in URL.finditer(value):
        url = unquote(html.unescape(match.group())).replace("\\u0026", "&")
        # Source-code regular expressions are not URLs; literal signed URLs still fail.
        if PurePosixPath(name).suffix.lower() == ".py" and "\\" in urlsplit(url).netloc:
            continue
        require(not SIGNED.search(urlsplit(url).query), "Signed URL in " + name)


def scan_public(files):
    checked = 0
    for name, data in files.items():
        checked += 1
        if data.startswith(b"PK\x03\x04"):
            checked += scan_public({name + "!" + n: b for n, b in unzip(data, False).items()})
        else:
            check_public_text(data, name)
    return checked


def expected_fingerprint(row):
    vh, vl = norm(row.get("VH", "")), norm(row.get("VL", ""))
    def full(prefix):
        protein = norm(row.get(prefix + "_protein_sequence", ""))
        dna = norm(row.get(prefix + "_dna_sequence", ""))
        return (protein, "protein") if protein else (dna, "dna") if dna else ("", "")
    heavy, ht = full("hc")
    light, lt = full("lc")
    if not any((vh, vl, heavy, light)):
        return None
    hs, ls = text_hash(vh) if vh else "", text_hash(vl) if vl else ""
    pair = text_hash(vh + "\x1f" + vl) if vh and vl else ""
    hc, lc = vh or heavy, vl or light
    honly = text_hash(("vh_protein" if vh else ht) + "\x1f" + hc) if hc and not lc else ""
    lonly = text_hash(("vl_protein" if vl else lt) + "\x1f" + lc) if lc and not hc else ""
    fullhash = text_hash(f"heavy:{ht}:{heavy}\x1flight:{lt}:{light}") if heavy or light else ""
    return {"record_id": stable_id("SEQFP", [row["record_id"], hs, ls, pair, honly, lonly, fullhash]),
            "normalized_vh_sha256": hs, "normalized_vl_sha256": ls, "normalized_vh_vl_pair_sha256": pair,
            "normalized_heavy_only_sha256": honly, "normalized_light_only_sha256": lonly,
            "normalized_full_sequence_sha256": fullhash, "vh_sha256": hs, "vl_sha256": ls, "pair_sha256": pair}


def verify_sequences(release, sequences, metadata):
    fingerprints = table(release["sequences/sequence_fingerprints.tsv"])
    qc = table(release["sequences/sequence_qc.tsv"])
    unique_rows(fingerprints, "record_id", "fingerprints")
    unique_rows(qc, "sequence_record_id", "QC")
    byseq = {r["sequence_record_id"]: r for r in fingerprints}
    byqc = {r["sequence_record_id"]: r for r in qc}
    require(len(byseq) == len(fingerprints) and len(byqc) == len(sequences), "Derived row coverage")
    groups = defaultdict(list)
    for row in sequences:
        expected = expected_fingerprint(row)
        if expected is None:
            require(row["record_id"] not in byseq, "Unexpected fingerprint")
            continue
        actual = byseq[row["record_id"]]
        require(all(actual[k] == v for k, v in expected.items()), "Fingerprint differs: " + row["record_id"])
        require(actual["fingerprint_id"] == actual["record_id"] and actual["source_input_sha256"] == INPUT_SHA, "Fingerprint identity or input hash")
        if expected["pair_sha256"]:
            groups[expected["pair_sha256"]].append(row)
    for row in sequences:
        q = byqc[row["record_id"]]
        vh, vl = norm(row.get("VH", "")), norm(row.get("VL", ""))
        pair = text_hash(vh + "\x1f" + vl) if vh and vl else ""
        count = len(groups.get(pair, []))
        require(q["vh_length"] == str(len(vh)) and q["vl_length"] == str(len(vl)), "QC length")
        require(q["vh_available"] == str(bool(vh)).lower() and q["vl_available"] == str(bool(vl)).lower(), "QC availability")
        require(q["duplicate_pair_record_count"] == str(count if count > 1 else 0), "QC duplicate count")
        require(q["duplicate_pair_group_id"] == (stable_id("DUPPAIR", [pair]) if count > 1 else ""), "QC duplicate group")
        require(q["source_input_sha256"] == INPUT_SHA, "QC input hash")
    shared = {p: group for p, group in groups.items() if len({r["antibody_id"] for r in group}) > 1}
    candidates = table(release["metadata/identity_mapping_candidates.tsv"])
    unique_rows(candidates, "record_id", "identity candidates")
    require(len(candidates) == len(shared), "Identity group count")
    names = defaultdict(set)
    for row in metadata + sequences:
        if row["antibody_name"]:
            names[row["antibody_id"]].add(row["antibody_name"])
    for row in candidates:
        pair = row["pair_fingerprints"]
        require(pair in shared, "Identity candidate fingerprint")
        group = shared[pair]
        ids = sorted({r["antibody_id"] for r in group})
        records = sorted({r["record_id"] for r in group})
        groupnames = sorted(set().union(*(names[i] for i in ids)))
        require(row["antibody_ids"] == "|".join(ids) and row["source_record_ids"] == "|".join(records), "Identity members")
        require(row["names"] == "|".join(groupnames), "Identity names")
        cid = stable_id("IDCAND", ["different_ids_same_pair", pair, "\x1e".join(ids), "\x1e".join(records), pair, "\x1e".join(groupnames)])
        require(row["record_id"] == row["candidate_id"] == cid and row["evidence_key"] == pair, "Identity candidate ID")
        require(row["category"] == "different_ids_same_pair" and row["proposed_antibody_id"] == "" and row["suggested_action"] == "manual_review_no_automatic_merge", "Identity nonmerge policy")
    return {"sequence_records": len(sequences), "paired_records": sum(len(g) for g in groups.values()),
            "distinct_pairs": len(groups), "shared_groups": len(shared),
            "shared_members": sum(len(g) for g in shared.values())}


def verify_provenance(release, metadata, sequences):
    corrections = table(release[PROVENANCE + "Thera corrections.tsv"])
    canonical = sorted((r["layer"], r["antibody_id"], r["field"], r["value"], r["new_value"]) for r in corrections)
    require(sha(json.dumps(canonical, separators=(",", ":"), ensure_ascii=False).encode()) == CORRECTIONS_SHA, "Approved correction set differs")
    maps = {"metadata": {r["antibody_id"]: r for r in metadata}, "sequences": {r["antibody_id"]: r for r in sequences}}
    for c in corrections:
        row = maps[c["layer"]][c["antibody_id"]]
        require(row[c["field"]] == c["new_value"], "Approved correction missing")
        payload = {v["header"]: v["value"] for v in json.loads(row["source_payload_json"])}
        require(str(payload[c["field"]]) == c["new_value"], "Correction absent from source payload")
    ledger = table(release[PROVENANCE + "Field provenance.tsv"])
    require(len(ledger) == 143608, "Field ledger scope")
    bycell = {(r["layer"], r["input_cell"]): r for r in ledger}
    require(len(bycell) == len(ledger), "Duplicate ledger cell")
    for row in ledger:
        require(text_hash(row["value"]) == row["value_sha256"], "Public value hash")
    for c in corrections:
        require(bycell[c["layer"], c["input_cell"]]["value"] == c["new_value"], "Corrected field ledger value")
    confirmed = table(release[PROVENANCE + "Source confirmations.tsv"])
    require(len(confirmed) == 18 and {(r["layer"], r["input_cell"]) for r in confirmed} == CONFIRMED_CELLS, "Manual confirmation scope")
    for r in confirmed:
        current = bycell[r["layer"], r["input_cell"]]
        require(r["source"] == "Thera-SAbDab" and r["status"] == MANUAL_STATUS and r["reviewer"] == "Wenzhi Li", "Manual confirmation attribution")
        require(current["status"] == MANUAL_STATUS and current["source_ids"] == "THERA" and current["value_sha256"] == r["value_sha256"], "Manual source ledger state")
    require(PROVENANCE + "Unresolved fields.tsv" not in release, "Retired pending list present")
    require(not any(r["status"] == "Unresolved field provenance" for r in ledger), "Stale source state")
    resolution = table(release[PROVENANCE + "Resolution of 131 fields.tsv"])
    require(len(resolution) == 131, "Resolution scope")
    require(all(r["matching_state"] == bycell[r["layer"], r["input_cell"]]["status"] for r in resolution), "Resolution matching states")
    evidence = table(release[PROVENANCE + "Matching evidence.tsv"])
    unique_rows(evidence, "evidence_id", "matching evidence")
    require(len(evidence) == 69695, "Evidence scope")
    manual = [r for r in evidence if r["evidence_id"].startswith("MANUAL:")]
    require(len(manual) == 18 and all(r["result"] == MANUAL_STATUS and not r["source_value"] and r["source_id"] == "THERA" for r in manual), "Manual evidence method")
    for row in evidence:
        require(text_hash(row["source_value"]) == row["source_value_sha256"], "Public evidence-value hash")
    evidence_ids = {r["evidence_id"] for r in evidence}
    for row in ledger:
        require({x.strip() for x in row["evidence_ids"].split(";") if x.strip()} <= evidence_ids, "Unknown evidence link")
    source_registry = table(release[PROVENANCE + "Source registry.tsv"])
    require(len(source_registry) == 31, "Source registry scope")
    require(all("/" not in r["file"] and "\\" not in r["file"] and r["snapshot_distribution"] == "not_bundled" and not r["archive_path"] for r in source_registry), "Snapshot portability")
    require(next(r for r in source_registry if r["source_id"] == "DOTAD")["sha256"] == INPUT_SHA, "Provenance input snapshot")
    require(next(r for r in source_registry if r["source_id"] == "LITERATURE")["sha256"] == "d7a736f00b77c17adc69d33f04f678ed7a2e915bfc6ca8ae091a62d84513a335", "Evidence snapshot rewritten")
    require(len(table(release[PROVENANCE + "Source comparison differences.tsv"])) == 5, "Comparison differences scope")
    expected_coverage = Counter((r["layer"], r["status"]) for r in ledger)
    actual_coverage = {(r["layer"], r["status"]): int(r["cells"]) for r in table(release[PROVENANCE + "Coverage.tsv"])}
    require(expected_coverage == actual_coverage, "Evidence coverage summary")
    expected_fields = Counter((r["layer"], r["field"], r["status"]) for r in ledger)
    field_rows = table(release[PROVENANCE + "Field coverage.tsv"])
    actual_fields = {(r["layer"], r["field"], r["status"]): int(r["cells"]) for r in field_rows}
    require(len(field_rows) == len(actual_fields) and expected_fields == actual_fields, "Field evidence coverage summary")
    return len(corrections)


def verify_lineage(release):
    lineage = table(release["provenance/record_lineage.tsv"])
    unique_rows(lineage, "lineage_id", "lineage")
    affected = {"antibody_metadata": "metadata/antibody_metadata.tsv", "antibody_sequences": "sequences/antibody_sequences.tsv",
        "antibody_aliases": "metadata/antibody_aliases.tsv", "sequence_fingerprints": "sequences/sequence_fingerprints.tsv",
        "sequence_qc": "sequences/sequence_qc.tsv", "identity_mapping_candidates": "metadata/identity_mapping_candidates.tsv",
        "identity_coverage_status": "metadata/identity_coverage_status.tsv"}
    ids = {name: {r["record_id"] for r in table(release[path])} for name, path in affected.items()}
    observed = defaultdict(set)
    for row in lineage:
        require(row["input_file_sha256"] and row["input_sheet"] and row["input_excel_row"], "Incomplete lineage")
        if row["output_table"] in affected:
            require(row["output_record_id"] in ids[row["output_table"]], "Stale derived lineage key")
            require(row["input_file_sha256"] == INPUT_SHA, "Stale current input hash")
            require(row["input_file"] == "DOTAD metadata and sequences.xlsx", "Current input name")
            require(row["lineage_id"] == stable_id("LINEAGE", [row[k] for k in ["output_table", "output_record_id", "input_file", "input_sheet", "input_excel_row", "transformation_rule_id"]]), "Lineage ID derivation")
            observed[row["output_table"]].add(row["output_record_id"])
    require(all(ids[k] == observed[k] for k in ids), "Missing derived-row lineage")
    return len(lineage)


def compare_baseline(outer, release, baseline):
    require(sha(baseline) == BASE_SHA, "Wrong baseline")
    old_outer = unzip(baseline)
    old_release = unzip(old_outer[RELEASE_ZIP])
    resolution = table(outer[SNAPSHOT + "Original release resolution.tsv"])
    for row in resolution:
        actual = old_release[row["path"]] if row["location"] == "base_archive" else outer[SNAPSHOT + row["path"]] if row["location"] == "snapshot" else release[row["path"]]
        require(actual == old_release[row["original_release_path"]], "Original snapshot bytes differ")
        require(sha(actual) == row["sha256"], "Original resolution source hash")
    for name, content in old_outer.items():
        if name.startswith("analysis_derivatives/") or name == "documentation/identifier_migration.tsv":
            require(outer[name] == content, "Protected outer member changed: " + name)
    for name, content in old_release.items():
        if (name.startswith(("experimental/", "literature/", "companion/", "dictionaries/")) or name in {"identifier_migration.tsv", "provenance/source_manifest.tsv"}) and name not in NOTICE_PATHS:
            require(release[name] == content, "Protected release member changed: " + name)
    verify_attribution_delta(old_release, release)
    require(outer["documentation/LICENSES_AND_ATTRIBUTION.md"] == release["THIRD_PARTY_NOTICES.md"], "Attribution mirror")
    expected = {(r["layer"], r["antibody_id"], r["field"]): (r["value"], r["new_value"]) for r in table(release[PROVENANCE + "Thera corrections.tsv"])}
    actual = {}
    for layer, name in [("metadata", "metadata/antibody_metadata.tsv"), ("sequences", "sequences/antibody_sequences.tsv")]:
        old, new = table(old_release[name]), table(release[name])
        require([r["record_id"] for r in old] == [r["record_id"] for r in new], "Source-row identities changed")
        for a, b in zip(old, new):
            fields_a = {v["header"]: v["value"] for v in json.loads(a["source_payload_json"])}
            fields_b = {v["header"]: v["value"] for v in json.loads(b["source_payload_json"])}
            require(fields_a.keys() == fields_b.keys(), "Source schema changed")
            for field in fields_a:
                if fields_a[field] != fields_b[field]:
                    key = (layer, a["antibody_id"], field)
                    actual[key] = (str(fields_a[field]), str(fields_b[field]))
                require((a[field] == b[field]) == (fields_a[field] == fields_b[field]), "Scalar/payload changes differ")
    require(actual == expected, "Scientific cell diff exceeds approved corrections")
    ledger = table(release["revision/Synchronized member changes.tsv"])
    excluded = {"release_manifest.tsv", "checksums_sha256.txt", "revision/Synchronized member changes.tsv"}
    changed = {n for n in set(old_release) | set(release) if old_release.get(n) != release.get(n)} - excluded
    require(changed == {r["path"] for r in ledger}, "Synchronized member ledger coverage")
    for row in ledger:
        require(row["before_sha256"] == (sha(old_release[row["path"]]) if row["path"] in old_release else "") and row["after_sha256"] == sha(release[row["path"]]), "Member ledger hash mismatch")
    return {"scientific_cell_changes": len(actual), "historical_analysis_members_preserved": sum(n.startswith("analysis_derivatives/") for n in old_outer)}


def verify_attribution_delta(old, new):
    allowed = {
        "companion/affinity/affinity_dataset_manifest.tsv": {"licence", "redistribution_status"},
        "companion/affinity/affinity_source_registry.tsv": {"dataset_licence", "redistribution_status", "notes"},
        "revision/affinity_licence_evidence.tsv": {"reported_licence", "evidence_level", "permission_conclusion"},
    }
    for name, fields in allowed.items():
        before, after = table(old[name]), table(new[name])
        require(len(before) == len(after), "Attribution row count")
        for a, b in zip(before, after):
            require(a.keys() == b.keys() and all(a[k] == b[k] for k in a if k not in fields), "Unrelated attribution field changed")
            for key in ("licence", "dataset_licence", "reported_licence"):
                if key in a:
                    expected = "FLAb collection: CC-BY-4.0" if a[key] == "NOT_SEPARATELY_SPECIFIED_BY_UPSTREAM" else a[key]
                    require(b[key] == expected, "Component licence scope changed")
    for a, b in zip(table(old["LICENSES.tsv"]), table(new["LICENSES.tsv"])):
        require(a.keys() == b.keys() and all(b[k] == a[k].replace(" Six study entries are not separately specified; collection-level evidence is recorded.", " Collection-level attribution is recorded.") for k in a), "Release licence changed")
    defs = "revision/affinity_registry_field_definitions.tsv"
    for a, b in zip(table(old[defs]), table(new[defs])):
        require(a["field"] == b["field"] and (a == b or a["field"] in {"dataset_licence", "author_intake_review", "redistribution_status"}), "Unrelated attribution definition changed")
    for name in ("THIRD_PARTY_NOTICES.md", "companion/affinity/THIRD_PARTY_NOTICES.md"):
        require(set(URL.findall(old[name].decode())) <= set(URL.findall(new[name].decode())), "Attribution URL removed")
        require("For six CSVs" not in new[name].decode(), "Retired attribution commentary")


def verify_snapshot(outer, release):
    files = {n.removeprefix(SNAPSHOT): b for n, b in outer.items() if n.startswith(SNAPSHOT)}
    manifest = table(files["Snapshot files.tsv"])
    unique_rows(manifest, "path", "snapshot manifest")
    require({r["path"] for r in manifest} == set(files) - {"Snapshot files.tsv"}, "Snapshot coverage")
    for row in manifest:
        data = files[row["path"]]
        require(sha(data) == row["sha256"] and len(data) == int(row["size_bytes"]), "Snapshot digest")
    resolution = table(files["Original release resolution.tsv"])
    unique_rows(resolution, "original_release_path", "original release resolution")
    original = {}
    archived_only = {}
    for row in resolution:
        require(row["location"] in {"snapshot", "current_release", "base_archive"}, "Snapshot location")
        if row["location"] == "base_archive":
            require(row["original_release_path"] in NOTICE_PATHS, "Scientific input absent from snapshot")
            archived_only[row["original_release_path"]] = row["sha256"]
            continue
        data = files[row["path"]] if row["location"] == "snapshot" else release[row["path"]]
        require(sha(data) == row["sha256"] and len(data) == int(row["size_bytes"]), "Resolved original member differs")
        original[row["original_release_path"]] = data
    original_manifest = table(original["release_manifest.tsv"])
    require({r["file_path"] for r in original_manifest} == (set(original) | set(archived_only)) - {"release_manifest.tsv", "checksums_sha256.txt"}, "Original manifest coverage")
    for row in original_manifest:
        digest = archived_only[row["file_path"]] if row["file_path"] in archived_only else sha(original[row["file_path"]])
        require(digest == row["sha256"], "Original manifest digest")
    hashes = dict(line.split("  ", 1)[::-1] for line in original["checksums_sha256.txt"].decode().splitlines())
    require(set(hashes) == (set(original) | set(archived_only)) - {"checksums_sha256.txt"}, "Original checksum coverage")
    require(all((archived_only[n] if n in archived_only else sha(original[n])) == h for n, h in hashes.items()), "Original checksum digest")
    old_sequence = table(original["sequences/antibody_sequences.tsv"])
    old_fps = table(original["sequences/sequence_fingerprints.tsv"])
    old_byid = {r["sequence_record_id"]: r for r in old_fps}
    pairs = Counter()
    for row in old_sequence:
        expected = expected_fingerprint(row)
        if expected:
            require(all(old_byid[row["record_id"]][k] == v for k, v in expected.items()), "Historical fingerprint")
            if expected["pair_sha256"]:
                pairs[expected["pair_sha256"]] += 1
    lineage = table(original["provenance/record_lineage.tsv"])
    groups = table(original["metadata/identity_mapping_candidates.tsv"])
    stats = {"metadata_records": len(table(original["metadata/antibody_metadata.tsv"])),
             "sequence_records": len(old_sequence), "paired_records": sum(pairs.values()),
             "distinct_pairs": len(pairs), "shared_groups": sum(v > 1 for v in pairs.values()),
             "shared_members": sum(v for v in pairs.values() if v > 1),
             "lineage_edges": len(lineage),
             "output_table_output_record_pairs": len({(r["output_table"], r["output_record_id"]) for r in lineage})}
    require(len(groups) == stats["shared_groups"] and sum(len(r["antibody_ids"].split("|")) for r in groups) == stats["shared_members"], "Historical identity candidates")
    old = table(files["DOTAD 1 reference comparison fields.tsv"])
    new = table(original["metadata/antibody_metadata.tsv"])
    clean = lambda value: str(value).strip()
    name_key = lambda value: re.sub(r"[^a-z0-9]", "", clean(value).lower())
    old_names, new_names = defaultdict(list), defaultdict(list)
    for r in old:
        old_names[name_key(r["INN"])].append(r)
    for r in new:
        new_names[name_key(r["antibody_name"])].append(r)
    fields = [("Format", "Format"), ("HC Class", "hc_subtype"), ("LC Type", "lc_subtype"),
              ("Highest_Clin_Trial", "Highest_Clin_Trial"), ("Target", "Target"), ("Species", "Species")]
    crosswalk = []
    for row in old:
        key = name_key(row["INN"])
        matches = new_names.get(key, [])
        require(key and len(matches) == len(old_names[key]) == 1, "Historical normalized-name uniqueness")
        match = matches[0]
        changed = [b for a, b in fields if clean(row[a]) != clean(match[b])]
        crosswalk.append({"v1_excel_row": row["source_excel_row"], "v1_id": row["ID"], "v1_name": row["INN"],
            "v2_id": match["antibody_id"], "v2_excel_row": match["source_excel_row"],
            "status": "retained_common_fields_changed" if changed else "retained_common_fields_identical",
            "changed_fields": ";".join(changed), "identity_rule": "unique_normalized_name; not numeric identifier"})
    require(crosswalk == table(files["dotad1_to_dotad2_metadata_crosswalk.tsv"]), "Historical comparison reproduction")
    unmatched = [{"v2_excel_row": r["source_excel_row"], "v2_id": r["antibody_id"], "name": r["antibody_name"],
                  "status": "not_matched_to_v1_by_name; not_proven_new_entity"}
                 for r in new if not name_key(r["antibody_name"]) or name_key(r["antibody_name"]) not in old_names]
    require(unmatched == table(files["dotad2_unmatched_metadata_rows.tsv"]), "Historical unmatched-row reproduction")
    stats["metadata_comparison"] = {"named_v1_rows": len(crosswalk),
        "identical_shared_fields": sum(not r["changed_fields"] for r in crosswalk),
        "changed_shared_fields": sum(bool(r["changed_fields"]) for r in crosswalk), "unmatched_v2_rows": len(unmatched)}
    scope = json.loads(files["Snapshot scope.json"])
    require(all(scope[k] == v for k, v in stats.items()), "Snapshot counts differ")
    require(scope["base_archive_sha256"] == BASE_SHA and scope["reference_workbook"]["sha256"] == "0d4df25b1bc20a32a6f8bd937dd9aed80a66df458a070beec53a68302ae83d4b", "Snapshot source pins")
    pins = {"dotad1_to_dotad2_metadata_crosswalk.tsv": "973176471cd0f6f0c32d1d7c06f7934a1fdb853e9edaff63f5852234e4057058",
            "dotad2_unmatched_metadata_rows.tsv": "86f3b8a266c4f51410a7e60bdb5dce0cc5561466f7e09c96a3fc074bb4b717b6"}
    require(all(sha(files[n]) == h for n, h in pins.items()), "Original comparison output bytes")
    return stats


def validate_members(outer, release, baseline=None, scan=True):
    outer_n, release_n = verify_manifests(outer, release)
    summary = json.loads(release["revision/Synchronization.json"])
    require(outer["documentation/Synchronization.json"] == release["revision/Synchronization.json"], "Summary mirror")
    require(summary["package_status"] == "LOCAL_SYNCHRONIZED_NOT_UPLOADED", "Publication status")
    require(summary["author_confirmed_full_resource_statistics"] == RESOURCE_COUNTS, "Full-resource statistics changed")
    meta = table(release["metadata/antibody_metadata.tsv"])
    seq = table(release["sequences/antibody_sequences.tsv"])
    require(len(meta) == 4100 and len(seq) == 9751, "Release row counts")
    for rows in (meta, seq):
        unique_rows(rows, "record_id", "source table")
        unique_rows(rows, "antibody_id", "source table antibody IDs")
        require(all(r["input_file_sha256"] == INPUT_SHA == r["source_input_sha256"] for r in rows), "Current source hash")
    stats = verify_sequences(release, seq, meta)
    require(stats == summary["after"] == {"sequence_records": 9751, "paired_records": 8961, "distinct_pairs": 8597, "shared_groups": 301, "shared_members": 665}, "Current identity summary")
    require(summary["before"] == {"sequence_records": 9751, "paired_records": 8961, "distinct_pairs": 8601, "shared_groups": 299, "shared_members": 659}, "Snapshot summary")
    snapshot = verify_snapshot(outer, release)
    require(all(summary["validation_snapshot"][k] == snapshot[k] for k in ["shared_groups", "shared_members", "distinct_pairs", "lineage_edges", "output_table_output_record_pairs", "metadata_comparison"]), "Validation snapshot summary")
    require("pairwise_comparisons" not in summary["validation_snapshot"], "Incorrect lineage-pair terminology")
    corrections = verify_provenance(release, meta, seq)
    edges = verify_lineage(release)
    require(edges == summary["lineage_edges"] == 118647, "Current lineage edge count")
    current_lineage = table(release["provenance/record_lineage.tsv"])
    current_pairs = len({(r["output_table"], r["output_record_id"]) for r in current_lineage})
    require(current_pairs == summary["output_table_output_record_pairs"], "Current output-pair count")
    metrics = {r["metric_name"]: r["metric_value"] for r in table(release["validation/technical_validation_metrics.tsv"])}
    require(metrics["unique_paired_vh_vl_fingerprint_count"] == "8597" and metrics["shared_paired_fingerprint_relationship_group_count"] == "301" and metrics["shared_paired_fingerprint_member_count"] == "665" and metrics["total_lineage_edge_count"] == "118647", "Stale technical summary")
    nonmerge = {r["metric_name"]: r["metric_value"] for r in table(release["validation/identity_nonmerge_validation.tsv"])}
    require(nonmerge["shared_paired_fingerprint_group_count"] == "301" and nonmerge["shared_paired_fingerprint_member_count"] == "665" and nonmerge["automatic_identity_merge_count"] == "0", "Nonmerge summary")
    registry = table(release["companion/affinity/affinity_source_registry.tsv"])
    require(len(registry) == 85 and sum(r["dataset_licence"] == "FLAb collection: CC-BY-4.0" for r in registry) == 6, "Affinity collection attribution count")
    require(sha(release["companion/affinity/dotad_affinity_benchmark_v2.0.zip"]) == "6a662263ea4f855c5e14f9504312a1d91f3091864ee7f95893f190b507c3cbcd", "Affinity scientific bytes")
    require(sha(outer["analysis_derivatives/figure4/Figure4_author_approved.pdf"]) == "1aa68513160f73b2620e4bbe5549cf9c9a71972ca3a1663e94e55179058ae09c", "Approved figure bytes")
    labels = table(outer["analysis_derivatives/benchmark_source_stratified/labels.tsv"])
    coverage = table(outer["analysis_derivatives/benchmark_source_stratified/coverage.tsv"])
    require(len(labels) == 2028 and len(coverage) == 9, "Benchmark scope")
    splitsets = defaultdict(set)
    for row in labels:
        splitsets[row["sequence_group"]].add(row["split"])
    require(all(len(v) == 1 for v in splitsets.values()), "Benchmark split leakage")
    preserved = compare_baseline(outer, release, baseline) if baseline is not None else {}
    scanned = scan_public({n: b for n, b in outer.items() if n != RELEASE_ZIP}) + scan_public(release) if scan else 0
    return {"status": "PASS_LOCAL_SYNCHRONIZED_PACKAGE", "outer_manifest_files": outer_n,
        "release_manifest_files": release_n, "current_release": stats, "lineage_edges": edges,
        "current_output_table_output_record_pairs": current_pairs, "validation_snapshot": snapshot,
        "approved_corrections": corrections, "manual_source_confirmations": len(CONFIRMED_CELLS),
        "public_members_scanned": scanned, "uploaded": False, "published": False, **preserved}


def validate(path, baseline=None):
    data = Path(path).read_bytes()
    outer = unzip(data)
    release = unzip(outer[RELEASE_ZIP])
    result = validate_members(outer, release, Path(baseline).read_bytes() if baseline else None)
    result.update(archive=Path(path).name, sha256=sha(data), size_bytes=len(data))
    return result


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("archive", type=Path)
    parser.add_argument("--baseline", type=Path)
    parser.add_argument("--output", type=Path)
    args = parser.parse_args()
    result = validate(args.archive, args.baseline)
    rendered = json.dumps(result, indent=2) + "\n"
    if args.output:
        args.output.write_text(rendered, encoding="utf-8")
    print(rendered)
