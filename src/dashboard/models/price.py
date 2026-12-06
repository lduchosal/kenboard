"""Model price models (ken #1261): a manual entry of the price table.

USD per million tokens, ``None`` for a bucket whose price is unknown (a usage row with
tokens there then stays unpriced instead of being valued at 0).
"""

from datetime import date
from decimal import Decimal
from typing import Annotated, Self

from pydantic import BaseModel, ConfigDict, Field, model_validator

from dashboard.models.usage import MODEL_MAX_LEN, PROVIDER_MAX_LEN

_IDENTIFIER = r"^[^<>\s/][^<>/]*$"
# DECIMAL(14,6): at most 8 digits before the point.
Rate = Annotated[Decimal | None, Field(ge=0, lt=10**8, decimal_places=6)]


class PriceManual(BaseModel):
    """``POST /api/v1/prices``: an admin's price, valid from ``valid_from`` on."""

    model_config = ConfigDict(extra="forbid")

    provider: str = Field(
        ..., min_length=1, max_length=PROVIDER_MAX_LEN, pattern=_IDENTIFIER
    )
    model: str = Field(..., min_length=1, max_length=MODEL_MAX_LEN, pattern=_IDENTIFIER)
    valid_from: date
    input_per_mtok: Rate = None
    output_per_mtok: Rate = None
    cache_read_per_mtok: Rate = None
    cache_write_per_mtok: Rate = None
    cache_write_1h_per_mtok: Rate = None

    @model_validator(mode="after")
    def _some_price(self) -> Self:
        """Refuse an entry that prices nothing."""
        if self.input_per_mtok is None is self.output_per_mtok:
            msg = "input_per_mtok or output_per_mtok is required"
            raise ValueError(msg)
        return self
