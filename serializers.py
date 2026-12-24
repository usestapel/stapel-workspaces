"""Serializers for workspaces API."""

import re

from drf_spectacular.types import OpenApiTypes
from drf_spectacular.utils import extend_schema_field
from rest_framework import serializers
from stapel_core.django.api.errors import StapelValidationError
from stapel_core.django.api.serializers import StapelDataclassSerializer

from . import services
from .capabilities import effective_roles
from .conf import CREATE_POLICIES, phone_invitations_on
from .dto import (
    AuditEventResponse,
    PROVISIONED_USER_POLICIES,
    DisplayNameResponse,
    DisplayNameUpdateRequest,
    InstanceShapeResponse,
    InvitationSurfaceCapabilities,
    WorkspacesCapabilitiesResponse,
    InternalMembershipResponse,
    InvitationAcceptRequest,
    InvitationClaimResponse,
    InvitationPreviewResponse,
    InvitationResponse,
    AccessResponse,
    JoinCodeLookupResponse,
    JoinCodeResponse,
    JoinRequestApproveRequest,
    JoinRequestCreateRequest,
    JoinRequestDeclineRequest,
    JoinRequestResponse,
    MyInvitationResponse,
    MemberInviteRequest,
    MemberInviteResponse,
    MemberPasswordResetRequest,
    MemberPasswordResetResponse,
    MemberResponse,
    MemberUpdateRequest,
    PreferredWorkspaceRequest,
    PreferredWorkspaceResponse,
    ProvisionMemberRequest,
    ProvisionMemberResponse,
    RoleListResponse,
    RoleResponse,
    WorkspaceCreateRequest,
    WorkspaceListResponse,
    WorkspaceResponse,
    WorkspaceUpdateRequest,
)
from .errors import (
    ERR_400_INVALID_INVITATION_PHONE,
    ERR_400_PHONE_INVITATIONS_DISABLED,
    ERR_400_INVALID_PROVISION_USERNAME,
    ERR_400_INVALID_ROLE,
    ERR_400_PAYLOAD_TOO_LARGE,
)
from .models import Role, WorkspaceInvitation, WorkspaceType
from .phones import normalize_phone


def _attr(attrs, name):
    """A validated value whether DRF handed over a dict or the dataclass."""
    if isinstance(attrs, dict):
        return attrs.get(name)
    return getattr(attrs, name, None)


def _checked_payload(value):
    """An opaque host payload: a JSON object within PAYLOAD_MAX_BYTES."""
    from .conf import payload_max_bytes
    from .hooks import PayloadTooLarge, check_payload

    try:
        return check_payload(value)
    except TypeError:
        raise serializers.ValidationError("payload must be a JSON object")  # noqa: R002
    except PayloadTooLarge:
        raise StapelValidationError(
            ERR_400_PAYLOAD_TOO_LARGE, params={"limit": payload_max_bytes()}
        )

#: Local (slash-free) username canon — mirrors stapel-auth's
#: ``_LOCAL_USERNAME_RE`` (utils.py): the stock Django username alphabet.
#: Auth re-validates authoritatively in ``auth.provision_user``; this local
#: check exists to fail fast (before billing debits) with a workspaces-keyed
#: 400 instead of a cross-service roundtrip.
_LOCAL_USERNAME_RE = re.compile(r"^[\w.@+-]+\Z")


class WorkspaceResponseSerializer(StapelDataclassSerializer):
    #: Byte counts outgrow 32 bits, so the schema has to say ``int64``.
    int64_fields = ("storage_used_bytes", "storage_limit_bytes")

    def get_fields(self):
        fields = super().get_fields()
        # Annotated in place: declaring the fields would reorder the component.
        for name in self.int64_fields:
            extend_schema_field(OpenApiTypes.INT64)(fields[name])
        return fields

    class Meta:
        dataclass = WorkspaceResponse


class WorkspaceListResponseSerializer(StapelDataclassSerializer):
    # Declared so the nested rows use the field types of the single response.
    workspaces = WorkspaceResponseSerializer(many=True, required=False)

    class Meta:
        dataclass = WorkspaceListResponse


class PreferredWorkspaceRequestSerializer(StapelDataclassSerializer):
    class Meta:
        dataclass = PreferredWorkspaceRequest


class PreferredWorkspaceResponseSerializer(StapelDataclassSerializer):
    class Meta:
        dataclass = PreferredWorkspaceResponse


class WorkspaceCreateRequestSerializer(StapelDataclassSerializer):
    class Meta:
        dataclass = WorkspaceCreateRequest

    def validate_type(self, value):
        if value not in WorkspaceType.values:
            raise StapelValidationError(ERR_400_INVALID_ROLE)
        return value


class WorkspaceUpdateRequestSerializer(StapelDataclassSerializer):
    class Meta:
        dataclass = WorkspaceUpdateRequest

    def validate_settings(self, value):
        # The `security` block is typed (dto.WorkspaceSecuritySettings,
        # spec §C3): the known keys are validated here, extra keys pass
        # through verbatim (client extension via the serializer seam).
        if value is None:
            return value
        security = value.get("security")
        if security is None:
            return value
        if not isinstance(security, dict):
            raise StapelValidationError(
                "error.400.field.invalid", params={"field": "settings.security"}
            )
        for key in ("require_mfa", "connectors_allowed"):
            if key in security and not isinstance(security[key], bool):
                raise StapelValidationError(
                    "error.400.field.invalid",
                    params={"field": f"settings.security.{key}"},
                )
        # #90: the policies are an independent SET. The pre-0.13 singular
        # string is still accepted so a client that has not been updated
        # can keep PATCHing; `from_settings` reads either spelling.
        policies = security.get("provisioned_user_policies")
        if policies is not None:
            if not isinstance(policies, list) or any(
                p not in PROVISIONED_USER_POLICIES for p in policies
            ):
                raise StapelValidationError(
                    "error.400.field.invalid_choice",
                    params={"field": "settings.security.provisioned_user_policies"},
                )
        policy = security.get("provisioned_user_policy")
        if policy is not None and policy not in PROVISIONED_USER_POLICIES:
            raise StapelValidationError(
                "error.400.field.invalid_choice",
                params={"field": "settings.security.provisioned_user_policy"},
            )
        return value


class MemberResponseSerializer(StapelDataclassSerializer):
    class Meta:
        dataclass = MemberResponse


class InternalMembershipResponseSerializer(StapelDataclassSerializer):
    class Meta:
        dataclass = InternalMembershipResponse


class MemberInviteRequestSerializer(StapelDataclassSerializer):
    # Explicit override: the auto-generated field for an `Optional[str] =
    # None` dataclass attribute allows null but not BLANK — a "   " (or ""
    # after normalization) display_name must be accepted and treated as
    # "no hint given" (validate_display_name below), not rejected outright.
    display_name = serializers.CharField(
        required=False, allow_null=True, allow_blank=True, max_length=35
    )

    class Meta:
        dataclass = MemberInviteRequest

    def get_fields(self):
        # Phone invitations off: the field does not exist for this
        # deployment and emails are the only anchor, so they are required.
        fields = super().get_fields()
        if not phone_invitations_on():
            fields.pop("phones", None)
            fields["emails"].required = True
            fields["emails"].help_text = "One or more emails to invite"
        return fields

    def to_internal_value(self, data):
        # Phones sent to a deployment that has them off are refused, not
        # dropped: the inviter would believe those people were invited.
        if not phone_invitations_on() and hasattr(data, "get") and data.get("phones"):
            raise serializers.ValidationError(
                {"phones": StapelValidationError(ERR_400_PHONE_INVITATIONS_DISABLED).detail}
            )
        return super().to_internal_value(data)

    def validate_role(self, value):
        # Validated against the EFFECTIVE registry (builtin + settings
        # overlay) — custom product roles are invitable; granting `owner`
        # via invitation stays forbidden (hardcoded owner protection).
        if value == Role.OWNER or value not in effective_roles():
            raise StapelValidationError(ERR_400_INVALID_ROLE)
        return value

    def validate_emails(self, value):
        if not value and not phone_invitations_on():
            raise serializers.ValidationError("At least one email is required")  # noqa: R002
        return [e.lower().strip() for e in (value or [])]

    def validate_phones(self, value):
        normalized = []
        for raw in value or []:
            phone = normalize_phone(raw)
            if phone is None:
                raise StapelValidationError(ERR_400_INVALID_INVITATION_PHONE)
            normalized.append(phone)
        return list(dict.fromkeys(normalized))

    def validate_payload(self, value):
        return _checked_payload(value)

    def validate(self, attrs):
        attrs = super().validate(attrs)
        if not (_attr(attrs, "emails") or _attr(attrs, "phones")):
            raise serializers.ValidationError("At least one email or phone is required")  # noqa: R002
        return attrs

    def validate_display_name(self, value):
        # A hint, not the canonical name (that canon — including its own
        # character/emoji rules — lives in stapel-profiles; this module does
        # not import it, per this module's own "never import a sibling
        # module" convention (MODULE.md), so it does not re-derive that
        # validator here). The length ceiling (35, matching stapel-profiles'
        # Profile.display_name) is enforced by the field declaration above;
        # this just normalizes "given but blank" to "no hint" — a stray
        # space in the modal must not read as a distinct choice from
        # leaving the field empty.
        if value is None:
            return value
        value = value.strip()
        return value or None


class MemberInviteResponseSerializer(StapelDataclassSerializer):
    class Meta:
        dataclass = MemberInviteResponse


class InvitationResponseSerializer(StapelDataclassSerializer):
    class Meta:
        dataclass = InvitationResponse


class InvitationPreviewResponseSerializer(StapelDataclassSerializer):
    class Meta:
        dataclass = InvitationPreviewResponse


class InvitationClaimResponseSerializer(StapelDataclassSerializer):
    class Meta:
        dataclass = InvitationClaimResponse


class InvitationAcceptRequestSerializer(StapelDataclassSerializer):
    class Meta:
        dataclass = InvitationAcceptRequest


class MemberUpdateRequestSerializer(StapelDataclassSerializer):
    class Meta:
        dataclass = MemberUpdateRequest

    def validate_role(self, value):
        # Effective registry, not the hardcoded four: custom product roles
        # are assignable. Granting `owner` remains possible here — the view
        # gates it on the requester being an owner.
        if value not in effective_roles():
            raise StapelValidationError(ERR_400_INVALID_ROLE)
        return value


#: Storage ceiling for a display name, read off the model rather than typed
#: again: `WorkspaceInvitation.display_name_hint` and stapel-profiles'
#: `Profile.display_name` are both CharField(max_length=35), and the roster's
#: name-edit endpoints write one or the other. Sourcing it from the column
#: means the serializer cannot drift from what the database will accept.
DISPLAY_NAME_MAX_LENGTH = WorkspaceInvitation._meta.get_field(
    "display_name_hint"
).max_length


class DisplayNameUpdateRequestSerializer(StapelDataclassSerializer):
    """The one-field body of both roster name-edit PATCHes.

    Two rules, from two different owners, and the split is the point:

    * the **ceiling** (35) is a storage fact of the column being written and
      is declared here, so an over-long name answers with the fleet-standard
      ``error.400.field.max_length`` carrying ``{field, max_length}``;
    * everything else a name may or may not contain — minimum length,
      control and invisible characters, emoji — belongs to stapel-profiles'
      ``validate_display_name`` and is asked of it BY NAME over comm
      (``services.check_display_name`` -> ``profiles.validate_display_name``).
      This module holds no copy of those rules. A second, differently-strict
      name check living inside the framework that canonizes the first is the
      drift this whole surface was absorbed to avoid.
    """

    # Explicit override, same reason as MemberInviteRequestSerializer above:
    # the auto-generated field for `Optional[str] = None` allows null but not
    # BLANK, and "" / "   " must be accepted — that is how a name is CLEARED.
    display_name = serializers.CharField(
        required=False,
        allow_null=True,
        allow_blank=True,
        max_length=DISPLAY_NAME_MAX_LENGTH,
    )

    class Meta:
        dataclass = DisplayNameUpdateRequest

    def validate_display_name(self, value):
        """Trim, then hand the result to stapel-profiles' canon verbatim.

        A missing key, ``null``, ``""`` and ``"   "`` all normalize to ``""``
        — one PATCH field has no third state between "set it to this" and
        "clear it", and a stray space in the roster's inline editor must not
        read as a distinct choice from an empty box. The canon itself
        short-circuits on the empty string, so clearing a name never trips
        its two-character minimum.

        Where stapel-profiles publishes no reachable provider the canon is
        simply absent; nothing is substituted for it here. That case cannot
        reach a member's canonical name unchecked — the write itself is
        ``profiles.set_display_name``, which re-runs the canon INSIDE
        profiles and, when it cannot be called at all, answers 503 rather
        than storing anything. For an invitation's local name hint it leaves
        exactly the rule this module already applied to the same column at
        invite time: the storage ceiling and nothing else.
        """
        value = (value or "").strip()
        error_key = services.check_display_name(value)
        if error_key is not None:
            # stapel-profiles' OWN error keys (error.400.display_name_*),
            # which this module re-declares in its registry so they appear in
            # its contract. Not re-keyed: one refusal vocabulary for one
            # field, whichever service the refusal came from.
            raise StapelValidationError(error_key)
        return value


class DisplayNameResponseSerializer(StapelDataclassSerializer):
    class Meta:
        dataclass = DisplayNameResponse


class ProvisionMemberRequestSerializer(StapelDataclassSerializer):
    class Meta:
        dataclass = ProvisionMemberRequest

    def validate_username_local(self, value):
        # Fail fast on a malformed local part (workspaces-keyed 400) before
        # any billing debit or auth roundtrip. In particular '/' must not
        # smuggle extra namespace levels into the full
        # "{workspace_slug}/{local}" login. Auth re-validates
        # authoritatively (error.400.username_namespace_invalid).
        value = (value or "").strip()
        if not _LOCAL_USERNAME_RE.match(value) or "/" in value:
            raise StapelValidationError(ERR_400_INVALID_PROVISION_USERNAME)
        return value

    def validate_role(self, value):
        # Effective registry (builtin + settings overlay); provisioning an
        # owner is forbidden, same hardcoded owner protection as invites.
        if value == Role.OWNER or value not in effective_roles():
            raise StapelValidationError(ERR_400_INVALID_ROLE)
        return value


class ProvisionMemberResponseSerializer(StapelDataclassSerializer):
    class Meta:
        dataclass = ProvisionMemberResponse


class MemberPasswordResetRequestSerializer(StapelDataclassSerializer):
    class Meta:
        dataclass = MemberPasswordResetRequest

    # No first_login_policies field: the server decides which first-login
    # steps a reset demands (services.reset_member_password). A body that
    # still names them is ignored, not refused.


class MemberPasswordResetResponseSerializer(StapelDataclassSerializer):
    class Meta:
        dataclass = MemberPasswordResetResponse


class RoleResponseSerializer(StapelDataclassSerializer):
    class Meta:
        dataclass = RoleResponse


class RoleListResponseSerializer(StapelDataclassSerializer):
    class Meta:
        dataclass = RoleListResponse


class InternalPersonalWorkspaceResponseSerializer(serializers.Serializer):
    """Get-or-create result for a user's personal workspace (service-to-service)."""

    workspace_id = serializers.UUIDField(help_text="Personal workspace UUID.")


class InstanceShapeResponseSerializer(StapelDataclassSerializer):
    class Meta:
        dataclass = InstanceShapeResponse


class AuditEventResponseSerializer(StapelDataclassSerializer):
    class Meta:
        dataclass = AuditEventResponse


class JoinCodeResponseSerializer(StapelDataclassSerializer):
    class Meta:
        dataclass = JoinCodeResponse


class JoinCodeLookupResponseSerializer(StapelDataclassSerializer):
    class Meta:
        dataclass = JoinCodeLookupResponse


class JoinRequestCreateRequestSerializer(StapelDataclassSerializer):
    class Meta:
        dataclass = JoinRequestCreateRequest

    def validate_payload(self, value):
        return _checked_payload(value)


class JoinRequestApproveRequestSerializer(StapelDataclassSerializer):
    class Meta:
        dataclass = JoinRequestApproveRequest

    def validate_role(self, value):
        # Same registry rule as an invitation: any effective role but owner.
        if value is None:
            return value
        if value == Role.OWNER or value not in effective_roles():
            raise StapelValidationError(ERR_400_INVALID_ROLE)
        return value


class JoinRequestDeclineRequestSerializer(StapelDataclassSerializer):
    reason = serializers.CharField(
        required=False, allow_blank=True, max_length=500, default=""
    )

    class Meta:
        dataclass = JoinRequestDeclineRequest


class JoinRequestResponseSerializer(StapelDataclassSerializer):
    class Meta:
        dataclass = JoinRequestResponse


class AccessResponseSerializer(StapelDataclassSerializer):
    class Meta:
        dataclass = AccessResponse


class MyInvitationResponseSerializer(StapelDataclassSerializer):
    class Meta:
        dataclass = MyInvitationResponse


class InvitationSurfaceCapabilitiesSerializer(StapelDataclassSerializer):
    class Meta:
        dataclass = InvitationSurfaceCapabilities


class WorkspacesCapabilitiesResponseSerializer(StapelDataclassSerializer):
    invitations = InvitationSurfaceCapabilitiesSerializer()
    create_policy = serializers.ChoiceField(
        choices=sorted(CREATE_POLICIES),
        help_text="Who may create a workspace here (the effective WORKSPACE_CREATE_POLICY).",
    )

    class Meta:
        dataclass = WorkspacesCapabilitiesResponse
