"""Private, versioned evidence retained for one unresolved business event."""

import hashlib
from graphlib import TopologicalSorter
from typing import Annotated, Literal
from uuid import UUID

from erp_mail_contracts import VERSION, Issue, ObjectDecision, Strict, verify_evidence
from erp_mail_contracts.commands import WORKFLOW_CLASSES
from erp_mail_contracts.registry import CatalogueEvent
from pydantic import Field, model_validator


class SourceSpan(Strict):
    path: str
    part: str
    start: int = Field(ge=0)
    end: int = Field(gt=0)
    part_sha256: str = Field(pattern="^[0-9a-f]{64}$")


def source_spans(assertion, passages):
    result = []
    for cite in assertion.evidence:
        text = passages[cite.part]
        offset = text.index(cite.quote)
        result.append(
            SourceSpan(
                path=cite.path,
                part=cite.part,
                start=offset,
                end=offset + len(cite.quote),
                part_sha256=hashlib.sha256(text.encode()).hexdigest(),
            ).model_dump()
        )
    return result


class MailSource(Strict):
    kind: Literal["classified_message"]
    message_id: str
    stream: Literal["inbox", "sent"]


class ContactSource(Strict):
    kind: Literal["contact"]
    contact_key: str


class CorrespondentSource(Strict):
    kind: Literal["correspondent"]
    correspondent_key: str


class EventSource(Strict):
    kind: Literal["event"]
    calendar_id: str
    event_id: str


class MessageSource(Strict):
    kind: Literal["message"]
    message_id: str
    fingerprint: str = Field(pattern="^[a-f0-9]{64}$")


GoogleSource = Annotated[
    MailSource | ContactSource | CorrespondentSource | EventSource | MessageSource,
    Field(discriminator="kind"),
]


class ReviewRecord(Strict):
    uid: UUID
    version: int = Field(gt=0)
    contract_version: Literal["1"] = VERSION
    status: Literal["needs_review"]
    binding: str
    source: GoogleSource
    stream: Literal["inbox", "sent"] | None = None
    classification: str | None = None
    message_id: str | None = None
    subject: str
    candidate: CatalogueEvent | None = None
    spans: list[SourceSpan] = Field(default_factory=list)
    objects: dict[str, ObjectDecision] = Field(default_factory=dict)
    issues: list[Issue] = Field(min_length=1)
    answers: dict[str, str] = Field(default_factory=dict)

    @model_validator(mode="before")
    @classmethod
    def read_mail_v1(cls, values):
        if (
            isinstance(values, dict)
            and "source" not in values
            and values.get("message_id")
            and values.get("stream")
        ):
            return {
                **values,
                "source": {
                    "kind": "classified_message",
                    "message_id": values["message_id"],
                    "stream": values["stream"],
                },
            }
        return values

    @model_validator(mode="after")
    def consistent(self):
        if self.source.kind != "classified_message":
            from src.capabilities import MANUAL_BINDINGS

            if self.binding != MANUAL_BINDINGS[self.source.kind] or any(
                (
                    self.stream,
                    self.classification,
                    self.candidate,
                    self.message_id,
                    self.spans,
                    self.objects,
                )
            ):
                raise ValueError("Manual review does not match the source binding")
            return self
        if self.source.stream != self.stream or self.source.message_id != self.message_id:
            raise ValueError("Mail source differs from enrollment")
        if self.classification not in WORKFLOW_CLASSES.get(self.binding, {}).get(self.stream, ()):
            raise ValueError("Review classification is outside enrollment")
        if self.candidate and self.candidate.classification != self.classification:
            raise ValueError("Wrong review candidate type")
        if self.candidate:
            verify_evidence(self.candidate)
        citations = self.candidate.evidence if self.candidate else []
        if len(citations) != len(self.spans) or any(
            (span.path, span.part, span.end - span.start) != (cite.path, cite.part, len(cite.quote))
            for span, cite in zip(self.spans, citations)
        ):
            raise ValueError("Review evidence is incomplete")
        edges = {key: obj.depends_on for key, obj in self.objects.items()}
        if any(dep not in edges for deps in edges.values() for dep in deps):
            raise ValueError("Missing review dependency")
        tuple(TopologicalSorter(edges).static_order())
        return self
