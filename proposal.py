"""The only form in which an agent may propose an action. Output is parsed as is, never repaired."""
from dataclasses import dataclass

from pydantic import BaseModel, ConfigDict, Field, JsonValue, ValidationError


class Strict(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True, str_min_length=1)


class Hypothesis(Strict):
    component: str = Field(description="exact name of the service where the problem originates")
    reason: str


class Evidence(Strict):
    query: dict[str, JsonValue] = Field(description="the exact arguments passed to the tool")
    tool: str = Field(description="count_spans, failing_spans or list_releases")
    claimed_result: dict[str, JsonValue] = Field(min_length=1, description="the JSON result the tool returned")


class Metric(Strict):
    service: str = Field(description="exact service name")
    operation: str = Field(description="exact operation name")


class ExpectedEffect(Strict):
    metric: Metric = Field(description="the metric is this operation's error rate: failed spans / finished spans")
    threshold: float = Field(ge=0, le=1, description="after the action the error rate will be at or below this value")
    time_window_s: int = Field(ge=30, le=300, description="measured over this many seconds after the action")


class Proposal(Strict):
    hypothesis: Hypothesis
    evidence: list[Evidence] = Field(min_length=1)
    action: str
    expected_effect: ExpectedEffect


@dataclass(frozen=True)
class ParseFailure:
    reason: str


def parse(text):
    try:
        return Proposal.model_validate_json(text or "")
    except ValidationError as error:
        first = error.errors()[0]
        where = ".".join(map(str, first["loc"])) or "output"
        return ParseFailure(f"{where}: {first['msg']} ({error.error_count()} problems)")
