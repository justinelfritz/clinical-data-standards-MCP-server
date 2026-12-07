# Clinical Standards MCP

A [Model Context Protocol](https://modelcontextprotocol.io) server that gives AI agents working knowledge of **CDISC clinical data standards** (SDTM, ADaM and controlled terminology) and a **conformance checker** for study datasets.

Connect it to Claude Code, Claude Desktop or any MCP client, and an agent can:

- **Answer standards questions.** "Which DM variables are required?", "What codelist does AESEV use, and is it extensible?"
- **Explore a study's data.** "How many subjects had a serious AE, and what were the outcomes?", "Summarize AGE by arm."
- **Check conformance.** "Validate this study and tell me what to fix first." The server runs 33 rules across SDTM and ADaM datasets, including cross-dataset checks such as AE subjects missing from DM, or ADSL demographics that disagree with DM.

```
Agent ──MCP──▶ clinical-standards server
                 ├─ standards library   SDTMIG 3.4 · ADaMIG 1.3 · CDISC CT (curated subset)
                 ├─ dataset layer       CSV / SAS XPT → profile · query · summarize
                 └─ rule engine         33 conformance rules → findings with sample rows/values
```

## What the server exposes

**Tools.** All are read-only and annotated that way, so clients can auto-approve them.

| Area | Tool | Purpose |
|---|---|---|
| Standards | `list_standards`, `list_domains` | What the server knows: domains, ADaM structures, codelists |
| | `get_domain_spec` | Variable-level spec: label, type, role, core (Req/Exp/Perm/Cond), codelist |
| | `get_variable` | One variable, with its codelist terms; accepts SDTM generics like `--STRESN` |
| | `search_standards` | Keyword search over names, labels and notes |
| | `get_codelist`, `check_controlled_terms` | CT lookup by short name or C-code; checks values, flags case mismatches and extensions |
| Data | `list_datasets`, `describe_dataset` | Inventory and profile: counts, nulls, distinct values, ranges, absent standard variables |
| | `query_dataset` | Exact-match filtering with column selection |
| | `summarize_variable` | Frequencies with distinct-subject counts, or numeric stats, optionally grouped |
| Validation | `list_validation_rules` | Rule catalog with severity, scope and rationale |
| | `validate_dataset`, `validate_study` | Findings with counts, sample rows and offending values |

**Resources:** `cdisc://spec/{domain}`, `cdisc://codelist/{name}`, `cdisc://rules`

**Prompt:** `conformance_review`, a guided workflow that validates a study and produces a prioritized fix list.

## Quick start

Requires Python 3.10+ and [uv](https://docs.astral.sh/uv/).

```bash
git clone https://github.com/<you>/ClinicalStandards-MCP.git
cd ClinicalStandards-MCP
uv sync
uv run python examples/demo_client.py   # scripted MCP session against the sample study
```

### Use with Claude Code

The repo includes a project-scoped [`.mcp.json`](.mcp.json), so opening the folder in Claude Code offers to enable the server, pointed at the bundled sample study. To add it for your own data from any directory:

```bash
claude mcp add clinical-standards \
  --env CLINICAL_DATA_DIR=/path/to/your/study \
  -- uv run --directory /path/to/ClinicalStandards-MCP clinical-standards-mcp
```

### Use with Claude Desktop

Add this to `claude_desktop_config.json`:

```json
{
  "mcpServers": {
    "clinical-standards": {
      "command": "uv",
      "args": ["run", "--directory", "/path/to/ClinicalStandards-MCP", "clinical-standards-mcp"],
      "env": { "CLINICAL_DATA_DIR": "/path/to/ClinicalStandards-MCP/examples/sample_study" }
    }
  }
}
```

Then try asking:

> Validate the study and give me a prioritized list of what to fix, citing the expected controlled terms.

> Which subjects had a serious adverse event? Do any of those records look inconsistent?

> What's the difference between LBORRES, LBSTRESC and LBSTRESN?

## The sample study

[`examples/sample_study/`](examples/sample_study) contains a small fictional study (`DEMO-01`, 8 subjects) with DM, AE, LB, ADSL and ADLB datasets. About 20 realistic issues were planted in it on purpose, for example:

| Dataset | Planted issue | Caught by |
|---|---|---|
| DM | `SEX = "Female"`, `RACE = "Asian"` (wrong case) | `CT-001` |
| DM | Screen failure with no `ARMNRS` | `DM-003` |
| AE | `AESER = "Y"` with no seriousness criterion | `AE-001` |
| AE | `AESDTH = "Y"` but `AEOUT` not `FATAL` | `AE-002` |
| AE | Subject `101-009` not in DM; duplicate `AESEQ`; `15/03/2024` date | `XDS-001`, `SDTM-002`, `SDTM-003` |
| LB | `LBSTRESN = 3.0` for `LBSTRESC = 30`; result recorded with `LBSTAT = NOT DONE` | `FND-002`, `FND-001` |
| ADSL | Null `SAFFL`; AGE differs from DM | `ADAM-001`, `XDS-003` |
| ADLB | Two baseline records; `CHG ≠ AVAL − BASE`; one PARAMCD with two PARAMs | `BDS-004`, `BDS-003`, `BDS-001` |

Output of `examples/demo_client.py` (excerpt):

```
### Errors by dataset
  ADLB  BDS-001   1 PARAMCD value(s) map to more than one PARAM.
  ADLB  BDS-004   2 baseline records share a subject/parameter.
  ADSL  XDS-003   AGE differs from DM for 1 subject(s).
  AE    AE-001    1 serious AE(s) have no criterion flagged 'Y'.
  AE    XDS-001   1 record(s) have a USUBJID not in DM.
  DM    CT-001    SEX has 1 value(s) not in non-extensible codelist SEX (C66731).
  LB    FND-002   LBSTRESN disagrees with numeric LBSTRESC in 1 record(s).
  ...
```

## Validation rules

Rule IDs belong to this project. The checks are modelled on the kinds of rules in the SDTMIG/ADaMIG conformance rules and CDISC CORE, but they are not a reproduction of any official rule set. "Applies to" is a dataset code or an SDTM class.

| ID | Severity | Standard | Applies to | Check |
|---|---|---|---|---|
| `VAR-001` | Error | Any | all | Required variable is missing from the dataset |
| `VAR-002` | Warning | SDTM | all | Expected variable is missing from the dataset |
| `VAR-003` | Error | Any | all | Required variable contains null values |
| `VAR-004` | Notice | SDTM | all | Variable is not defined for this domain (consider SUPP--) |
| `VAR-005` | Error | Any | all | Numeric variable contains non-numeric values |
| `VAR-006` | Error | Any | all | Variable name is not a valid SAS V5 transport name |
| `VAR-007` | Error | Any | all | Character value exceeds 200 characters |
| `CT-001` | Error / Warning | Any | all | Value not in codelist (Error if non-extensible, Warning if extensible) |
| `SDTM-001` | Error | SDTM | all | DOMAIN value does not match the domain code |
| `SDTM-002` | Error | SDTM | all | --SEQ is not unique within USUBJID |
| `SDTM-003` | Error | SDTM | all | --DTC value is not valid ISO 8601 (partial dates allowed) |
| `SDTM-004` | Error | SDTM | all | Start date/time is after end date/time |
| `SDTM-005` | Error | SDTM | all | Study day equals 0 |
| `SDTM-006` | Warning | SDTM | all | More than one STUDYID |
| `DM-001` | Error | SDTM | DM | USUBJID is not unique |
| `DM-002` | Error | SDTM | DM | AGE populated but AGEU null |
| `DM-003` | Error | SDTM | DM | ARMNRS inconsistent with ARMCD/ACTARMCD |
| `DM-004` | Error | SDTM | DM | DTHFL and DTHDTC inconsistent |
| `AE-001` | Error | SDTM | AE | Serious AE without a seriousness criterion (or vice versa) |
| `AE-002` | Error | SDTM | AE | AESDTH and AEOUT inconsistent |
| `FND-001` | Error | SDTM | Findings | Result and --STAT inconsistent |
| `FND-002` | Error | SDTM | Findings | --STRESN does not match numeric --STRESC |
| `FND-003` | Warning | SDTM | Findings | --TEST does not match CT decode of --TESTCD |
| `ADAM-001` | Error | ADaM | ADSL | Population flag null or not Y/N |
| `ADAM-002` | Error | ADaM | ADSL | USUBJID is not unique |
| `BDS-001` | Error | ADaM | BDS | PARAMCD and PARAM not one-to-one |
| `BDS-002` | Error | ADaM | BDS | Both AVAL and AVALC null |
| `BDS-003` | Error | ADaM | BDS | CHG ≠ AVAL − BASE |
| `BDS-004` | Error | ADaM | BDS | More than one baseline record per subject/parameter |
| `BDS-005` | Error | ADaM | BDS | Invalid PARAMCD value |
| `XDS-001` | Error | Any | all | USUBJID missing from DM (SDTM) or ADSL (ADaM) |
| `XDS-002` | Warning | SDTM | all | --DY inconsistent with the date and DM.RFSTDTC |
| `XDS-003` | Error | ADaM | ADSL | ADSL AGE/SEX/RACE differ from DM |

## Design notes

- **One source of truth for rules.** Each rule is a function registered with its ID, severity, scope and rationale. `list_validation_rules` reads that registry, so the catalog the agent sees always matches the code that runs.
- **Findings are written for agents.** Each finding is aggregated per rule and variable, with a count, sample row numbers and sample values. Validating a large dataset doesn't flood the model's context, and the model still has enough to explain each finding and propose a fix.
- **Values are kept as submitted.** Datasets load as strings, and an empty value means null. pandas would otherwise turn `NA`, a valid term in the NY codelist, into a missing value, and would reformat numbers.
- **Datasets are resolved by structure.** `ADLB`, `ADVS` and other BDS datasets are recognized by their `PARAMCD` column rather than by a hard-coded list of names.
- **File access is sandboxed.** Every dataset path is resolved inside `CLINICAL_DATA_DIR`, and paths outside it are rejected. Expected failures, such as an unknown variable or a missing file, come back as readable tool errors with suggestions, so the agent can recover.

## Project layout

```
src/clinical_standards_mcp/
  server.py        MCP tools, resources and prompt
  standards.py     SDTM/ADaM/CT lookup
  datasets.py      loading (CSV/XPT), path sandbox, profiling, querying
  validation.py    rule registry + engine
  data/            sdtmig.json, adamig.json, terminology.json
examples/
  sample_study/    fictional study with planted issues
  demo_client.py   scripted MCP session over stdio
tests/             unit tests + end-to-end tests through an in-process MCP client
```

## Development

```bash
uv run pytest          # 25 tests: rules, standards lookup, and MCP round-trips
uv run ruff check .
uv run ruff format --check .
```

To add a rule, write a function in `validation.py` and decorate it with `@rule(...)`. It then shows up in the catalog, in `validate_*` and in the resources.

## Scope and limitations

- The bundled metadata is a **curated, illustrative subset**: 7 SDTM domains (DM, AE, CM, EX, DS, LB, VS), 3 ADaM structures (ADSL, OCCDS/ADAE, BDS) and 26 codelists. It is not the complete standard. For submission work, use the official [CDISC Library](https://www.cdisc.org/cdisc-library) and a full controlled terminology package.
- MedDRA and WHODrug are licensed dictionaries and are not included. Variables coded to them are not value-checked.
- This is not a replacement for validated tools such as Pinnacle 21 or CDISC CORE.
- This project is not affiliated with or endorsed by CDISC.

## License

MIT
