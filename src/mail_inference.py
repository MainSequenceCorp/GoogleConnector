"""Use an LLM for subject classification and bind the admitted owner's type for extraction."""

from functools import cache
from typing import Literal

import dspy
from erp_mail_contracts import Strict, verify_evidence
from erp_mail_contracts.registry import binding_for
from pydantic import Field, create_model, model_validator

from src.mail_reader import SourceIssue
from src.provider_http import ProviderReadError


class Subject(Strict):
    id: int
    subject: str
    suggested_classes: list[str] = Field(default_factory=list)


class Decision(Strict):
    id: int
    decision: Literal["inspect", "skip", "uncertain"]
    classes: list[str] = Field(default_factory=list, max_length=8)

    @model_validator(mode="after")
    def valid_selection(self):
        if bool(self.classes) != (self.decision == "inspect") or len(set(self.classes)) != len(
            self.classes
        ):
            raise ValueError("Inspect requires distinct specific classifications")
        return self


class Classify(dspy.Signature):
    """Classify each subject using the allowed classes for its stream. Suggested classes are optional hints for that subject. Choose any supported class regardless of hints. Skip ordinary mail. Abstain on vague subjects. In Inbox a supplier issues a bill to us. In Sent our company issues a customer invoice. Requests for copies, disputes, payment reminders and pro formas are different communications."""

    stream: str = dspy.InputField()
    allowed_classes: list[str] = dspy.InputField()
    subjects: list[Subject] = dspy.InputField()
    decisions: list[Decision] = dspy.OutputField()


class Extract(dspy.Signature):
    """Use only the supplied passages as evidence. Extract each distinct event of the selected class. If it belongs to another allowed class, return mismatch and that class, without events. Return ordinary for forwarded history, requests for a copy, pro formas or unrelated evidence. Use uncertain when an actionable document is unreadable or its direction is ambiguous. Omit unobserved facts. For each populated scalar including classification, cite an exact quote, part key and JSON Pointer relative to its assertion. Never invent identities, amounts or dates."""

    stream: str = dspy.InputField()
    classification: str = dspy.InputField()
    allowed_classes: list[str] = dspy.InputField()
    passages: dict[str, str] = dspy.InputField()


class Extraction(Strict):
    disposition: Literal["matched", "ordinary", "uncertain", "mismatch"]
    corrected_class: str | None = None


@cache
def extractor(stream, classification):
    assertion = binding_for(stream, classification).assertion_type()
    envelope = create_model(
        assertion.__name__ + "Result",
        __base__=Extraction,
        events=(list[assertion], Field(default_factory=list, max_length=8)),
    )
    return dspy.Predict(Extract.append("result", dspy.OutputField(), type_=envelope)), envelope


class MailInference:
    def __init__(self, lm):
        self.lm = lm
        self.classifier = dspy.Predict(Classify)

    def call(self, predictor, **inputs):
        with dspy.context(
            lm=self.lm,
            adapter=dspy.JSONAdapter(),
            disable_history=True,
            max_history_size=0,
            trace=[],
        ):
            try:
                return predictor(**inputs)
            except Exception:
                # Provider exceptions can include private prompt contents.
                raise ProviderReadError(
                    "The configured mail model could not complete the request"
                ) from None

    def classify(self, titles, stream, allowed_classes, suggested_classes=None):
        for key in allowed_classes:
            binding_for(stream, key)
        if not titles:
            return []
        raw = self.call(
            self.classifier,
            subjects=[
                Subject(
                    id=i,
                    subject=t,
                    suggested_classes=suggested_classes[i] if suggested_classes else [],
                )
                for i, t in enumerate(titles)
            ],
            stream=stream,
            allowed_classes=list(allowed_classes),
        ).decisions
        decisions = sorted((Decision.model_validate(x) for x in raw), key=lambda d: d.id)
        if [d.id for d in decisions] != list(range(len(titles))) or any(
            set(d.classes) - set(allowed_classes) for d in decisions
        ):
            raise ValueError("Invalid subject classification response")
        return [d.classes for d in decisions]

    def extract(self, passages, stream, classification, allowed_classes=()):
        predictor, envelope = extractor(stream, classification)
        result = envelope.model_validate(
            self.call(
                predictor,
                stream=stream,
                classification=classification,
                passages=passages,
                allowed_classes=list(allowed_classes),
            ).result
        )
        if bool(result.events) != (result.disposition == "matched"):
            raise ValueError("Invalid typed extraction response")
        if result.disposition == "mismatch":
            if (
                result.corrected_class == classification
                or result.corrected_class not in allowed_classes
            ):
                raise ValueError("Corrected classification outside the enabled workflow")
        elif result.corrected_class is not None:
            raise ValueError("Unexpected corrected classification")
        for event in result.events:
            try:
                verify_evidence(event, passages)
            except ValueError as exc:
                raise SourceIssue("The extracted fields need verifiable source evidence") from exc
        return result
