from __future__ import annotations

import hashlib
import re
import tomllib
from dataclasses import dataclass
from pathlib import Path

from pydantic import BaseModel, ConfigDict, field_validator, model_validator

QUARTERS = (1, 2, 3, 4)
TICKER_PATTERN = re.compile(r"^[A-Z0-9.\-]{1,10}$")


class Corpus(BaseModel):
    """The filings an evaluation is allowed to ask about: named tickers, one reporting year, some quarters.

    Years and quarters are the calendar period the filings were reported in. Groups name sets of companies
    that broad questions compare, e.g. "technology".
    """

    model_config = ConfigDict(extra="forbid", frozen=True)

    reporting_year: int
    quarters: list[int]
    groups: dict[str, list[str]]

    @field_validator("quarters")
    @classmethod
    def quarters_are_valid(cls, value: list[int]) -> list[int]:
        """Require distinct calendar quarters.

        Args:
            value: The configured quarters.

        Returns:
            The same quarters.

        Raises:
            ValueError: If the list is empty, repeats a quarter or holds a number outside 1 to 4.
        """
        if not value or len(set(value)) != len(value) or any(quarter not in QUARTERS for quarter in value):
            raise ValueError("quarters must be a non-empty list of distinct numbers from 1 to 4")
        return value

    @field_validator("groups")
    @classmethod
    def groups_are_valid(cls, value: dict[str, list[str]]) -> dict[str, list[str]]:
        """Upper-case the tickers and require non-empty groups without repeated tickers.

        Args:
            value: The configured groups.

        Returns:
            The groups with upper-case tickers.

        Raises:
            ValueError: If there are no groups, a group is empty, a ticker is malformed or appears twice.
        """
        groups = {name: [ticker.strip().upper() for ticker in tickers] for name, tickers in value.items()}
        if not groups or any(not tickers for tickers in groups.values()):
            raise ValueError("groups must be a non-empty table of non-empty ticker lists")
        every = [ticker for tickers in groups.values() for ticker in tickers]
        invalid = [ticker for ticker in every if TICKER_PATTERN.match(ticker) is None]
        if invalid:
            raise ValueError(f"not valid tickers: {', '.join(invalid)}")
        repeated = sorted({ticker for ticker in every if every.count(ticker) > 1})
        if repeated:
            raise ValueError(f"tickers listed more than once: {', '.join(repeated)}")
        return groups

    @model_validator(mode="after")
    def year_is_plausible(self) -> Corpus:
        """Reject a reporting year that cannot hold SEC filings.

        Returns:
            The corpus.

        Raises:
            ValueError: If the year is before 1993, when EDGAR filing began.
        """
        if self.reporting_year < 1993:
            raise ValueError("reporting_year must be 1993 or later")
        return self

    @property
    def tickers(self) -> list[str]:
        """List every ticker of the corpus.

        Returns:
            The tickers in group order.
        """
        return [ticker for tickers in self.groups.values() for ticker in tickers]

    def slots(self) -> list[tuple[str, int, int]]:
        """List every (ticker, reporting year, reporting quarter) the corpus covers.

        Returns:
            The slots, ticker by ticker.
        """
        return [(ticker, self.reporting_year, quarter) for ticker in self.tickers for quarter in self.quarters]

    def covers(self, ticker: str, reporting_year: int, reporting_quarter: int) -> bool:
        """Tell whether a filing slot belongs to the corpus.

        Args:
            ticker: Ticker symbol.
            reporting_year: Calendar year the filing was reported in.
            reporting_quarter: Calendar quarter the filing was reported in.

        Returns:
            Whether the corpus names the ticker, year and quarter.
        """
        return (
            ticker.upper() in self.tickers
            and reporting_year == self.reporting_year
            and reporting_quarter in self.quarters
        )


@dataclass(frozen=True, slots=True)
class LoadedCorpus:
    """A corpus and a hash of its file, so runs over different corpora are not compared."""

    corpus: Corpus
    sha256: str


def load_corpus(path: Path) -> LoadedCorpus:
    """Read and validate a corpus file.

    Args:
        path: Path of the TOML file.

    Returns:
        The corpus and the SHA-256 of the file.
    """
    raw = path.read_bytes()
    return LoadedCorpus(Corpus.model_validate(tomllib.loads(raw.decode("utf-8"))), hashlib.sha256(raw).hexdigest())
