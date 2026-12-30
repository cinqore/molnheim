"""Sign-in with an LDAP server or Active Directory that Administration manages (accounts.methods), with django-auth-ldap. An account is known to belong to the server
by its identity, ldap:<method>: a panel user who has the name already is not taken over, unless the method says so."""
import hashlib
import logging
import re

from django.conf import settings
from django.contrib.auth.models import User
from django.utils.translation import gettext, gettext_lazy as _

from .methods import ByPassword, follow, gives, let_in, named, title_of, SUPERUSER

logger = logging.getLogger(__name__)
ACTIVE, NAMES, UNIQUE = "ad", "names", "unique"
SCHEMAS = [(ACTIVE, "Active Directory"), (NAMES, "OpenLDAP, groupOfNames"), (UNIQUE, "OpenLDAP, groupOfUniqueNames")]
MOST = 5000  # groups that the form offers
FILTERS = {ACTIVE: "(sAMAccountName=%(user)s)", NAMES: "(uid=%(user)s)", UNIQUE: "(uid=%(user)s)"}


def subject_of(dn):
    dn = dn.lower()
    return dn if len(dn) <= 255 else hashlib.sha256(dn.encode()).hexdigest()


PLACE = re.compile(r"\(\s*([\w;-]+)\s*=\s*%\(user\)s\s*\)")  # of the user's name in a filter


def _filter(method, name):
    """The filter for a user; for an e-mail address it takes the attributes of one too, in the same place of the filter."""
    base = method.config.get("user_filter") or FILTERS[method.config.get("schema", ACTIVE)]
    if "@" not in name:
        return base
    more = "(mail=%(user)s)" + ("(userPrincipalName=%(user)s)" if method.config.get("schema", ACTIVE) == ACTIVE else "")
    return PLACE.sub(lambda found: f"(|{found.group(0)}{more})", base)


def _name(method, found):
    """The user name of a person that was found, as the directory has it: they may have written their e-mail address."""
    place = PLACE.search(_filter(method, ""))
    return str(((found.attrs.get(place.group(1)) if place else None) or [found._username])[0])


def _values(method, name=""):
    """The settings of django-auth-ldap for the method."""
    import ldap
    from django_auth_ldap.config import GroupOfNamesType, GroupOfUniqueNamesType, LDAPSearch, NestedActiveDirectoryGroupType

    from molnheim.ldap_env import SYSTEM_CA

    conf = method.config
    schema = conf.get("schema", ACTIVE)
    group, objects = {ACTIVE: (NestedActiveDirectoryGroupType, "group"), NAMES: (GroupOfNamesType, "groupOfNames"), UNIQUE: (GroupOfUniqueNamesType, "groupOfUniqueNames")}[schema]
    return {
        "SERVER_URI": conf["uri"], "BIND_DN": conf.get("bind_dn", ""), "BIND_PASSWORD": str(method.secret or ""), "START_TLS": bool(conf.get("start_tls")),
        # of the connection, as each server has its own; the last one makes the others take effect
        "CONNECTION_OPTIONS": {ldap.OPT_NETWORK_TIMEOUT: 5, ldap.OPT_TIMEOUT: 10, ldap.OPT_REFERRALS: 0, ldap.OPT_X_TLS_CACERTFILE: SYSTEM_CA,
                               ldap.OPT_X_TLS_REQUIRE_CERT: ldap.OPT_X_TLS_DEMAND if conf.get("tls_verify", True) else ldap.OPT_X_TLS_NEVER, ldap.OPT_X_TLS_NEWCTX: 0},
        "USER_SEARCH": LDAPSearch(conf["user_base"], ldap.SCOPE_SUBTREE, _filter(method, name)),
        "GROUP_SEARCH": LDAPSearch(conf.get("group_base") or conf["user_base"], ldap.SCOPE_SUBTREE, f"(objectClass={objects})"),
        "GROUP_TYPE": group(),
        "USER_ATTR_MAP": {"first_name": "givenName", "last_name": "sn"},
    }


def _has(found):
    """Whether the person of the directory is in a group, also by way of another group; by its whole name, as two groups may share a short one."""
    return lambda dn: dn.lower() in {name.lower() for name in found.group_dns}


def _backend(method, name=""):
    from django_auth_ldap.backend import LDAPBackend, _LDAPUser

    kind = Ldap()

    class Directory(LDAPBackend):
        settings_prefix = "MOLNHEIM_NO_SUCH_"  # nothing of the environment's
        default_settings = _values(method, name)
        made = False

        def get_or_build_user(self, username, ldap_user):
            if not let_in(method.config, _has(ldap_user)):
                logger.warning("%s: %s is not in the group that may use the panel", method, username)
                raise _LDAPUser.AuthenticationFailed("not in the group")
            username = _name(method, ldap_user)
            user = named(username)
            if user is None and method.config.get("create_users", True):
                self.made = True
                return User(username=username), True
            if user is None or not kind.may_know(method, user, username):
                logger.warning("%s: %s is no user of the panel, or another one", method, username)
                raise _LDAPUser.AuthenticationFailed("not their account")
            return user, False

    return Directory()


class Ldap(ByPassword):
    slug, title, icon = "ldap", _("LDAP or Active Directory"), "diagram-2"
    about = _("Users sign in with the name and password of your directory. Its groups can say who may use the panel, and which internal groups they are in.")

    def told(self, method):
        return method.config.get("uri", "")

    def check(self, method, request, name, password):
        if not settings.HAS_LDAP:
            logger.error("%s: python-ldap and django-auth-ldap are not installed", method)
            return None
        backend = _backend(method, name)
        try:
            user = backend.authenticate(request, username=name, password=password)
        except Exception:  # one directory that answers strangely keeps nobody from the others
            logger.exception("%s: the sign-in failed", method)
            return None
        if user is None:
            return None
        self._address(user)
        self.welcome(method, user, subject_of(user.ldap_user.dn), backend.made)
        if not user.has_usable_password() and (method.config.get("mapping") or method.config.get("mirror_groups")):
            follow(user, method.config, _has(user.ldap_user), user.ldap_user.group_names, str(method))
        return user

    def _address(self, user):
        """The e-mail address, which one user has at most: another's is not taken."""
        address = str((user.ldap_user.attrs.get("mail") or [""])[0])[:254]
        if address and address != user.email and not User.objects.filter(email__iexact=address).exclude(pk=user.pk).exists():
            user.email = address
            user.save(update_fields=["email"])

    def _server(self, method):
        import ldap

        values = _values(method)
        server = ldap.initialize(values["SERVER_URI"], bytes_mode=False)
        for option, value in values["CONNECTION_OPTIONS"].items():
            server.set_option(option, value)
        if values["START_TLS"]:
            server.start_tls_s()
        server.simple_bind_s(values["BIND_DN"], values["BIND_PASSWORD"])
        return server

    lists_groups, cut = True, False  # cut: the server gave no more than some of them

    def groups(self, method):
        if not settings.HAS_LDAP:
            return []
        import ldap
        from ldap.controls import SimplePagedResultsControl

        search, found, page = _values(method)["GROUP_SEARCH"], [], SimplePagedResultsControl(False, size=500, cookie="")
        try:
            server = self._server(method)
            while len(found) < MOST:  # in pages, as Active Directory gives no more than a thousand at once
                asked = server.search_ext(search.base_dn, search.scope, search.filterstr, ["description"], serverctrls=[page])
                _kind, data, _id, controls = server.result3(asked)
                found += [(dn, (attributes.get("description") or [b""])[0].decode("utf-8", "replace")[:200]) for dn, attributes in data if dn]
                page.cookie = next((control.cookie for control in controls if control.controlType == page.controlType), b"")
                if not page.cookie:
                    break
        except ldap.LDAPError as err:
            logger.warning("%s: its groups could not be read: %s", method, err)
            page.cookie = page.cookie or b"cut"
        self.cut = bool(found and page.cookie)
        return sorted(found, key=lambda group: group[0].lower())

    def proves(self, method, name, password):
        if not settings.HAS_LDAP or not password:
            return None
        import ldap
        from django_auth_ldap.backend import _LDAPUser

        found = _LDAPUser(_backend(method), username=name)
        try:
            found._authenticate_user_dn(password)
            return subject_of(found.dn) if let_in(method.config, _has(found)) else None
        except (_LDAPUser.AuthenticationFailed, ldap.LDAPError):
            return None

    def try_out(self, method, name=""):
        if not settings.HAS_LDAP:
            return [(False, gettext("The LDAP packages are not installed (conf/requirements-ldap.txt)."))]
        import ldap
        from django_auth_ldap.backend import _LDAPUser

        rows = []
        try:
            server = self._server(method)
            rows.append((True, gettext("The server answers and accepts the service account.")))
            server.search_s(method.config["user_base"], ldap.SCOPE_BASE, "(objectClass=*)", ["objectClass"])
            rows.append((True, gettext("Users are looked for in %(base)s.") % {"base": method.config["user_base"]}))
            if name:
                rows += self._one(method, _LDAPUser(_backend(method, name), username=name), name)
        except ldap.LDAPError as err:
            rows.append((False, _words(ldap, err, method)))
        return rows

    def _one(self, method, found, name):
        if found.dn is None:
            return [(False, gettext("There is no user %(name)s there, or the filter leaves them out.") % {"name": name})]
        name = _name(method, found)
        rows, conf = [(True, gettext("%(name)s is %(dn)s.") % {"name": name, "dn": found.dn})], method.config
        has = _has(found)
        if not let_in(conf, has):
            return [*rows, (False, gettext("They are not in the group that may use the panel."))]
        mine, _every = gives(conf, has)
        rows.append((True, gettext("They may sign in, as an administrator.") if SUPERUSER in mine else gettext("They may sign in, as a user.")))
        if mine:
            rows.append((True, gettext("They get the internal groups: %(names)s.") % {"names": ", ".join(sorted({title_of(row) for row in conf["mapping"] if has(row["from"])}))}))
        elif conf.get("mapping"):
            rows.append((None, gettext("They are in none of the mapped groups.")))
        return rows + self.of_name(method, name)


def _words(ldap, err, method):
    text = str((err.args[0] if err.args and isinstance(err.args[0], dict) else {}).get("info") or "")
    if isinstance(err, ldap.INVALID_CREDENTIALS):
        return gettext("The server does not accept the service account or its password.")
    if isinstance(err, ldap.NO_SUCH_OBJECT):
        return gettext("There is nothing at %(base)s.") % {"base": method.config["user_base"]}
    if isinstance(err, (ldap.SERVER_DOWN, ldap.CONNECT_ERROR, ldap.TIMEOUT)):
        return gettext("The server cannot be reached, or its certificate is not trusted.") + (f" {text}" if text else "")
    return gettext("The server refused: %(why)s") % {"why": text or type(err).__name__}

