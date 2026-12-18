import re
from typing import Annotated
from uuid import UUID

from pydantic import (
    AfterValidator,
    BaseModel,
    ConfigDict,
    EmailStr,
    Field,
    HttpUrl,
    StringConstraints,
    field_validator,
    model_validator,
)


class StrictModel(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)


class ServiceError(Exception):
    """A failure message safe for the customer. Never include raw provider errors."""


def public_url(url: HttpUrl) -> HttpUrl:
    host = (url.host or "").rstrip(".")
    if (
        url.username is not None
        or url.password is not None
        or not re.fullmatch(r"(?:[a-z0-9-]+\.)+[a-z][a-z0-9-]+", host)
        or host.endswith((".local", ".localhost", ".internal", ".lan"))
    ):
        raise ValueError("Use an HTTP(S) website with a public domain and no login.")
    return url


Website = Annotated[HttpUrl, AfterValidator(public_url)]
Name = Annotated[str, StringConstraints(min_length=1, max_length=100, pattern=r"^[^\x00-\x1f\x7f]+$")]


class Company(StrictModel):
    name: Name
    website: Website | None = None
    description: str | None = Field(default=None, min_length=3, max_length=600)

    @model_validator(mode="after")
    def has_details(self):
        if not self.website and not self.description:
            raise ValueError("Include a company website or short description.")
        return self


class Competitor(StrictModel):
    name: Name
    website: Website


class AnalysisRequest(StrictModel):
    company: Company
    competitors: list[Competitor] = Field(min_length=2, max_length=2)
    priorities: list[Name] = Field(default_factory=list, max_length=8)
    recipient: EmailStr

    @field_validator("recipient", mode="before")
    @classmethod
    def one_address(cls, value):
        if not isinstance(value, str) or re.search(r"[\x00-\x20<>,;]", value) or not value.isascii():
            raise ValueError("Supply one plain ASCII email address.")
        return value

    @model_validator(mode="after")
    def distinct_companies(self):
        if len({item.name.casefold() for item in self.subjects}) != 3:
            raise ValueError("Use three distinct company or product names.")
        return self

    @property
    def subjects(self):
        return [self.company, *self.competitors]


class Claim(StrictModel):
    analysis_id: UUID


class Hit(StrictModel):
    url: str = Field(max_length=2100)
    content: str = Field(max_length=2000)


class Search(StrictModel):
    index: int = Field(ge=0, le=5)
    failed: bool
    results: list[Hit] = Field(max_length=4)


class Evidence(Claim):
    searches: list[Search] = Field(min_length=6, max_length=6)

    @model_validator(mode="after")
    def all_queries(self):
        if {s.index for s in self.searches} != set(range(6)):
            raise ValueError("Expected each search exactly once.")
        return self
