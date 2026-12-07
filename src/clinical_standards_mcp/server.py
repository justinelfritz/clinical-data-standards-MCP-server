"""MCP server exposing CDISC SDTM/ADaM metadata, controlled terminology and conformance checks."""

from __future__ import annotations

import json
from collections.abc import Iterator
from contextlib import contextmanager
from typing import Annotated, Any

from mcp.server.mcpserver import MCPServer
from mcp.server.mcpserver.exceptions import ResourceNotFoundError, ToolError
from mcp.types import ToolAnnotations
from pydantic import Field

from . import datasets as data
from . import validation
from .standards import EXTERNAL_DICTIONARIES, library

INSTRUCTIONS = """\
Tools for CDISC clinical data standards.

- Standards questions ("what is AESER?", "which DM variables are required?"): use get_variable,
  get_domain_spec, search_standards, get_codelist and check_controlled_terms.
- Questions about a study's data: start with list_datasets, then describe_dataset, and answer with
  query_dataset / summarize_variable. Count subjects with USUBJID, not records.
- Conformance: validate_study checks all datasets together (enables cross-dataset rules such as
  subjects missing from DM); validate_dataset checks one. Explain findings with list_validation_rules.

Bundled metadata is a curated subset of SDTMIG 3.4, ADaMIG 1.3 and CDISC CT for demonstration;
say so when a question needs the full, authoritative standard.
"""

mcp = MCPServer(name="clinical-standards", instructions=INSTRUCTIONS)
READ_ONLY = ToolAnnotations(read_only_hint=True, destructive_hint=False, idempotent_hint=True, open_world_hint=False)


@contextmanager
def tool_errors() -> Iterator[None]:
    """Turn anticipated failures into tool errors the model can read and recover from."""
    try:
        yield
    except (data.DatasetError, ValueError, KeyError) as exc:
        raise ToolError(str(exc).strip("'\"")) from exc


# ================================================================== standards
@mcp.tool(annotations=READ_ONLY)
def list_standards() -> dict[str, Any]:
    """List the standards, dataset structures and codelists this server knows about."""
    lib = library()
    return {
        "standards": [
            {
                "standard": "SDTM",
                "implementation_guide": "SDTMIG v3.4",
                "domains": [s.code for s in lib.list_specs("SDTM")],
            },
            {
                "standard": "ADaM",
                "implementation_guide": "ADaMIG v1.3 (OCCDS v1.1)",
                "datasets": [s.code for s in lib.list_specs("ADaM")],
            },
        ],
        "codelists": sorted(lib.codelists),
        "external_dictionaries": EXTERNAL_DICTIONARIES,
        "notices": lib.notices,
    }


@mcp.tool(annotations=READ_ONLY)
def list_domains(
    standard: Annotated[str | None, Field(description="'SDTM' or 'ADaM'; omit for both")] = None,
) -> list[dict[str, Any]]:
    """List SDTM domains and ADaM dataset structures with their class and record structure."""
    with tool_errors():
        return [s.summary() for s in library().list_specs(standard)]


@mcp.tool(annotations=READ_ONLY)
def get_domain_spec(
    domain: Annotated[str, Field(description="Domain or dataset code, e.g. 'AE', 'DM', 'ADSL', 'BDS', or 'ADLB'")],
    core: Annotated[str | None, Field(description="Filter by core status: 'Req', 'Exp', 'Perm' or 'Cond'")] = None,
) -> dict[str, Any]:
    """Get the full variable-level specification for an SDTM domain or ADaM dataset:
    names, labels, types, roles, core status (Req/Exp/Perm/Cond) and codelists."""
    lib = library()
    spec = lib.get_spec(domain) or lib.resolve_spec(domain, ["PARAMCD"])
    if spec is None:
        raise ToolError(f"Unknown domain '{domain}'. Available: {', '.join(lib.specs)}")
    return spec.to_dict(core)


@mcp.tool(annotations=READ_ONLY)
def get_variable(
    variable: Annotated[str, Field(description="Variable name, e.g. 'AESER', or SDTM generic form like '--STRESN'")],
    domain: Annotated[str | None, Field(description="Restrict to one domain/dataset, e.g. 'LB'")] = None,
) -> dict[str, Any]:
    """Look up a variable's standard metadata, including its codelist terms when it has one."""
    lib = library()
    hits = lib.find_variable(variable, domain)
    if not hits:
        suggestions = [f"{h['dataset']}.{h['name']}" for h in lib.search(variable.strip("-"), limit=8)]
        hint = f"; similar: {', '.join(suggestions)}" if suggestions else "."
        raise ToolError(f"No variable '{variable}' found{hint}")
    for h in hits:
        cl = lib.get_codelist(h["codelist"]) if h.get("codelist") else None
        if cl:
            h["codelist_detail"] = cl.to_dict()
        elif h.get("codelist") in EXTERNAL_DICTIONARIES:
            h["codelist_detail"] = {"external_dictionary": EXTERNAL_DICTIONARIES[h["codelist"]]}
    return {"matches": hits}


@mcp.tool(annotations=READ_ONLY)
def search_standards(
    query: Annotated[str, Field(description="Text to find in variable names, labels and notes, e.g. 'baseline'")],
    limit: Annotated[int, Field(ge=1, le=100)] = 25,
) -> list[dict[str, Any]]:
    """Search SDTM and ADaM variable metadata by keyword."""
    return library().search(query, limit)


@mcp.tool(annotations=READ_ONLY)
def get_codelist(
    codelist: Annotated[str, Field(description="Codelist short name (e.g. 'SEX', 'NY'), NCI C-code, or name")],
) -> dict[str, Any]:
    """Get a controlled terminology codelist with its terms and extensibility."""
    cl = library().get_codelist(codelist)
    if cl is None:
        raise ToolError(f"Unknown codelist '{codelist}'. Available: {', '.join(sorted(library().codelists))}")
    return cl.to_dict()


@mcp.tool(annotations=READ_ONLY)
def check_controlled_terms(
    codelist: Annotated[str, Field(description="Codelist short name or C-code")],
    values: Annotated[list[str], Field(description="Values to check against the codelist")],
) -> dict[str, Any]:
    """Check whether values conform to a codelist, flagging case mismatches and sponsor extensions."""
    lib = library()
    cl = lib.get_codelist(codelist)
    if cl is None:
        raise ToolError(f"Unknown codelist '{codelist}'.")
    return lib.check_terms(cl, values)


# =================================================================== datasets
@mcp.tool(annotations=READ_ONLY)
def list_datasets(
    directory: Annotated[str, Field(description="Directory relative to the data root")] = ".",
) -> dict[str, Any]:
    """List the CSV/XPT datasets available in a directory under the configured data root."""
    with tool_errors():
        files = data.list_dataset_files(directory)
        out = []
        for f in files:
            try:
                ds = data.load_dataset(str(f))
                spec = ds.spec
                out.append(
                    {
                        "file": f.name,
                        "dataset": ds.name,
                        "records": len(ds.df),
                        "standard": spec.standard if spec else None,
                    }
                )
            except data.DatasetError as exc:
                out.append({"file": f.name, "error": str(exc)})
        return {"data_root": str(data.data_root()), "directory": directory, "datasets": out}


@mcp.tool(annotations=READ_ONLY)
def describe_dataset(
    path: Annotated[str, Field(description="Dataset file path relative to the data root, e.g. 'ae.csv'")],
) -> dict[str, Any]:
    """Profile a dataset: record and subject counts, and for each variable its population, distinct
    values, numeric range, and standard metadata. Also lists standard Req/Exp variables that are absent."""
    with tool_errors():
        return data.describe(data.load_dataset(path))


@mcp.tool(annotations=READ_ONLY)
def query_dataset(
    path: Annotated[str, Field(description="Dataset file path relative to the data root")],
    filters: Annotated[
        dict[str, str | list[str]] | None,
        Field(description="Exact-match filters, e.g. {'AESER': 'Y'} or {'SEX': ['F', 'U']}"),
    ] = None,
    columns: Annotated[list[str] | None, Field(description="Variables to return; omit for all")] = None,
    limit: Annotated[int, Field(ge=1, le=200)] = 25,
) -> dict[str, Any]:
    """Return records from a dataset matching exact-value filters."""
    with tool_errors():
        return data.query(data.load_dataset(path), filters, columns, limit)


@mcp.tool(annotations=READ_ONLY)
def summarize_variable(
    path: Annotated[str, Field(description="Dataset file path relative to the data root")],
    variable: Annotated[str, Field(description="Variable to summarize, e.g. 'AEDECOD' or 'AGE'")],
    by: Annotated[str | None, Field(description="Optional grouping variable, e.g. 'ARM' or 'AESEV'")] = None,
) -> dict[str, Any]:
    """Summarize a variable: frequencies (with distinct subject counts) for character data, or
    n/mean/std/min/median/max for numeric data. Optionally grouped by another variable."""
    with tool_errors():
        return data.summarize(data.load_dataset(path), variable, by)


# ================================================================= validation
@mcp.tool(annotations=READ_ONLY)
def list_validation_rules(
    standard: Annotated[str | None, Field(description="'SDTM' or 'ADaM'; omit for all")] = None,
) -> list[dict[str, Any]]:
    """List the conformance rules this server checks, with severity, scope and rationale."""
    return validation.catalog(standard)


@mcp.tool(annotations=READ_ONLY)
def validate_dataset(
    path: Annotated[str, Field(description="Dataset file path relative to the data root")],
    rule_ids: Annotated[list[str] | None, Field(description="Only run these rules, e.g. ['CT-001']")] = None,
) -> dict[str, Any]:
    """Check one dataset for conformance. Cross-dataset rules (e.g. subjects must exist in DM) use the
    other datasets in the same directory automatically."""
    with tool_errors():
        ds = data.load_dataset(path)
        if rule_ids:
            unknown = [r for r in rule_ids if r not in validation.RULES]
            if unknown:
                raise ToolError(f"Unknown rule id(s): {', '.join(unknown)}")
        siblings = {d.name: d for d in _load_dir(ds.path.parent)}
        siblings[ds.name] = ds
        return validation.validate(ds, siblings, rule_ids)


@mcp.tool(annotations=READ_ONLY)
def validate_study(
    directory: Annotated[str, Field(description="Directory of study datasets relative to the data root")] = ".",
    include_findings: Annotated[bool, Field(description="Include individual findings, not just counts")] = True,
) -> dict[str, Any]:
    """Validate every dataset in a directory together, including cross-dataset consistency checks."""
    with tool_errors():
        result = validation.validate_study(_load_dir(data.resolve_path(directory)))
        if not include_findings:
            for r in result["reports"]:
                r.pop("findings")
        return result


def _load_dir(directory: Any) -> list[data.Dataset]:
    loaded = []
    for f in data.list_dataset_files(str(directory)):
        try:
            loaded.append(data.load_dataset(str(f)))
        except data.DatasetError:
            continue
    return loaded


# ================================================================== resources
@mcp.resource(
    "cdisc://spec/{domain}",
    mime_type="application/json",
    description="Variable-level specification for an SDTM domain or ADaM dataset",
)
def spec_resource(domain: str) -> str:
    spec = library().get_spec(domain)
    if spec is None:
        raise ResourceNotFoundError(f"Unknown domain '{domain}'")
    return json.dumps(spec.to_dict(), indent=2)


@mcp.resource("cdisc://codelist/{name}", mime_type="application/json", description="Controlled terminology codelist")
def codelist_resource(name: str) -> str:
    cl = library().get_codelist(name)
    if cl is None:
        raise ResourceNotFoundError(f"Unknown codelist '{name}'")
    return json.dumps(cl.to_dict(), indent=2)


@mcp.resource("cdisc://rules", mime_type="application/json", description="Catalog of conformance rules")
def rules_resource() -> str:
    return json.dumps(validation.catalog(), indent=2)


# ==================================================================== prompts
@mcp.prompt(title="Study conformance review")
def conformance_review(directory: str = ".") -> str:
    """Review a study's SDTM/ADaM datasets for conformance and summarize the issues."""
    return (
        f"Review the clinical study datasets in '{directory}' for CDISC conformance.\n"
        "1. Call list_datasets, then validate_study on the directory.\n"
        "2. Group findings by severity. For each Error, explain the rule (list_validation_rules), name the "
        "affected subjects or records, and propose the specific data or mapping fix.\n"
        "3. Use get_variable / get_codelist to cite the expected metadata or terms.\n"
        "4. Finish with a short, prioritized fix list. Note that the bundled standards are a curated subset."
    )


def main() -> None:
    mcp.run()


if __name__ == "__main__":
    main()
