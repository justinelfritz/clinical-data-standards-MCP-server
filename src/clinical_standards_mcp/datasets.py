"""Loading, profiling and querying study datasets (CSV or SAS XPORT).

All values are loaded as strings, the way they appear in a submission dataset, and an
empty string means null. This keeps legitimate values such as "NA" (a valid NY term)
from being turned into missing values by pandas.
"""

from __future__ import annotations

import os
from dataclasses import dataclass
from functools import lru_cache
from pathlib import Path
from typing import Any

import pandas as pd

from .standards import DatasetSpec, library

SUPPORTED_SUFFIXES = {".csv", ".xpt"}
DATA_DIR_ENV = "CLINICAL_DATA_DIR"


class DatasetError(Exception):
    """A dataset could not be found, read or queried."""


@dataclass(frozen=True)
class Dataset:
    name: str  # upper-case dataset name, e.g. "DM" or "ADSL"
    path: Path
    df: pd.DataFrame

    @property
    def spec(self) -> DatasetSpec | None:
        return library().resolve_spec(self.name, list(self.df.columns))


# --------------------------------------------------------------------------- paths
def data_root() -> Path:
    """Directory that dataset paths are resolved against and confined to."""
    return Path(os.environ.get(DATA_DIR_ENV) or os.getcwd()).expanduser().resolve()


def resolve_path(path: str) -> Path:
    root = data_root()
    p = Path(path).expanduser()
    p = (p if p.is_absolute() else root / p).resolve()
    if p != root and root not in p.parents:
        raise DatasetError(f"Path '{path}' is outside the data directory {root} (set {DATA_DIR_ENV} to change it).")
    return p


def list_dataset_files(directory: str = ".") -> list[Path]:
    d = resolve_path(directory)
    if not d.is_dir():
        raise DatasetError(f"'{directory}' is not a directory.")
    return sorted(p for p in d.iterdir() if p.suffix.lower() in SUPPORTED_SUFFIXES)


# ------------------------------------------------------------------------- loading
def load_dataset(path: str) -> Dataset:
    p = resolve_path(path)
    if not p.is_file():
        raise DatasetError(f"Dataset '{path}' not found.")
    if p.suffix.lower() not in SUPPORTED_SUFFIXES:
        raise DatasetError(f"Unsupported file type '{p.suffix}'. Use .csv or .xpt.")
    df = _read(str(p), p.stat().st_mtime_ns)
    return Dataset(name=_infer_name(p, df), path=p, df=df)


@lru_cache(maxsize=32)
def _read(path: str, _mtime: int) -> pd.DataFrame:
    try:
        if path.lower().endswith(".csv"):
            df = pd.read_csv(path, dtype=str, keep_default_na=False, na_values=[], encoding="utf-8-sig")
        else:
            df = _stringify(pd.read_sas(path, format="xport", encoding="utf-8"))
    except Exception as exc:  # noqa: BLE001 - surface any parser error to the caller
        raise DatasetError(f"Could not read '{Path(path).name}': {exc}") from exc
    df.columns = [str(c).strip().upper() for c in df.columns]
    return df.apply(lambda s: s.str.strip())


def _stringify(df: pd.DataFrame) -> pd.DataFrame:
    out = pd.DataFrame(index=df.index)
    for col in df.columns:
        s = df[col]
        if pd.api.types.is_numeric_dtype(s):
            out[col] = s.map(lambda x: "" if pd.isna(x) else (str(int(x)) if float(x).is_integer() else repr(float(x))))
        else:
            out[col] = s.fillna("").astype(str)
    return out


def _infer_name(path: Path, df: pd.DataFrame) -> str:
    stem = path.stem.upper()
    if library().resolve_spec(stem, list(df.columns)) or stem.startswith("AD"):
        return stem
    if "DOMAIN" in df.columns:
        domains = df["DOMAIN"].loc[df["DOMAIN"] != ""].unique()
        if len(domains) == 1:
            return str(domains[0]).upper()
    return stem


# ---------------------------------------------------------------------- helpers
def is_null(s: pd.Series) -> pd.Series:
    return s.isna() | (s.astype(str).str.strip() == "")


def to_numeric(s: pd.Series) -> pd.Series:
    return pd.to_numeric(s.where(~is_null(s)), errors="coerce")


def _jsonable(x: Any) -> Any:
    if isinstance(x, float):
        return round(x, 4)
    return x.item() if hasattr(x, "item") else x


# -------------------------------------------------------------------- profiling
def describe(ds: Dataset, top_n: int = 8) -> dict[str, Any]:
    df, spec = ds.df, ds.spec
    variables = []
    for col in df.columns:
        s = df[col]
        nulls = int(is_null(s).sum())
        present = s[~is_null(s)]
        info: dict[str, Any] = {
            "name": col,
            "populated": len(present),
            "null": nulls,
            "distinct": int(present.nunique()),
        }
        nums = to_numeric(present)
        if len(present) and nums.notna().all():
            info.update(min=_jsonable(nums.min()), max=_jsonable(nums.max()))
        elif 0 < info["distinct"] <= top_n:
            info["values"] = {k: int(v) for k, v in present.value_counts().items()}
        meta = spec.variable(col) if spec else None
        if meta:
            info.update(label=meta["label"], core=meta["core"], codelist=meta.get("codelist"))
        else:
            info["in_standard"] = False
        variables.append(info)

    result: dict[str, Any] = {
        "dataset": ds.name,
        "file": ds.path.name,
        "records": len(df),
        "standard_spec": spec.summary() if spec else None,
        "variables": variables,
    }
    if "USUBJID" in df.columns:
        result["subjects"] = int(df.loc[~is_null(df["USUBJID"]), "USUBJID"].nunique())
    if spec:
        missing = [v for v in spec.names() if v not in df.columns and spec.variable(v)["core"] in ("Req", "Exp")]
        result["standard_variables_absent"] = missing
    return result


def query(
    ds: Dataset,
    filters: dict[str, str | list[str]] | None = None,
    columns: list[str] | None = None,
    limit: int = 25,
) -> dict[str, Any]:
    df = ds.df
    mask = pd.Series(True, index=df.index)
    for col, wanted in (filters or {}).items():
        col = col.upper()
        _require_column(ds, col)
        values = wanted if isinstance(wanted, list) else [wanted]
        mask &= df[col].isin([str(v) for v in values])
    cols = [c.upper() for c in columns] if columns else list(df.columns)
    for c in cols:
        _require_column(ds, c)
    hits = df.loc[mask, cols]
    limit = max(1, min(limit, 200))
    return {
        "dataset": ds.name,
        "matched": len(hits),
        "returned": min(len(hits), limit),
        "rows": hits.head(limit).to_dict(orient="records"),
    }


def summarize(ds: Dataset, variable: str, by: str | None = None, top_n: int = 30) -> dict[str, Any]:
    df = ds.df
    var = variable.upper()
    _require_column(ds, var)
    groups = [("ALL", df)]
    if by:
        by = by.upper()
        _require_column(ds, by)
        groups = [(str(k), g) for k, g in df.groupby(by, sort=True)]

    out: dict[str, Any] = {"dataset": ds.name, "variable": var, "by": by, "groups": {}}
    for key, g in groups:
        s = g[var]
        present = s[~is_null(s)]
        nums = to_numeric(present)
        entry: dict[str, Any] = {"n": len(present), "null": int(is_null(s).sum())}
        if len(present) and nums.notna().all():
            d = nums.describe()
            entry.update({k: _jsonable(d[k]) for k in ("mean", "std", "min", "50%", "max") if pd.notna(d[k])})
            if "50%" in entry:
                entry["median"] = entry.pop("50%")
        else:
            counts = present.value_counts().head(top_n)
            entry["frequencies"] = {k: int(v) for k, v in counts.items()}
            if "USUBJID" in g.columns and var != "USUBJID":
                subj = g.loc[~is_null(s)].groupby(var)["USUBJID"].nunique()
                entry["subjects_per_value"] = {k: int(subj[k]) for k in counts.index}
        out["groups"][key] = entry
    return out


def _require_column(ds: Dataset, col: str) -> None:
    if col not in ds.df.columns:
        raise DatasetError(f"Variable '{col}' is not in {ds.name}. Available: {', '.join(ds.df.columns)}")
