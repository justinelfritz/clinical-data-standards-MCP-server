"""Lookup layer over the bundled CDISC metadata (SDTMIG, ADaMIG, controlled terminology)."""

from __future__ import annotations

import json
from dataclasses import dataclass
from functools import lru_cache
from importlib import resources
from typing import Any

SDTM = "SDTM"
ADAM = "ADaM"


@dataclass(frozen=True)
class DatasetSpec:
    """Standard metadata for one SDTM domain or ADaM dataset structure."""

    standard: str  # "SDTM" or "ADaM"
    version: str
    code: str  # e.g. "DM", "ADSL", "BDS"
    label: str
    cls: str
    structure: str
    keys: tuple[str, ...]
    variables: tuple[dict[str, Any], ...]

    def variable(self, name: str) -> dict[str, Any] | None:
        name = name.upper()
        return next((v for v in self.variables if v["name"] == name), None)

    def names(self, core: str | None = None) -> list[str]:
        return [v["name"] for v in self.variables if core is None or v["core"] == core]

    def summary(self) -> dict[str, Any]:
        return {
            "standard": f"{self.standard} ({'SDTMIG' if self.standard == SDTM else 'ADaMIG'} v{self.version})",
            "code": self.code,
            "label": self.label,
            "class": self.cls,
            "structure": self.structure,
        }

    def to_dict(self, core: str | None = None) -> dict[str, Any]:
        return {
            **self.summary(),
            "keys": list(self.keys),
            "variables": [v for v in self.variables if core is None or v["core"] == core],
        }


@dataclass(frozen=True)
class Codelist:
    short_name: str
    code: str
    name: str
    extensible: bool
    terms: dict[str, str | None]  # submission value -> decode (if known)
    external: bool = False

    def to_dict(self) -> dict[str, Any]:
        return {
            "short_name": self.short_name,
            "code": self.code,
            "name": self.name,
            "extensible": self.extensible,
            "external_dictionary": self.external,
            "terms": [{"value": k, "decode": v} if v else {"value": k} for k, v in self.terms.items()],
        }


# Codelists referenced by variables but maintained outside CDISC CT.
EXTERNAL_DICTIONARIES = {
    "MedDRA": "Medical Dictionary for Regulatory Activities (licensed; not bundled)",
    "WHODrug": "WHO Drug Global dictionary (licensed; not bundled)",
}


def _load(name: str) -> dict[str, Any]:
    return json.loads(resources.files("clinical_standards_mcp.data").joinpath(name).read_text("utf-8"))


class StandardsLibrary:
    """In-memory index over the bundled standards metadata."""

    def __init__(self) -> None:
        self.notices: dict[str, str] = {}
        self.specs: dict[str, DatasetSpec] = {}
        for standard, filename in ((SDTM, "sdtmig.json"), (ADAM, "adamig.json")):
            raw = _load(filename)
            self.notices[standard] = raw["notice"]
            for code, d in raw["domains"].items():
                self.specs[code] = DatasetSpec(
                    standard=standard,
                    version=raw["version"],
                    code=code,
                    label=d["label"],
                    cls=d["class"],
                    structure=d["structure"],
                    keys=tuple(d["keys"]),
                    variables=tuple(d["variables"]),
                )
        ct = _load("terminology.json")
        self.notices["CT"] = ct["notice"]
        self.codelists: dict[str, Codelist] = {}
        for short, c in ct["codelists"].items():
            terms = c["terms"]
            terms = dict(terms) if isinstance(terms, dict) else {t: None for t in terms}
            self.codelists[short] = Codelist(
                short_name=short,
                code=c["code"],
                name=c["name"],
                extensible=c["extensible"],
                terms=terms,
                external=c.get("external", False),
            )

    # ------------------------------------------------------------------ datasets
    def list_specs(self, standard: str | None = None) -> list[DatasetSpec]:
        std = _normalize_standard(standard) if standard else None
        return [s for s in self.specs.values() if std is None or s.standard == std]

    def get_spec(self, code: str) -> DatasetSpec | None:
        return self.specs.get(code.upper())

    def resolve_spec(self, dataset_name: str, columns: list[str] | None = None) -> DatasetSpec | None:
        """Map a dataset name (e.g. "dm", "ADLB") to the spec that governs it.

        ADaM datasets other than ADSL/ADAE are mapped by structure: anything with a
        PARAMCD column is BDS; other AD* datasets with a --TERM/--TRT topic look like OCCDS.
        """
        name = dataset_name.upper()
        if name in self.specs:
            return self.specs[name]
        cols = {c.upper() for c in (columns or [])}
        if name.startswith("AD"):
            if "PARAMCD" in cols:
                return self.specs["BDS"]
            if "AEDECOD" in cols:
                return self.specs["ADAE"]
        return None

    # ----------------------------------------------------------------- variables
    def find_variable(self, name: str, domain: str | None = None) -> list[dict[str, Any]]:
        """Find a variable by exact name. Accepts SDTM generic names such as "--SEV"."""
        name = name.upper().strip()
        specs = [self.get_spec(domain)] if domain else list(self.specs.values())
        hits: list[dict[str, Any]] = []
        for spec in specs:
            if spec is None:
                continue
            for v in spec.variables:
                generic = spec.standard == SDTM and name.startswith("--")
                if v["name"] == name or (generic and v["name"] == spec.code + name[2:]):
                    hits.append({"dataset": spec.code, "standard": spec.standard, **v})
        return hits

    def search(self, query: str, limit: int = 25) -> list[dict[str, Any]]:
        """Case-insensitive search over variable names, labels and notes."""
        q = query.lower().strip()
        results = []
        for spec in self.specs.values():
            for v in spec.variables:
                hay = " ".join([v["name"], v["label"], v.get("notes", "")]).lower()
                if q in hay:
                    score = 0 if v["name"].lower() == q else 1 if v["name"].lower().startswith(q) else 2
                    results.append((score, spec.code, v))
        results.sort(key=lambda r: (r[0], r[1], r[2]["name"]))
        return [
            {"dataset": code, "name": v["name"], "label": v["label"], "core": v["core"], "type": v["type"]}
            for _, code, v in results[:limit]
        ]

    # --------------------------------------------------------------- terminology
    def get_codelist(self, key: str) -> Codelist | None:
        key = key.strip()
        if key.upper() in self.codelists:
            return self.codelists[key.upper()]
        return next(
            (c for c in self.codelists.values() if c.code.upper() == key.upper() or c.name.lower() == key.lower()),
            None,
        )

    def check_terms(self, codelist: Codelist, values: list[str]) -> dict[str, Any]:
        valid, invalid = [], []
        upper_terms = {t.upper(): t for t in codelist.terms}
        for value in values:
            if value in codelist.terms:
                valid.append(value)
                continue
            entry: dict[str, Any] = {"value": value}
            if value.upper() in upper_terms:
                entry["suggestion"] = upper_terms[value.upper()]
                entry["reason"] = "case mismatch: CT submission values are case-sensitive"
            elif codelist.extensible:
                entry["reason"] = "not in codelist; allowed only as a sponsor extension (document it in Define-XML)"
            else:
                entry["reason"] = "not in non-extensible codelist"
            invalid.append(entry)
        return {
            "codelist": codelist.short_name,
            "code": codelist.code,
            "extensible": codelist.extensible,
            "valid": valid,
            "invalid": invalid,
            "conformant": not invalid,
        }


def _normalize_standard(standard: str) -> str:
    s = standard.strip().upper()
    if s.startswith("SDTM"):
        return SDTM
    if s.startswith("ADAM"):
        return ADAM
    raise ValueError(f"Unknown standard '{standard}'. Use 'SDTM' or 'ADaM'.")


@lru_cache(maxsize=1)
def library() -> StandardsLibrary:
    return StandardsLibrary()
