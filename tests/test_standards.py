from clinical_standards_mcp.standards import library


def test_domain_spec_core_filter():
    dm = library().get_spec("dm")
    assert dm is not None and dm.standard == "SDTM"
    assert {"STUDYID", "DOMAIN", "USUBJID", "SUBJID", "SITEID", "SEX", "COUNTRY"} == set(dm.names("Req"))


def test_adam_structures_resolve_by_name_and_columns():
    lib = library()
    assert lib.resolve_spec("ADSL").code == "ADSL"
    assert lib.resolve_spec("ADLB", ["USUBJID", "PARAMCD", "AVAL"]).code == "BDS"
    assert lib.resolve_spec("ADCM", ["USUBJID", "AEDECOD"]).code == "ADAE"
    assert lib.resolve_spec("XX", ["USUBJID"]) is None


def test_generic_variable_lookup():
    hits = library().find_variable("--STRESN")
    assert {h["dataset"] for h in hits} == {"LB", "VS"}


def test_search_ranks_exact_name_first():
    results = library().search("AESER")
    assert results[0]["name"] == "AESER"


def test_codelist_lookup_by_short_name_and_code():
    lib = library()
    assert lib.get_codelist("sex").code == "C66731"
    assert lib.get_codelist("C66742").short_name == "NY"


def test_check_terms_reports_case_mismatch_and_extensibility():
    lib = library()
    sex = lib.check_terms(lib.get_codelist("SEX"), ["F", "female"])
    assert sex["valid"] == ["F"]
    assert sex["invalid"] == [{"value": "female", "reason": "not in non-extensible codelist"}]
    assert not sex["conformant"]
    route = lib.check_terms(lib.get_codelist("ROUTE"), ["oral", "NASAL"])
    assert route["invalid"][0]["suggestion"] == "ORAL"
    assert "sponsor extension" in route["invalid"][1]["reason"]
