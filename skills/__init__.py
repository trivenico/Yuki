"""Built-in, narrowly scoped Yuki skills."""
from .base import Skill, SkillResult
from .time_skill import TimeSkill
from .system_skill import SystemSkill
from .file_skill import FileSkill

def __getattr__(name):
    # Keep registry loading lazy: core.skill_packs imports skills.base, and
    # eager registry import here would re-enter core.skill_packs mid-import.
    if name == "SkillRegistry":
        from .registry import SkillRegistry
        return SkillRegistry
    raise AttributeError(name)


__all__ = ["Skill", "SkillResult", "TimeSkill", "SystemSkill", "FileSkill", "SkillRegistry"]
