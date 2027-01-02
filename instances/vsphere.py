"""The SOAP API of VMware vCenter and ESXi (https://server/sdk), as far as an import needs it: sign in, list the VMs, tell what one has, shut it
down, and lend its disks for an export. Nothing else is asked of the server, and nothing in it is changed but for the shutdown one asks for."""
import hashlib
import http.client
import re
import ssl
import time
from urllib.parse import urlsplit

from cryptography import x509
from cryptography.hazmat.primitives import serialization
from django.utils.translation import gettext as _
from lxml import etree

VIM, ENVELOPE = "urn:vim25", "http://schemas.xmlsoap.org/soap/envelope/"
XSI = "http://www.w3.org/2001/XMLSchema-instance"
TIMEOUT = 30
MOST = 64 << 20  # bytes of an answer
PAGE = 500  # VMs of one answer
REF = re.compile(r"[A-Za-z0-9_.-]{1,80}")  # the server's id of a VM
LISTED = {"name": "name", "state": "runtime.powerState", "host": "runtime.host", "template": "summary.config.template", "vcpu": "summary.config.numCpu",
          "memory": "summary.config.memorySizeMB", "guest": "summary.config.guestFullName", "disks": "summary.config.numVirtualDisks",
          "used": "summary.storage.committed"}


class VsphereError(Exception):
    """What went wrong, to show."""


class Untrusted(VsphereError):
    """The server's certificate is neither one that the system trusts nor the one approved."""


class Fault(VsphereError):
    """The server answered and said no. kind: the fault's type"""

    def __init__(self, kind, message):
        super().__init__(message)
        self.kind = kind


class Ref(str):
    """The id of an object there, with its type"""

    def __new__(cls, kind, value):
        ref = super().__new__(cls, value)
        ref.kind = kind
        return ref


# -- certificates ------------------------------------------------------------

def _unchecked():
    context = ssl.create_default_context()
    context.check_hostname, context.verify_mode = False, ssl.CERT_NONE
    return context


def same_print(certificate, wanted):
    """Whether a certificate (DER) has the fingerprint, SHA-1 or SHA-256 by its length, however it is written."""
    wanted = re.sub("[^0-9a-f]", "", wanted.lower())
    kind = {40: "sha1", 64: "sha256"}.get(len(wanted))
    return bool(kind) and hashlib.new(kind, certificate).hexdigest() == wanted


class Connection(http.client.HTTPSConnection):
    """To a server whose certificate is the approved one, or, without an approved one, trusted by the system. It is looked at before anything is sent."""

    def __init__(self, host, port, approved="", timeout=TIMEOUT):
        super().__init__(host, port, timeout=timeout, context=_unchecked() if approved else ssl.create_default_context())
        self.approved, self.certificate = approved, b""

    def connect(self):
        try:
            super().connect()
        except ssl.SSLCertVerificationError as error:
            raise Untrusted(_("The server's certificate is not trusted: %(error)s") % {"error": error.verify_message}) from None
        self.certificate = self.sock.getpeercert(True)
        if self.approved and not same_print(self.certificate, self.approved):
            self.close()
            raise Untrusted(_("The server has another certificate than the one you approved"))


def _place(url):
    parts = urlsplit(url)
    return parts.hostname, parts.port or 443


def certificate_of(url):
    """{fingerprint (SHA-256), subject, issuer, until} of the certificate that the server shows, trusted or not."""
    host, port = _place(url)
    connection = http.client.HTTPSConnection(host, port, timeout=10, context=_unchecked())
    try:
        connection.connect()
        found = x509.load_der_x509_certificate(connection.sock.getpeercert(True))
    except (OSError, ValueError) as error:
        raise VsphereError(str(error)) from None
    finally:
        connection.close()
    return {"fingerprint": ":".join(re.findall("..", hashlib.sha256(found.public_bytes(serialization.Encoding.DER)).hexdigest().upper())),
            "subject": found.subject.rfc4514_string(), "issuer": found.issuer.rfc4514_string(), "until": found.not_valid_after_utc}


# -- the words of the protocol -----------------------------------------------

def _put(parent, name, value, kind=""):
    """An element of the request: text, a Ref, or what it holds as [(name, value)]; kind: its type, where the protocol leaves a choice"""
    node = etree.SubElement(parent, f"{{{VIM}}}{name}")
    if kind:
        node.set(f"{{{XSI}}}type", kind)
    if isinstance(value, Ref):
        node.set("type", value.kind)
        node.text = str(value)
    elif isinstance(value, list):
        for part in value:
            _put(node, *part)
    else:
        node.text = {True: "true", False: "false"}.get(value) or str(value)


def child(node, *path):
    """The element at the path of names, or None"""
    for name in path:
        node = None if node is None else node.find(f"{{{VIM}}}{name}")
    return node


def text(node, *path):
    found = child(node, *path)
    return "" if found is None else (found.text or "").strip()


def number(node, *path):
    told = text(node, *path)
    return int(told) if told.lstrip("-").isdigit() else 0


def kind_of(node):
    """The xsi:type of an element, without its prefix"""
    return node.get(f"{{{XSI}}}type", "").rpartition(":")[2]


def _ref(node):
    return None if node is None else Ref(node.get("type", ""), (node.text or "").strip())


class Session:
    """with Session(server) as session. server: has url, username, password and fingerprint (models.VMwareServer)."""

    def __init__(self, server, timeout=TIMEOUT):
        self.server, self.cookie = server, ""
        self.host, self.port = _place(server.url)
        self.version = "6.7"
        self.connection = Connection(self.host, self.port, server.fingerprint, timeout)
        self.certificate = b""

    def __enter__(self):
        try:
            self._newest()
            self.content = child(self.call("RetrieveServiceContent", Ref("ServiceInstance", "ServiceInstance")), "returnval")
            self.about = text(self.content, "about", "fullName")
            self.is_host = text(self.content, "about", "apiType") == "HostAgent"
            try:
                self.call("Login", self._manager("sessionManager"), ("userName", self.server.username), ("password", self.server.password))
            except Fault as error:
                if error.kind in ("InvalidLogin", "InvalidLoginFault"):
                    raise VsphereError(_("The server refused the user name or password")) from None
                raise
        except BaseException:
            self.connection.close()
            raise
        return self

    def __exit__(self, *exc):
        try:
            self.call("Logout", self._manager("sessionManager"))
        except VsphereError:
            pass  # the session ends by itself
        self.connection.close()

    def _manager(self, name):
        return _ref(child(self.content, name))

    def _newest(self):
        """The newest version of the protocol that the server speaks: an old one could leave out what is asked for."""
        status, raw = self._send("GET", "/sdk/vimServiceVersions.xml")
        try:
            spaces = etree.fromstring(raw, _parser()).iterfind("namespace") if status == 200 else ()
            self.version = next(space.findtext("version").strip() for space in spaces if space.findtext("name", "").strip() == VIM)
        except (etree.XMLSyntaxError, StopIteration, AttributeError):
            pass  # an old server does not say: every one since 6.7 knows that

    def _send(self, method, path, body=None, headers=None):
        """(status, the answer). A connection that the server closed meanwhile is opened anew."""
        headers = {"User-Agent": "Molnheim", **({"Cookie": self.cookie} if self.cookie else {}), **(headers or {})}
        for again in (False, True):
            try:
                fresh = self.connection.sock is None
                self.connection.request(method, path, body, headers)
                self.certificate = self.connection.certificate
                answer = self.connection.getresponse()
                raw = answer.read(MOST + 1)
                break
            except (http.client.RemoteDisconnected, BrokenPipeError, ConnectionResetError) as error:
                self.connection.close()
                if again or fresh:
                    raise VsphereError(str(error) or type(error).__name__) from None
            except (OSError, http.client.HTTPException) as error:
                self.connection.close()
                raise VsphereError(str(error) or type(error).__name__) from None
        if len(raw) > MOST:
            self.connection.close()
            raise VsphereError(_("The server's answer is too large."))
        for cookie in answer.headers.get_all("Set-Cookie") or ():
            if cookie.startswith("vmware_soap_session"):
                self.cookie = cookie.partition(";")[0]
        return answer.status, raw

    def call(self, method, this, *params):
        """Asks a method of an object there; the element of its answer. params: (name, value[, type]), in the order that the protocol has them"""
        envelope = etree.Element(f"{{{ENVELOPE}}}Envelope", nsmap={"soapenv": ENVELOPE, "xsi": XSI, None: VIM})
        request = etree.SubElement(etree.SubElement(envelope, f"{{{ENVELOPE}}}Body"), f"{{{VIM}}}{method}")
        for name, *rest in (("_this", this), *params):
            _put(request, name, *rest)
        status, raw = self._send("POST", "/sdk", etree.tostring(envelope, encoding="UTF-8", xml_declaration=True),
                                 {"Content-Type": "text/xml; charset=utf-8", "SOAPAction": f'"{VIM}/{self.version}"'})
        try:
            body = etree.fromstring(raw, _parser()).find(f"{{{ENVELOPE}}}Body")
            answer = body[0]
        except (etree.XMLSyntaxError, TypeError, IndexError):
            raise VsphereError(_("This is not the API of VMware vCenter or ESXi (HTTP %(status)s).") % {"status": status}) from None
        if answer.tag == f"{{{ENVELOPE}}}Fault":
            detail = answer.find("detail")
            inner = detail[0] if detail is not None and len(detail) else None
            kind = "" if inner is None else kind_of(inner) or etree.QName(inner).localname.removesuffix("Fault")
            self._refuse(kind, (answer.findtext("faultstring") or kind or method).strip())
        return answer

    @staticmethod
    def _refuse(kind, message):
        if kind == "RestrictedVersion":
            message = _("The free version of ESXi does not let its VMs be exported through the API. Export the VM in its web page, and upload the files here.")
        elif kind == "NoPermission":
            message = _("The user has no right to do that there: %(error)s") % {"error": message}
        raise Fault(kind, message[:500])

    # -- properties ----------------------------------------------------------

    def _properties(self, kind, paths, *objects, through=None):
        """[(Ref, {path: element})] of the objects, or of what they lead to. through: (the type of them, the path to follow)"""
        select = [("selectSet", [("type", through[0]), ("path", through[1]), ("skip", False)], "TraversalSpec")] if through else []
        spec = [("propSet", [("type", kind), ("all", False), *(("pathSet", path) for path in paths)]),
                *(("objectSet", [("obj", one), ("skip", bool(through)), *select]) for one in objects)]
        collector = self._manager("propertyCollector")
        answer, found = self.call("RetrievePropertiesEx", collector, ("specSet", spec), ("options", [("maxObjects", PAGE)])), []
        while True:
            page = child(answer, "returnval")
            if page is None:
                return found
            for one in page.iterfind(f"{{{VIM}}}objects"):
                found.append((_ref(child(one, "obj")), {text(part, "name"): child(part, "val") for part in one.iterfind(f"{{{VIM}}}propSet")}))
            token = text(page, "token")
            if not token:
                return found
            answer = self.call("ContinueRetrievePropertiesEx", collector, ("token", token))

    def _of(self, ref, *paths):
        """{path: element} of one object"""
        found = self._properties(ref.kind, paths, ref)
        return found[0][1] if found else {}

    def vms(self):
        """Every VM that the user sees there, by name: {id, name, state (on, off, suspended), host, vcpu, memory (MiB), guest, disks, used (bytes)}"""
        view = _ref(child(self.call("CreateContainerView", self._manager("viewManager"), ("container", self._manager("rootFolder")),
                                    ("type", "VirtualMachine"), ("type", "HostSystem"), ("recursive", True)), "returnval"))
        try:
            hosts = {ref: _told(values.get("name")) for ref, values in self._properties("HostSystem", ["name"], view, through=("ContainerView", "view"))}
            rows = self._properties("VirtualMachine", list(LISTED.values()), view, through=("ContainerView", "view"))
        finally:
            self.call("DestroyView", view)
        found = []
        for ref, values in rows:
            told = {key: _told(values.get(path)) for key, path in LISTED.items()}
            if told["template"] == "true" or not told["name"]:
                continue
            found.append({"id": str(ref), "name": _plain(told["name"]), "state": _state(told["state"]), "host": hosts.get(told["host"], ""), "guest": told["guest"],
                          **{key: int(told[key] or 0) for key in ("vcpu", "memory", "disks", "used")}})
        return sorted(found, key=lambda vm: vm["name"].casefold())

    def state(self, vm):
        return _state(_told(self._of(Ref("VirtualMachine", vm), "runtime.powerState").get("runtime.powerState")))

    def details(self, vm):
        """What the VM has: {id, name, state, vcpu, memory, guest (its words), uefi, secure, tpm, encrypted, used, disks: [{key, size}], cards: [their networks],
        macs: [of the cards]}"""
        known = self._of(Ref("VirtualMachine", vm), "name", "config", "network", "runtime.powerState", "summary.storage.committed")
        config = known.get("config")
        if config is None:
            raise VsphereError(_("The VM is gone there, or the user does not see what it has"))
        networks = [_ref(node) for node in (known["network"] if known.get("network") is not None else ())]
        names = {}
        for kind in {ref.kind for ref in networks}:
            names |= {str(ref): _plain(_told(values.get("name"))) for ref, values in self._properties(kind, ["name"], *(ref for ref in networks if ref.kind == kind))}
        devices = list(child(config, "hardware").iterfind(f"{{{VIM}}}device"))
        controllers = {text(device, "key"): f"{kind_of(device)}{text(device, 'busNumber')}" for device in devices if child(device, "busNumber") is not None}
        buses = {key: number(device, "busNumber") for device in devices if (key := text(device, "key")) in controllers}
        disks, cards, macs, tpm = [], [], [], False
        for device in devices:
            if kind_of(device) == "VirtualDisk":
                control = text(device, "controllerKey")
                disks.append({"key": f"{controllers.get(control, '')}:{number(device, 'unitNumber')}", "size": number(device, "capacityInKB") * 1024,
                              "at": (buses.get(control, 0), int(control or 0), number(device, "unitNumber"))})
            elif child(device, "macAddress") is not None:
                backing = child(device, "backing")
                group = text(backing, "port", "portgroupKey")
                cards.append(names.get(group) or _plain(text(backing, "deviceName")) or group)
                macs.append(text(device, "macAddress").lower())
            elif kind_of(device) == "VirtualTPM":
                tpm = True
        return {"id": str(vm), "name": _plain(_told(known.get("name"))), "state": _state(_told(known.get("runtime.powerState"))), "vcpu": number(config, "hardware", "numCPU") or 1,
                "memory": number(config, "hardware", "memoryMB") or 1024, "guest": [text(config, "guestId"), text(config, "guestFullName")],
                "uefi": text(config, "firmware") == "efi", "secure": text(config, "bootOptions", "efiSecureBootEnabled") == "true", "tpm": tpm,
                "encrypted": child(config, "keyId") is not None, "used": int(_told(known.get("summary.storage.committed")) or 0),
                "disks": [{"key": disk["key"], "size": disk["size"]} for disk in sorted(disks, key=lambda disk: disk["at"])], "cards": cards, "macs": macs}

    # -- what an import does -------------------------------------------------

    def shut_down(self, vm):
        """Asks the guest to; it takes VMware Tools."""
        try:
            self.call("ShutdownGuest", Ref("VirtualMachine", vm))
        except Fault as error:
            if error.kind == "ToolsUnavailable":
                raise VsphereError(_("VMware Tools does not run in the VM, so it cannot be asked to shut down: shut it down yourself")) from None
            raise

    def power_on(self, vm):
        self.call("PowerOnVM_Task", Ref("VirtualMachine", vm))

    def export(self, vm):
        return Lease(self, vm)


def _parser():
    return etree.XMLParser(resolve_entities=False, no_network=True, huge_tree=True)


def _told(node):
    return "" if node is None else (node.text or "").strip()


def _plain(name):
    """A name there has /, \\ and % written as in an address"""
    return re.sub("%(2f|5c|25)", lambda found: {"2f": "/", "5c": "\\", "25": "%"}[found[1].lower()], name, flags=re.I)


def _state(told):
    return {"poweredOn": "on", "poweredOff": "off", "suspended": "suspended"}.get(told, "")


class Lease:
    """The disks of a shut-off VM, lent for a copy: with session.export(vm) as lease. disks: [{key, url, cookie, prints}], one for each of them, to be
    read by whoever has the address. The server takes them back after some minutes unless keep() is called; left by an error, the export is undone."""
    RENEW = 20  # seconds

    def __init__(self, session, vm):
        self.session, self.vm, self.disks, self._last = session, vm, [], 0

    def __enter__(self):
        self.ref = _ref(child(self.session.call("ExportVm", Ref("VirtualMachine", self.vm)), "returnval"))
        until = time.monotonic() + 300
        try:
            while (state := _told((known := self.session._of(self.ref, "state", "error")).get("state"))) != "ready":
                if state == "error":
                    error = known.get("error")
                    fault = child(error, "fault")
                    self.session._refuse("" if fault is None else kind_of(fault), text(error, "localizedMessage") or _("The server could not export the VM"))
                if time.monotonic() > until:
                    raise VsphereError(_("The server did not get the disks ready in time"))
                time.sleep(1)
            self._read(self.session._of(self.ref, "info").get("info"))
        except BaseException:
            self._end("HttpNfcLeaseAbort")
            raise
        self._last = time.monotonic()
        return self

    def __exit__(self, kind, *_rest):
        self._end("HttpNfcLeaseAbort" if kind else "HttpNfcLeaseComplete")

    def _end(self, method):
        try:
            self.session.call(method, self.ref)
        except VsphereError:
            pass  # it runs out by itself

    def _read(self, info):
        session = self.session
        own = hashlib.sha256(session.certificate).hexdigest()
        for device in () if info is None else info.iterfind(f"{{{VIM}}}deviceUrl"):
            if text(device, "disk") == "false":
                continue  # the UEFI variables
            url = text(device, "url").replace("://*", f"://{session.host}", 1)  # an ESXi does not know by which name it is called
            there = _place(url)[0] == session.host
            self.disks.append({"key": text(device, "key").rpartition("/")[2], "url": url, "print": own if there else text(device, "sslThumbprint") or self._print(),
                               "cookie": session.cookie if there else ""})  # another host is let in by the address alone

    def _print(self):
        """The fingerprint of the host that the VM is on, which an old vCenter does not tell with the address"""
        host = _ref(session_host) if (session_host := self.session._of(Ref("VirtualMachine", self.vm), "runtime.host").get("runtime.host")) is not None else None
        return _told(self.session._of(host, "summary.config.sslThumbprint").get("summary.config.sslThumbprint")) if host else ""

    def keep(self, percent):
        """Tells that the copy goes on, and how far it is; to be called often."""
        if time.monotonic() - self._last >= self.RENEW:
            self._last = time.monotonic()
            self.session.call("HttpNfcLeaseProgress", self.ref, ("percent", max(0, min(100, int(percent)))))
