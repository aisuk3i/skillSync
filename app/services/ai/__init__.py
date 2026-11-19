"""AI Engine (Backend 1). Публичный API для объединения с Backend 2."""
from .engine import generate_ai_insights
from .errors import AIConfigError, AIEngineError
from .schemas import (
    AIResponseSchema,
    BridgeProject,
    ResumeBullet,
    RoadmapStep,
    SkillDemand,
)

__all__ = [
    "generate_ai_insights", "AIEngineError", "AIConfigError", "AIResponseSchema",
    "SkillDemand", "RoadmapStep", "BridgeProject", "ResumeBullet",
]
