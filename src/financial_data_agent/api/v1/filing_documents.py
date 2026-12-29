from __future__ import annotations

from typing import Annotated

from fastapi import APIRouter, Depends, HTTPException, Response
from fastapi.responses import RedirectResponse
from sqlalchemy.orm import Session

from financial_data_agent.db.database import get_session
from financial_data_agent.services.filing_document import (
    CompanyNotFoundError,
    FilingDocumentService,
    FilingNotFoundError,
)

router = APIRouter(tags=["Filing documents"])


@router.get(
    "/filings/{ticker}/{reporting_year}/{reporting_quarter}/{period_type}",
    summary="Open the stored markdown of a filing",
)
def open_filing_document(
    ticker: str,
    reporting_year: int,
    reporting_quarter: int,
    period_type: str,
    session: Annotated[Session, Depends(get_session)],
) -> Response:
    """Open the markdown a cited filing was stored as, so answers can be checked against it.

    Args:
        ticker: Ticker symbol of the company.
        reporting_year: Calendar year the filing was reported in.
        reporting_quarter: Calendar quarter the filing was reported in, from 1 to 4.
        period_type: "quarterly" for a 10-Q or "annual" for a 10-K.
        session: Database session dependency.

    Returns:
        A redirect to the filing's public URL, or its markdown as plain text when storage has none.

    Raises:
        HTTPException: 404 if the company or the filing is not stored.
    """
    try:
        document = FilingDocumentService(session).open(ticker, reporting_year, reporting_quarter, period_type)
    except (CompanyNotFoundError, FilingNotFoundError) as error:
        raise HTTPException(status_code=404, detail=str(error)) from None
    if document.url is not None:
        return RedirectResponse(document.url, status_code=307)
    return Response(content=document.content, media_type="text/plain; charset=utf-8")
