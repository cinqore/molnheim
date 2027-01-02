"""Runs on a host, sent there over SSH (instances.vmware): reads an OVA, an OVF or a VMDK in a storage pool, and converts a disk of it.
The request is one line of JSON on the input; when the input ends, the work is stopped and what it wrote is deleted.

A VMDK can name other files, which QEMU would open and copy into the new disk. One that came from elsewhere could so take
a file of the host with it: only disks that hold their own data are taken, or those whose parts lie beside them."""
import hashlib
import http.client
import json
import os
import re
import select
import shutil
import signal
import ssl
import subprocess
import sys
import tarfile
import threading
import time
from urllib.parse import urlsplit

MOST_OVF = 2 * 1024 * 1024
SPARSE = b"KDMV"
STAGED = ".molnheim-import-"  # the folder of a pool that an export is sent to, and that goes when the VM is made
KINDS = ("monolithicSparse", "streamOptimized", "monolithicFlat", "vmfs", "twoGbMaxExtentSparse", "twoGbMaxExtentFlat", "vmfsSparse")


def say(word, value):
    print("@%s %s" % (word, json.dumps(value)), flush=True)


def beside(source, name):
    """The file of that name in the source's folder, and nowhere else."""
    if not name or os.path.basename(name) != name or name in (".", ".."):
        raise ValueError("%s names a file in another folder" % os.path.basename(source))
    path = os.path.join(os.path.dirname(source), name)
    if os.path.islink(path) or not os.path.isfile(path):
        raise ValueError("%s is missing: choose it too" % name)
    return path


def members(source):
    """{name: (offset, size)} of the files in an OVA."""
    found = {}
    with tarfile.open(source, "r:") as archive:
        for item in archive:
            if item.isreg() and not item.issparse():
                found[item.name] = (item.offset_data, item.size)
    return found


def check(path, offset=0, alone=True):
    """Refuses a VMDK that leads to other files. alone: it is in an OVA, so it has no parts beside it."""
    with open(path, "rb") as stream:
        stream.seek(offset)
        head = stream.read(64 * 1024)
        if head[:4] == SPARSE:
            capacity, start = int.from_bytes(head[12:20], "little"), int.from_bytes(head[28:36], "little")
            stream.seek(offset + start * 512)
            if not capacity or b"parentFileNameHint" in head or b"parentFileNameHint" in stream.read(20 * 512):
                raise ValueError("the disk builds on another one, such as a snapshot's: export the VM without snapshots")
            return
    if head[:2] == b"\x1f\x8b":
        raise ValueError("the disk is packed with gzip: export it without compression")
    if alone or b"# Disk DescriptorFile" not in head[:512]:
        raise ValueError("the disk is no VMDK the host can convert")
    text = head.split(b"\0", 1)[0].decode("utf-8", "replace")
    if "parentFileNameHint" in text:
        raise ValueError("the disk builds on another one, such as a snapshot's: export the VM without snapshots")
    lines = re.findall(r'^(?:RW|RDONLY|NOACCESS)\s+\d+\s+(\w+)(?:\s+"([^"]*)")?', text, re.M)
    if not lines or len(re.findall(r"^(?:RW|RDONLY|NOACCESS)\s", text, re.M)) != len(lines):
        raise ValueError("the disk names no file with its data")
    for kind, name in lines:
        if kind not in ("FLAT", "SPARSE", "VMFS", "VMFSSPARSE", "ZERO") or kind != "ZERO" and not beside(path, name):
            raise ValueError("the disk is no VMDK the host can convert")


def image(path, member):
    """What qemu-img is told of a disk: a file, or a part of the OVA it is in."""
    if member is None:
        return {"driver": "vmdk", "file": {"driver": "file", "filename": path}}
    offset, size = member
    return {"driver": "vmdk", "file": {"driver": "raw", "offset": offset, "size": size, "file": {"driver": "file", "filename": path}}}


def find(source, name):
    """(the file, its place in it or None) of a disk of the source, checked."""
    if source.lower().endswith(".ova"):
        found = members(source)
        if name not in found:
            raise ValueError("%s is not in the OVA" % name)
        check(source, found[name][0])
        return source, found[name]
    path = source if name == os.path.basename(source) else beside(source, name)
    check(path, alone=False)
    return path, None


def details(path, member):
    done = subprocess.run(["qemu-img", "info", "--output=json", "json:" + json.dumps(image(path, member))], stdin=subprocess.DEVNULL,
                          stdout=subprocess.PIPE, stderr=subprocess.PIPE, timeout=60)
    if done.returncode:
        raise ValueError(reason(done.stderr))
    told = json.loads(done.stdout.decode())
    kind = told.get("format-specific", {}).get("data", {}).get("create-type")
    if "backing-filename" in told or kind not in KINDS:
        raise ValueError("the disk is no VMDK the host can convert")
    return told["virtual-size"]


def reason(text):
    lines = text.decode("utf-8", "replace").strip().splitlines()
    return lines[-1][:300] if lines else "qemu-img failed"


def look(data, size_of=details):
    """The OVF as it is, and the size of each disk; what cannot be converted says why."""
    source, ovf = data["source"], None
    if source.lower().endswith(".ova"):
        names = members(source)
        described = sorted(name for name in names if name.lower().endswith(".ovf"))
        if described:
            offset, size = names[described[0]]
            if size > MOST_OVF:
                raise ValueError("the OVF is too large")
            with open(source, "rb") as stream:
                stream.seek(offset)
                ovf = stream.read(size)
        disks = [name for name in names if not name.lower().endswith((".ovf", ".mf", ".cert", ".nvram", ".iso", ".xml"))]
    elif source.lower().endswith(".ovf"):
        if os.path.getsize(source) > MOST_OVF:
            raise ValueError("the OVF is too large")
        with open(source, "rb") as stream:
            ovf = stream.read()
        folder = os.path.dirname(source)
        disks = [name for name in sorted(os.listdir(folder)) if name.lower().endswith(".vmdk") and name.encode() in ovf]
    else:
        disks = [os.path.basename(source)]
    found = []
    for name in disks[:64]:
        try:
            found.append({"name": name, "size": size_of(*find(source, name))})
        except (ValueError, OSError, subprocess.SubprocessError) as err:
            found.append({"name": name, "error": str(err)})
    return {"ovf": None if ovf is None else ovf.decode("utf-8", "replace"), "disks": found}


def own(folder):
    """A folder that this made, and nothing else"""
    if not os.path.basename(folder).startswith(STAGED) or os.path.islink(folder):
        raise ValueError("%s is no folder of an import" % folder)
    return folder


def ready(data):
    """Whether the host can convert, and the room there is where the disks go"""
    if not shutil.which("qemu-img"):
        raise ValueError("qemu-img is not installed on the host")
    room = os.statvfs(data["folder"])
    return {"free": room.f_bavail * room.f_frsize}


def staged(data):
    """The path of a file to write in the folder of an import, which is made"""
    os.umask(0o077)
    os.makedirs(own(data["folder"]), exist_ok=True)
    name = data["name"]
    if os.path.basename(name) != name or name in ("", ".", ".."):
        raise ValueError("the name of the file is not valid")
    return os.path.join(data["folder"], name)


def receive(data, start):
    """Writes a file whose bytes follow the request, telling how far it is. start: the first of them, read with the request."""
    path, last, size, got = staged(data), time.monotonic(), data["size"], 0
    with open(path, "xb") as target:
        while True:
            target.write(start)
            got += len(start)
            if got == size or time.monotonic() - last >= 1:
                last = time.monotonic()
                say("progress", got)
            if got >= size:
                break
            start = os.read(0, min(1 << 20, size - got))
            if not start:
                raise ValueError("the copy was stopped")
        target.flush()
        os.fsync(target.fileno())
    return {}


def pieces(start):
    """What follows the request in pieces, each after its length in four bytes; one of none is the end. For a file whose size nobody knows."""
    def read(count):
        nonlocal start
        while len(start) < count:
            more = os.read(0, 1 << 20)
            if not more:
                raise ValueError("the copy was stopped")
            start += more
        part, start = start[:count], start[count:]
        return part

    while True:
        size = int.from_bytes(read(4), "big")
        if not size:
            return
        yield read(size)


def write(path, parts):
    """Writes the parts to a new file, telling how far it is."""
    got, last = 0, time.monotonic()
    if os.path.lexists(path):
        os.unlink(path)  # of a copy that broke off
    with open(path, "xb") as target:
        for part in parts:
            target.write(part)
            got += len(part)
            if time.monotonic() - last >= 1:
                last = time.monotonic()
                say("progress", got)
        target.flush()
        os.fsync(target.fileno())
    return {"size": got}


def fetch(data):
    """Reads a disk from a VMware server, whose certificate is the one of the fingerprint (SHA-1 or SHA-256), and writes it. {"reached": False} when
    the host has no way there: the panel may have one. {"broken": why} when the copy broke off, which another may not."""
    path, place = staged(data), urlsplit(data["url"])
    wanted = re.sub("[^0-9a-f]", "", data["print"].lower())
    context = ssl.create_default_context()
    context.check_hostname, context.verify_mode = False, ssl.CERT_NONE  # by its fingerprint, before anything is sent
    connection = http.client.HTTPSConnection(place.hostname, place.port or 443, timeout=10, context=context)
    try:
        connection.connect()
    except OSError as err:
        return {"reached": False, "why": str(err)}
    shown = connection.sock.getpeercert(True)
    if len(wanted) not in (40, 64) or hashlib.new("sha1" if len(wanted) == 40 else "sha256", shown).hexdigest() != wanted:
        raise ValueError("%s has another certificate than VMware told" % place.hostname)
    connection.sock.settimeout(180)
    try:
        connection.request("GET", place.path + ("?" + place.query if place.query else ""), headers={"Cookie": data["cookie"]} if data.get("cookie") else {})
        answer = connection.getresponse()
    except (OSError, http.client.HTTPException) as err:
        return {"reached": True, "broken": str(err) or type(err).__name__}
    if answer.status != 200:
        raise ValueError("%s answered HTTP %d" % (place.hostname, answer.status))
    done = threading.Lock()

    def until_gone():
        """The panel ends the input when the work is to stop."""
        while os.read(0, 4096):
            pass
        if done.acquire(blocking=False):
            os.unlink(path) if os.path.exists(path) else None
            os._exit(1)

    threading.Thread(target=until_gone, daemon=True).start()
    told, broken = answer.length, []

    def parts():
        try:
            while True:
                part = answer.read(1 << 20)
                if not part:
                    return
                yield part
        except (OSError, http.client.HTTPException) as err:  # of the reading: one of the writing is none to try again
            broken.append(str(err) or type(err).__name__)

    found = write(path, parts())
    done.acquire()
    if not broken and told is not None and found["size"] != told:
        broken.append("the copy from %s broke off" % place.hostname)
    return {"reached": True, "broken": broken[0]} if broken else {"reached": True, **found}


def clean(data):
    shutil.rmtree(own(data["folder"]), ignore_errors=True)
    return {}


def convert(data):
    """Writes the disk to target, which must not be there yet, telling how far it is."""
    path, member = find(data["source"], data["name"])
    details(path, member)
    target = data["target"]
    os.umask(0o077)
    os.close(os.open(target, os.O_CREAT | os.O_EXCL | os.O_WRONLY, 0o600))
    done = False
    try:
        process = subprocess.Popen(["qemu-img", "convert", "-p", "-O", "qcow2", "json:" + json.dumps(image(path, member)), target],
                                   stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, stderr=subprocess.PIPE, start_new_session=True)
        threading.Thread(target=watch, args=(process,), daemon=True).start()
        text, last = b"", -1
        while True:
            chunk = os.read(process.stdout.fileno(), 4096)
            if not chunk:
                break
            text = (text + chunk)[-64:]
            shown = re.findall(rb"\((\d+)\.\d+/100%\)", text)
            if shown and int(shown[-1]) != last:
                last = int(shown[-1])
                say("progress", last)
        errors = process.stderr.read()
        if process.wait():
            raise ValueError(reason(errors) if process.returncode > 0 else "the conversion was stopped")
        done = True
    finally:
        if not done:
            os.unlink(target)
    return {}


def watch(process):
    """Stops the work when the panel is gone, which tells it by ending the input."""
    while process.poll() is None:
        if select.select([0], [], [], 1)[0] and not os.read(0, 4096):
            try:
                os.killpg(process.pid, signal.SIGKILL)
            except ProcessLookupError:
                pass
            return


def main():
    line = b""
    while b"\n" not in line and len(line) < 65536:
        chunk = os.read(0, 4096)
        if not chunk:
            return 1
        line += chunk
    line, _end, rest = line.partition(b"\n")
    data = json.loads(line.decode())
    try:
        say("reply", {"return": "success", **({"receive": lambda told: receive(told, rest), "pieces": lambda told: write(staged(told), pieces(rest)), "fetch": fetch, "convert": convert, "ready": ready, "clean": clean}[data["do"]](data))})
    except FileNotFoundError as err:
        say("reply", {"return": "error", "message": "qemu-img is not installed on the host" if err.filename == "qemu-img" else str(err)})
    except (ValueError, OSError, tarfile.TarError, subprocess.SubprocessError, http.client.HTTPException) as err:
        say("reply", {"return": "error", "message": str(err) or type(err).__name__})
    return 0


if __name__ == "__main__":
    sys.exit(main())
