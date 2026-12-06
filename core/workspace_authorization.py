"""Central fail-closed authorization for workspace-scoped actions.

Global account roles and workspace membership roles are separate authorities.
The host supplies the explicit policy for global actions such as workspace creation.
"""
from __future__ import annotations

from typing import Any, Callable

from core.auth import AuthenticatedUser, BuiltInAuthService
from core.workspace_membership import SQLiteWorkspaceMembershipStore


class WorkspaceAuthorizationPolicy:
    """Evaluate actions against the live account and selected workspace.

    Workspace role hierarchy is deliberately not inferred from global admin or
    operator roles. Unknown actions and inactive/missing memberships are denied.
    """

    def __init__(
        self,
        auth_service: BuiltInAuthService,
        membership_store: SQLiteWorkspaceMembershipStore,
        *,
        authorize_global: Callable[[AuthenticatedUser, str, str | None], bool],
    ) -> None:
        if not isinstance(auth_service, BuiltInAuthService):
            raise TypeError("auth_service must be a BuiltInAuthService")
        if not isinstance(membership_store, SQLiteWorkspaceMembershipStore):
            raise TypeError("membership_store must be a SQLiteWorkspaceMembershipStore")
        if membership_store.database_path != auth_service.database_path:
            raise ValueError("authorization policy stores must share the authentication database")
        if not callable(authorize_global):
            raise TypeError("explicit global authorization callback is required")
        self.auth = auth_service
        self.memberships = membership_store
        self.authorize_global = authorize_global

    def authorize_user(
        self, user: Any, action: str, workspace_id: str | None
    ) -> bool:
        if not isinstance(user, AuthenticatedUser):
            return False
        if not isinstance(action, str) or not action:
            return False
        try:
            with self.auth._connect() as db:
                row = db.execute(
                    "SELECT role FROM auth_users WHERE user_id=? AND disabled=0",
                    (user.user_id,),
                ).fetchone()
            if row is None or row["role"] != user.role:
                return False
            if action == "workspace:create":
                return workspace_id is None and self.authorize_global(user, action, None) is True
            if action == "workspace:members:read" and workspace_id is None:
                return True
            if action not in {
                "workspace:members:manage",
                "workspace:admins:manage",
                "workspace:audit:read",
                "workspace:disable",
                "workspace:owner:transfer",
                "recovery:run",
                "income:read",
                "income:manage",
                "evaluations:read",
                "evaluations:manage",
                "integrations:read",
                "integrations:manage",
                "automation:read",
                "automation:manage",
                "automation:run",
            }:
                return False
            if not isinstance(workspace_id, str):
                return False
            with self.memberships._connect() as db:
                row = db.execute(
                    """SELECT m.membership_role
                       FROM workspace_memberships m
                       JOIN workspaces w ON w.workspace_id=m.workspace_id
                       WHERE m.workspace_id=? AND m.user_id=?
                         AND m.status='active' AND w.status='active'""",
                    (workspace_id, user.user_id),
                ).fetchone()
            if row is None:
                return False
            role = row["membership_role"]
            if action == "income:read":
                return role in {"owner", "admin", "member"}
            if action == "income:manage":
                return role in {"owner", "admin"}
            if action == "evaluations:read":
                return role in {"owner", "admin", "member"}
            if action == "evaluations:manage":
                return role in {"owner", "admin"}
            if action == "integrations:read":
                return role in {"owner", "admin", "member"}
            if action == "integrations:manage":
                return role in {"owner", "admin"}
            if action == "automation:read":
                return role in {"owner", "admin", "member"}
            if action in {"automation:manage", "automation:run"}:
                return role in {"owner", "admin"}
            if action in {"workspace:members:manage", "workspace:audit:read"}:
                return role in {"owner", "admin"}
            if action == "workspace:admins:manage":
                return role == "owner"
            if action in {"workspace:disable", "workspace:owner:transfer"}:
                return role == "owner"
            if action == "recovery:run":
                return role in {"owner", "admin"} and user.role in {"admin", "operator"}
            return False
        except Exception:
            return False

    def authorize_actor(
        self, actor_id: str, action: str, workspace_id: str | None
    ) -> bool:
        """Adapter for SQLiteWorkspaceMembershipStore's actor-ID callback."""
        try:
            with self.auth._connect() as db:
                row = db.execute(
                    "SELECT user_id,username,role FROM auth_users WHERE user_id=? AND disabled=0",
                    (actor_id,),
                ).fetchone()
            if row is None:
                return False
            user = self.auth._user(row)
            return self.authorize_user(user, action, workspace_id)
        except Exception:
            return False



def build_workspace_authorization(
    auth_service: BuiltInAuthService,
    *,
    authorize_global: Callable[[AuthenticatedUser, str, str | None], bool],
) -> tuple[SQLiteWorkspaceMembershipStore, WorkspaceAuthorizationPolicy]:
    """Build a membership store and policy with the policy enforced at the store boundary.

    The temporary closure denies every mutation until the policy has been fully
    constructed. The returned store therefore cannot accidentally start with a
    permissive placeholder authorizer.
    """
    if not isinstance(auth_service, BuiltInAuthService):
        raise TypeError("auth_service must be a BuiltInAuthService")
    policy_ref: dict[str, WorkspaceAuthorizationPolicy] = {}
    store = SQLiteWorkspaceMembershipStore(
        auth_service.database_path,
        authorize=lambda actor, action, workspace_id: (
            policy_ref["policy"].authorize_actor(actor, action, workspace_id)
            if "policy" in policy_ref else False
        ),
    )
    policy = WorkspaceAuthorizationPolicy(
        auth_service, store, authorize_global=authorize_global,
    )
    policy_ref["policy"] = policy
    return store, policy
