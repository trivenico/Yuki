"""Validated registry for Yuki's explicitly enabled skills."""
from __future__ import annotations
from pathlib import Path
import os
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
from core.approval_audit import SQLiteApprovalAuditLog
from core.tool_execution_ledger import SQLiteToolExecutionLedger
from core.approval_recovery import ApprovalRecoveryScanner
from skills.github_lifecycle import GitHubLifecycleSkill
from skills.connector_management import ConnectorManagementSkill
from core.plugin_loader import PluginLoader
from core.skill_packs import load_installed_skill_packs


class SkillRegistry:
    def __init__(self, skills: Iterable[Skill] = ()):
        self._skills = {}
        self.skill_pack_load_errors = []
        for skill in skills:
            self.register(skill)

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

    def names(self):
        return tuple(sorted(self._skills))

    def describe(self):
        return [{"name": s.name, "description": s.description, "risk": s.risk}
                for s in sorted(self._skills.values(), key=lambda item: item.name)]

    def __len__(self):
        return len(self._skills)

    @classmethod
    def defaults(cls, workspace, *, gmail_enabled=False, gmail_credentials="credentials.json",
                 gmail_token="token.json", web_allowed_hosts=(), plugin_discovery_enabled=False, trusted_plugin_modules=None, github_allowed_roots=None, mcp_servers=(), mcp_state_dir=None):
        root = Path(workspace).expanduser().resolve()
        configured_github_roots = [root]
        if github_allowed_roots:
            configured_github_roots.extend(Path(item).expanduser().resolve() for item in github_allowed_roots)
        mcp_execution_ledger = None
        mcp_execution_audit_log = None
        self_mcp_recovery_scanner = None
        if mcp_servers:
            configured_state_dir = mcp_state_dir
            if configured_state_dir is None:
                configured_state_dir = os.environ.get("YUKI_MCP_EXECUTION_STATE_DIR")
            state_root = (
                Path(configured_state_dir).expanduser().resolve()
                if configured_state_dir
                else root / ".yuki_state"
            )
            state_root.mkdir(mode=0o700, parents=True, exist_ok=True)
            mcp_execution_ledger = SQLiteToolExecutionLedger(str(state_root / "mcp_tool_execution.sqlite3"))
            mcp_execution_audit_log = SQLiteApprovalAuditLog(str(state_root / "mcp_execution_audit.sqlite3"))
            self_mcp_recovery_scanner = ApprovalRecoveryScanner(
                mcp_execution_audit_log, mcp_execution_ledger
            )
        registry = cls((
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
            RoleSkill(), GitHubPushSkill(allowed_roots=configured_github_roots), GitHubLifecycleSkill(allowed_roots=configured_github_roots), MCPPluginSkill(servers=mcp_servers, execution_ledger=mcp_execution_ledger,
                execution_audit_log=mcp_execution_audit_log), ConnectorManagementSkill(servers=mcp_servers),
        ))
        # Installed packs contain bounded, data-only guidance. They are loaded from
        # the shared YUKI_HOME data root and remain subject to the normal skill
        # approval runtime; importing a pack never imports or executes its code.
        installed_packs, load_errors = load_installed_skill_packs()
        registry.skill_pack_load_errors = load_errors
        registry.mcp_execution_ledger = mcp_execution_ledger
        registry.mcp_execution_audit_log = mcp_execution_audit_log
        registry.mcp_recovery_scanner = self_mcp_recovery_scanner
        for skill in installed_packs:
            try:
                registry.register(skill)
            except (TypeError, ValueError) as exc:
                registry.skill_pack_load_errors.append({
                    "file": skill.name,
                    "error": f"skill pack could not be registered ({type(exc).__name__})",
                })
        if plugin_discovery_enabled:
            loader = PluginLoader(enabled=True, trusted_modules=trusted_plugin_modules)
            discovered = loader.discover()
            for skill in discovered["loaded"]:
                if skill.name not in registry._skills:
                    try:
                        registry.register(skill)
                    except (ValueError, TypeError):
                        continue
        return registry
