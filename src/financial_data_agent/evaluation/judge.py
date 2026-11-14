from __future__ import annotations

import json
from collections.abc import Sequence
from typing import Literal

from langchain_core.language_models import BaseChatModel
from langchain_core.messages import HumanMessage, SystemMessage
from pydantic import BaseModel, Field, ValidationError

from financial_data_agent.agent.tablerag.parsing import BARE_JSON_PATTERN, FENCED_JSON_PATTERN
from financial_data_agent.evaluation.dataset import Question
from financial_data_agent.services.chat import ChatStep

JUDGE_PROMPT = """\
You grade an answer to a question about SEC filings of S&P 500 companies.
Compare the answer with the reference and judge only whether it is correct and supported by the tool outputs.
Ignore style, length and formatting. Numbers match when they agree after unit conversion and rounding.
{criteria}
Reply with one JSON object and nothing else:
{{"verdict": 1 or 0, "score": integer 0-5 or null, "reasoning": "one or two sentences"}}
verdict is 1 when the answer is correct, otherwise 0. score rates how fully the answer meets the reference
(5 = fully, 0 = not at all)."""

NUMERIC_CRITERIA = "The reference is the correct answer."
RUBRIC_CRITERIA = "The reference is a rubric: the answer is correct when it satisfies every point of the rubric."
TOOL_OUTPUT_CHARS = 2000


class JudgeParseError(Exception):
    """Raised when the judge's reply is not the expected JSON verdict."""


class JudgeVerdict(BaseModel):
    """The judge's decision on one answer."""

    verdict: Literal[0, 1]
    score: int | None = Field(default=None, ge=0, le=5)
    reasoning: str


def parse_verdict(text: str) -> JudgeVerdict:
    """Extract the verdict from the judge's reply.

    Args:
        text: The judge's reply, with the JSON bare or in a fenced block.

    Returns:
        The parsed verdict.

    Raises:
        JudgeParseError: If no JSON object is found or it is not a valid verdict.
    """
    match = FENCED_JSON_PATTERN.search(text) or BARE_JSON_PATTERN.search(text)
    if match is None:
        raise JudgeParseError(f"No JSON object in judge reply: {text!r}")
    try:
        return JudgeVerdict.model_validate(json.loads(match.group(1)))
    except (json.JSONDecodeError, ValidationError) as error:
        raise JudgeParseError(str(error)) from error


class Judge:
    """Grades answers with a chat model that is pinned independently of the model under test."""

    def __init__(self, chat_model: BaseChatModel) -> None:
        """Initialize the judge.

        Args:
            chat_model: The judge model.
        """
        self.chat_model = chat_model

    def judge(self, question: Question, answer: str, steps: Sequence[ChatStep]) -> JudgeVerdict:
        """Grade one answer.

        Args:
            question: The gold question; its rubric is used when it has one, otherwise its gold answer.
            answer: The model's answer.
            steps: The tool calls behind the answer, shown to the judge as evidence.

        Returns:
            The verdict.

        Raises:
            JudgeParseError: If the judge does not reply with a valid verdict.
        """
        criteria = RUBRIC_CRITERIA if question.rubric else NUMERIC_CRITERIA
        reference = question.rubric or question.answer
        evidence = "\n".join(f"- {step.tool}({step.arguments}): {step.result[:TOOL_OUTPUT_CHARS]}" for step in steps)
        reply = self.chat_model.invoke(
            [
                SystemMessage(JUDGE_PROMPT.format(criteria=criteria)),
                HumanMessage(
                    f"Question: {question.question}\nReference: {reference}\n"
                    f"Tool outputs:\n{evidence or '(none)'}\nAnswer: {answer}"
                ),
            ]
        )
        return parse_verdict(reply.text)
