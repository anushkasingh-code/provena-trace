from datetime import datetime
from uuid import UUID

from pydantic import BaseModel, Field


class JobCreate(BaseModel):
    claim_text: str = Field(min_length=5, max_length=500)


class JobOut(BaseModel):
    id: UUID
    claim_text: str
    status: str
    verdict: str | None
    verdict_rule: str | None
    created_at: datetime
