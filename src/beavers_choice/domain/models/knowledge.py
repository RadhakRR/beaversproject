"""Knowledge retrieval and source contracts, independent of the storage backend."""

from pydantic import BaseModel, ConfigDict, Field

from beavers_choice.domain.models.records import KnowledgeDocumentRecord


class KnowledgeQuery(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)
    query: str = Field(max_length=500)
    limit: int = Field(default=5, ge=1, le=10, strict=True)


class KnowledgeHit(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")
    document: KnowledgeDocumentRecord
    score: float = Field(allow_inf_nan=False)


class KnowledgeSource(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")
    document_id: str
    title: str
    category: str
    source_name: str
    excerpt: str
    content_sha256: str
    truncated: bool = False


class KnowledgeIndexReport(BaseModel):
    created: int = 0
    updated: int = 0
    unchanged: int = 0


class KnowledgeError(RuntimeError):
    def __init__(self, code: str, message: str):
        self.code = code
        super().__init__(message)
