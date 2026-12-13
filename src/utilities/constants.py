"""Code-level identifiers and bounds shared across the application."""

from pathlib import Path


PROJECT_ROOT = Path(__file__).resolve().parents[2]
CONFIG_SCHEMA_VERSION = 1

FLEX_ENDO_DEVICE = 'flex-endo'
SCRUB_NURSE_DEVICE = 'scrub-nurse'
SUPPORTED_DEVICES = (FLEX_ENDO_DEVICE, SCRUB_NURSE_DEVICE)

DEFAULT_JOG_SPEED_SCALE = 10
JOG_SPEED_SCALES = (3, 5, DEFAULT_JOG_SPEED_SCALE, 15)
DEFAULT_RCM_LOCAL = (0.0, 0.0, -0.30)
DEFAULT_TIP_LOCAL = (0.0, 0.0, 0.20195)

DRIVER_CONFIGURATIONS = ('Debug', 'Release')
DRIVER_FEEDBACK_MODES = ('Planned', 'Encoder', 'Simulated')
