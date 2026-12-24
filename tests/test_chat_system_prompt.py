from __future__ import annotations

from financial_data_agent.agent.chat_graph import build_system_prompt

ALL_TOOLS = {"query_database", "table_rag", "list_available_filings", "acquire_filing", "get_fourth_quarter"}


def test_system_prompt_for_every_production_tool_names_each_tool() -> None:
    prompt = build_system_prompt(ALL_TOOLS, "SCHEMA")

    for tool in ALL_TOOLS:
        assert f"- {tool}:" in prompt
    assert "call get_fourth_quarter for that slot next, without list_available_filings or table_rag." in prompt
    assert prompt.endswith("SCHEMA")


def test_system_prompt_for_sql_only_omits_tools_that_are_not_bound() -> None:
    prompt = build_system_prompt({"query_database", "get_fourth_quarter"}, "SCHEMA")

    assert "- query_database:" in prompt
    for tool in ("table_rag", "list_available_filings", "acquire_filing", "naive_rag"):
        assert tool not in prompt


def test_system_prompt_for_naive_rag_describes_only_that_text_tool() -> None:
    prompt = build_system_prompt({"naive_rag"}, "SCHEMA")

    assert "- naive_rag:" in prompt
    assert "table_rag" not in prompt


def test_system_prompt_without_a_sql_tool_omits_the_schema_and_the_fourth_quarter_rule() -> None:
    prompt = build_system_prompt({"naive_rag"}, "SCHEMA")

    assert "get_fourth_quarter" not in prompt
    assert "SCHEMA" not in prompt
    assert "Write PostgreSQL" not in prompt
    assert prompt.endswith("Do not re-run a call to double-check it.")


def test_system_prompt_keeps_the_generic_guidance_for_every_arm() -> None:
    guidance = "Do not re-run a call to double-check it."

    assert guidance in build_system_prompt({"naive_rag"}, "SCHEMA")
    assert guidance in build_system_prompt({"query_database", "get_fourth_quarter"}, "SCHEMA")
