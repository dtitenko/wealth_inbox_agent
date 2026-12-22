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


# shortcut: money as float, graded with tolerance; switch to Decimal at the ledger boundary (Phase 2).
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
