"""Apply the author's source confirmations and concise attribution presentation."""
from collections import Counter
import hashlib
import re

SOURCE_NAME = "Thera-SAbDab"
SOURCE_URL = "https://opig.stats.ox.ac.uk/webapps/sabdab-sabpred/therasabdab/"
SOURCE_DOI = "10.1093/nar/gkz827"
MANUAL_STATUS = "Source verified by manual review"
CONFIRMED_CELLS = {
    ("metadata", f"'metadata'!{col}{row}")
    for row in (59, 726) for col in ("B", "C", "D", "E", "F", "H")
} | {
    ("metadata", "'metadata'!G4018"), ("metadata", "'metadata'!G4019"),
    ("sequences", "'sequences'!B59"), ("sequences", "'sequences'!C59"),
    ("sequences", "'sequences'!D59"), ("sequences", "'sequences'!B726"),
}
NOTICE_PATHS = {
    "LICENSES.tsv", "THIRD_PARTY_NOTICES.md",
    "companion/affinity/THIRD_PARTY_NOTICES.md",
    "companion/affinity/affinity_dataset_manifest.tsv",
    "companion/affinity/affinity_source_registry.tsv",
    "revision/affinity_licence_evidence.tsv",
    "revision/affinity_registry_field_definitions.tsv",
}
COLLECTION_LABEL = "FLAb collection: CC-BY-4.0"
COLLECTION_STATUS = "UPSTREAM_COLLECTION_ATTRIBUTION_RETAINED"


def confirm_sources(files, prefix, table, tsv):
    ledger = table(files[prefix + "Field provenance.tsv"])
    evidence = table(files[prefix + "Matching evidence.tsv"])
    selected = [r for r in ledger if (r["layer"], r["input_cell"]) in CONFIRMED_CELLS]
    assert len(selected) == 18
    confirmations = []
    for row in selected:
        eid = "MANUAL:" + hashlib.sha256((row["layer"] + row["input_cell"]).encode()).hexdigest()[:16]
        row.update(status=MANUAL_STATUS, source_ids="THERA", source_locations=SOURCE_NAME,
                   source_url=SOURCE_URL, doi=SOURCE_DOI, historical_collection=SOURCE_NAME,
                   evidence_ids=eid, note="Manually verified source.")
        # Do not invent a downloaded source value, row coordinate, or new machine match.
        evidence.append({k: v for k, v in {
            "evidence_id": eid, "layer": row["layer"],
            "input_row": re.search(r"(\d+)$", row["input_cell"]).group(1),
            "field": row["field"], "source_id": "THERA", "source_record": "",
            "source_locator": SOURCE_NAME, "source_field": "", "source_value": "",
            "source_value_sha256": hashlib.sha256(b"").hexdigest(),
            "result": MANUAL_STATUS, "comparison_rule": "Manual source verification by Wenzhi Li",
            "doi": SOURCE_DOI, "source_url": SOURCE_URL,
            "provenance_scope": "Manual review confirmation recorded 2026-10-22",
        }.items()})
        confirmations.append({"layer": row["layer"], "antibody_id": row["antibody_id"],
            "input_cell": row["input_cell"], "field": row["field"],
            "value_sha256": row["value_sha256"], "source": SOURCE_NAME,
            "source_url": SOURCE_URL, "source_doi": SOURCE_DOI,
            "status": MANUAL_STATUS, "reviewer": "Wenzhi Li", "confirmation_recorded_on": "2026-10-22"})
    bycell = {(r["layer"], r["input_cell"]): r for r in ledger}
    resolution = table(files[prefix + "Resolution of 131 fields.tsv"])
    for row in resolution:
        row.pop("pre_resolution_status", None)
        key = row["layer"], row["input_cell"]
        row["matching_state"] = bycell[key]["status"]
        if key in CONFIRMED_CELLS:
            current = bycell[key]
            for field in ("source_ids", "source_locations", "doi", "source_url", "evidence_ids", "historical_collection", "note"):
                row[field] = current[field]
            row.update(disposition="Source verified; current value retained", verified_source=SOURCE_NAME,
                verified_locator=SOURCE_NAME, verified_field="", verified_source_value="",
                verified_url=SOURCE_URL, verified_doi=SOURCE_DOI, identity_basis="Manual verification",
                resolution_note="Source verified by Wenzhi Li; no scientific value changed in this update.",
                source_label=SOURCE_NAME)
    files.pop(prefix + "Unresolved fields.tsv", None)
    files[prefix + "Field provenance.tsv"] = tsv(ledger)
    files[prefix + "Matching evidence.tsv"] = tsv(evidence)
    files[prefix + "Resolution of 131 fields.tsv"] = tsv(resolution)
    files[prefix + "Source confirmations.tsv"] = tsv(confirmations)
    files[prefix + "Coverage.tsv"] = tsv([
        {"layer": layer, "status": status, "cells": count}
        for (layer, status), count in sorted(Counter((r["layer"], r["status"]) for r in ledger).items())])
    files[prefix + "Field coverage.tsv"] = tsv([
        {"layer": layer, "field": field, "status": status, "cells": count}
        for (layer, field, status), count in sorted(Counter((r["layer"], r["field"], r["status"]) for r in ledger).items())])


def concise_attribution(release, outer, table, tsv):
    old_phrase = "NOT_SEPARATELY_SPECIFIED_BY_UPSTREAM"
    old_status = "COLLECTION_DECLARATION_RECORDED_STUDY_TERMS_UNSPECIFIED"
    for name in ("companion/affinity/affinity_dataset_manifest.tsv",
                 "companion/affinity/affinity_source_registry.tsv",
                 "revision/affinity_licence_evidence.tsv"):
        rows = table(release[name])
        for row in rows:
            selected = old_phrase in row.values()
            for key, value in row.items():
                row[key] = value.replace(old_phrase, COLLECTION_LABEL).replace(old_status, COLLECTION_STATUS)
            if selected and name.endswith("affinity_licence_evidence.tsv"):
                row["evidence_level"] = "official_upstream_collection_declaration"
                row["permission_conclusion"] = "Retain FLAb attribution and applicable component terms"
            if name.endswith("affinity_source_registry.tsv"):
                row["notes"] = "Original study -> FLAb curated distribution -> DOTAD. Retain original study and FLAb attribution and applicable component terms. See upstream_evidence/flab_distribution_evidence.json and THIRD_PARTY_NOTICES.md."
        release[name] = tsv(rows)
    rows = table(release["LICENSES.tsv"])
    for row in rows:
        for key, value in row.items():
            row[key] = value.replace(" Six study entries are not separately specified; collection-level evidence is recorded.", " Collection-level attribution is recorded.")
    release["LICENSES.tsv"] = tsv(rows)
    rows = table(release["revision/affinity_registry_field_definitions.tsv"])
    definitions = {
        "dataset_licence": "Recorded component terms or explicitly labelled FLAb collection declaration.",
        "author_intake_review": "Manual intake review before inclusion in DOTAD.",
        "redistribution_status": "Recorded upstream distribution and attribution basis.",
    }
    for row in rows:
        if row["field"] in definitions:
            row["definition"] = definitions[row["field"]]
    release["revision/affinity_registry_field_definitions.tsv"] = tsv(rows)
    text = release["THIRD_PARTY_NOTICES.md"].decode("utf-8-sig")
    text = re.sub(r"For six CSVs .*?(?=\n\n)", "The distribution registry records the FLAb collection declaration, original study identifiers and applicable component terms. Upstream file comparisons are retained in upstream_evidence/flab_distribution_evidence.json.", text, flags=re.S)
    text = text.replace("The authors report manually reviewing these data before inclusion in DOTAD. This describes author-performed intake quality control, not new experiments, an independent blinded review, or a new grant of third-party rights.", "The authors manually reviewed these data before inclusion in DOTAD.")
    text = text.replace(" No unrestricted permission covering all third-party content is claimed. Any concrete conflict between applicable terms should be clarified before the affected reuse.", "")
    text = text.replace(" Public declarations are documented evidence, not a retrospective legal audit of every original study.", "")
    for name in ("THIRD_PARTY_NOTICES.md", "companion/affinity/THIRD_PARTY_NOTICES.md"):
        release[name] = text.encode()
    outer["documentation/LICENSES_AND_ATTRIBUTION.md"] = text.encode()
