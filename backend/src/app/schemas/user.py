from datetime import datetime

from pydantic import BaseModel, Field, model_validator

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
    """Filters combined with AND; at least one is required. Ids come from the catalog endpoints."""

    sport_id: int | None = None
    competition_id: int | None = None
    competitor_id: int | None = None
    nation_id: int | None = None
    event_kind_ids: list[int] = Field(default_factory=list, description="Empty means every kind")

    @model_validator(mode="after")
    def at_least_one_filter(self) -> "SubscriptionCreate":
        # Also enforced by the service and the database; this gives the client a clear 422 early.
        if not (self.sport_id or self.competition_id or self.competitor_id or self.nation_id):
            raise ValueError("Set at least one of sport_id, competition_id, competitor_id or nation_id")
        return self


class SubscriptionResponse(ORMModel):
    id: int
    sport: SportResponse | None
    competition: CompetitionResponse | None
    competitor: CompetitorResponse | None
    nation: NationResponse | None
    event_kinds: list[EventKindResponse]
    created_at: datetime
