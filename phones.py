"""Phone anchors of invitations: E.164 normalisation and masking.

The same normalisation stapel-auth applies to a phone it verifies
(``phonenumbers`` parse with no default region, ``is_valid_number``, E.164),
so a number typed into an invitation and the number an account verified
compare as equal strings.
"""
from __future__ import annotations

import phonenumbers


def normalize_phone(value) -> str | None:
    """E.164 form of *value* (``+79991234567``), or ``None`` if it is not a
    valid international number."""
    if not isinstance(value, str) or not value.strip():
        return None
    try:
        parsed = phonenumbers.parse(value.strip(), None)
    except phonenumbers.NumberParseException:
        return None
    if not phonenumbers.is_valid_number(parsed):
        return None
    e164 = phonenumbers.format_number(parsed, phonenumbers.PhoneNumberFormat.E164)
    return e164 if len(e164) <= 16 else None


def mask_phone(phone: str) -> str:
    """Mask a phone for the public invitation preview: ``+7******67``.

    The country prefix and the last two digits survive — enough for the
    invitee to recognise their own number, useless for harvesting.
    """
    if not phone:
        return ""
    digits = phone.lstrip("+")
    try:
        country = str(phonenumbers.parse(phone, None).country_code)
    except phonenumbers.NumberParseException:
        country = digits[:1]
    tail = digits[-2:]
    hidden = max(0, len(digits) - len(country) - len(tail))
    return f"+{country}{'*' * hidden}{tail}"


def verified_phone_of(user) -> str | None:
    """The user's phone in E.164 if the account VERIFIED it, else ``None``.

    Reads the two fields stapel-core's user model carries
    (``phone``, ``is_phone_verified``); a user model without them has no
    verified phone.
    """
    if not getattr(user, "is_phone_verified", False):
        return None
    return normalize_phone(getattr(user, "phone", "") or "")
