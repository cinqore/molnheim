"""The settings of each kind of sign-in method (accounts.methods), as forms. What a form has beside the name and the secret is kept in SignInMethod.config."""
from urllib.parse import urlsplit

from django import forms
from django.contrib.auth.models import Group
from django.utils.translation import gettext
from django.utils.translation import gettext_lazy as _

from .directory import SCHEMAS
from .methods import EDITOR, SUPERUSER
from .models import SignInMethod
from .oidc import DEFAULTS


MOST = 200  # lines of the table of groups


class MethodForm(forms.ModelForm):
    """The part all kinds have. server: the field that says where the secret goes; sections: [(title, text, fields)] as the page shows them."""
    server = ""
    secret_label = _("Password")
    secret_needed = False
    accounts = ("create_users", "new_groups", "link_existing")

    create_users = forms.BooleanField(label=_("Make an account at the first sign-in"), required=False, initial=True,
                                      help_text=_("Off: only those who have an account in the panel already can sign in."))
    new_groups = forms.ModelMultipleChoiceField(label=_("Groups for new users"), queryset=Group.objects.order_by("name"), required=False, widget=forms.CheckboxSelectMultiple,
                                                help_text=_("Without a group a new user sees an empty panel until you give them something."))
    link_existing = forms.BooleanField(label=_("Join a panel user of the same name"), required=False,
                                       help_text=_("Turn it on only if nobody can choose their own user name there. An administrator with a password in the panel is not joined."))
    secret = forms.CharField(required=False, strip=False, max_length=512, widget=forms.PasswordInput(attrs={"autocomplete": "new-password"}))

    class Meta:
        model = SignInMethod
        fields = ["name"]
        help_texts = {"name": _("What you and your users see it as.")}

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.mapping = []
        for key, value in self.instance.config.items():
            if key in self.fields:
                self.initial[key] = value
        self.fields["secret"].label = self.secret_label
        if self.instance.secret:
            self.fields["secret"].widget.attrs["placeholder"] = gettext("Stored, leave empty to keep")

    def clean_secret(self):
        return self.cleaned_data["secret"] or self.instance.secret  # one that no key opens stays as it is stored

    def clean(self):
        data = super().clean()
        written = bool(self.data.get(self.add_prefix("secret")))
        if self.instance.secret and not written and self.server in data and data[self.server] != self.instance.config.get(self.server):
            self.add_error("secret", _("Write it again for another server."))  # the kept one goes to no other
        self.mapping = [{"from": there.strip(), "to": to} for there, to in zip(self.data.getlist("map_from"), self.data.getlist("map_to"), strict=False) if there.strip() or to][:MOST]
        known = {key for key, _title in self.targets()}
        for row in self.mapping:
            if not row["from"] or row["to"] not in known:
                self.add_error(None, _("In the table of groups, each line needs a group and what it gives."))
                break
            try:
                self.clean_there(row["from"])
            except forms.ValidationError as error:
                self.add_error(None, error)
                break
        return data

    def clean_there(self, name):
        """Raises ValidationError when it is no name of a group there."""

    def targets(self):
        """[(key, title)] of what a group there can give: a group of the panel, told with its roles."""
        rows = [(SUPERUSER, gettext("Superuser: may do everything")), (EDITOR, gettext("Template editor"))]
        for group in Group.objects.order_by("name").prefetch_related("roles"):
            roles = ", ".join(role.name for role in group.roles.all())
            rows.append((str(group.pk), f"{group.name} · {roles or gettext('no roles')}"))
        return rows

    def lines(self):
        """The table as the page shows it, with an empty line at its end."""
        rows = self.mapping if self.is_bound else self.instance.config.get("mapping") or []
        return [*rows, {"from": "", "to": ""}]

    def method(self):
        """The method as the form says, not saved."""
        data = dict(self.cleaned_data)
        self.instance.name, self.instance.secret = data.pop("name"), data.pop("secret")
        data["new_groups"] = [group.pk for group in data["new_groups"]]
        self.instance.config = data | {"mapping": self.mapping}
        return self.instance

    def shown(self):
        return [(title, text, [self[name] for name in names]) for title, text, names in self.sections]


def _dn(value):
    if value and "=" not in value:
        raise forms.ValidationError(_("Write the whole name, such as CN=panel,OU=Groups,DC=example,DC=com."))
    return value


class LdapForm(MethodForm):
    server, secret_label = "uri", _("Password of the service account")
    uri = forms.CharField(label=_("Server"), max_length=500, widget=forms.TextInput(attrs={"placeholder": "ldaps://dc1.example.com"}),
                          help_text=_("ldaps:// is encrypted. Several, with a space between them, are tried in order."))
    schema = forms.ChoiceField(label=_("Kind of directory"), choices=SCHEMAS)
    start_tls = forms.BooleanField(label=_("Encrypt with StartTLS"), required=False, help_text=_("For an ldap:// address."))
    tls_verify = forms.BooleanField(label=_("Verify the certificate"), required=False, initial=True, help_text=_("Turn it off only for a server with a certificate of its own making."))
    bind_dn = forms.CharField(label=_("Service account"), required=False, max_length=500, widget=forms.TextInput(attrs={"placeholder": "CN=molnheim,OU=Service,DC=example,DC=com"}),
                              help_text=_("It looks users up and needs to read only. Empty: the server is asked without an account."))
    user_base = forms.CharField(label=_("Where the users are"), max_length=500, widget=forms.TextInput(attrs={"placeholder": "OU=Users,DC=example,DC=com"}))
    user_filter = forms.CharField(label=_("Filter for a user"), required=False, max_length=500, widget=forms.TextInput(attrs={"placeholder": "(sAMAccountName=%(user)s)"}),
                                  help_text=_("Empty: the usual one of the kind of directory. %(user)s is the name the user writes."))
    group_base = forms.CharField(label=_("Where the groups are"), required=False, max_length=500, help_text=_("Empty: where the users are."))
    group_access = forms.CharField(label=_("Group that may use the panel"), required=False, max_length=500, help_text=_("Empty: every user found there."))
    mirror_groups = forms.BooleanField(label=_("Follow the directory's groups"), required=False,
                                       help_text=_("At each sign-in the user is put in the panel's groups that have the names of their groups there, and in no others."))
    sections = [
        (_("Server"), "", ["uri", "start_tls", "tls_verify", "schema", "bind_dn", "secret"]),
        (_("Users"), "", ["user_base", "user_filter"]),
        (_("Groups"), _("The whole names of groups in the directory."), ["group_base", "group_access", "mirror_groups"]),
        (_("Accounts"), "", MethodForm.accounts),
    ]

    def clean_there(self, name):
        _dn(name)

    clean_group_access = lambda self: _dn(self.cleaned_data["group_access"])  # noqa: E731
    clean_user_base = lambda self: _dn(self.cleaned_data["user_base"])  # noqa: E731
    clean_group_base = lambda self: _dn(self.cleaned_data["group_base"])  # noqa: E731

    def clean_uri(self):
        for one in (value := " ".join(self.cleaned_data["uri"].split())).split():
            if urlsplit(one).scheme not in ("ldap", "ldaps") or not urlsplit(one).hostname:
                raise forms.ValidationError(_("Write an address such as ldaps://dc1.example.com."))
        return value

    def clean_user_filter(self):
        value = self.cleaned_data["user_filter"]
        if value:
            try:
                told = value % {"user": "molnheim"}
            except (ValueError, KeyError, TypeError):
                told = ""
            if "%(user)s" not in value or "molnheim" not in told or not told.startswith("(") or told.count("(") != told.count(")"):
                raise forms.ValidationError(_("Write a filter in brackets with %(user)s in it."))
        return value

    def clean(self):
        data = super().clean()
        if data.get("start_tls") and "ldaps://" in data.get("uri", ""):
            self.add_error("start_tls", _("ldaps:// is encrypted already."))
        if data.get("bind_dn") and not data.get("secret") and "secret" not in self.errors:
            self.add_error("secret", _("This field is required."))
        return data


class OpenIdForm(MethodForm):
    server, secret_label = "issuer", _("Client secret")
    issuer = forms.URLField(label=_("Issuer"), max_length=255, assume_scheme="https", widget=forms.TextInput(attrs={"placeholder": "https://login.example.com/realms/main"}),
                            help_text=_("The address of the provider, as it names itself."))
    client_id = forms.CharField(label=_("Client ID"), max_length=255)
    scopes = forms.CharField(label=_("Scopes"), max_length=500, initial=DEFAULTS["scopes"])
    username_claim = forms.CharField(label=_("Claim with the user name"), max_length=100, initial=DEFAULTS["username_claim"])
    groups_claim = forms.CharField(label=_("Claim with the groups"), max_length=100, initial=DEFAULTS["groups_claim"])
    redirect_uri = forms.URLField(label=_("Redirect address"), required=False, max_length=500, assume_scheme="https",
                                  help_text=_("Only if the panel does not see its own public address."))
    group_access = forms.CharField(label=_("Group that may use the panel"), required=False, max_length=255, help_text=_("Empty: every user of the provider."))
    mirror_groups = forms.BooleanField(label=_("Follow the provider's groups"), required=False,
                                       help_text=_("At each sign-in the user is put in the panel's groups that have the names the provider sends, and in no others."))
    sections = [
        (_("Provider"), "", ["issuer", "client_id", "secret"]),
        (_("Groups"), _("The names of groups as the provider sends them."), ["group_access", "mirror_groups"]),
        (_("Accounts"), "", MethodForm.accounts),
        (_("Details"), _("Most providers need none of this changed."), ["scopes", "username_claim", "groups_claim", "redirect_uri"]),
    ]

    def clean_issuer(self):
        if not self.cleaned_data["issuer"].startswith("https://"):
            raise forms.ValidationError(_("The address must begin with https://."))
        return self.cleaned_data["issuer"]

    def clean_scopes(self):
        if "openid" not in self.cleaned_data["scopes"].split():
            raise forms.ValidationError(_("The scopes must have openid."))
        return self.cleaned_data["scopes"]


FORMS = {"ldap": LdapForm, "oidc": OpenIdForm}
