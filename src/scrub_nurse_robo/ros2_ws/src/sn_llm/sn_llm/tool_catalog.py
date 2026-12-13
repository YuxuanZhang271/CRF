"""Canonical detector labels shared by the LLM command pipeline."""

SUPPORTED_TARGETS = frozenset(
    {
        "clip",
        "curved_grasper",
        "forceps",
        "gauze",
        "laparoscopic_scissors",
        "mayo_scissors",
        "needle_holder",
        "straight_grasper",
    }
)
