from pathlib import Path

import pandas as pd
import pytest

from clinical_standards_mcp import validation
from clinical_standards_mcp.datasets import Dataset, DatasetError, load_dataset, resolve_path


def make(name: str, rows: list[dict]) -> Dataset:
    df = pd.DataFrame(rows).fillna("").astype(str)
    return Dataset(name=name, path=Path(f"{name.lower()}.csv"), df=df)


def rule_hits(report: dict) -> set[tuple[str, str | None]]:
    return {(f["rule_id"], f["variable"]) for f in report["findings"]}


DM_ROW = {
    "STUDYID": "S1",
    "DOMAIN": "DM",
    "USUBJID": "S1-001",
    "SUBJID": "001",
    "SITEID": "01",
    "RFSTDTC": "2024-01-10",
    "RFENDTC": "2024-02-10",
    "AGE": "40",
    "AGEU": "YEARS",
    "SEX": "F",
    "RACE": "WHITE",
    "ARMCD": "A",
    "ARM": "Arm A",
    "ACTARMCD": "A",
    "ACTARM": "Arm A",
    "COUNTRY": "USA",
}


def test_clean_dm_has_no_errors():
    report = validation.validate(make("DM", [DM_ROW]))
    assert report["summary"]["Error"] == 0, report["findings"]


def test_codelist_severity_depends_on_extensibility():
    report = validation.validate(make("DM", [{**DM_ROW, "SEX": "Female", "ARMNRS": "", "COUNTRY": "XYZ"}]))
    sev = {f["variable"]: f["severity"] for f in report["findings"] if f["rule_id"] == "CT-001"}
    assert sev == {"SEX": "Error", "COUNTRY": "Warning"}


def test_partial_iso_dates_are_valid_but_bad_formats_are_not():
    rows = [
        {**DM_ROW, "USUBJID": "S1-001", "RFSTDTC": "2024-01"},
        {**DM_ROW, "USUBJID": "S1-002", "RFSTDTC": "2024-13-01"},
        {**DM_ROW, "USUBJID": "S1-003", "RFSTDTC": "01/10/2024"},
    ]
    findings = [f for f in validation.validate(make("DM", rows))["findings"] if f["rule_id"] == "SDTM-003"]
    assert findings[0]["count"] == 2 and findings[0]["sample_rows"] == [2, 3]


def test_start_after_end_compares_at_shared_precision():
    rows = [
        {**DM_ROW, "USUBJID": "S1-001", "RFSTDTC": "2024-02", "RFENDTC": "2024-02-01"},  # same month: OK
        {**DM_ROW, "USUBJID": "S1-002", "RFSTDTC": "2024-03-01", "RFENDTC": "2024-02-28"},
    ]
    hits = [f for f in validation.validate(make("DM", rows))["findings"] if f["rule_id"] == "SDTM-004"]
    assert hits[0]["count"] == 1


def test_ae_seriousness_and_death_consistency():
    base = {
        "STUDYID": "S1",
        "DOMAIN": "AE",
        "USUBJID": "S1-001",
        "AETERM": "X",
        "AEDECOD": "X",
        "AESER": "Y",
        "AESDTH": "N",
        "AESHOSP": "N",
        "AEOUT": "RECOVERED/RESOLVED",
    }
    rows = [{**base, "AESEQ": "1"}, {**base, "AESEQ": "2", "AESDTH": "Y"}]
    hits = rule_hits(validation.validate(make("AE", rows)))
    assert ("AE-001", "AESER") in hits
    assert ("AE-002", "AEOUT") in hits


def test_study_day_rule_has_no_day_zero():
    dm = make("DM", [DM_ROW])
    ae = make(
        "AE",
        [
            {
                "STUDYID": "S1",
                "DOMAIN": "AE",
                "USUBJID": "S1-001",
                "AESEQ": "1",
                "AETERM": "X",
                "AEDECOD": "X",
                "AESTDTC": "2024-01-09",
                "AESTDY": "-1",
            },
            {
                "STUDYID": "S1",
                "DOMAIN": "AE",
                "USUBJID": "S1-001",
                "AESEQ": "2",
                "AETERM": "Y",
                "AEDECOD": "Y",
                "AESTDTC": "2024-01-10",
                "AESTDY": "0",
            },
        ],
    )
    report = validation.validate(ae, {"DM": dm, "AE": ae})
    xds = [f for f in report["findings"] if f["rule_id"] == "XDS-002"]
    assert xds[0]["count"] == 1 and xds[0]["sample_rows"] == [2]
    assert ("SDTM-005", "AESTDY") in rule_hits(report)


def test_bds_rules():
    base = {"STUDYID": "S1", "USUBJID": "S1-001", "PARAMCD": "ALT", "PARAM": "ALT (U/L)"}
    rows = [
        {**base, "AVAL": "20", "BASE": "20", "CHG": "", "ABLFL": "Y"},
        {**base, "AVAL": "30", "BASE": "20", "CHG": "12", "ABLFL": ""},
        {**base, "PARAM": "Alanine Aminotransferase", "AVAL": "", "BASE": "20", "ABLFL": "Y"},
    ]
    hits = {r for r, _ in rule_hits(validation.validate(make("ADLB", rows)))}
    assert {"BDS-001", "BDS-002", "BDS-003", "BDS-004"} <= hits


def test_rule_catalog_matches_registry():
    ids = [r["id"] for r in validation.catalog()]
    assert len(ids) == len(set(ids)) == len(validation.RULES)
    assert all(r["standard"] in ("Any", "ADaM") for r in validation.catalog("ADaM"))


def test_sample_study_detects_planted_issues():
    datasets = [load_dataset(p) for p in ("dm.csv", "ae.csv", "lb.csv", "adsl.csv", "adlb.csv")]
    result = validation.validate_study(datasets)
    found = {(r["dataset"], f["rule_id"]) for r in result["reports"] for f in r["findings"]}
    expected = {
        ("DM", "CT-001"),
        ("DM", "DM-002"),
        ("DM", "DM-003"),
        ("DM", "SDTM-004"),
        ("AE", "AE-001"),
        ("AE", "AE-002"),
        ("AE", "SDTM-002"),
        ("AE", "SDTM-003"),
        ("AE", "XDS-001"),
        ("AE", "XDS-002"),
        ("LB", "FND-001"),
        ("LB", "FND-002"),
        ("LB", "FND-003"),
        ("LB", "SDTM-005"),
        ("ADSL", "ADAM-001"),
        ("ADSL", "XDS-003"),
        ("ADLB", "BDS-001"),
        ("ADLB", "BDS-002"),
        ("ADLB", "BDS-003"),
        ("ADLB", "BDS-004"),
    }
    assert expected <= found, expected - found
    assert not result["conformant"]


def test_paths_are_confined_to_data_root():
    with pytest.raises(DatasetError, match="outside the data directory"):
        resolve_path("../../pyproject.toml")


def test_na_is_preserved_as_a_value(tmp_path, monkeypatch):
    monkeypatch.setenv("CLINICAL_DATA_DIR", str(tmp_path))
    (tmp_path / "x.csv").write_text("USUBJID,AEPRESP\nS1,NA\nS2,\n")
    df = load_dataset("x.csv").df
    assert df["AEPRESP"].tolist() == ["NA", ""]
