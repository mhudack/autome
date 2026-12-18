"""Import all domain tool modules so they register into backend.mcp_tools.registry."""

from . import (  # noqa: F401
    biometrics,
    genetics,
    journal,
    labs,
    meta,
    nutrition,
    profile,
    supplements,
    wellness,
    workouts,
)
