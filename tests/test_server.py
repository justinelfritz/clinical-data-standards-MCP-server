"""End-to-end tests through a real MCP client connected in-process."""

import json

import pytest
from mcp import Client

from clinical_standards_mcp.server import mcp

pytestmark = pytest.mark.anyio


def payload(result):
    assert not result.is_error, result.content
    if result.structured_content is not None:
        sc = result.structured_content
        return sc.get("result", sc) if isinstance(sc, dict) and set(sc) == {"result"} else sc
    return json.loads(result.content[0].text)


async def test_tools_are_listed_and_read_only():
    async with Client(mcp) as client:
        tools = (await client.list_tools()).tools
    names = {t.name for t in tools}
    assert {"get_variable", "describe_dataset", "validate_study", "check_controlled_terms"} <= names
    assert all(t.annotations and t.annotations.read_only_hint for t in tools)


async def test_get_variable_includes_codelist_terms():
    async with Client(mcp) as client:
        data = payload(await client.call_tool("get_variable", {"variable": "AESEV"}))
    match = data["matches"][0]
    assert match["codelist"] == "AESEV"
    assert [t["value"] for t in match["codelist_detail"]["terms"]] == ["MILD", "MODERATE", "SEVERE"]


async def test_unknown_variable_is_a_readable_tool_error():
    async with Client(mcp) as client:
        result = await client.call_tool("get_variable", {"variable": "AESEVX"})
    assert result.is_error
    assert "AESEV" in result.content[0].text  # suggests the near match


async def test_answer_a_data_question():
    """'How many subjects had a serious adverse event?'"""
    async with Client(mcp) as client:
        data = payload(await client.call_tool("summarize_variable", {"path": "ae.csv", "variable": "AESER"}))
    assert data["groups"]["ALL"]["subjects_per_value"]["Y"] == 2


async def test_query_with_filters():
    async with Client(mcp) as client:
        data = payload(
            await client.call_tool(
                "query_dataset", {"path": "dm.csv", "filters": {"ARMCD": "PBO"}, "columns": ["USUBJID", "SEX"]}
            )
        )
    assert data["matched"] == 3
    assert set(data["rows"][0]) == {"USUBJID", "SEX"}


async def test_validate_dataset_uses_sibling_datasets():
    async with Client(mcp) as client:
        data = payload(await client.call_tool("validate_dataset", {"path": "ae.csv", "rule_ids": ["XDS-001"]}))
    assert [f["sample_values"] for f in data["findings"]] == [["DEMO-01-101-009"]]


async def test_path_escape_is_rejected():
    async with Client(mcp) as client:
        result = await client.call_tool("describe_dataset", {"path": "../../README.md"})
    assert result.is_error and "outside the data directory" in result.content[0].text


async def test_resources_and_prompt():
    async with Client(mcp) as client:
        templates = (await client.list_resource_templates()).resource_templates
        assert {t.uri_template for t in templates} >= {"cdisc://spec/{domain}", "cdisc://codelist/{name}"}
        res = await client.read_resource("cdisc://codelist/NY")
        assert json.loads(res.contents[0].text)["code"] == "C66742"
        prompt = await client.get_prompt("conformance_review", {"directory": "."})
        assert "validate_study" in prompt.messages[0].content.text
