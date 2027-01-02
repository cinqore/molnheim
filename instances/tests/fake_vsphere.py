"""A vCenter, or an ESXi host, as far as an import asks one (instances.vsphere), for the tests and the demo: its answers have the form of the real
ones, which VMware's own simulator (govmomi's vcsim) and its Python client were held against."""
import datetime
import hashlib
import ssl
import tempfile
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from xml.sax.saxutils import escape

from cryptography import x509
from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import ec
from cryptography.x509.oid import NameOID
from lxml import etree

VIM = "{urn:vim25}"
ENVELOPE = ('<?xml version="1.0" encoding="UTF-8"?>\n<soapenv:Envelope xmlns:soapenv="http://schemas.xmlsoap.org/soap/envelope/" xmlns:xsd="http://www.w3.org/2001/XMLSchema" '
            'xmlns:xsi="http://www.w3.org/2001/XMLSchema-instance"><soapenv:Body>%s</soapenv:Body></soapenv:Envelope>')
CONTENT = """<rootFolder type="Folder">group-d1</rootFolder><propertyCollector type="PropertyCollector">propertyCollector</propertyCollector>
<viewManager type="ViewManager">ViewManager</viewManager><about><name>%(name)s</name><fullName>%(name)s 8.0.3 build-24022510</fullName><vendor>VMware, Inc.</vendor>
<version>8.0.3</version><build>24022510</build><osType>linux-x64</osType><productLineId>vpx</productLineId><apiType>%(api)s</apiType><apiVersion>8.0.3.0</apiVersion></about>
<sessionManager type="SessionManager">SessionManager</sessionManager>"""


def certificate():
    """(PEM with its key, the certificate in DER) of a server that vouches for itself"""
    key, now = ec.generate_private_key(ec.SECP256R1()), datetime.datetime.now(datetime.UTC)
    name = x509.Name([x509.NameAttribute(NameOID.ORGANIZATION_NAME, "VMware Engineering"), x509.NameAttribute(NameOID.COMMON_NAME, "vcenter.example.com")])
    found = (x509.CertificateBuilder().subject_name(name).issuer_name(name).public_key(key.public_key()).serial_number(7).not_valid_before(now - datetime.timedelta(days=1))
             .not_valid_after(now + datetime.timedelta(days=700)).sign(key, hashes.SHA256()))
    pem = key.private_bytes(serialization.Encoding.PEM, serialization.PrivateFormat.PKCS8, serialization.NoEncryption()) + found.public_bytes(serialization.Encoding.PEM)
    return pem, found.public_bytes(serialization.Encoding.DER)


def value(text, kind="string"):
    return f'<val xsi:type="xsd:{kind}">{escape(str(text))}</val>'


class FakeServer:
    """vms: {id: {name, state, vcpu, memory, guest, guest_id, host, uefi, net, disks: [(bytes of the VMDK, its size as a disk)], used}}. calls: what was asked"""

    def __init__(self, vms, esxi=False, port=0, name=""):
        self.vms, self.esxi, self.calls, self.refuse, self.sent = vms, esxi, [], {}, []
        self.parts, self.breaks = [], 0  # the disks that were read, and how many of the next readings break off
        self.name = name or ("VMware ESXi" if esxi else "VMware vCenter Server")
        pem, self.der = certificate()
        fake = self

        class Handler(BaseHTTPRequestHandler):
            protocol_version = "HTTP/1.1"

            def log_message(self, *_args):
                pass

            def answer(self, status, body, kind="text/xml; charset=utf-8", **headers):
                self.send_response(status)
                self.send_header("Content-Type", kind)
                self.send_header("Content-Length", str(len(body)))
                for key, text in headers.items():
                    self.send_header(key.replace("_", "-"), text)
                self.end_headers()
                self.wfile.write(body)

            def do_GET(self):
                if self.path == "/sdk/vimServiceVersions.xml":
                    return self.answer(200, b'<?xml version="1.0" encoding="UTF-8" ?><namespaces version="1.0"><namespace><name>urn:vim25</name><version>8.0.3.0</version>'
                                            b'<priorVersions><version>8.0.2.0</version></priorVersions></namespace></namespaces>')
                _empty, _nfc, vm, number = self.path.split("/")
                fake.sent.append((vm, self.headers.get("Cookie")))
                fake.parts.append(number)
                data = fake.vms[vm]["disks"][int(number.removeprefix("disk-").removesuffix(".vmdk"))][0]
                self.send_response(200)  # as ESXi does: how long it is shows at its end
                self.send_header("Content-Type", "application/x-vnd.vmware-streamVmdk")
                self.send_header("Transfer-Encoding", "chunked")
                self.end_headers()
                if fake.breaks:  # the connection ends in the middle of it
                    fake.breaks -= 1
                    self.wfile.write(b"%x\r\n%s" % (len(data), data[:len(data) // 2]))
                    self.close_connection = True
                    return
                for start in range(0, len(data), 1 << 16):
                    part = data[start:start + (1 << 16)]
                    self.wfile.write(b"%x\r\n%s\r\n" % (len(part), part))
                self.wfile.write(b"0\r\n\r\n")

            def do_POST(self):
                request = etree.fromstring(self.rfile.read(int(self.headers["Content-Length"])))[0][0]
                method = etree.QName(request).localname
                fake.calls.append(method)
                if fault := fake.fault(method, request, self.headers.get("Cookie", "")):
                    kind, text = fault
                    return self.answer(500, (ENVELOPE % f'<soapenv:Fault><faultcode>ServerFaultCode</faultcode><faultstring>{escape(text)}</faultstring><detail>'
                                             f'<{kind}Fault xmlns="urn:vim25" xsi:type="{kind}"/></detail></soapenv:Fault>').encode())
                body = getattr(fake, method, lambda _request: "")(request)
                more = {"Set_Cookie": 'vmware_soap_session="a1b2"; Path=/; HttpOnly; Secure;'} if method == "Login" else {}
                self.answer(200, (ENVELOPE % f'<{method}Response xmlns="urn:vim25">{body}</{method}Response>').encode(), **more)

        self.http = ThreadingHTTPServer(("127.0.0.1", port), Handler)
        context = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
        with tempfile.NamedTemporaryFile() as file:
            file.write(pem)
            file.flush()
            context.load_cert_chain(file.name)
        self.http.socket = context.wrap_socket(self.http.socket, server_side=True)
        self.http.daemon_threads = True
        self.url = f"https://127.0.0.1:{self.http.server_port}"
        threading.Thread(target=self.http.serve_forever, daemon=True).start()

    def close(self):
        self.http.shutdown()
        self.http.server_close()

    def fault(self, method, request, cookie):
        if method in self.refuse:
            return self.refuse[method]
        if method == "Login" and request.findtext(f"{VIM}password") != "secret":
            return "InvalidLogin", "Cannot complete login due to an incorrect user name or password."
        if method not in ("RetrieveServiceContent", "Login") and "a1b2" not in cookie:
            return "NotAuthenticated", "The session is not authenticated."
        if method == "ExportVm" and self.vms[request.findtext(f"{VIM}_this")]["state"] != "poweredOff":
            return "InvalidPowerState", "The attempted operation cannot be performed in the current state (Powered on)."
        return None

    def RetrieveServiceContent(self, _request):  # noqa: N802 (the protocol's names, here and below)
        return f"<returnval>{CONTENT % {'name': self.name, 'api': 'HostAgent' if self.esxi else 'VirtualCenter'}}</returnval>"

    def Login(self, request):  # noqa: N802
        return f"<returnval><key>52</key><userName>{escape(request.findtext(f'{VIM}userName'))}</userName><fullName>x</fullName><loginTime>2030-01-01T00:00:00Z</loginTime>" \
               "<lastActiveTime>2030-01-01T00:00:00Z</lastActiveTime><locale>en</locale><messageLocale>en</messageLocale></returnval>"

    def CreateContainerView(self, _request):  # noqa: N802
        return '<returnval type="ContainerView">session[52]view</returnval>'

    def ShutdownGuest(self, request):  # noqa: N802
        self.vms[request.findtext(f"{VIM}_this")]["state"] = "poweredOff"
        return ""

    def PowerOnVM_Task(self, request):  # noqa: N802
        self.vms[request.findtext(f"{VIM}_this")]["state"] = "poweredOn"
        return '<returnval type="Task">task-1</returnval>'

    def ExportVm(self, request):  # noqa: N802
        self.lent = request.findtext(f"{VIM}_this")
        return '<returnval type="HttpNfcLease">session[52]lease</returnval>'

    def RetrievePropertiesEx(self, request):  # noqa: N802
        kind, paths = request.findtext(f".//{VIM}propSet/{VIM}type"), [node.text for node in request.iterfind(f".//{VIM}propSet/{VIM}pathSet")]
        asked = [node.text for node in request.iterfind(f".//{VIM}objectSet/{VIM}obj")]
        through = request.find(f".//{VIM}selectSet") is not None
        found = {"VirtualMachine": lambda: self.vms if through else asked, "HostSystem": lambda: sorted({vm["host"] for vm in self.vms.values()}) if through else asked}.get(kind, lambda: asked)()
        objects = ""
        for one in found:
            told = {path: self.tell(kind, one, path) for path in paths}
            objects += f'<objects><obj type="{kind}">{escape(one)}</obj>' + "".join(f"<propSet><name>{path}</name>{text}</propSet>" for path, text in told.items() if text) + "</objects>"
        return f"<returnval>{objects}</returnval>"

    def tell(self, kind, one, path):
        if kind == "HttpNfcLease":
            return self.lease(path)
        if kind == "HostSystem":
            return value(f"{one}.example.com") if path == "name" else value(self.sha1())
        if kind != "VirtualMachine":
            return value(next(vm["net"] for vm in self.vms.values() if self.net(vm) == one))
        vm = self.vms[one]
        return {
            "name": lambda: value(vm["name"].replace("/", "%2f")), "runtime.powerState": lambda: f'<val xsi:type="VirtualMachinePowerState">{vm["state"]}</val>',
            "runtime.host": lambda: f'<val type="HostSystem" xsi:type="ManagedObjectReference">{vm["host"]}</val>', "summary.config.template": lambda: value("false", "boolean"),
            "summary.config.numCpu": lambda: value(vm["vcpu"], "int"), "summary.config.memorySizeMB": lambda: value(vm["memory"], "int"), "summary.config.guestFullName": lambda: value(vm["guest"]),
            "summary.config.numVirtualDisks": lambda: value(len(vm["disks"]), "int"), "summary.storage.committed": lambda: value(vm["used"], "long"),
            "network": lambda: f'<val xsi:type="ArrayOfManagedObjectReference"><ManagedObjectReference type="DistributedVirtualPortgroup" xsi:type="ManagedObjectReference">{self.net(vm)}'
                               "</ManagedObjectReference></val>",
            "config": lambda: self.config(vm)}[path]()

    @staticmethod
    def net(vm):
        return f"dvportgroup-{sum(map(ord, vm['net']))}"

    def config(self, vm):
        def at(key):
            return f"<key>{key}</key><deviceInfo><label>x</label><summary>y</summary></deviceInfo>"

        disks = "".join(f'<device xsi:type="VirtualDisk">{at(2000 + n)}<backing xsi:type="VirtualDiskFlatVer2BackingInfo"><fileName>[ds] a.vmdk</fileName><diskMode>persistent</diskMode></backing>'
                        f"<controllerKey>1000</controllerKey><unitNumber>{n}</unitNumber><capacityInKB>{size // 1024}</capacityInKB></device>" for n, (_data, size) in reversed(list(enumerate(vm["disks"]))))
        card = (f"<device xsi:type=\"VirtualVmxnet3\">{at(4000)}<backing xsi:type=\"VirtualEthernetCardDistributedVirtualPortBackingInfo\"><port><switchUuid>50 1</switchUuid>"
                f"<portgroupKey>{self.net(vm)}</portgroupKey></port></backing><controllerKey>100</controllerKey><unitNumber>7</unitNumber><addressType>assigned</addressType>"
                "<macAddress>00:50:56:aa:bb:01</macAddress></device>")
        return ('<val xsi:type="VirtualMachineConfigInfo"><changeVersion>1</changeVersion><modified>1970-01-01T00:00:00Z</modified>'
                f"<name>{escape(vm['name'])}</name><guestFullName>{escape(vm['guest'])}</guestFullName><version>vmx-19</version><uuid>42</uuid><template>false</template><guestId>{vm['guest_id']}</guestId>"
                "<files/><flags/><defaultPowerOps/><hardware>"
                f"<numCPU>{vm['vcpu']}</numCPU><numCoresPerSocket>1</numCoresPerSocket><memoryMB>{vm['memory']}</memoryMB><device xsi:type=\"ParaVirtualSCSIController\">{at(1000)}<controllerKey>100</controllerKey>"
                f"<busNumber>0</busNumber><sharedBus>noSharing</sharedBus></device>{disks}{card}</hardware><bootOptions><efiSecureBootEnabled>{str(vm.get('secure', False)).lower()}</efiSecureBootEnabled></bootOptions>"
                f"<firmware>{'efi' if vm['uefi'] else 'bios'}</firmware>{'<keyId><keyId>k</keyId></keyId>' if vm.get('encrypted') else ''}</val>")

    def sha1(self):
        text = hashlib.sha1(self.der, usedforsecurity=False).hexdigest().upper()
        return ":".join(text[n:n + 2] for n in range(0, 40, 2))

    def lease(self, path):
        if path == "state":
            return '<val xsi:type="HttpNfcLeaseState">ready</val>'
        if path != "info":
            return ""
        place = "*" if self.esxi else "localhost"  # an ESXi does not tell its name; a vCenter tells that of the host, which is another
        disks = "".join(f"<deviceUrl><key>/{self.lent}/ParaVirtualSCSIController0:{n}</key><importKey></importKey><url>https://{place}:{self.http.server_port}/nfc/{self.lent}/disk-{n}.vmdk</url>"
                        f"<sslThumbprint>{self.sha1()}</sslThumbprint><disk>true</disk><targetId>disk-{n}.vmdk</targetId><datastoreKey>1</datastoreKey><fileSize>0</fileSize></deviceUrl>"
                        for n in range(len(self.vms[self.lent]["disks"])))
        extra = f"<deviceUrl><key>/{self.lent}/nvram</key><importKey></importKey><url>https://{place}/nfc/x/a.nvram</url><sslThumbprint></sslThumbprint><disk>false</disk><targetId>a.nvram</targetId></deviceUrl>"
        return (f'<val xsi:type="HttpNfcLeaseInfo"><lease type="HttpNfcLease">session[52]lease</lease><entity type="VirtualMachine">{self.lent}</entity>{disks}{extra}'
                "<totalDiskCapacityInKB>1</totalDiskCapacityInKB><leaseTimeout>300</leaseTimeout></val>")
