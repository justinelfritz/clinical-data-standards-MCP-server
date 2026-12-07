"""Drive the server over stdio the way an agent would, and print each step.

    uv run python examples/demo_client.py

No API key needed: this script plays the agent's role with a fixed sequence of tool calls.
"""

from __future__ import annotations

import asyncio
import json
import os
import sys
from pathlib import Path

from mcp import Client, StdioServerParameters

SAMPLE_STUDY = Path(__file__).resolve().parent / "sample_study"


def show(title: str, result, keys: tuple[str, ...] = ()) -> dict:
    print(f"\n### {title}")
    if result.is_error:
        print("  [tool error]", result.content[0].text)
        return {}
    data = result.structured_content
    if isinstance(data, dict) and set(data) == {"result"}:
        data = data["result"]
    if data is None:
        data = json.loads(result.content[0].text)
    shown = {k: data[k] for k in keys} if keys else data
    text = json.dumps(shown, indent=2)
    print(text if len(text) < 1500 else text[:1500] + "\n  ...")
    return data


async def main() -> None:
    server = StdioServerParameters(
        command=sys.executable,
        args=["-m", "clinical_standards_mcp.server"],
        env={**os.environ, "CLINICAL_DATA_DIR": str(SAMPLE_STUDY)},
    )
    async with Client(server) as client:
        tools = (await client.list_tools()).tools
        print(f"Connected. {len(tools)} tools: {', '.join(t.name for t in tools)}")

        # 1. A standards question.
        show(
            "What is AESER, and what values can it take?", await client.call_tool("get_variable", {"variable": "AESER"})
        )

        # 2. A question about the study data.
        show(
            "Which subjects had a serious adverse event?",
            await client.call_tool(
                "query_dataset",
                {"path": "ae.csv", "filters": {"AESER": "Y"}, "columns": ["USUBJID", "AEDECOD", "AESEV", "AEOUT"]},
            ),
        )

        show(
            "AE preferred terms, with subject counts",
            await client.call_tool("summarize_variable", {"path": "ae.csv", "variable": "AEDECOD"}),
        )

        # 3. A terminology check.
        show(
            "Are 'Female' and 'F' valid SEX values?",
            await client.call_tool("check_controlled_terms", {"codelist": "SEX", "values": ["F", "Female"]}),
        )

        # 4. Conformance across the whole study.
        report = show(
            "Study conformance summary",
            await client.call_tool("validate_study", {"include_findings": False}),
            keys=("datasets", "summary", "conformant"),
        )
        full = await client.call_tool("validate_study", {})
        data = full.structured_content or json.loads(full.content[0].text)
        print("\n### Errors by dataset")
        for r in data["reports"]:
            for f in r["findings"]:
                if f["severity"] == "Error":
                    print(f"  {r['dataset']:5} {f['rule_id']:9} {f['message']}")
        print(f"\nConformant: {report.get('conformant')}")


if __name__ == "__main__":
    asyncio.run(main())
