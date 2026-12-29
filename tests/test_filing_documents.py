from __future__ import annotations

from types import SimpleNamespace

import pytest
from fastapi.testclient import TestClient

from financial_data_agent.api.main import app
from financial_data_agent.services import filing_document

BLOB_NAME = "ticker=NVDA/year=2024/quarter=Q2/NVDA_2024_Q2_quarterly.md"
URL = "/api/v1/filings/NVDA/2024/2/quarterly"


class FakeCompanyRepository:
    def __init__(self, session: object) -> None:
        self.session = session

    def get_by_ticker(self, ticker: str) -> object | None:
        return SimpleNamespace(id=7) if ticker == "NVDA" else None


class FakeDocumentRepository:
    def __init__(self, session: object) -> None:
        self.session = session

    def list_by_period(self, company_id: int, reporting_year: int, reporting_quarter: int) -> list[object]:
        assert (company_id, reporting_year, reporting_quarter) == (7, 2024, 2)
        return [
            SimpleNamespace(period_type="annual", raw_document_path="ticker=NVDA/year=2024/quarter=Q2/annual.md"),
            SimpleNamespace(period_type="quarterly", raw_document_path=BLOB_NAME),
        ]


class FakeStorage:
    def __init__(self, files: dict[str, str], base_url: str | None = None) -> None:
        self.files = files
        self.base_url = base_url

    def public_url(self, blob_name: str) -> str | None:
        return None if self.base_url is None else f"{self.base_url}/{blob_name}"

    def read_text(self, blob_name: str) -> str:
        if blob_name not in self.files:
            raise FileNotFoundError(f"{blob_name} was not found")
        return self.files[blob_name]


@pytest.fixture
def client(monkeypatch: pytest.MonkeyPatch) -> TestClient:
    monkeypatch.setattr(filing_document, "CompanyRepository", FakeCompanyRepository)
    monkeypatch.setattr(filing_document, "DocumentRepository", FakeDocumentRepository)
    return TestClient(app)


def test_open_filing_document_redirects_to_public_url_of_matching_period_type(
    client: TestClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(filing_document, "build_data_storage", lambda: FakeStorage({}, "https://cdn.test/filings"))

    response = client.get(URL, follow_redirects=False)

    assert response.status_code == 307
    assert response.headers["location"] == f"https://cdn.test/filings/{BLOB_NAME}"


def test_open_filing_document_serves_plain_text_inline_when_storage_has_no_public_url(
    client: TestClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(filing_document, "build_data_storage", lambda: FakeStorage({BLOB_NAME: "# NVDA 10-Q"}))

    response = client.get(URL)

    assert response.status_code == 200
    assert response.text == "# NVDA 10-Q"
    assert response.headers["content-type"] == "text/plain; charset=utf-8"
    assert "content-disposition" not in response.headers


def test_open_filing_document_returns_404_for_unknown_company(
    client: TestClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(filing_document, "build_data_storage", lambda: FakeStorage({}))

    response = client.get("/api/v1/filings/ZZZZ/2024/2/quarterly")

    assert response.status_code == 404


def test_open_filing_document_returns_404_when_stored_file_is_missing(
    client: TestClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(filing_document, "build_data_storage", lambda: FakeStorage({}))

    response = client.get(URL)

    assert response.status_code == 404
