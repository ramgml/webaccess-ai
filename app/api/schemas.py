"""Request/response schemas for the public API."""

from typing import Literal

from pydantic import BaseModel, Field, field_validator

Category = Literal["general", "news", "images", "videos", "science", "it"]
TimeRange = Literal["day", "week", "month", "year"]


class SearchRequestModel(BaseModel):
    query: str = Field(min_length=1, max_length=2048)
    category: Category = "general"
    language: str = Field(default="ru", min_length=2, max_length=16)
    max_results: int = Field(default=5, ge=1, le=20)
    time_range: TimeRange | None = None
    # explicit provider or fallback chain, bypassing round-robin
    provider: str | list[str] | None = None
    allow_fallback: bool = True
    timeout_s: float = Field(default=8.0, ge=1.0, le=30.0)


class ResultModel(BaseModel):
    title: str
    url: str
    snippet: str = ""
    content: str | None = None
    score: float | None = None


class AttemptModel(BaseModel):
    provider: str
    status: str
    detail: str | None = None


class SearchResponse(BaseModel):
    provider_used: str | None = None
    attempts: list[AttemptModel] = []
    results: list[ResultModel] = []
    took_ms: int = 0


class ExtractRequestModel(BaseModel):
    urls: list[str] = Field(min_length=1, max_length=10)
    provider: str | list[str] | None = None
    allow_fallback: bool = True
    # None means "derive from the number of urls" (see app.api.extract.effective_timeout)
    timeout_s: float | None = Field(default=None, ge=2.0, le=120.0)

    @field_validator("urls")
    @classmethod
    def _only_http_urls(cls, urls: list[str]) -> list[str]:
        for url in urls:
            if not url.startswith(("http://", "https://")):
                raise ValueError(f"unsupported url: {url}")
        return urls


class ExtractedPage(BaseModel):
    url: str
    markdown: str = ""
    title: str | None = None
    success: bool = True
    error: str | None = None


class ExtractResponse(BaseModel):
    provider_used: str | None = None
    attempts: list[AttemptModel] = []
    pages: list[ExtractedPage] = []
    took_ms: int = 0


class ProviderStatusModel(BaseModel):
    type: str
    capability: str
    enabled: bool
    used: int
    quota: int | None = None
    remaining: int | None = None
    cooling: bool = False


class StatsResponse(BaseModel):
    providers: list[ProviderStatusModel] = []
    today_total: int = 0
    today_ok: int = 0
    today_errors: int = 0
