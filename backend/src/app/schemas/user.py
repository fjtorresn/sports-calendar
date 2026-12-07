from datetime import datetime

from pydantic import BaseModel, ConfigDict, Field, model_validator

from app.schemas.catalog import (
    CompetitionResponse,
    CompetitorResponse,
    EventKindResponse,
    NationResponse,
    ORMModel,
    SportResponse,
)


class UserResponse(ORMModel):
    id: int
    email: str
    timezone: str
    created_at: datetime


class UserUpdate(BaseModel):
    timezone: str | None = Field(default=None, examples=["America/Santiago"])


class IcalResponse(BaseModel):
    url: str


class SubscriptionCreate(BaseModel):
    """Filters combined with AND. Ids come from the catalog endpoints.

    A competition or a competitor is required; ``sport_id`` only narrows them. Following by
    nation exists in the model but isn't offered until a sport needs it (design.md §4.3).
    """

    model_config = ConfigDict(extra="forbid")

    sport_id: int | None = None
    competition_id: int | None = None
    competitor_id: int | None = None
    event_kind_ids: list[int] = Field(default_factory=list, description="Empty means every kind")

    @model_validator(mode="after")
    def competition_or_competitor(self) -> "SubscriptionCreate":
        # Also enforced by the service and the database; this gives the client a clear 422 early.
        if not (self.competition_id or self.competitor_id):
            raise ValueError("Set competition_id or competitor_id; a sport alone is too broad")
        return self


class SubscriptionResponse(ORMModel):
    id: int
    sport: SportResponse | None
    competition: CompetitionResponse | None
    competitor: CompetitorResponse | None
    nation: NationResponse | None
    event_kinds: list[EventKindResponse]
    created_at: datetime
