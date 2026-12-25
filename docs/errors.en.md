# Errors — English

`86` error keys. Canonical texts live in the code (`register_service_errors`); localized texts in `translations/errors.en.json`.

| Code | Status | Params | Remediation | Text |
|---|---|---|---|---|
| `error.400.already_workspace_member` | 400 | — | `fix_input` | User is already a member of this workspace |
| `error.400.bad_request` | 400 | — | `fix_input` | Bad request |
| `error.400.captcha_invalid` | 400 | — | `retry` | Captcha verification failed. Please try again. |
| `error.400.captcha_required` | 400 | — | `retry` | Captcha token is required. |
| `error.400.display_name_emoji` | 400 | — | `fix_input` | Display name cannot contain emoji |
| `error.400.display_name_forbidden_chars` | 400 | — | `fix_input` | Display name contains forbidden characters |
| `error.400.display_name_invisible_chars` | 400 | — | `fix_input` | Display name contains invisible characters |
| `error.400.display_name_too_short` | 400 | — | `fix_input` | Display name must be at least 2 characters |
| `error.400.expected_account_invalid` | 400 | — | `bug` | The expected account is not a valid account id |
| `error.400.expected_list` | 400 | — | `fix_input` | Expected a list of items |
| `error.400.field.blank` | 400 | `field` | `fix_input` | {field} may not be blank |
| `error.400.field.does_not_exist` | 400 | `field` | `fix_input` | {field} does not exist |
| `error.400.field.invalid` | 400 | `field` | `fix_input` | {field} is invalid |
| `error.400.field.invalid_choice` | 400 | `field` | `fix_input` | {field} is not a valid choice |
| `error.400.field.max_length` | 400 | `field`, `max_length` | `fix_input` | {field} must be at most {max_length} characters |
| `error.400.field.max_value` | 400 | `field`, `max_value` | `fix_input` | {field} must be at most {max_value} |
| `error.400.field.min_length` | 400 | `field`, `min_length` | `fix_input` | {field} must be at least {min_length} characters |
| `error.400.field.min_value` | 400 | `field`, `min_value` | `fix_input` | {field} must be at least {min_value} |
| `error.400.field.null` | 400 | `field` | `fix_input` | {field} may not be null |
| `error.400.field.required` | 400 | `field` | `fix_input` | {field} is required |
| `error.400.field.unique` | 400 | `field` | `fix_input` | {field} must be unique |
| `error.400.invalid_ad_id` | 400 | — | `fix_input` | Invalid advertisement ID |
| `error.400.invalid_invitation_phone` | 400 | — | `fix_input` | Not a valid international phone number |
| `error.400.invalid_provision_username` | 400 | — | `fix_input` | Invalid username for a provisioned account |
| `error.400.invalid_role` | 400 | — | `fix_input` | Invalid role |
| `error.400.invitation_already_used` | 400 | — | `fix_input` | Invitation has already been used |
| `error.400.invitation_declined` | 400 | — | `contact_support` | Invitation has been declined |
| `error.400.invitation_expired` | 400 | — | `contact_support` | Invitation has expired |
| `error.400.invitation_revoked` | 400 | — | `contact_support` | Invitation has been revoked |
| `error.400.payload_too_large` | 400 | `limit` | `fix_input` | The attached data is too large (limit {limit} bytes) |
| `error.400.phone_invitations_disabled` | 400 | — | `fix_input` | Invitations by phone number are not available here |
| `error.400.too_many_ids` | 400 | `requested`, `limit` | `fix_input` | Too many ids: {requested} requested, at most {limit} per batch request |
| `error.400.validation_error` | 400 | — | `fix_input` | Validation error |
| `error.400.verification_failed` | 400 | — | `verify` | Verification failed |
| `error.400.verification_invalid_factor` | 400 | — | `verify` | This verification factor is not available |
| `error.400.workspace_slug_taken` | 400 | — | `fix_input` | Workspace slug is already taken |
| `error.401.unauthorized` | 401 | — | `reauthenticate` | Authentication required |
| `error.402.entitlement_required` | 402 | — | `fix_input` | The workspace owner's plan does not include this feature |
| `error.402.member_limit_reached` | 402 | `limit` | `fix_input` | The workspace member limit ({limit}) has been reached |
| `error.402.payment_required` | 402 | — | `retry` | Payment required |
| `error.403.delegation_scope` | 403 | — | `bug` | This delegated access does not cover this request |
| `error.403.forbidden` | 403 | — | `retry` | You do not have permission to perform this action |
| `error.403.forbidden_workspace` | 403 | — | `contact_support` | You do not have access to this workspace |
| `error.403.last_owner_cannot_be_removed` | 403 | — | `fix_input` | The last owner cannot be removed; transfer ownership first |
| `error.403.membership_suspended` | 403 | `reason` | `fix_input` | Your membership in this workspace is suspended ({reason}) |
| `error.403.missing_capability` | 403 | `capability` | `contact_support` | Your role does not include the {capability} capability in this workspace |
| `error.403.network_blocked` | 403 | — | `contact_support` | Requests from this network are not allowed |
| `error.403.role_exceeds_inviter_rank` | 403 | `role` | `fix_input` | You cannot grant a role that outranks your own ({role}) |
| `error.403.verification_enrollment_required` | 403 | — | `verify` | Verification factor enrollment required |
| `error.403.verification_required` | 403 | — | `verify` | Additional verification required |
| `error.403.workspace_creation_closed` | 403 | — | `contact_support` | This instance does not allow you to create workspaces |
| `error.404.ad_not_found` | 404 | — | `retry` | Listing not found |
| `error.404.invitation_not_found` | 404 | — | `fix_input` | Invitation not found |
| `error.404.join_code_not_found` | 404 | — | `fix_input` | No workspace has this join code |
| `error.404.join_request_not_found` | 404 | — | `fix_input` | Join request not found |
| `error.404.member_not_found` | 404 | — | `fix_input` | Member not found in this workspace |
| `error.404.not_found` | 404 | — | `retry` | Requested resource not found |
| `error.404.verification_challenge_not_found` | 404 | — | `verify` | Verification challenge not found or expired |
| `error.404.workspace_not_found` | 404 | — | `fix_input` | Workspace not found |
| `error.405.method_not_allowed` | 405 | — | `retry` | Method not allowed |
| `error.406.not_acceptable` | 406 | — | `retry` | Not acceptable |
| `error.408.request_timeout` | 408 | — | `retry` | Request timeout |
| `error.409.account_mismatch` | 409 | — | `reauthenticate` | This request was made for an account that is not signed in here |
| `error.409.conflict` | 409 | — | `fix_input` | Resource already exists |
| `error.409.email_already_registered` | 409 | — | `reauthenticate` | An account with this email already exists — log in instead |
| `error.409.invitation_requires_phone_sign_in` | 409 | — | `reauthenticate` | This invitation was sent to a phone number — sign in with that number to accept it |
| `error.409.join_request_not_pending` | 409 | — | `fix_input` | This join request has already been decided or withdrawn |
| `error.409.join_request_pending` | 409 | — | `fix_input` | You already have a join request waiting for a decision here |
| `error.409.workspace_is_instance_default` | 409 | — | `fix_input` | This is the instance's default workspace and cannot be deleted; point the instance at another workspace first |
| `error.409.workspace_is_personal` | 409 | — | `fix_input` | A personal workspace cannot be deleted on this instance — it is recreated the next time you sign in |
| `error.410.gone` | 410 | — | `retry` | Resource has been permanently removed |
| `error.413.payload_too_large` | 413 | — | `retry` | Request body is too large |
| `error.415.unsupported_media_type` | 415 | — | `retry` | Unsupported media type |
| `error.422.unprocessable_entity` | 422 | — | `wait_and_retry` | Unprocessable entity |
| `error.423.locked` | 423 | — | `wait_and_retry` | Resource is locked |
| `error.423.verification_locked` | 423 | — | `wait_and_retry` | Too many failed attempts — verification locked |
| `error.429.invitation_grant_pending` | 429 | `retry_after` | `wait_and_retry` | A sign-in link for this invitation is still valid; you can request another one in {retry_after} seconds |
| `error.429.invitation_resend_cooldown` | 429 | `retry_after` | `wait_and_retry` | This invitation was emailed recently; you can send it again in {retry_after} seconds |
| `error.429.rate_limit` | 429 | `retry_after_display`, `retry_after`, `retry_after_minutes` | `wait_and_retry` | Too many attempts. Try again in {retry_after_display} ({retry_after} s, about {retry_after_minutes} min). |
| `error.429.too_many_requests` | 429 | — | `wait_and_retry` | Too many requests. Please try again later. |
| `error.500.internal` | 500 | — | `contact_support` | Something went wrong |
| `error.503.auth_unavailable` | 503 | — | `wait_and_retry` | The authentication service is unavailable; try again later |
| `error.503.billing_unavailable` | 503 | — | `wait_and_retry` | The billing service is unavailable; try again later |
| `error.503.mandate_unavailable` | 503 | — | `retry` | Cannot verify workspace mandate right now |
| `error.503.profiles_not_configured` | 503 | — | `contact_support` | This deployment has no profiles service configured, so a display name cannot be written here |
| `error.503.profiles_unavailable` | 503 | — | `wait_and_retry` | The profiles service is unavailable; try again later |
