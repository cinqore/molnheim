"""Single sign-on with OpenID Connect (doc/sso.md), a kind of sign-in method (accounts.methods): the authorization code flow
with PKCE. A provider is that of the environment, or a method that Administration manages; conf is its settings, those of molnheim.oidc_env. A person is known by the provider's issuer and subject, never by a name or address the provider
lets them choose: an account that exists already is joined by its owner, signed in, or with
its link_existing."""
import base64
import hashlib
import logging
import re
import secrets
from functools import lru_cache
from time import time

import jwt
import requests
from django.conf import settings
from django.contrib import messages
from django.contrib.auth import login
from django.contrib.auth.decorators import login_not_required
from django.contrib.auth.models import User
from django.core.exceptions import ValidationError
from django.db import IntegrityError, transaction
from django.http import Http404
from django.shortcuts import redirect
from django.urls import reverse
from django.utils.http import url_has_allowed_host_and_scheme, urlencode
from django.utils.translation import gettext as _
from django.utils.translation import gettext_lazy
from django.views.decorators.cache import never_cache
from django.views.decorators.http import require_GET, require_POST

from logs.audit import audit, write

from .gate import API_TEXT, OUT, barred
from .methods import BACKEND, EDITOR, SUPERUSER, Kind, follow, issuers_like, let_in, methods_that_open
from .models import ExternalIdentity, SignInMethod

logger = logging.getLogger(__name__)

TIMEOUT = 10
VALID = 600  # seconds between the start and the answer
ALGORITHMS = ["RS256", "RS384", "RS512", "PS256", "PS384", "PS512", "ES256", "ES384", "ES512", "EdDSA"]  # no shared-key ones
SESSION = "oidc"


class Refused(Exception):
    """The sign-in is not accepted; the text is for the page."""


DEFAULTS = {"client_secret": "", "name": "", "scopes": "openid profile email", "redirect_uri": "", "insecure": False, "username_claim": "preferred_username",
            "groups_claim": "groups", "group_access": "", "mapping": [], "mirror_groups": False, "create_users": True, "link_existing": False}


def of_method(method):
    return {**DEFAULTS, **{key: value for key, value in method.config.items() if value not in (None, "")}, "client_secret": str(method.secret or ""), "name": method.name}


def conf_of(pk):
    """The settings of a provider: a method's that is on, or for None those of the environment."""
    if pk is None:
        if not settings.OIDC:
            raise Http404
        given = [{"from": settings.OIDC[name], "to": key} for name, key in (("group_admins", SUPERUSER), ("group_staff", EDITOR)) if settings.OIDC.get(name)]
        return {**DEFAULTS, "mapping": given, **settings.OIDC}
    method = SignInMethod.objects.filter(pk=pk, kind="oidc", enabled=True).first()
    if method is None:
        raise Http404
    return of_method(method)


@lru_cache(maxsize=16)
def _discover(issuer, insecure, _hour):
    answer = requests.get(issuer.rstrip("/") + "/.well-known/openid-configuration", timeout=TIMEOUT)
    answer.raise_for_status()
    found = answer.json()
    if found["issuer"].rstrip("/") != issuer.rstrip("/"):
        raise ValueError("the provider names another issuer")
    for key in ("authorization_endpoint", "token_endpoint", "jwks_uri"):
        if not found[key].startswith("https://") and not insecure:
            raise ValueError(f"{key} is not https")
    return found, jwt.PyJWKClient(found["jwks_uri"], timeout=TIMEOUT)


def provider(conf):
    """(the provider's configuration, its keys), read again each hour."""
    return _discover(conf["issuer"], conf["insecure"], int(time() // 3600))


def callback_url(request, conf):
    return conf["redirect_uri"] or request.build_absolute_uri(reverse("accounts:oidc_callback"))


def _to_provider(request, pk, link=None):
    conf = conf_of(pk)
    try:
        found, _keys = provider(conf)
    except Exception as err:
        logger.error("single sign-on: the provider's configuration could not be read: %s", err)
        messages.error(request, _("The sign-in service cannot be reached. Try again, or sign in with a password."))
        return redirect("accounts:profile" if link else "accounts:login")
    verifier, state, nonce = secrets.token_urlsafe(48), secrets.token_urlsafe(24), secrets.token_urlsafe(24)
    after = request.GET.get("next", "")
    if not url_has_allowed_host_and_scheme(after, allowed_hosts={request.get_host()}, require_https=request.is_secure()):
        after = ""
    request.session[SESSION] = {"state": state, "nonce": nonce, "verifier": verifier, "next": after, "at": time(), "link": link, "method": pk}
    challenge = base64.urlsafe_b64encode(hashlib.sha256(verifier.encode()).digest()).rstrip(b"=").decode()
    query = urlencode({"response_type": "code", "client_id": conf["client_id"], "redirect_uri": callback_url(request, conf),
                       "scope": conf["scopes"], "state": state, "nonce": nonce,
                       "code_challenge": challenge, "code_challenge_method": "S256"})
    return redirect(found["authorization_endpoint"] + ("&" if "?" in found["authorization_endpoint"] else "?") + query)


@never_cache
@require_GET
@login_not_required
def start(request, pk=None):
    return _to_provider(request, pk)


@never_cache
@require_GET
def link(request, pk=None):
    """The signed-in user joins their account to the person the provider then names. A GET: the page's policy
    (form-action) lets no form lead to another site; the state guards the answer."""
    return _to_provider(request, pk, link=request.user.pk)


@require_POST
def unlink(request, pk=None):
    if not request.user.has_usable_password():
        messages.error(request, _("Without single sign-on you could not sign in: the account has no password."))
        return redirect("accounts:profile")
    with audit(request, None, f"User {request.user.username}", "disconnect single sign-on"):
        issuer = SignInMethod.objects.filter(pk=pk, kind="oidc").values_list("config__issuer", flat=True).first() if pk else settings.OIDC.get("issuer")
        ExternalIdentity.objects.filter(issuers_like(issuer), user=request.user).delete()
    messages.success(request, _("Single sign-on is disconnected from your account."))
    return redirect("accounts:profile")


def _claims(request, conf, kept, code):
    """The claims of the ID token the code gives, checked; with those of the userinfo endpoint."""
    found, keys = provider(conf)
    data = {"grant_type": "authorization_code", "code": code, "redirect_uri": callback_url(request, conf), "code_verifier": kept["verifier"]}
    methods = found.get("token_endpoint_auth_methods_supported") or ["client_secret_basic"]
    auth = None
    if not conf["client_secret"]:
        data["client_id"] = conf["client_id"]
    elif "client_secret_basic" in methods:
        auth = (requests.utils.quote(conf["client_id"], safe=""), requests.utils.quote(conf["client_secret"], safe=""))
    else:
        data.update(client_id=conf["client_id"], client_secret=conf["client_secret"])
    answer = requests.post(found["token_endpoint"], data=data, auth=auth, timeout=TIMEOUT)
    answer.raise_for_status()
    tokens = answer.json()
    token = tokens["id_token"]
    claims = jwt.decode(token, keys.get_signing_key_from_jwt(token).key, algorithms=ALGORITHMS, audience=conf["client_id"],
                        issuer=found["issuer"], leeway=60, options={"require": ["exp", "iat", "sub", "aud", "iss"]})
    if not secrets.compare_digest(str(claims.get("nonce", "")), kept["nonce"]):
        raise ValueError("wrong nonce")
    if isinstance(claims["aud"], list) and len(claims["aud"]) > 1 and claims.get("azp") != conf["client_id"]:
        raise ValueError("the token is for another client")
    if conf["groups_claim"] not in claims and tokens.get("access_token") and found.get("userinfo_endpoint"):
        more = requests.get(found["userinfo_endpoint"], headers={"Authorization": f"Bearer {tokens['access_token']}"}, timeout=TIMEOUT)
        more.raise_for_status()
        more = more.json()
        if more.get("sub") == claims["sub"]:
            claims = {**more, **claims}
    return claims


def _groups(conf, claims):
    value = claims.get(conf["groups_claim"]) or []
    return {str(name) for name in ([value] if isinstance(value, str) else value)}


def _username(conf, claims):
    name = str(claims.get(conf["username_claim"]) or claims.get("email") or "")
    name = re.sub(r"[^\w.@+-]", "", name)[:150]
    if not name:
        raise Refused(_("The sign-in service sent no user name."))
    return name


def _user(conf, claims):
    """The account of the person, made or joined as the settings say."""
    issuer, subject = claims["iss"], str(claims["sub"])[:255]
    groups = _groups(conf, claims)
    if not let_in(conf, groups.__contains__):
        raise Refused(_("Your account may not use this panel."))
    with transaction.atomic():
        known = ExternalIdentity.objects.select_related("user").filter(issuer=issuer, subject=subject).first()
        if known:
            user = known.user
        else:
            name = _username(conf, claims)
            user = User.objects.filter(username__iexact=name).first()
            if user is not None:
                if not conf["link_existing"]:
                    raise Refused(_("The panel has a user named %(name)s already. Sign in with its password once and connect single "
                                    "sign-on on your profile.") % {"name": name})
                if ExternalIdentity.objects.filter(user=user, issuer=issuer).exists():
                    raise Refused(_("The user %(name)s belongs to another person at the sign-in service.") % {"name": name})
            elif not conf["create_users"]:
                raise Refused(_("The panel has no account for you. Ask an administrator for one."))
            else:
                user = User(username=name)
                user.set_unusable_password()
                try:
                    user.full_clean(exclude=["password"])
                    user.save()
                except (ValidationError, IntegrityError):
                    raise Refused(_("The panel could not make an account for you. Ask an administrator.")) from None
                write("-", "-", "-", f"User {user.username}: add: first single sign-on", True)
            ExternalIdentity.objects.create(user=user, issuer=issuer, subject=subject)
        if not user.has_usable_password():  # an account with a password is the panel's to manage
            _follow(conf, user, claims, groups)
    return user


def _follow(conf, user, claims, groups):
    """Names and address as the provider has them now, and what its groups give."""
    fields = {}
    for field, claim in (("first_name", "given_name"), ("last_name", "family_name")):
        if claims.get(claim):
            fields[field] = str(claims[claim])[:150]
    email = str(claims.get("email") or "")[:254]
    if email and claims.get("email_verified", True) and not User.objects.filter(email__iexact=email).exclude(pk=user.pk).exists():
        fields["email"] = email
    changed = [field for field, value in fields.items() if getattr(user, field) != value]
    for field in changed:
        setattr(user, field, fields[field])
    if changed:
        user.save(update_fields=changed)
        write("-", "-", "-", f"User {user.username}: change {', '.join(changed)}: single sign-on", True)
    follow(user, conf, groups.__contains__, groups, "single sign-on")


@never_cache
@require_GET
@login_not_required
def callback(request):
    kept = request.session.pop(SESSION, None)
    if kept is None and not methods_that_open("oidc"):
        raise Http404
    back = "accounts:profile" if kept and kept["link"] else "accounts:login"
    try:
        if not kept or not secrets.compare_digest(request.GET.get("state", "").encode(), kept["state"].encode()) or time() - kept["at"] > VALID:
            raise Refused(_("The sign-in took too long or was started in another window. Try again."))
        conf = conf_of(kept["method"])
        if "code" not in request.GET:
            logger.warning("single sign-on refused: %.200r", request.GET.get("error", ""))
            raise Refused(_("The sign-in service did not sign you in."))
        try:
            if request.GET.get("iss", conf["issuer"]).rstrip("/") != conf["issuer"].rstrip("/"):  # another provider's answer
                raise ValueError("the answer is of another issuer")
            claims = _claims(request, conf, kept, request.GET["code"])
        except (requests.RequestException, jwt.PyJWTError, ValueError, KeyError, TypeError) as err:
            logger.error("single sign-on failed: %s: %.300s", type(err).__name__, err)
            raise Refused(_("The sign-in service's answer could not be checked. Try again, or tell an administrator.")) from None
        if kept["link"]:
            return _join(request, kept, claims)
        user = _user(conf, claims)
        if not user.is_active:
            raise Refused(_("Your access to the panel has ended."))
        if (why := barred(user)) in OUT:
            raise Refused(API_TEXT[why])
    except Refused as refusal:
        messages.error(request, str(refusal))
        return redirect(back)
    login(request, user, backend=BACKEND)
    return redirect(kept["next"] or settings.LOGIN_REDIRECT_URL)


def _join(request, kept, claims):
    if not request.user.is_authenticated or request.user.pk != kept["link"]:
        raise Refused(_("Sign in again and connect single sign-on from your profile."))
    issuer, subject = claims["iss"], str(claims["sub"])[:255]
    if ExternalIdentity.objects.filter(issuer=issuer, subject=subject).exclude(user=request.user).exists():
        raise Refused(_("Another user of the panel is connected to this sign-in."))
    with audit(request, None, f"User {request.user.username}", "connect single sign-on"), transaction.atomic():
        ExternalIdentity.objects.filter(user=request.user, issuer=issuer).delete()
        ExternalIdentity.objects.create(user=request.user, issuer=issuer, subject=subject)
    messages.success(request, _("Single sign-on is connected to your account."))
    return redirect("accounts:profile")


class OpenId(Kind):
    slug, title, icon = "oidc", gettext_lazy("OpenID Connect"), "person-badge"
    about = gettext_lazy("Single sign-on: users are sent to your provider, such as Keycloak, Authentik, Microsoft Entra ID or Google, and come back signed in.")
    open, connect, disconnect = "accounts:oidc_start_with", "accounts:oidc_link_with", "accounts:oidc_unlink_with"

    def issuers(self, method):
        return issuers_like(method.config.get("issuer"))

    def told(self, method):
        return method.config.get("issuer", "")

    def try_out(self, method, name=""):
        conf = of_method(method)
        try:
            found, _keys = _discover.__wrapped__(conf["issuer"], conf["insecure"], 0)
            keys = requests.get(found["jwks_uri"], timeout=TIMEOUT)
            keys.raise_for_status()
            count = len(keys.json()["keys"])
        except (requests.RequestException, ValueError, KeyError, TypeError, AttributeError) as err:
            return [(False, _("The provider's configuration could not be read: %(why)s") % {"why": str(err)[:300]})]
        rows = [(True, _("The provider answers, and has %(count)s signing keys.") % {"count": count})]
        missing = set(conf["scopes"].split()) - set(found.get("scopes_supported") or conf["scopes"].split())
        if missing:
            rows.append((None, _("The provider does not list these scopes: %(names)s.") % {"names": ", ".join(sorted(missing))}))
        rows.append((None, _("Whether the client and its secret are right shows at the first sign-in: try it in a private window before you rely on it.")))
        return rows
