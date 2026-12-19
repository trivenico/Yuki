"""Built-in, narrowly scoped Yuki skills.

The registry is imported lazily because it depends on core.skill_packs;
that module imports the lightweight skills.base definitions. Eagerly
importing the registry here creates a package-initialization cycle.
"""
from .base import Skill, SkillResult
from .time_skill import TimeSkill
from .system_skill import SystemSkill
from .file_skill import FileSkill

__all__ = ["Skill", "SkillResult", "TimeSkill", "SystemSkill", "FileSkill", "SkillRegistry"]


def __getattr__(name: str):
    if name == "SkillRegistry":
        from .registry import SkillRegistry
        return SkillRegistry
    raise AttributeError(f"module {__name__!r} has no attribute {name!r}")


def __dir__():
    return sorted(set(globals()) | {"SkillRegistry"})
