from django.contrib import admin

from stapel_core.django.admin.base import StapelModelAdmin

from .models import JoinRequest, Workspace, WorkspaceInvitation, WorkspaceMember


@admin.register(Workspace)
class WorkspaceAdmin(admin.ModelAdmin):
    list_display = ["name", "slug", "type", "owner", "storage_used_bytes", "created_at"]
    list_filter = ["type", "created_at"]
    search_fields = ["name", "slug", "owner__email"]
    readonly_fields = ["id", "created_at", "updated_at"]


@admin.register(WorkspaceMember)
class WorkspaceMemberAdmin(admin.ModelAdmin):
    list_display = [
        "workspace", "user", "role", "invited_at", "accepted_at",
        "provisioned", "suspended_at", "suspension_reason",
    ]
    list_filter = ["role", "provisioned", "suspension_reason"]
    search_fields = ["workspace__name", "user__email"]
    readonly_fields = ["id", "invited_at"]


@admin.register(WorkspaceInvitation)
class WorkspaceInvitationAdmin(StapelModelAdmin):
    # secret category (AS-3): superuser-only at the admin layer, `token`
    # masked — it is a bearer capability (secrets.token_urlsafe) email-gated
    # only at accept time, not safe to show in plaintext to any staff.
    list_display = ["workspace", "email", "phone", "role", "expires_at", "accepted_at", "revoked_at"]
    list_filter = ["role", "accepted_at", "revoked_at"]
    search_fields = ["workspace__name", "email", "phone"]
    readonly_fields = ["id", "created_at"]
    secret_fields = ("token",)  # explicit — pattern detection would match too


@admin.register(JoinRequest)
class JoinRequestAdmin(admin.ModelAdmin):
    list_display = ["workspace", "user", "status", "role", "created_at", "decided_at"]
    list_filter = ["status"]
    search_fields = ["workspace__name", "user__email"]
    readonly_fields = ["id", "created_at", "updated_at"]
