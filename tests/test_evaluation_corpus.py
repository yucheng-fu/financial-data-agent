from __future__ import annotations

from pathlib import Path

import pytest
from pydantic import ValidationError

from financial_data_agent.evaluation.corpus import Corpus, load_corpus
from financial_data_agent.evaluation.dataset import CorpusViolationError, Question, validate_against_corpus

CORPUS_TOML = """
reporting_year = 2019
quarters = [1, 2]

[groups]
technology = ["aapl", "MSFT"]
other_sectors = ["JPM"]
"""


def question(ticker: str, year: int, quarter: int) -> Question:
    return Question.model_validate(
        {
            "id": f"{ticker}-{year}q{quarter}",
            "question": "q",
            "answer": "a",
            "answer_type": "text",
            "tier": "closed",
            "source": "sql",
            "expected_filings": [{"ticker": ticker, "reporting_year": year, "reporting_quarter": quarter}],
        }
    )


def test_load_corpus_normalises_tickers_and_lists_every_slot(tmp_path: Path) -> None:
    path = tmp_path / "corpus.toml"
    path.write_text(CORPUS_TOML, encoding="utf-8")

    loaded = load_corpus(path)

    assert loaded.corpus.tickers == ["AAPL", "MSFT", "JPM"]
    assert len(loaded.corpus.slots()) == 6
    assert ("MSFT", 2019, 2) in loaded.corpus.slots()
    assert len(loaded.sha256) == 64


@pytest.mark.parametrize(
    "fields",
    [
        {"quarters": [1, 5]},
        {"quarters": []},
        {"quarters": [1, 1]},
        {"groups": {"a": ["AAPL"], "b": ["aapl"]}},
        {"groups": {"a": []}},
        {"groups": {"a": ["AA PL"]}},
        {"groups": {"a": ["X'; DROP TABLE companies; --"]}},
        {"reporting_year": 1900},
    ],
)
def test_corpus_rejects_invalid_values(fields: dict[str, object]) -> None:
    valid = {"reporting_year": 2019, "quarters": [1], "groups": {"technology": ["AAPL"]}}

    with pytest.raises(ValidationError):
        Corpus.model_validate({**valid, **fields})


def test_validate_against_corpus_names_questions_outside_the_corpus(tmp_path: Path) -> None:
    path = tmp_path / "corpus.toml"
    path.write_text(CORPUS_TOML, encoding="utf-8")
    corpus = load_corpus(path).corpus

    validate_against_corpus([question("AAPL", 2019, 1)], corpus)
    with pytest.raises(CorpusViolationError) as error:
        validate_against_corpus(
            [question("AAPL", 2019, 1), question("NVDA", 2019, 1), question("AAPL", 2020, 1)], corpus
        )
    assert "NVDA-2019q1" in str(error.value) and "AAPL-2020q1" in str(error.value)
    assert "AAPL-2019q1" not in str(error.value)
    with pytest.raises(CorpusViolationError, match="AAPL-2019q3"):
        validate_against_corpus([question("AAPL", 2019, 3)], corpus)
