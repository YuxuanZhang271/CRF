import pytest
from pydantic import ValidationError

from sn_llm.command_schema import RobotCommand
from sn_llm.tool_catalog import SUPPORTED_TARGETS


@pytest.mark.parametrize("target", sorted(SUPPORTED_TARGETS))
def test_grasp_accepts_every_supported_target(target):
    command = RobotCommand(action="grasp", target=target)

    assert command.target == target


@pytest.mark.parametrize(
    "target",
    [
        "cotton_swab",
        "scalpel",
        "tissue_forceps",
        "straight_hemostat",
        "curved_hemostat",
        "surgical_scissors",
        "sponge_forceps",
        "laparoscopic_grasper",
    ],
)
def test_grasp_rejects_removed_targets(target):
    with pytest.raises(ValidationError):
        RobotCommand(action="grasp", target=target)


def test_non_target_actions_clear_the_target():
    assert RobotCommand(action="none", target="clip").target is None
    assert RobotCommand(action="deliver", target="clip").target is None
    assert RobotCommand(
        action="move_to_startup_pose",
        target="clip",
    ).target is None


def test_grasp_requires_a_target():
    with pytest.raises(ValidationError):
        RobotCommand(action="grasp", target=None)


def test_grasp_and_deliver_requires_a_supported_target():
    command = RobotCommand(
        action="grasp_and_deliver",
        target="needle_holder",
    )

    assert command.target == "needle_holder"
