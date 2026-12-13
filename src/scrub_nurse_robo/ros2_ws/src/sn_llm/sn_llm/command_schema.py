from enum import Enum

from pydantic import (
    BaseModel,
    ConfigDict,
    field_validator,
    model_validator,
)

from .tool_catalog import SUPPORTED_TARGETS


class RobotAction(str, Enum):
    NONE = "none"
    MOVE_TO_STARTUP = "move_to_startup_pose"
    GRASP = "grasp"
    DELIVER = "deliver"
    GRASP_AND_DELIVER = "grasp_and_deliver"


class RobotCommand(BaseModel):
    model_config = ConfigDict(
        extra="forbid",
    )

    action: RobotAction
    target: str | None = None

    @field_validator("target")
    @classmethod
    def normalize_target(cls, value):
        if value is None:
            return None

        normalized = value.strip().lower()

        return normalized or None

    @model_validator(mode="after")
    def validate_command(self):
        target_required_actions = {
            RobotAction.GRASP,
            RobotAction.GRASP_AND_DELIVER,
        }

        if self.action in target_required_actions:
            if self.target is None:
                raise ValueError(
                    f"{self.action.value} requires a target"
                )
            if self.target not in SUPPORTED_TARGETS:
                raise ValueError(
                    f"unsupported target: {self.target}"
                )
        else:
            self.target = None

        return self
