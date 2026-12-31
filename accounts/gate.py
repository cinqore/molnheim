"""What stands between a signed-in user and the panel: an account whose last day passed, a password
to change, a one-time code to set up, no role that lets them in. The pages (accounts.middleware), API
tokens (accounts.auth) and native clients (accounts.devices) all ask barred()."""
from django.conf import settings
from django.contrib.auth.models import User
from django.db import transaction
from django.db.models import Q
from django.utils import timezone
from django.utils.translation import gettext_lazy as _
from django_otp.plugins.otp_totp.models import TOTPDevice

from appsettings.settings import app_settings, switched_on

from .models import ExternalIdentity, Role, UserAttributes

EXPIRED, PASSWORD, OTP, NO_PAGES, NO_API = "expired", "password", "otp", "no_pages", "no_api"
OUT = (EXPIRED, NO_PAGES)  # no page is theirs to see, and none of the panel's helps them
API_TEXT = {
    EXPIRED: _("Your access to the panel has ended."),
    PASSWORD: _("Change your password before using the API."),
    OTP: _("Set up two-factor sign-in in the panel before using the API."),
    NO_PAGES: _("Your account may not sign in to the panel yet. Ask an administrator to put you in a group that may."),
    NO_API: _("Your account may not use the API. Ask an administrator to put you in a group that may."),
}


def may_sign_in(user):
    return not settings.ACCESS_NEEDS_ROLE or user.has_perm("accounts.sign_in")


def opens(groups):
    """Whether one of the groups lets its members sign in."""
    return not settings.ACCESS_NEEDS_ROLE or groups.filter(permissions__content_type__app_label="accounts", permissions__codename="sign_in").exists()


def may_use_api(user):
    return not settings.ACCESS_NEEDS_ROLE or user.has_perm("accounts.use_api")


def needs_otp(user):
    """Whether the settings or a role of the user ask for a one-time code they have not set up."""
    if not switched_on("TWO_FACTOR"):
        return False
    if not user.has_usable_password() and "django_auth_ldap.backend.LDAPBackend" not in settings.AUTHENTICATION_BACKENDS:
        issuers = list(ExternalIdentity.objects.filter(user=user).values_list("issuer", flat=True))
        if issuers and all(issuer.startswith("http") for issuer in issuers):
            return False  # signs in with single sign-on only: the second factor is the provider's
    who = getattr(app_settings, "TWO_FACTOR_REQUIRED", "nobody")
    asked = who == "everyone" or who == "administrators" and user.is_superuser
    return ((asked or Role.objects.filter(require_otp=True, groups__user=user).exists())
            and not TOTPDevice.objects.filter(user=user, confirmed=True).exists())


def barred(user, pages=True, api=False):
    """Why the user is kept from the pages, the API or both, whichever is asked for, or None."""
    row = UserAttributes.objects.filter(user=user).filter(
        Q(must_change_password=True) | Q(expires_on__isnull=False)).first()
    if row and row.expires_on and row.expires_on < timezone.localdate() and not user.is_superuser:
        return EXPIRED
    if pages and not may_sign_in(user):
        return NO_PAGES
    if api and not may_use_api(user):
        return NO_API
    if not pages and not may_sign_in(user):
        return None  # a script's account: it has no page to do the rest on, and its tokens are an administrator's to give
    if row and row.must_change_password:
        return PASSWORD
    return OTP if needs_otp(user) else None


def end_expired():
    """Blocks the users whose last day passed, as an administrator would: signed out, their API tokens
    and passkeys deleted. A periodic task of the worker; barred() stops them before it runs."""
    from logs.audit import write
    from .sessions import end_sessions, forget_ways_in

    for user in User.objects.filter(is_active=True, is_superuser=False, userattributes__expires_on__lt=timezone.localdate()):
        with transaction.atomic():
            if not User.objects.filter(pk=user.pk, is_active=True).update(is_active=False):
                continue
            forget_ways_in(user, user.has_usable_password())
            end_sessions(user)
        write("-", "-", "-", f"User {user.username}: block: access ended", True)
