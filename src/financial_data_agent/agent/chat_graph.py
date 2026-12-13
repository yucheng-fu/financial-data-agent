from __future__ import annotations

from collections.abc import Callable, Collection, Sequence
from functools import partial
from typing import Any

from langchain_core.language_models import BaseChatModel
from langchain_core.messages import BaseMessage, SystemMessage
from langchain_core.runnables import Runnable
from langgraph.graph import START, MessagesState, StateGraph
from langgraph.graph.state import CompiledStateGraph
from langgraph.prebuilt import ToolNode, tools_condition

from financial_data_agent.agent.schema import build_schema_prompt

PROMPT_INTRO = "You answer questions about S&P 500 companies and their SEC filings; never invent numbers.\nTools:\n"

TOOL_GUIDES: dict[str, str] = {
    "query_database": """\
- query_database: exact lookups of stored metrics, e.g. one company's revenue in one period.
  Always select c.ticker, d.reporting_year, d.reporting_quarter and d.period_type for each metric row;
  the API uses them to cite the filing, so do not repeat them in your answer unless asked.""",
    "table_rag": """\
- table_rag: questions that need filing text or several steps, e.g. comparisons or explanations.
  It is slow, so call it at most once per question and pass the whole question.""",
    "naive_rag": """\
- naive_rag: questions answered from the text of the filings.
  Call it at most once per question and pass the whole question.""",
    "list_available_filings": "- list_available_filings: which filings are stored.",
    "acquire_filing": """\
- acquire_filing: download a filing that is not stored. Use it only when a result says the filing is missing,
  at most once per period, and then repeat the earlier tool call.""",
    "get_fourth_quarter": (
        "- get_fourth_quarter: single-quarter figures of a derived fiscal Q4, "
        "only for change or Q4 questions (see the notes)."
    ),
}

TWO_ROW_RULE = (
    "If a plain value question returns only a 10-K row, follow the two-row rule in the notes below: run the two-row\n"
    "query next"
)
ACQUIRE_TWO_ROW = (
    " If the earlier 10-Q is not in the result, call\n"
    "acquire_filing once for the calendar quarter before the 10-K's slot (Q1 of year Y: ask for Q4 of Y-1), "
    "then repeat\n"
    "the two-row query."
)
PROMPT_OUTRO = """\
The database holds only the filings imported so far, so a result covering few companies or periods is expected.
Answer as soon as a result gives you the data you need, and say which companies and periods it covers.
Do not re-run a call to double-check it."""
SCHEMA_LEAD = " Write PostgreSQL against this schema:\n\n"


def build_system_prompt(tool_names: Collection[str], schema: str) -> str:
    """Compose the system prompt, describing only the tools the model can call.

    The two-row rule and the schema go only to a model that can write SQL; without `query_database` they
    describe work it has no tool to do.

    Args:
        tool_names: Names of the tools bound to the model.
        schema: The database schema and notes, as built by `build_schema_prompt`.

    Returns:
        The system prompt text.
    """
    guides = "\n".join(guide for name, guide in TOOL_GUIDES.items() if name in tool_names)
    skipped = [name for name in ("list_available_filings", "table_rag") if name in tool_names]
    skip_clause = f", without {' or '.join(skipped)}" if skipped else ""
    acquire = ACQUIRE_TWO_ROW if "acquire_filing" in tool_names else ""
    writes_sql = "query_database" in tool_names
    two_row = f"{TWO_ROW_RULE}{skip_clause}.{acquire}\n" if writes_sql else ""
    sql = f"{SCHEMA_LEAD}{schema}" if writes_sql else ""
    return f"{PROMPT_INTRO}{guides}\n{two_row}{PROMPT_OUTRO}{sql}"


def call_model(
    state: MessagesState,
    model: Runnable[Sequence[BaseMessage], BaseMessage],
    system_prompt: str,
) -> dict[str, list[BaseMessage]]:
    """Ask the tool-bound chat model for the next message.

    The system prompt comes first so that providers can cache it across calls.

    Args:
        state: The conversation so far.
        model: The chat model with the tools bound.
        system_prompt: The system prompt, built once per graph.

    Returns:
        The model's reply, appended to the conversation by the graph.
    """
    return {"messages": [model.invoke([SystemMessage(system_prompt), *state["messages"]])]}


def build_chat_graph(chat_model: BaseChatModel, tools: Sequence[Callable[..., Any]]) -> CompiledStateGraph:
    """Compile the agent loop: the model calls tools until it can answer.

    Args:
        chat_model: The chat model that drives the conversation.
        tools: Functions the model may call.

    Returns:
        The compiled graph, to be invoked with a `recursion_limit`.
    """
    system_prompt = build_system_prompt({tool.__name__ for tool in tools}, build_schema_prompt())
    graph = StateGraph(MessagesState)
    graph.add_node(
        "agent",
        partial(call_model, model=chat_model.bind_tools(tools), system_prompt=system_prompt),
    )
    graph.add_node("tools", ToolNode(tools))  # Add node for tool calling
    graph.add_edge(START, "agent")
    graph.add_conditional_edges("agent", tools_condition)
    graph.add_edge("tools", "agent")
    return graph.compile()
