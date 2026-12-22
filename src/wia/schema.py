"""Typed extraction target. Shared by the generator (truth), the extractor (LLM output) and graders."""

from datetime import date
from enum import StrEnum

from pydantic import BaseModel, Field


class Provider(StrEnum):
    degiro = "degiro"
    ing = "ing"


class DocType(StrEnum):
    broker_statement = "broker_statement"
    bank_statement = "bank_statement"


# shortcut: money as float, graded with tolerance; switch to Decimal at the ledger boundary (Phase 3).
class Holding(BaseModel):
    isin: str = Field(description="12-character ISIN")
    name: str
    quantity: float
    price: float = Field(description="Price per unit in the holding's currency")
    value: float = Field(description="Position value in the holding's currency")
    currency: str = Field(description="ISO 4217 code")


class Statement(BaseModel):
    provider: Provider
    doc_type: DocType
    account_id: str
    currency: str = Field(description="Account base currency, ISO 4217 code")
    period_start: date
    period_end: date
    holdings: list[Holding] = Field(description="Empty for bank statements")
    cash: float = Field(description="Closing cash balance in base currency")
    fees: float = Field(description="Total fees charged in the period, positive number, 0 if none")
    total: float | None = Field(
        description="Stated total account value in base currency. For a bank statement this is the stated "
        "closing balance. Null if the document does not print it; never calculate it"
    )


class Source(BaseModel):
    field: str = Field(
        description="provider, account_id, period_start, period_end, cash, fees or total; for a holding, its ISIN"
    )
    page: int = Field(description="Page number, the first page is 1")
    quote: str = Field(description="The printed text holding the value, copied exactly. For a holding, its whole row")


class FxRate(BaseModel):
    currency: str = Field(description="ISO 4217 code")
    rate: float = Field(description="Printed value of 1 unit in the account base currency")


class Extraction(Statement):
    """What the pipeline asks for: the graded statement plus what validation needs to check it."""

    sources: list[Source]
    fx_rates: list[FxRate] = Field(description="Exchange rates printed in the document, empty if none")
