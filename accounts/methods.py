"""The ways to sign in, one framework for all (doc/sign-in.md): each kind is a Kind here, and each method of a kind, such as one LDAP server, is a SignInMethod that
Administration manages. Those of the environment (MOLNHEIM_LDAP_*, MOLNHEIM_OIDC_*) are shown beside them and are not changed there.

A name and a password go through Backend, which asks the methods that may know the user; a kind with pages of its own (open is set) has a button on the sign-in
page instead. A new kind subclasses Kind or ByPassword, is listed in kinds(), and has a form for its settings in accounts.method_forms."""
import logging
import re

from django.conf import settings
from django.contrib.auth.backends import ModelBackend
from django.contrib.auth.models import Group, User
from django.db.models import Q
from django.urls import reverse
from django.utils.translation import gettext, ngettext
from django.utils.translation import gettext_lazy as _

from logs.audit import write

from .models import ExternalIdentity, SignInMethod
from .sessions import end_sessions_of

logger = logging.getLogger(__name__)
BACKEND = "accounts.methods.Backend"  # of every session, whichever method let the user in
ENV_LDAP = "django_auth_ldap.backend.LDAPBackend"


class Kind:
    slug = title = icon = about = ""
    many = True  # there can be several of it
    password = False  # it checks a name and a password
    open = None  # the page its button on the sign-in page leads to

    def may_know(self, method, user, name):
        """Whether to ask it for the name; user: the panel's of that name, or None."""
        return True

    def check(self, method, request, name, password):
        """The user, or None."""
        raise NotImplementedError

    def try_out(self, method, name=""):
        """[(True, None or False: how it went, text)], one row a step; name: a user to look for. Nothing is saved."""
        return []

    lists_groups = cut = False

    def groups(self, method):
        """[(the name, what is written about it)] of the server's groups, to choose from in the form; [] where it cannot tell (lists_groups)."""
        return []

    def told(self, method):
        """One line about it for the list."""
        return ""

    def issuers(self, method):
        """A Q of the ExternalIdentity rows of its users, or None when it has no users of its own."""
        return None


class Internal(Kind):
    slug, title, icon = "internal", _("Internal users"), "person-lock"
    about = _("Users whose password the panel keeps.")
    many, password = False, True

    def may_know(self, method, user, name):
        # one that has never had a password here belongs to another method. A name that nobody has is asked too: it takes as long as a wrong password
        return user is None or user.has_usable_password()

    def check(self, method, request, name, password):
        user = ModelBackend().authenticate(request, username=name, password=password)
        # the way back in when nothing else works
        return user if user is None or method.enabled or user.is_superuser else None

    def told(self, method):
        count = User.objects.filter(is_active=True).exclude(password__startswith="!").count()
        return ngettext("%(count)s user with a password", "%(count)s users with a password", count) % {"count": count}


def kinds():
    from .directory import Ldap
    from .oidc import OpenId

    return {kind.slug: kind for kind in (Internal(), Ldap(), OpenId())}


def issuers_like(issuer):
    """Of an address, with or without the slash at its end."""
    issuer = (issuer or "-").rstrip("/")
    return Q(issuer__in=[issuer, issuer + "/"])


def internal():
    return SignInMethod.objects.filter(kind="internal").first() or SignInMethod(kind="internal", name="Internal users")


def of_environment():
    """[(kind, name, one line)] of those that .env or config/local_settings.py sets up."""
    known, found = kinds(), []
    if ENV_LDAP in settings.AUTHENTICATION_BACKENDS:
        found.append((known["ldap"], "LDAP", str(getattr(settings, "AUTH_LDAP_SERVER_URI", ""))))
    if settings.OIDC:
        found.append((known["oidc"], settings.OIDC["name"] or gettext("single sign-on"), settings.OIDC["issuer"]))
    return found


SUPERUSER, EDITOR = "superuser", "staff"  # what a mapping can give beside a group, whose key is its id


def gives(conf, has):
    """(what the groups of a person give, all that groups there can give): keys of the mapping, [{"from": a group there, "to": key}]. has: whether the person is in one."""
    mapping = conf.get("mapping") or []
    return {row["to"] for row in mapping if has(row["from"])}, {row["to"] for row in mapping}


def let_in(conf, has):
    """Whether the person may use the panel, by the group that .env can name for it: a method of the panel has none, there a role says it.
    A superuser need not be in the other group too."""
    return not conf.get("group_access") or has(conf["group_access"]) or SUPERUSER in gives(conf, has)[0]


def follow(user, conf, has, names, why):
    """Gives the user what their groups at the server say now, and takes back what another group of theirs gave before. Groups of the panel that the mapping does not name
    are left as they are, unless mirror_groups is on: then the user is in those of the same names (names) too, and in no others."""
    if user.has_usable_password():  # an account with a password is the panel's to manage
        return
    mine, every = gives(conf, has)
    flags = {}
    if SUPERUSER in every:
        flags["is_superuser"] = SUPERUSER in mine
    if every & {SUPERUSER, EDITOR}:
        flags["is_staff"] = bool(mine & {SUPERUSER, EDITOR})
    changed = [field for field, value in flags.items() if getattr(user, field) != value]
    for field in changed:
        setattr(user, field, flags[field])
    if changed:
        user.save(update_fields=changed)
    before = set(user.groups.all())
    if conf.get("mirror_groups"):
        after = set(Group.objects.filter(name__in=names))
    else:
        after = {group for group in before if str(group.pk) not in every}
    after |= set(Group.objects.filter(pk__in=[key for key in mine if key.isdecimal()]))
    if before != after:
        user.groups.set(after)
        changed.append("groups: " + (", ".join(sorted(group.name for group in after)) or "none"))
    if changed:
        write("-", "-", "-", f"User {user.username}: change {', '.join(changed)}: {why}"[:900], True)


SAME = "same"  # in a form: the group of the panel with the same name, made when there is none


def short_name(there):
    """ops of CN=ops,OU=Groups,DC=example,DC=com, and of ops."""
    first = re.match(r"\s*(?:cn|ou)\s*=\s*((?:\\.|[^,\\])+)", there, re.IGNORECASE)
    return re.sub(r"\\(.)", r"\1", first.group(1) if first else there).strip()[:150]


def title_of(row):
    """What a line of the mapping gives, in words."""
    if row["to"] in (SUPERUSER, EDITOR):
        return gettext("Superuser") if row["to"] == SUPERUSER else gettext("Template editor")
    if row["to"] == SAME:
        return short_name(row["from"])
    return Group.objects.filter(pk=row["to"]).values_list("name", flat=True).first() or "–"


def mapped_to(group):
    """[(method, the group there)] of those whose members are put in this group."""
    return [(method, row["from"]) for method in SignInMethod.objects.all() for row in method.config.get("mapping") or [] if row["to"] == str(group.pk)]


def methods_that_open(slug=None):
    """[(kind, method, or None for that of the environment, name)] of the ways in that have a page of their own."""
    known, found = kinds(), []
    if settings.OIDC and slug in (None, "oidc"):
        found.append((known["oidc"], None, settings.OIDC.get("name") or gettext("single sign-on")))
    for method in SignInMethod.objects.filter(enabled=True, **({"kind": slug} if slug else {})):
        kind = known.get(method.kind)
        if kind and kind.open:
            found.append((kind, method, method.name))
    return found


def buttons():
    """[(name, address)] for the sign-in page."""
    return [(name, reverse(kind.open, args=[method.pk]) if method else reverse("accounts:oidc_start")) for kind, method, name in methods_that_open()]


def connections(user):
    """For the profile: [{name, joined, connect, disconnect}] of the ways in that an account can be joined to."""
    rows = []
    for kind, method, name in methods_that_open():
        issuers = kind.issuers(method) if method else issuers_like(settings.OIDC["issuer"])
        address = (lambda which: reverse(which, args=[method.pk])) if method else (lambda which: reverse(which.removesuffix("_with")))
        rows.append({"name": name, "joined": ExternalIdentity.objects.filter(issuers, user=user).exists(), "connect": address(kind.connect),
                     "disconnect": address(kind.disconnect), "by_password": False})
    if user.has_usable_password():  # else it is where the account comes from
        known = kinds()
        for method in SignInMethod.objects.filter(enabled=True):
            if isinstance(kind := known.get(method.kind), ByPassword):
                rows.append({"name": method.name, "joined": ExternalIdentity.objects.filter(kind.issuers(method), user=user).exists(), "by_password": True,
                             "connect": reverse("accounts:directory_join", args=[method.pk]), "disconnect": reverse("accounts:directory_leave", args=[method.pk])})
    return rows


def users_of(method):
    """The accounts that sign in with it."""
    issuers = kinds()[method.kind].issuers(method) if method.pk else None
    return User.objects.none() if issuers is None else User.objects.filter(identities__in=ExternalIdentity.objects.filter(issuers)).distinct()


def users_kept(method):
    """The identities of the method with a password that is kept for when its server is down."""
    issuers = kinds()[method.kind].issuers(method)
    return ExternalIdentity.objects.none() if issuers is None else ExternalIdentity.objects.filter(issuers).exclude(kept="")


def closed(user):
    """Whether every way in that the user has was turned off here: then no token or passkey of theirs works either."""
    off = list(SignInMethod.objects.filter(enabled=False))
    if not off:
        return False
    known, ids, identities = kinds(), {method.pk for method in off}, ExternalIdentity.objects.filter(user=user)
    if user.has_usable_password() and (user.is_superuser or not any(method.kind == "internal" for method in off)):
        return False
    if not user.has_usable_password() and ENV_LDAP in settings.AUTHENTICATION_BACKENDS and not identities.exists():
        return False
    if settings.OIDC and identities.filter(issuers_like(settings.OIDC["issuer"])).exists():
        return False
    theirs = {method.pk for method in SignInMethod.objects.exclude(kind="internal")
              if method.kind in known and identities.filter(known[method.kind].issuers(method)).exists()}
    return bool(theirs or user.has_usable_password()) and theirs <= ids


def shut_out(users):
    """Ends the sessions of those of the users for whom no way in is left; how many they are."""
    gone = {str(user.pk) for user in users if closed(user)}
    end_sessions_of(gone)
    return len(gone)


def administrator_left():
    """Whether an administrator could still sign in: with a password here, or with a method that is on."""
    return any(user.has_usable_password() or not closed(user) and user.identities.exists() for user in User.objects.filter(is_superuser=True, is_active=True))


class Backend(ModelBackend):
    """The only one that checks passwords, but for an LDAP server of the environment, which comes after it."""

    def authenticate(self, request, username=None, password=None, **credentials):
        name = username if username is not None else credentials.get(User.USERNAME_FIELD)
        if not name or not password:
            return None
        known = kinds()
        user = named(name) or by_email(name)
        name = user.username if user else name
        for method in [internal(), *SignInMethod.objects.filter(enabled=True).exclude(kind="internal")]:
            kind = known.get(method.kind)
            # a password goes to no server that has nothing to do with the user
            if kind is None or not kind.password or not kind.may_know(method, user, name):
                continue
            found = kind.check(method, request, name, password)
            if found is not None and self.user_can_authenticate(found):
                return found
        return None


def named(name):
    return User.objects.filter(username=name).first() or User.objects.filter(username__iexact=name).first()


def by_email(address):
    """The user of an e-mail address, when it is of one alone."""
    users = User.objects.filter(email__iexact=address)[:2] if "@" in address else ()
    return users[0] if len(users) == 1 else None


class ByPassword(Kind):
    """A kind that asks a server about a name and a password. An account belongs to the method by its identity, <kind>:<method>: a panel user who has the name
    already is taken over only where the method says so, and never an administrator who has a password here."""
    password = True

    def issuer(self, method):
        return f"{self.slug}:{method.pk}"

    def issuers(self, method):
        return Q(issuer=self.issuer(method))

    def proves(self, method, name, password):
        """Who the server says it is (the subject of the identity) when the password is right and they may use the panel, else None. Makes and changes nothing."""
        raise NotImplementedError

    def may_know(self, method, user, name):
        if user is None:  # an address that the panel does not know may be of a user it knows by name: the server tells the name
            return "@" in name or bool(method.config.get("create_users", True))
        if ExternalIdentity.objects.filter(self.issuers(method), user=user).exists():
            return True
        # an account without any way in of its own waits for its first sign-in: made by .env's LDAP, or by an administrator without a password
        return not user.has_usable_password() and not user.is_superuser and not user.identities.exists()

    def welcome(self, method, user, subject, new):
        """Notes that the user has signed in with the method, for the first time or again."""
        if new:
            write("-", "-", "-", f"User {user.username}: add: first sign-in with {method}", True)
        ExternalIdentity.objects.update_or_create(user=user, issuer=self.issuer(method), defaults={"subject": subject})
        return user

    def of_name(self, method, name):
        """The rows of try_out about the panel's own side of a user."""
        user = named(name)
        if user and not self.may_know(method, user, name):
            return [(False, gettext("They cannot sign in with it yet: the panel has a user of that name already, with a password of its own. That user signs in with that password, opens their profile and chooses Connect under Other ways to sign in."))]
        if user is None and not method.config.get("create_users", True):
            return [(False, gettext("But the panel has no account for them, and makes none."))]
        return []
