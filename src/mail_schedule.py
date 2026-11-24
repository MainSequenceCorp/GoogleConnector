"""UTC boundaries for automatic Gmail extraction."""

import re
import sysconfig
from functools import cache
from pathlib import Path
from typing import Literal
from uuid import UUID

import yaml
from pydantic import BaseModel, ConfigDict, Field

Frequency = Literal["off", "daily"]
DAY = 86400


JOB_NAME = "Google email object extraction"
JOB_PATH = "jobs/import_mail.py"
WORKER_NAME = "Google mailbox owner extraction"
WORKER_PATH = "jobs/import_owner.py"
ROOT = "/api/connector/v1/mail-import/scheduled"


class BatchRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")
    through: int = Field(ge=0, strict=True)
    after: UUID | None = None


class BatchResult(BaseModel):
    model_config = ConfigDict(extra="forbid")
    completed: int = Field(default=0, ge=0)
    deferred: int = Field(default=0, ge=0)
    again: bool = False
    cursor: UUID | None = None


@cache
def daily_cron():
    declaration = Path(__file__).resolve().parents[1] / ".mainsequence/workflows/connector.yaml"
    if not declaration.is_file():
        declaration = Path(sysconfig.get_path("data")) / "share/googleconnector/connector.yaml"
    resources = yaml.safe_load(declaration.read_text())["resources"]
    schedule = next(r for r in resources if r["key"] == "email-object-extraction")["spec"][
        "task_schedule"
    ]["schedule"]
    expression = schedule["expression"]
    match = re.fullmatch(r"([0-5]?[0-9]) ([01]?[0-9]|2[0-3]) \* \* \*", expression)
    if schedule["type"] != "crontab" or schedule["timezone"] != "UTC" or not match:
        raise ValueError("Email extraction requires one fixed daily UTC time in the Job workflow")
    minute, hour = map(int, match.groups())
    return expression, 3600 * hour + 60 * minute


def daily_time_utc() -> str:
    offset = daily_cron()[1]
    return f"{offset // 3600:02d}:{offset % 3600 // 60:02d}"


def daily_boundary(stamp: int) -> int:
    offset = daily_cron()[1]
    return stamp - (stamp - offset) % DAY


def frequency_of(data) -> Frequency:
    # A former weekly opt-in does not authorize increasing the read frequency.
    return "daily" if data.get("frequency", "daily") == "daily" else "off"


def scheduled_at(status, data):
    if status != "enabled" or frequency_of(data) == "off" or data.get("awaiting_model"):
        return None
    end = data.get("end")
    eligible = daily_boundary(end + DAY - 1) if end else 0
    return max(data.get("next_due", 0), data.get("schedule_retry", 0), eligible)


def change_frequency(data, frequency: Frequency, now: int):
    if frequency == "daily":
        data["next_due"] = daily_boundary(now) + DAY
    else:
        data.pop("next_due", None)
    data["frequency"] = frequency
    data.pop("window_frequency", None)
    data.pop("schedule_changes", None)


def finish_window(data, end):
    data.update(start=max(data["start"], end), end=None, cursor=None)
    data.pop("schedule_retry", None)
    if frequency_of(data) == "daily" and data.get("next_due", 0) <= data["start"]:
        data["next_due"] = daily_boundary(data["start"]) + DAY
