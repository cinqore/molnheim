import json
import re
import ssl
import urllib.parse

from django import forms
from django.core.exceptions import ValidationError
from django.utils.translation import gettext
from django.utils.translation import gettext_lazy as _

from computes.models import Cluster, Compute
from instances.chosen import group_choices
from operations.notify_forms import SecretField

from .models import PatchServer

DEFAULT = "-"  # the organization without a name


class ServerForm(forms.ModelForm):
    everything = forms.TypedChoiceField(label=_("What it is for"), coerce=lambda value: value == "yes", initial="yes", widget=forms.RadioSelect,
                                        choices=(("yes", _("All VMs and hosts")), ("no", _("Those of some organizations, clusters or VM groups"))))
    organizations = forms.MultipleChoiceField(label=_("Organizations"), required=False, widget=forms.SelectMultiple(attrs={"data-searchable": "1"}))
    clusters = forms.ModelMultipleChoiceField(Cluster.objects.order_by("customer", "datacenter", "name"), label=_("Clusters"), required=False,
                                              widget=forms.SelectMultiple(attrs={"data-searchable": "1"}))
    vm_groups = forms.MultipleChoiceField(label=_("VM groups"), required=False, widget=forms.SelectMultiple(attrs={"data-searchable": "1"}),
                                          help_text=_("With the groups inside them, but without the hosts."))
    password = SecretField(label=_("Password"))

    class Meta:
        model = PatchServer
        fields = ["name", "url", "username", "password", "ca", "unchecked", "everything", "organizations", "clusters", "vm_groups", "enabled", "installs", "registers", "accepts", "bootstrap"]
        labels = {"name": _("Name"), "url": _("Address"), "username": _("User"), "ca": _("CA certificate"), "unchecked": _("Do not check the server's certificate"), "enabled": _("Read the patches every six hours"),
                  "installs": _("Install patches from the panel"), "registers": _("Offer its activation keys for new VMs"), "accepts": _("Accept the Salt keys of these VMs"), "bootstrap": _("Bootstrap script")}
        help_texts = {"name": _("Tells several servers apart. Empty: its address."), "url": _("Such as https://manager.example.com"),
                      "username": _("The name the panel's own user has on that server."),
                      "unchecked": _("Simple, but anyone who can answer at that address gets the user name and password. Pasting the CA certificate is safer."),
                      "installs": _("Administrators can then have the server install patches on VMs and hosts. Its user there must not be read-only."),
                      "registers": _("A VM made with cloud-init can then register there at its first start. The user needs the role Activation Key Administrator to see the keys."),
                      "accepts": _("Without it, accept each key on the server. The user needs the role Organization Administrator. The server tells only the name of a waiting machine: another one in your network could take the name of a new VM before it. So only the names of VMs made within the last day are accepted."),
                      "bootstrap": _("Its name in /pub/bootstrap/ on the server."),
                      "ca": _("PEM. Only when its certificate is signed by a CA the panel does not trust, as a new server's is. On the server: /srv/www/htdocs/pub/RHN-ORG-TRUSTED-SSL-CERT")}
        widgets = {"ca": forms.Textarea(attrs={"rows": 5, "spellcheck": "false", "class": "font-monospace small", "placeholder": "-----BEGIN CERTIFICATE-----"}),
                   "username": forms.TextInput(attrs={"autocomplete": "off"}), "url": forms.TextInput(attrs={"inputmode": "url"})}

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.saved = (self.instance.url, self.instance.username, self.instance.password)
        self.initial.pop("password", None)
        self.fields["bootstrap"].required = False
        self.initial["everything"] = "yes" if self.instance.everything else "no"
        names = {*Cluster.objects.values_list("customer", flat=True), *Compute.objects.values_list("customer", flat=True), *self.instance.organizations}
        self.fields["organizations"].choices = [(name or DEFAULT, name or gettext("Default")) for name in sorted(names, key=str.casefold)]
        self.initial["organizations"] = [name or DEFAULT for name in self.instance.organizations]
        choices = group_choices()
        known = {value for value, _label in choices}
        self.initial["vm_groups"] = kept = [json.dumps(list(pair)) for pair in self.instance.vm_groups]
        self.fields["vm_groups"].choices = [*choices, *((value, json.loads(value)[1]) for value in kept if value not in known)]  # one whose last VM is gone
        if self.instance.password:
            self.fields["password"].widget.attrs["placeholder"] = _("Saved. Leave empty to keep it.")

    def clean_url(self):
        url = self.cleaned_data["url"].strip()
        try:
            parts = urllib.parse.urlsplit(url if "://" in url else "https://" + url)
            port = parts.port
        except ValueError:
            parts = None
        if not parts or parts.scheme != "https" or not parts.hostname or parts.username or parts.password:
            raise ValidationError(_("Enter an address that starts with https://"))
        host = f"[{parts.hostname}]" if ":" in parts.hostname else parts.hostname
        return f"https://{host}" + (f":{port}" if port else "")

    def clean_bootstrap(self):
        name = self.cleaned_data["bootstrap"].strip() or "bootstrap.sh"
        if not re.fullmatch(r"[A-Za-z0-9_-][A-Za-z0-9._-]*", name):
            raise ValidationError(_("Only the name of the script, such as bootstrap.sh"))
        return name

    def clean_ca(self):
        text = self.cleaned_data["ca"].strip()
        if text:
            try:
                ssl.create_default_context(cadata=text)
            except (ssl.SSLError, ValueError):
                raise ValidationError(_("This is not a certificate in PEM format.")) from None
        return text

    def clean_organizations(self):
        return ["" if name == DEFAULT else name for name in self.cleaned_data["organizations"]]

    def clean_vm_groups(self):
        return [json.loads(value) for value in self.cleaned_data["vm_groups"]]

    def clean(self):
        data = super().clean()
        if not data.get("registers"):
            data["accepts"] = False
        if data.get("everything"):
            data.update(organizations=[], clusters=Cluster.objects.none(), vm_groups=[])
        elif "everything" in data and not (data.get("organizations") or data.get("clusters") or data.get("vm_groups")):
            self.add_error("everything", gettext("Choose at least one organization, cluster or VM group."))
        if not data.get("password") and "password" not in self.errors:
            url, _user, password = self.saved
            if password and url != data.get("url"):  # the saved one is not sent to another server
                self.add_error("password", _("Enter the password again: the address is another one."))
            elif not password:
                self.add_error("password", self.fields["password"].error_messages["required"])
            data["password"] = password
        return data
