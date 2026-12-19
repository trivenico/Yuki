"""Validated registry for Yuki's explicitly enabled skills."""
from __future__ import annotations
from pathlib import Path
from typing import Iterable
from .base import Skill
from .file_skill import FileSkill
from .system_skill import SystemSkill
from .time_skill import TimeSkill
from .interview import InterviewSkill
from .course_coach import CourseCoachSkill
from .web_skill import WebSkill
from .email_skill import GmailReadSkill
from .web_deep_read import DeepReadSkill
from .knowledge_skill import KnowledgeSkill
from .health_skill import HealthSkill
from .exploit_suggester import ExploitSuggesterSkill
from .browser_skill import BrowserSkill
from .youtube_skill import YouTubeSkill
from .image_skill import ImageGenerationSkill
from .webcam_skill import WebcamSkill
from .wiki_skill import WikiSkill
from .identity_skill import IdentitySkill
from .project_skill import ProjectSkill
from .content_marketer import ContentMarketerSkill
from .seo_optimizer import SEOOptimizerSkill
from .monetization_advisor import MonetizationAdvisorSkill
from .prediction_engine import PredictionEngineSkill
from .multi_model_critique import MultiModelCritiqueSkill
from .ai_mentor import AIMentorSkill
from .ai_humanizer import AIHumanizerSkill
from .youtube_shorts import YouTubeShortsSkill
from .seo_geo_optimizer import SEOGEOOptimizerSkill
from .conversation_analyzer import ConversationAnalyzerSkill
from .vibe_coder import VibeCoderSkill
from .long_video_generator import LongVideoGeneratorSkill
from .video_generator import VideoGeneratorSkill
from .auto_personalizer import AutoPersonalizerSkill
from .chat_organizer import ChatOrganizerSkill
from .smart_home_full import SmartHomeFullSkill
from .device_scanner import DeviceScannerSkill
from .car_integration import CarIntegrationSkill
from .canvas_workspace import CanvasWorkspaceSkill
from .financial_manager import FinancialManagerSkill
from .health_agent import HealthAgentSkill
from .home_security import HomeSecuritySkill
from .messaging_expanded import MessagingExpandedSkill
from .tiered_autonomy_skill import TieredAutonomySkill
from companion.identity_manager import IdentityManager
from skills.role_skill import RoleSkill
from skills.github_push import GitHubPushSkill
from skills.mcp_plugin import MCPPluginSkill
from skills.github_lifecycle import GitHubLifecycleSkill
from skills.connector_management import ConnectorManagementSkill
from core.skill_packs import load_installed_skill_packs


class SkillRegistry:
    def __init__(self, skills: Iterable[Skill] = ()):
        self._skills = {}
        self.skill_pack_load_errors = []
        for skill in skills:
            self.register(skill)
        # The constructor is the trusted bootstrap boundary. Later registrations
        # are not trusted merely because they reuse a familiar skill name.
        self._trusted_builtin_instances = dict(self._skills)

    def register(self, skill):
        name = getattr(skill, "name", None)
        if not isinstance(name, str) or not name or not name.replace("_", "").replace("-", "").isalnum():
            raise ValueError("Skill name must be a simple identifier.")
        if name in self._skills:
            raise ValueError(f"Duplicate skill name: {name}")
        if not callable(getattr(skill, "execute", None)):
            raise TypeError("Registered skills must implement execute().")
        self._skills[name] = skill

    def get(self, name):
        return self._skills.get(name)

    def unregister(self, name, *, expected_instance=None):
        """Remove a dynamic skill only while its exact registered identity matches.

        First-party bootstrap instances cannot be removed through this API.
        The identity fence prevents stale review cleanup from deleting a replacement.
        """
        current = self._skills.get(name)
        if current is None or any(
            current is builtin for builtin in self.trusted_builtin_instances.values()
        ):
            return False
        if expected_instance is not None and current is not expected_instance:
            return False
        del self._skills[name]
        return True

    def names(self):
        return tuple(sorted(self._skills))

    def describe(self):
        return [{"name": s.name, "description": s.description, "risk": s.risk}
                for s in sorted(self._skills.values(), key=lambda item: item.name)]

    @property
    def trusted_builtin_instances(self):
        """Exact first-party default objects, excluding packs and discovered plugins."""
        return dict(getattr(self, "_trusted_builtin_instances", {}))

    @property
    def trusted_builtin_names(self):
        """Names of first-party defaults, excluding packs and discovered plugins."""
        return frozenset(self.trusted_builtin_instances)

    def __len__(self):
        return len(self._skills)

    @classmethod
    def defaults(cls, workspace, *, gmail_enabled=False, gmail_credentials="credentials.json",
                 gmail_token="token.json", web_allowed_hosts=(), plugin_discovery_enabled=False, trusted_plugin_modules=None, github_allowed_roots=None, mcp_servers=()):
        root = Path(workspace).expanduser().resolve()
        configured_github_roots = [root]
        if github_allowed_roots:
            configured_github_roots.extend(Path(item).expanduser().resolve() for item in github_allowed_roots)
        builtin_skills = (
            TimeSkill(), SystemSkill(), FileSkill(root), InterviewSkill(), CourseCoachSkill(), WebSkill(allowed_hosts=web_allowed_hosts),
            GmailReadSkill(enabled=gmail_enabled, credentials_path=gmail_credentials, token_path=gmail_token),
            DeepReadSkill(allowed_hosts=web_allowed_hosts),
            KnowledgeSkill(root), HealthSkill(root), ExploitSuggesterSkill(),
            BrowserSkill(allowed_hosts=web_allowed_hosts), YouTubeSkill(), ImageGenerationSkill(), WebcamSkill(),
            WikiSkill(allowed_hosts=web_allowed_hosts), IdentitySkill(IdentityManager(root / "yuki_identities.json")), ProjectSkill(),
            ContentMarketerSkill(), SEOOptimizerSkill(), MonetizationAdvisorSkill(),
            PredictionEngineSkill(), MultiModelCritiqueSkill(), AIMentorSkill(root), AIHumanizerSkill(),
            YouTubeShortsSkill(), SEOGEOOptimizerSkill(), ConversationAnalyzerSkill(root), VibeCoderSkill(), LongVideoGeneratorSkill(),
            VideoGeneratorSkill(root), AutoPersonalizerSkill(root), ChatOrganizerSkill(root),
            SmartHomeFullSkill(), DeviceScannerSkill(), CarIntegrationSkill(), CanvasWorkspaceSkill(root),
            FinancialManagerSkill(root), HealthAgentSkill(root), HomeSecuritySkill(root),
            MessagingExpandedSkill(root), TieredAutonomySkill(root),
            RoleSkill(), GitHubPushSkill(allowed_roots=configured_github_roots), GitHubLifecycleSkill(allowed_roots=configured_github_roots), MCPPluginSkill(servers=mcp_servers), ConnectorManagementSkill(servers=mcp_servers),
        )
        registry = cls(builtin_skills)
        # Only first-party defaults are exempt from persistent external-skill
        # review. Installed packs and dynamically loaded plugins are not.
        registry._trusted_builtin_instances = {
            name: registry.get(name) for name in registry.names()
        }
        # Installed packs contain bounded, data-only guidance. They may be listed
        # for discovery, but are not in the trusted-instance snapshot above.
        # The persistent runtime blocks their execution until a manifest-bound
        # review and trusted wiring path is available.
        installed_packs, load_errors = load_installed_skill_packs()
        registry.skill_pack_load_errors = load_errors
        for skill in installed_packs:
            try:
                registry.register(skill)
            except (TypeError, ValueError) as exc:
                registry.skill_pack_load_errors.append({
                    "file": skill.name,
                    "error": f"skill pack could not be registered ({type(exc).__name__})",
                })
        if plugin_discovery_enabled and (
            trusted_plugin_modules is None or bool(trusted_plugin_modules)
        ):
            # Importing a Python module executes it with Yuki's privileges. The
            # legacy loader has no persistent manifest approval or isolation
            # boundary, so production composition must not activate it.
            raise ValueError(
                "plugin_discovery_requires_persistent_approval_and_isolation"
            )
        return registry
