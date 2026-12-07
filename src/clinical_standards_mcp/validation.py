"""Conformance rules for SDTM and ADaM datasets.

Each rule is a small function registered with its metadata (id, severity, scope and
rationale), so the catalog exposed to agents is generated from the same code that runs.
Rule IDs are this project's own; the checks are modelled on the kinds of conformance
rules published by CDISC (SDTMIG/ADaMIG conformance rules, CDISC CORE) but are not a
reproduction of any official rule set.
"""

from __future__ import annotations

import re
from collections.abc import Callable, Iterable, Iterator
from dataclasses import dataclass, field
from datetime import date
from typing import Any

import pandas as pd

from .datasets import Dataset, is_null, to_numeric
from .standards import ADAM, SDTM, DatasetSpec, library

ERROR, WARNING, NOTICE = "Error", "Warning", "Notice"
SAMPLE_ROWS = 5

ISO8601 = re.compile(r"^\d{4}(-\d{2}(-\d{2}(T\d{2}(:\d{2}(:\d{2}(\.\d+)?)?)?)?)?)?$")
SAS_NAME = re.compile(r"^[A-Z][A-Z0-9_]{0,7}$")
POPULATION_FLAGS = ("ITTFL", "SAFFL", "FASFL", "PPROTFL", "COMPLFL", "RANDFL", "ENRLFL")
SERIOUS_CRITERIA = ("AESCAN", "AESCONG", "AESDISAB", "AESDTH", "AESHOSP", "AESLIFE", "AESOD", "AESMIE")


# ============================================================================ model
@dataclass
class Finding:
    rule_id: str
    severity: str
    dataset: str
    message: str
    variable: str | None = None
    count: int = 1
    rows: list[int] = field(default_factory=list)  # 1-based data row numbers (sample)
    values: list[str] = field(default_factory=list)  # offending values (sample)

    def to_dict(self) -> dict[str, Any]:
        d: dict[str, Any] = {
            "rule_id": self.rule_id,
            "severity": self.severity,
            "dataset": self.dataset,
            "variable": self.variable,
            "message": self.message,
            "count": self.count,
        }
        if self.rows:
            d["sample_rows"] = self.rows
        if self.values:
            d["sample_values"] = self.values
        return d


@dataclass
class Context:
    ds: Dataset
    spec: DatasetSpec | None
    study: dict[str, Dataset]

    @property
    def df(self) -> pd.DataFrame:
        return self.ds.df

    @property
    def prefix(self) -> str:
        return self.spec.code if self.spec else self.ds.name

    def has(self, *cols: str) -> bool:
        return all(c in self.df.columns for c in cols)

    def finding(
        self,
        rule: Rule,
        message: str,
        variable: str | None = None,
        mask: pd.Series | None = None,
        values: Iterable[Any] = (),
        severity: str | None = None,
    ) -> Finding:
        rows = [int(i) + 1 for i in self.df.index[mask.to_numpy()][:SAMPLE_ROWS]] if mask is not None else []
        count = int(mask.sum()) if mask is not None else 1
        sample = list(dict.fromkeys(str(v) for v in values))[:SAMPLE_ROWS]
        return Finding(rule.id, severity or rule.severity, self.ds.name, message, variable, count, rows, sample)


Check = Callable[["Rule", Context], Iterator[Finding]]


@dataclass(frozen=True)
class Rule:
    id: str
    severity: str
    standard: str  # SDTM, ADaM or "Any"
    description: str
    rationale: str
    datasets: tuple[str, ...] = ()  # dataset codes / classes this applies to; empty = all
    cross_dataset: bool = False
    check: Check | None = None

    def applies_to(self, ctx: Context) -> bool:
        if ctx.spec is None:
            return self.standard == "Any" and not self.datasets
        if self.standard not in ("Any", ctx.spec.standard):
            return False
        return not self.datasets or ctx.spec.code in self.datasets or ctx.spec.cls in self.datasets

    def catalog_entry(self) -> dict[str, Any]:
        return {
            "id": self.id,
            "severity": self.severity,
            "standard": self.standard,
            "applies_to": list(self.datasets) or "all datasets",
            "cross_dataset": self.cross_dataset,
            "description": self.description,
            "rationale": self.rationale,
        }


RULES: dict[str, Rule] = {}


def rule(
    id: str,
    severity: str,
    standard: str,
    description: str,
    rationale: str,
    datasets: tuple[str, ...] = (),
    cross_dataset: bool = False,
) -> Callable[[Check], Check]:
    def register(fn: Check) -> Check:
        RULES[id] = Rule(id, severity, standard, description, rationale, datasets, cross_dataset, fn)
        return fn

    return register


# ======================================================================= helpers
def _null(s: pd.Series) -> pd.Series:
    return is_null(s)


def _parse_date(value: str) -> date | None:
    if len(value) < 10 or not ISO8601.match(value):
        return None
    try:
        return date.fromisoformat(value[:10])
    except ValueError:
        return None


def _valid_iso(value: str) -> bool:
    if not ISO8601.match(value):
        return False
    parts = value[:10].split("-")
    try:
        if len(parts) >= 2 and not 1 <= int(parts[1]) <= 12:
            return False
        if len(parts) == 3:
            date.fromisoformat(value[:10])
    except ValueError:
        return False
    return True


def _reference(ctx: Context, *names: str) -> Dataset | None:
    return next((ctx.study[n] for n in names if n in ctx.study), None)


# =================================================================== variables
@rule(
    "VAR-001",
    ERROR,
    "Any",
    "Required variable is missing from the dataset.",
    "Variables with Core = 'Req' must be present in every dataset of that type.",
)
def required_present(r: Rule, ctx: Context) -> Iterator[Finding]:
    for v in ctx.spec.names("Req") if ctx.spec else []:
        if v not in ctx.df.columns:
            yield ctx.finding(r, f"Required variable {v} is missing.", v)


@rule(
    "VAR-002",
    WARNING,
    SDTM,
    "Expected variable is missing from the dataset.",
    "Variables with Core = 'Exp' should be included even when all values are null.",
)
def expected_present(r: Rule, ctx: Context) -> Iterator[Finding]:
    for v in ctx.spec.names("Exp"):
        if v not in ctx.df.columns:
            yield ctx.finding(r, f"Expected variable {v} is missing.", v)


@rule(
    "VAR-003",
    ERROR,
    "Any",
    "Required variable contains null values.",
    "Variables with Core = 'Req' must be populated on every record.",
)
def required_populated(r: Rule, ctx: Context) -> Iterator[Finding]:
    for v in ctx.spec.names("Req") if ctx.spec else []:
        if v in ctx.df.columns:
            mask = _null(ctx.df[v])
            if mask.any():
                yield ctx.finding(r, f"Required variable {v} is null in {int(mask.sum())} record(s).", v, mask)


@rule(
    "VAR-004",
    NOTICE,
    SDTM,
    "Variable is not defined for this domain in the SDTMIG.",
    "Non-standard variables belong in a SUPP-- dataset rather than the parent domain.",
)
def nonstandard_variables(r: Rule, ctx: Context) -> Iterator[Finding]:
    for col in ctx.df.columns:
        if ctx.spec.variable(col) is None:
            yield ctx.finding(r, f"{col} is not an SDTMIG {ctx.spec.code} variable; consider SUPP{ctx.spec.code}.", col)


@rule(
    "VAR-005",
    ERROR,
    "Any",
    "Numeric variable contains non-numeric values.",
    "Variables of type Num must hold numeric values only.",
)
def numeric_type(r: Rule, ctx: Context) -> Iterator[Finding]:
    for v in ctx.spec.variables if ctx.spec else []:
        if v["type"] == "Num" and v["name"] in ctx.df.columns:
            s = ctx.df[v["name"]]
            mask = ~_null(s) & to_numeric(s).isna()
            if mask.any():
                msg = f"{v['name']} has {int(mask.sum())} non-numeric value(s)."
                yield ctx.finding(r, msg, v["name"], mask, s[mask])


@rule(
    "VAR-006",
    ERROR,
    "Any",
    "Variable name is not a valid SAS V5 transport name.",
    "Submission datasets use SAS V5 XPORT: names are at most 8 characters, start with a letter, "
    "and contain only letters, digits and underscores.",
)
def variable_names(r: Rule, ctx: Context) -> Iterator[Finding]:
    for col in ctx.df.columns:
        if not SAS_NAME.match(col):
            yield ctx.finding(r, f"Variable name '{col}' is not a valid V5 name.", col)


@rule(
    "VAR-007",
    ERROR,
    "Any",
    "Character value exceeds 200 characters.",
    "SAS V5 XPORT limits character values to 200 bytes; longer text must be split.",
)
def value_length(r: Rule, ctx: Context) -> Iterator[Finding]:
    for col in ctx.df.columns:
        mask = ctx.df[col].astype(str).str.len() > 200
        if mask.any():
            yield ctx.finding(r, f"{col} has {int(mask.sum())} value(s) longer than 200 characters.", col, mask)


@rule(
    "CT-001",
    ERROR,
    "Any",
    "Value is not in the controlled terminology codelist.",
    "Values must come from the assigned codelist. Severity is Error for non-extensible codelists and "
    "Warning for extensible ones, where sponsor terms are allowed but must be documented.",
)
def codelist_values(r: Rule, ctx: Context) -> Iterator[Finding]:
    lib = library()
    for v in ctx.spec.variables if ctx.spec else []:
        cl = lib.get_codelist(v["codelist"]) if v.get("codelist") else None
        if cl is None or v["name"] not in ctx.df.columns:
            continue
        s = ctx.df[v["name"]]
        allowed = set(cl.terms)
        if v["name"].endswith("FL") and ctx.spec.standard == ADAM:
            allowed = {"Y", "N"}
        mask = ~_null(s) & ~s.isin(allowed)
        if mask.any():
            sev = WARNING if cl.extensible else ERROR
            kind = "extensible" if cl.extensible else "non-extensible"
            msg = f"{v['name']} has {int(mask.sum())} value(s) not in {kind} codelist {cl.short_name} ({cl.code})."
            yield ctx.finding(r, msg, v["name"], mask, s[mask], severity=sev)


# ================================================================ SDTM general
@rule(
    "SDTM-001",
    ERROR,
    SDTM,
    "DOMAIN value does not match the dataset's domain code.",
    "DOMAIN must equal the two-letter domain abbreviation on every record.",
)
def domain_value(r: Rule, ctx: Context) -> Iterator[Finding]:
    if ctx.has("DOMAIN"):
        s = ctx.df["DOMAIN"]
        mask = ~_null(s) & (s != ctx.spec.code)
        if mask.any():
            yield ctx.finding(r, f"DOMAIN should be '{ctx.spec.code}'.", "DOMAIN", mask, s[mask])


@rule(
    "SDTM-002",
    ERROR,
    SDTM,
    "--SEQ is not unique within USUBJID.",
    "--SEQ must uniquely identify a record within a subject in a domain.",
)
def seq_unique(r: Rule, ctx: Context) -> Iterator[Finding]:
    seq = f"{ctx.prefix}SEQ"
    if ctx.has("USUBJID", seq):
        mask = ctx.df.duplicated(["USUBJID", seq], keep=False) & ~_null(ctx.df[seq])
        if mask.any():
            yield ctx.finding(
                r,
                f"{int(mask.sum())} record(s) share a USUBJID/{seq} combination.",
                seq,
                mask,
                ctx.df.loc[mask, "USUBJID"] + "/" + ctx.df.loc[mask, seq],
            )


@rule(
    "SDTM-003",
    ERROR,
    SDTM,
    "Date/time value is not valid ISO 8601.",
    "--DTC variables must use ISO 8601 extended format (e.g. 2024-03-15 or 2024-03-15T09:30); "
    "partial dates are allowed by truncating from the right.",
)
def iso8601(r: Rule, ctx: Context) -> Iterator[Finding]:
    for col in ctx.df.columns:
        if col.endswith("DTC"):
            s = ctx.df[col]
            mask = ~_null(s) & ~s.map(_valid_iso)
            if mask.any():
                yield ctx.finding(r, f"{col} has {int(mask.sum())} non-ISO 8601 value(s).", col, mask, s[mask])


@rule(
    "SDTM-004",
    ERROR,
    SDTM,
    "Start date/time is after end date/time.",
    "--STDTC must be on or before --ENDTC (compared at the precision both values share).",
)
def start_before_end(r: Rule, ctx: Context) -> Iterator[Finding]:
    pairs = [(f"{ctx.prefix}STDTC", f"{ctx.prefix}ENDTC")]
    if ctx.prefix == "DM":
        pairs = [("RFSTDTC", "RFENDTC"), ("RFXSTDTC", "RFXENDTC")]
    for st, en in pairs:
        if not ctx.has(st, en):
            continue
        a, b = ctx.df[st], ctx.df[en]

        def after(x: str, y: str) -> bool:
            if not (x and y and _valid_iso(x) and _valid_iso(y)):
                return False
            n = min(len(x), len(y))
            return x[:n] > y[:n]

        mask = pd.Series([after(x, y) for x, y in zip(a, b, strict=True)], index=ctx.df.index)
        if mask.any():
            yield ctx.finding(
                r, f"{st} is after {en} in {int(mask.sum())} record(s).", st, mask, a[mask] + " > " + b[mask]
            )


@rule(
    "SDTM-005",
    ERROR,
    SDTM,
    "Study day variable equals 0.",
    "SDTM study days have no day 0: the reference start date is Day 1 and the day before is Day -1.",
)
def no_day_zero(r: Rule, ctx: Context) -> Iterator[Finding]:
    for col in ctx.df.columns:
        if col.endswith("DY") and col != "VISITDY":
            mask = to_numeric(ctx.df[col]) == 0
            if mask.any():
                yield ctx.finding(r, f"{col} is 0 in {int(mask.sum())} record(s).", col, mask)


@rule(
    "SDTM-006",
    WARNING,
    SDTM,
    "Dataset contains more than one STUDYID.",
    "A submission dataset normally holds a single study; multiple values often indicate a merge error.",
)
def single_study(r: Rule, ctx: Context) -> Iterator[Finding]:
    if ctx.has("STUDYID"):
        ids = ctx.df.loc[~_null(ctx.df["STUDYID"]), "STUDYID"].unique()
        if len(ids) > 1:
            yield ctx.finding(r, f"Found {len(ids)} STUDYID values.", "STUDYID", values=ids)


# ========================================================================== DM
@rule("DM-001", ERROR, SDTM, "USUBJID is not unique in DM.", "DM has exactly one record per subject.", datasets=("DM",))
def dm_one_per_subject(r: Rule, ctx: Context) -> Iterator[Finding]:
    if ctx.has("USUBJID"):
        mask = ctx.df.duplicated("USUBJID", keep=False)
        if mask.any():
            yield ctx.finding(
                r, f"{int(mask.sum())} records have a duplicated USUBJID.", "USUBJID", mask, ctx.df.loc[mask, "USUBJID"]
            )


@rule(
    "DM-002",
    ERROR,
    SDTM,
    "AGE is populated but AGEU is null.",
    "Age units must accompany every populated age.",
    datasets=("DM",),
)
def dm_age_units(r: Rule, ctx: Context) -> Iterator[Finding]:
    if ctx.has("AGE", "AGEU"):
        mask = ~_null(ctx.df["AGE"]) & _null(ctx.df["AGEU"])
        if mask.any():
            yield ctx.finding(r, f"AGEU is null for {int(mask.sum())} subject(s) with AGE.", "AGEU", mask)


@rule(
    "DM-003",
    ERROR,
    SDTM,
    "ARMNRS is inconsistent with ARMCD/ACTARMCD.",
    "ARMNRS must be populated when ARMCD or ACTARMCD is null, and null when both are populated.",
    datasets=("DM",),
)
def dm_arm_null_reason(r: Rule, ctx: Context) -> Iterator[Finding]:
    if not ctx.has("ARMCD", "ACTARMCD"):
        return
    arm_null = _null(ctx.df["ARMCD"]) | _null(ctx.df["ACTARMCD"])
    nrs_null = _null(ctx.df["ARMNRS"]) if ctx.has("ARMNRS") else pd.Series(True, index=ctx.df.index)
    missing = arm_null & nrs_null
    extra = ~arm_null & ~nrs_null
    if missing.any():
        yield ctx.finding(
            r,
            f"ARMNRS is null for {int(missing.sum())} subject(s) with a null arm code.",
            "ARMNRS",
            missing,
            ctx.df.loc[missing, "USUBJID"] if ctx.has("USUBJID") else (),
        )
    if extra.any():
        yield ctx.finding(
            r, f"ARMNRS is populated for {int(extra.sum())} subject(s) with both arm codes.", "ARMNRS", extra
        )


@rule(
    "DM-004",
    ERROR,
    SDTM,
    "DTHFL and DTHDTC are inconsistent.",
    "DTHFL is 'Y' when the subject died; a populated DTHDTC requires DTHFL = 'Y'.",
    datasets=("DM",),
)
def dm_death(r: Rule, ctx: Context) -> Iterator[Finding]:
    if ctx.has("DTHFL", "DTHDTC"):
        mask = ~_null(ctx.df["DTHDTC"]) & (ctx.df["DTHFL"] != "Y")
        if mask.any():
            yield ctx.finding(
                r, f"DTHDTC is populated but DTHFL is not 'Y' for {int(mask.sum())} subject(s).", "DTHFL", mask
            )


# ========================================================================== AE
@rule(
    "AE-001",
    ERROR,
    SDTM,
    "Serious AE has no seriousness criterion.",
    "When AESER = 'Y', at least one seriousness criterion (AESDTH, AESLIFE, AESHOSP, AESDISAB, AESCONG, "
    "AESMIE, ...) should be 'Y'.",
    datasets=("AE",),
)
def ae_serious_criteria(r: Rule, ctx: Context) -> Iterator[Finding]:
    crit = [c for c in SERIOUS_CRITERIA if c in ctx.df.columns]
    if not ctx.has("AESER") or not crit:
        return
    any_y = (ctx.df[crit] == "Y").any(axis=1)
    mask = (ctx.df["AESER"] == "Y") & ~any_y
    if mask.any():
        yield ctx.finding(r, f"{int(mask.sum())} serious AE(s) have no criterion flagged 'Y'.", "AESER", mask)
    mask = (ctx.df["AESER"] == "N") & any_y
    if mask.any():
        yield ctx.finding(
            r, f"{int(mask.sum())} non-serious AE(s) have a seriousness criterion flagged 'Y'.", "AESER", mask
        )


@rule(
    "AE-002",
    ERROR,
    SDTM,
    "AESDTH and AEOUT are inconsistent.",
    "An AE that results in death (AESDTH = 'Y') must have AEOUT = 'FATAL', and vice versa.",
    datasets=("AE",),
)
def ae_death_outcome(r: Rule, ctx: Context) -> Iterator[Finding]:
    if ctx.has("AESDTH", "AEOUT"):
        mask = (ctx.df["AESDTH"] == "Y") != (ctx.df["AEOUT"] == "FATAL")
        if mask.any():
            yield ctx.finding(
                r,
                f"{int(mask.sum())} record(s) have inconsistent AESDTH/AEOUT.",
                "AEOUT",
                mask,
                ctx.df.loc[mask, "AESDTH"] + "/" + ctx.df.loc[mask, "AEOUT"],
            )


# ==================================================================== Findings
@rule(
    "FND-001",
    ERROR,
    SDTM,
    "Result and completion status are inconsistent.",
    "When --STAT = 'NOT DONE' the result must be null; a null --ORRES should be explained by --STAT.",
    datasets=("Findings",),
)
def findings_status(r: Rule, ctx: Context) -> Iterator[Finding]:
    res, stat = f"{ctx.prefix}ORRES", f"{ctx.prefix}STAT"
    if not ctx.has(res):
        return
    st = ctx.df[stat] if ctx.has(stat) else pd.Series("", index=ctx.df.index)
    both = ~_null(ctx.df[res]) & (st == "NOT DONE")
    neither = _null(ctx.df[res]) & (st != "NOT DONE")
    if both.any():
        yield ctx.finding(r, f"{int(both.sum())} record(s) have a result and {stat} = 'NOT DONE'.", stat, both)
    if neither.any():
        yield ctx.finding(r, f"{int(neither.sum())} record(s) have no result and no 'NOT DONE' status.", res, neither)


@rule(
    "FND-002",
    ERROR,
    SDTM,
    "--STRESN does not match a numeric --STRESC.",
    "When the standardized character result is numeric, --STRESN must hold the same value.",
    datasets=("Findings",),
)
def findings_stresn(r: Rule, ctx: Context) -> Iterator[Finding]:
    c, n = f"{ctx.prefix}STRESC", f"{ctx.prefix}STRESN"
    if ctx.has(c, n):
        cn, nn = to_numeric(ctx.df[c]), to_numeric(ctx.df[n])
        mask = cn.notna() & ((nn.isna()) | ((cn - nn).abs() > 1e-9))
        if mask.any():
            yield ctx.finding(
                r,
                f"{n} disagrees with numeric {c} in {int(mask.sum())} record(s).",
                n,
                mask,
                ctx.df.loc[mask, c] + " vs " + ctx.df.loc[mask, n].replace("", "<null>"),
            )


@rule(
    "FND-003",
    WARNING,
    SDTM,
    "--TEST does not match the CT decode for --TESTCD.",
    "--TESTCD and --TEST are paired codelists; each test code has exactly one test name.",
    datasets=("Findings",),
)
def findings_test_pair(r: Rule, ctx: Context) -> Iterator[Finding]:
    cd, nm = f"{ctx.prefix}TESTCD", f"{ctx.prefix}TEST"
    cl = library().get_codelist(cd)
    if cl is None or not ctx.has(cd, nm):
        return
    expected = ctx.df[cd].map(lambda x: cl.terms.get(x))
    mask = expected.notna() & (ctx.df[nm] != expected)
    if mask.any():
        yield ctx.finding(
            r,
            f"{int(mask.sum())} record(s) have a {nm} that does not match {cd}.",
            nm,
            mask,
            ctx.df.loc[mask, cd] + " -> " + ctx.df.loc[mask, nm],
        )


# ================================================================== ADaM
@rule(
    "ADAM-001",
    ERROR,
    ADAM,
    "Population flag is null or not Y/N.",
    "ADSL population flags (SAFFL, ITTFL, ...) must be 'Y' or 'N' for every subject; nulls are not allowed.",
    datasets=("ADSL",),
)
def adsl_population_flags(r: Rule, ctx: Context) -> Iterator[Finding]:
    for col in POPULATION_FLAGS:
        if ctx.has(col):
            mask = ~ctx.df[col].isin(["Y", "N"])
            if mask.any():
                msg = f"{col} is not Y/N for {int(mask.sum())} subject(s)."
                yield ctx.finding(r, msg, col, mask, ctx.df[col][mask])


@rule(
    "ADAM-002",
    ERROR,
    ADAM,
    "USUBJID is not unique in ADSL.",
    "ADSL has exactly one record per subject.",
    datasets=("ADSL",),
)
def adsl_one_per_subject(r: Rule, ctx: Context) -> Iterator[Finding]:
    if ctx.has("USUBJID"):
        mask = ctx.df.duplicated("USUBJID", keep=False)
        if mask.any():
            yield ctx.finding(
                r, f"{int(mask.sum())} records have a duplicated USUBJID.", "USUBJID", mask, ctx.df.loc[mask, "USUBJID"]
            )


@rule(
    "BDS-001",
    ERROR,
    ADAM,
    "PARAMCD and PARAM are not one-to-one.",
    "Each PARAMCD must map to exactly one PARAM and vice versa.",
    datasets=("BDS",),
)
def bds_param_map(r: Rule, ctx: Context) -> Iterator[Finding]:
    if not ctx.has("PARAMCD", "PARAM"):
        return
    pairs = ctx.df[["PARAMCD", "PARAM"]].drop_duplicates()
    for a, b in (("PARAMCD", "PARAM"), ("PARAM", "PARAMCD")):
        bad = pairs[a][pairs[a].duplicated(keep=False)].unique()
        if len(bad):
            mask = ctx.df[a].isin(bad)
            yield ctx.finding(r, f"{len(bad)} {a} value(s) map to more than one {b}.", a, mask, bad)


@rule(
    "BDS-002",
    ERROR,
    ADAM,
    "Both AVAL and AVALC are null.",
    "Every BDS record needs an analysis value in AVAL or AVALC.",
    datasets=("BDS",),
)
def bds_aval(r: Rule, ctx: Context) -> Iterator[Finding]:
    aval = _null(ctx.df["AVAL"]) if ctx.has("AVAL") else pd.Series(True, index=ctx.df.index)
    avalc = _null(ctx.df["AVALC"]) if ctx.has("AVALC") else pd.Series(True, index=ctx.df.index)
    mask = aval & avalc
    if mask.any():
        yield ctx.finding(r, f"{int(mask.sum())} record(s) have no analysis value.", "AVAL", mask)


@rule(
    "BDS-003",
    ERROR,
    ADAM,
    "CHG is not equal to AVAL - BASE.",
    "Change from baseline is defined as AVAL - BASE.",
    datasets=("BDS",),
)
def bds_chg(r: Rule, ctx: Context) -> Iterator[Finding]:
    if ctx.has("AVAL", "BASE", "CHG"):
        aval, base, chg = (to_numeric(ctx.df[c]) for c in ("AVAL", "BASE", "CHG"))
        mask = aval.notna() & base.notna() & chg.notna() & ((aval - base - chg).abs() > 1e-6)
        if mask.any():
            yield ctx.finding(r, f"CHG != AVAL - BASE in {int(mask.sum())} record(s).", "CHG", mask)


@rule(
    "BDS-004",
    ERROR,
    ADAM,
    "More than one baseline record per subject and parameter.",
    "ABLFL = 'Y' identifies a single baseline record per USUBJID, PARAMCD (and BASETYPE).",
    datasets=("BDS",),
)
def bds_single_baseline(r: Rule, ctx: Context) -> Iterator[Finding]:
    if ctx.has("USUBJID", "PARAMCD", "ABLFL"):
        keys = ["USUBJID", "PARAMCD"] + (["BASETYPE"] if ctx.has("BASETYPE") else [])
        base = ctx.df["ABLFL"] == "Y"
        mask = base & ctx.df[base].duplicated(keys, keep=False).reindex(ctx.df.index, fill_value=False)
        if mask.any():
            yield ctx.finding(
                r,
                f"{int(mask.sum())} baseline records share a subject/parameter.",
                "ABLFL",
                mask,
                ctx.df.loc[mask, "USUBJID"] + "/" + ctx.df.loc[mask, "PARAMCD"],
            )


@rule(
    "BDS-005",
    ERROR,
    ADAM,
    "PARAMCD value is not a valid parameter code.",
    "PARAMCD values are at most 8 characters, start with a letter or underscore, and contain only "
    "letters, digits and underscores.",
    datasets=("BDS",),
)
def bds_paramcd_format(r: Rule, ctx: Context) -> Iterator[Finding]:
    if ctx.has("PARAMCD"):
        s = ctx.df["PARAMCD"]
        mask = ~_null(s) & ~s.str.match(r"^[A-Za-z_][A-Za-z0-9_]{0,7}$")
        if mask.any():
            yield ctx.finding(r, f"{int(mask.sum())} invalid PARAMCD value(s).", "PARAMCD", mask, s[mask])


# ============================================================ cross-dataset
@rule(
    "XDS-001",
    ERROR,
    "Any",
    "Subject is not present in the subject-level dataset.",
    "Every USUBJID in SDTM must exist in DM; every USUBJID in an ADaM dataset must exist in ADSL "
    "(and ADSL subjects in DM).",
    cross_dataset=True,
)
def subjects_in_reference(r: Rule, ctx: Context) -> Iterator[Finding]:
    if not ctx.spec or not ctx.has("USUBJID") or ctx.spec.code == "DM":
        return
    is_adam_child = ctx.spec.standard == ADAM and ctx.spec.code != "ADSL"
    ref = _reference(ctx, "ADSL", "DM") if is_adam_child else _reference(ctx, "DM")
    if ref is None or "USUBJID" not in ref.df.columns:
        return
    mask = ~_null(ctx.df["USUBJID"]) & ~ctx.df["USUBJID"].isin(set(ref.df["USUBJID"]))
    if mask.any():
        yield ctx.finding(
            r,
            f"{int(mask.sum())} record(s) have a USUBJID not in {ref.name}.",
            "USUBJID",
            mask,
            ctx.df.loc[mask, "USUBJID"],
        )


@rule(
    "XDS-002",
    WARNING,
    SDTM,
    "Study day is inconsistent with the date and DM.RFSTDTC.",
    "--DY = (date - RFSTDTC) + 1 when on or after the reference start, otherwise (date - RFSTDTC).",
    cross_dataset=True,
)
def study_day_derivation(r: Rule, ctx: Context) -> Iterator[Finding]:
    dm = _reference(ctx, "DM")
    if dm is None or not ctx.has("USUBJID") or not {"USUBJID", "RFSTDTC"} <= set(dm.df.columns):
        return
    rfst = dict(zip(dm.df["USUBJID"], dm.df["RFSTDTC"].map(_parse_date), strict=True))
    p = ctx.prefix
    for dy, dtc in ((f"{p}DY", f"{p}DTC"), (f"{p}STDY", f"{p}STDTC"), (f"{p}ENDY", f"{p}ENDTC")):
        if not ctx.has(dy, dtc):
            continue

        def expected(row: pd.Series, dtc: str = dtc) -> float | None:
            d, ref = _parse_date(row[dtc]), rfst.get(row["USUBJID"])
            if d is None or ref is None:
                return None
            delta = (d - ref).days
            return delta + 1 if delta >= 0 else delta

        exp = ctx.df.apply(expected, axis=1).astype("float64")
        got = to_numeric(ctx.df[dy])
        mask = exp.notna() & got.notna() & (exp != got)
        if mask.any():
            vals = [f"{g:g} (expected {e:g})" for g, e in zip(got[mask], exp[mask], strict=True)]
            yield ctx.finding(
                r, f"{dy} disagrees with {dtc} and RFSTDTC in {int(mask.sum())} record(s).", dy, mask, vals
            )


@rule(
    "XDS-003",
    ERROR,
    ADAM,
    "ADSL demographics differ from DM.",
    "AGE, SEX and RACE in ADSL should be traceable to (and normally identical to) DM.",
    datasets=("ADSL",),
    cross_dataset=True,
)
def adsl_matches_dm(r: Rule, ctx: Context) -> Iterator[Finding]:
    dm = _reference(ctx, "DM")
    if dm is None or not ctx.has("USUBJID") or "USUBJID" not in dm.df.columns:
        return
    merged = ctx.df.reset_index().merge(dm.df, on="USUBJID", how="inner", suffixes=("", "_DM")).set_index("index")
    for col in ("AGE", "SEX", "RACE"):
        if col in merged.columns and f"{col}_DM" in merged.columns:
            diff = merged[col] != merged[f"{col}_DM"]
            mask = pd.Series(False, index=ctx.df.index)
            mask.loc[diff[diff].index] = True
            if mask.any():
                yield ctx.finding(
                    r,
                    f"{col} differs from DM for {int(mask.sum())} subject(s).",
                    col,
                    mask,
                    merged.loc[diff, "USUBJID"]
                    + ": "
                    + merged.loc[diff, col]
                    + " vs DM "
                    + merged.loc[diff, f"{col}_DM"],
                )


# ===================================================================== engine
def validate(ds: Dataset, study: dict[str, Dataset] | None = None, rule_ids: list[str] | None = None) -> dict[str, Any]:
    """Run every applicable rule against one dataset."""
    ctx = Context(ds=ds, spec=ds.spec, study=study or {})
    selected = [RULES[i] for i in rule_ids] if rule_ids else list(RULES.values())
    applicable = [r for r in selected if r.applies_to(ctx)]
    findings: list[Finding] = []
    for r in applicable:
        findings.extend(r.check(r, ctx))
    order = {ERROR: 0, WARNING: 1, NOTICE: 2}
    findings.sort(key=lambda f: (order[f.severity], f.rule_id, f.variable or ""))
    counts = {sev: sum(f.severity == sev for f in findings) for sev in order}
    return {
        "dataset": ds.name,
        "file": ds.path.name,
        "records": len(ds.df),
        "standard_spec": ctx.spec.summary() if ctx.spec else None,
        "rules_checked": len(applicable),
        "summary": counts,
        "conformant": counts[ERROR] == 0,
        "findings": [f.to_dict() for f in findings],
        **({} if ctx.spec else {"note": f"No standard spec found for '{ds.name}'; only generic checks ran."}),
    }


def validate_study(datasets: list[Dataset]) -> dict[str, Any]:
    """Validate several datasets together so cross-dataset rules can run."""
    study = {d.name: d for d in datasets}
    reports = [validate(d, study) for d in datasets]
    totals = {sev: sum(r["summary"][sev] for r in reports) for sev in (ERROR, WARNING, NOTICE)}
    return {
        "datasets": [r["dataset"] for r in reports],
        "summary": totals,
        "conformant": totals[ERROR] == 0,
        "reports": reports,
    }


def catalog(standard: str | None = None) -> list[dict[str, Any]]:
    std = standard.upper() if standard else None
    return [
        r.catalog_entry() for r in RULES.values() if std is None or r.standard == "Any" or r.standard.upper() == std
    ]
