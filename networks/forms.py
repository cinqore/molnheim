import ipaddress
import re

from django import forms
from django.utils.translation import gettext_lazy as _


def checked_subnet(subnet, version):
    """subnet, if it is empty or an IPv<version> network that has room for a
    gateway, a DHCP range and (IPv4) a broadcast address; else a field error."""
    if not subnet:
        return subnet
    try:
        network = ipaddress.ip_network(subnet, strict=False)
    except ValueError:
        network = None
    if network is None or network.version != version:
        raise forms.ValidationError(_("%(subnet)s is not an IPv%(version)s subnet") % {"subnet": subnet, "version": version})
    if version == 4 and network.prefixlen > 30:
        raise forms.ValidationError(_("The IPv4 network prefix must be /30 or shorter"))
    if version == 6 and network.prefixlen != 64:
        raise forms.ValidationError(_("For libvirt, the IPv6 network prefix must be /64"))
    return subnet


VLANS = 64  # that one form makes at most


def vlan_ids(text):
    """The VLANs of "100, 110-115 120", in order"""
    found = set()
    for part in re.split(r"[\s,;]+", re.sub(r"\s*-\s*", "-", text.strip())):
        if not part:
            continue
        ends = re.fullmatch(r"(\d{1,4})(?:-(\d{1,4}))?", part)
        first, last = (int(ends[1]), int(ends[2] or ends[1])) if ends else (0, 0)
        if not 1 <= first <= last <= 4094:
            raise forms.ValidationError(_("%(part)s is not a VLAN number from 1 to 4094, nor a range as 110-115") % {"part": part})
        found.update(range(first, last + 1))
    if len(found) > VLANS:
        raise forms.ValidationError(_("At most %(most)s VLANs at a time") % {"most": VLANS})
    return sorted(found)


class AddNetPool(forms.Form):
    """A new network, or one for each of vlans, whose number then ends its
    name. networks: those of each host it is made on (get_networks_info); a
    host that has the name keeps its own, and no subnet may overlap another
    network's. NAT and routed networks need an IPv4 subnet; an isolated one
    may have none; a bridge or macvtap network takes its addresses from the
    outside network, and needs the host's bridge or interface."""

    MODES = ("nat", "route", "none", "bridge", "macvtap")

    name = forms.CharField(
        label=_("Network name"), error_messages={"required": _("No pool name has been entered")},
        max_length=20
    )
    subnet = forms.CharField(label=_("IPv4 subnet"), max_length=20, required=False)
    subnet6 = forms.CharField(label=_("IPv6 subnet"), max_length=42, required=False)
    forward = forms.ChoiceField(label=_("Type"), choices=[(mode, mode) for mode in MODES])
    dhcp4 = forms.BooleanField(label=_("Give the VMs addresses from the subnet"), required=False)
    enable_ipv6 = forms.BooleanField(label=_("IPv6 too"), required=False)
    dhcp6 = forms.BooleanField(label=_("Give the VMs IPv6 addresses"), required=False)
    bridge_name = forms.CharField(label=_("Bridge or interface"), max_length=20, required=False)
    openvswitch = forms.BooleanField(label=_("It is an Open vSwitch bridge"), required=False)
    vlans = forms.CharField(label=_("VLANs"), max_length=300, required=False)

    def __init__(self, *args, networks=(), **kwargs):
        super().__init__(*args, **kwargs)
        self.networks = networks

    def clean_name(self):
        name = self.cleaned_data["name"]
        if not re.fullmatch(r"[a-zA-Z0-9._-]+", name):
            raise forms.ValidationError(
                _("The pool name must not contain any special characters")
            )
        if not name.strip("."):  # "." and ".." would be no page address of their own
            raise forms.ValidationError(_("The name must have a character other than '.'"))
        return name

    def clean_vlans(self):
        return vlan_ids(self.cleaned_data["vlans"])

    def asked(self):
        """[(name, VLAN or None)]"""
        name, vlans = self.cleaned_data["name"], self.cleaned_data["vlans"]
        return [(f"{name}{vlan}", vlan) for vlan in vlans] or [(name, None)]

    def clean_subnet(self):
        return checked_subnet(self.cleaned_data["subnet"], 4)

    def clean_subnet6(self):
        return checked_subnet(self.cleaned_data["subnet6"], 6)

    def clean_bridge_name(self):
        bridge_name = self.cleaned_data["bridge_name"]
        if bridge_name and not re.fullmatch(r"[a-zA-Z0-9._:-]+", bridge_name):
            raise forms.ValidationError(
                _("The pool bridge name must not contain any special characters")
            )
        return bridge_name

    def clean(self):
        data = super().clean()
        mode = data.get("forward")
        if mode in ("bridge", "macvtap"):
            # the outside network gives the addresses: none of libvirt's
            data.update(subnet="", subnet6="", dhcp4=False, dhcp6=False)
            if not data.get("bridge_name") and "bridge_name" not in self.errors:
                self.add_error("bridge_name", _("This field is required."))
        else:
            data["bridge_name"] = ""
            if mode in ("nat", "route") and not data.get("subnet") and "subnet" not in self.errors:
                self.add_error("subnet", _("This field is required."))
            if not data.get("enable_ipv6"):
                data["subnet6"] = ""
            elif not data.get("subnet6") and "subnet6" not in self.errors:
                self.add_error("subnet6", _("This field is required."))
        if mode != "bridge":
            data.update(openvswitch=False, vlans=[])
        elif data.get("vlans") and not data.get("openvswitch"):
            self.add_error("vlans", _("VLANs need an Open vSwitch bridge. For a Linux bridge, make a bridge for each VLAN on the host and choose it here."))
        if "name" not in self.errors and "vlans" not in self.errors:
            names = {name for name, _vlan in self.asked()}
            if self.networks and all(names <= {net["name"] for net in nets} for nets in self.networks):
                self.add_error("name", forms.ValidationError(_("The chosen hosts have a network of that name") if len(names) == 1 else _("The chosen hosts have these networks already"), code="taken"))
        else:
            names = set()
        for field in ("subnet", "subnet6"):
            if data.get(field) and field not in self.errors:
                subnet = ipaddress.ip_network(data[field], strict=False)
                for net in (net for nets in self.networks for net in nets if net["name"] not in names):
                    taken = next((ip["subnet"] for ip in net["ips"]
                                  if ip["subnet"] and ip["subnet"].version == subnet.version and ip["subnet"].overlaps(subnet)), None)
                    if taken:
                        self.add_error(field, _("Network %(net)s has %(subnet)s") % {"net": net["name"], "subnet": taken})
                        break
        return data
