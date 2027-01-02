#!/usr/bin/env python3
"""Takes the website's pictures of the demo panel (dev/demo.py), whose names are all invented.

    pip install playwright pillow && playwright install chromium
    python dev/pictures.py                  all of them, into public-web/assets/img
    python dev/pictures.py pool readiness   only these

PLAYWRIGHT_CHANNEL=chrome uses the browser that is installed."""
import math
import os
import re
import subprocess
import sys
import tempfile
import time
import urllib.request
from io import BytesIO
from pathlib import Path

from PIL import Image
from playwright.sync_api import sync_playwright

ROOT = Path(__file__).resolve().parent.parent
TO = ROOT / "public-web" / "assets" / "img"
PORT = 8123
SITE = f"http://127.0.0.1:{PORT}"
PRODUCTION = "customer=Drakkar+Systems&site=Bergen&cluster=Production"
# the badges of the menu count what is wrong in the demo, and are in every picture
CALM = "document.querySelectorAll('#navbar .badge').forEach(badge => badge.remove())"


class Camera:
    def __init__(self, page):
        self.page = page
        self.panel = page.frame_locator("#vm-panel iframe:not(.coming)")

    def go(self, address, wait=2500):
        self.page.goto(SITE + address)
        self.page.wait_for_timeout(wait)

    def scroll(self, selector, above=12):
        self.page.evaluate("([what, above]) => scrollTo(0, document.querySelector(what).getBoundingClientRect().top + scrollY - above)", [selector, above])

    def vm(self, tab=""):
        self.go("/instances/", 3000)
        self.go(self.page.locator('a[href^="/instances/"]', has_text=re.compile(r"^\s*web-01\s*$")).first.get_attribute("href").split("#")[0] + tab, 3000 if tab else 40000)

    def administration(self, section, then=None):
        self.go("/")
        self.page.click("#administration")
        self.panel.locator(f".admin-menu a[data-section={section}]").click()
        self.panel.locator(f".admin-menu a[data-section={section}].active").wait_for()
        self.page.wait_for_timeout(900)
        if then:
            self.panel.locator(then).first.click()
            self.page.wait_for_timeout(1300)

    # -- the pictures that take more than an address --------------------------

    def heatmap(self):
        self.go("/")
        self.page.select_option("#heat-count", "100")
        self.scroll("#heatmap")

    def pies(self):
        self.go("/")
        self.scroll("[data-pies]")

    def health(self):
        self.go("/tuning/", 5000)
        self.page.locator("[data-filters-toggle]").first.click()
        self.page.select_option("[data-filter=host]", "ber-prod-01")

    def remediate(self):
        self.health()
        self.page.locator("[data-remediate]:visible").first.click()
        self.page.wait_for_timeout(1500)

    def patches(self):
        self.go("/patches/")
        for number in range(3):
            self.page.locator("input[name=state]").nth(number).check()

    def backups(self):
        self.go(f"/backups/?{PRODUCTION}", 3500)
        for number in range(3):
            self.page.locator("#backup-coverage tbody [data-choose]").nth(number).check()

    def restore(self):
        self.go("/backups/?tab=all")
        self.page.locator("#backups tbody [data-bs-toggle=dropdown]").first.click()
        self.page.click(".dropdown-menu.show >> text=As a new VM")
        self.page.wait_for_timeout(1500)

    def vmbackups(self):
        self.vm()
        self.page.click("#vm-operations > button")
        self.page.click("#backups-tab")
        self.page.wait_for_timeout(2500)

    def graphs(self):
        self.vm("#graphics")
        self.page.click("#usage-range [data-hours='24']")
        self.page.wait_for_timeout(2500)

    def clone(self):
        self.vm("#clone")
        for _step in range(2):
            self.page.click("#clone-dialog [data-next]")
        self.page.wait_for_timeout(500)

    def host(self):
        self.go(f"/computes/?{PRODUCTION}", 4000)
        self.page.locator('a[data-panel-name=""][href*="add"]').first.click()
        self.page.wait_for_timeout(1500)
        for field, text in (("name", "ber-prod-03"), ("hostname", "ber-prod-03.example.com"), ("login", "molnheim"), ("details", "Rack 3")):
            self.panel.locator(f"#id_{field}").fill(text)

    def vmware(self):
        self.go("/instances/import/server/", 3000)
        for name in ("erp-app-01", "file-02"):
            self.page.locator("[data-row]", has_text=name).locator("input").check()

    def network(self):
        self.go(f"/computes/networks/?{PRODUCTION}")
        self.page.click('a[href*="?vlans"]')
        self.panel.locator("#net_vlans").fill("130, 140-141")
        self.page.wait_for_timeout(900)

    def hardware(self):
        self.go("/computes/1/diagnostics/", 3000)
        self.page.locator("summary", has_text="Hardware sensors").evaluate("line => scrollTo(0, line.getBoundingClientRect().top + scrollY - 12)")

    def availability(self):
        self.go(f"/computes/availability/?{PRODUCTION}")
        self.scroll("#redundancy", 90)

    def order(self):
        self.go(f"/computes/availability/?{PRODUCTION}")
        self.page.locator(".rg-order a").last.evaluate("link => link.click()")
        self.panel.locator("#start-order li").first.wait_for()
        self.page.wait_for_timeout(900)

    def failure(self):
        self.go("/computes/?customer=Drakkar+Systems&site=Bergen&cluster=Staging", 3000)
        host = self.page.locator("a", has_text="ber-stag-03").first.get_attribute("href").rstrip("/").split("/")[-1]
        self.go(f"/computes/{host}/failure/", 3000)


PLACES = {
    "dashboard": "/", "organization": "/?customer=Drakkar+Systems", "site": "/?customer=Drakkar+Systems&site=Bergen", "cluster": f"/?{PRODUCTION}", "list": "/instances/", "rules": "/tuning/rules/",
    "forecast": "/tuning/forecast/storage/?customer=Drakkar+Systems", "services": "/tuning/services/", "usage": "/tuning/usage/", "week": "/jobs/week/",
    "map": "/computes/network-map/?customer=Longship+Retail&site=Aarhus&cluster=Stores", "pool": f"/computes/resources/?{PRODUCTION}", "readiness": f"/computes/readiness/?{PRODUCTION}",
    "plan": f"/computes/recovery-plan/?{PRODUCTION}", "protection": f"/computes/protection/?{PRODUCTION}", "trends": "/computes/?customer=Drakkar+Systems", "logical": f"/instances/?{PRODUCTION}&logical=1"}
SECTIONS = {"administration": ("settings", None), "notifications": ("notify", None), "rocketchat": ("notify", 'a:has-text("Ops chat")'), "roles": ("users", '.admin-menu a:has-text("Roles")')}
# of a demo with 2,304 hosts more, which takes some minutes to fill
LARGE = {"large": "/", "branches": "/computes/?customer=Fenrir+Energy&site=Halden"}
OWN = ("heatmap", "pies", "health", "remediate", "patches", "backups", "restore", "vmbackups", "graphs", "clone", "host", "network", "hardware", "availability", "order", "failure", "import")
ALL = [*PLACES, *LARGE, *SECTIONS, "vm", "settings", *OWN]


def take(camera, name):
    if name in PLACES or name in LARGE:
        camera.go((PLACES | LARGE)[name], 3000)
    elif name in SECTIONS:
        camera.administration(*SECTIONS[name])
    elif name in ("vm", "settings"):
        camera.vm("#processor" if name == "settings" else "")
    else:
        getattr(camera, {"import": "vmware"}.get(name, name))()
    page = camera.page
    page.evaluate(CALM)
    page.mouse.move(5, 890)
    page.wait_for_timeout(300)
    picture = Image.open(BytesIO(page.screenshot())).convert("RGB")
    for width in (2000, 1000):
        picture.resize((width, width * 5 // 8), Image.LANCZOS).save(TO / f"{name}-{width}.webp", quality=82, method=6)


def demo(folder, *options):
    """The demo panel, once it answers."""
    server = subprocess.Popen([sys.executable, str(ROOT / "dev" / "demo.py"), folder, "--port", str(PORT), *options], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    for _second in range(600 if "--large" in options else 120):
        if server.poll() is not None:
            break
        try:
            urllib.request.urlopen(SITE + "/", timeout=5).close()
            return server
        except OSError:
            time.sleep(1)
    server.kill()
    sys.exit("The demo panel does not start. Run dev/demo.py to see why.")


def readings(route):
    """A VM's live graphs: those of the test driver stand still."""
    at = time.time() / 6
    route.fulfill(json={"sample": "x", "timeline": "", "cpudata": round(34 + 9 * math.sin(at) + 4 * math.sin(3 * at), 1), "memdata": {"used": 6348800, "total": 8388608, "guest_used": 5222400, "guest_total": 8110000},
                        "netdata": [{"dev": "vnet3", "data": [round(61 + 14 * math.sin(1.4 * at), 1), round(22 + 6 * math.sin(2 * at), 1)]}], "blkdata": [{"dev": "vda", "data": [round(18 + 6 * math.sin(at), 1), round(9 + 4 * math.sin(2.3 * at), 1)]}]})


def main():
    wanted = sys.argv[1:] or ALL
    if unknown := set(wanted) - set(ALL):
        sys.exit(f"No such picture: {', '.join(sorted(unknown))}. There are {', '.join(ALL)}.")
    failed = []
    with tempfile.TemporaryDirectory(prefix="molnheim-demo-") as folder, sync_playwright() as playwright:
        browser = playwright.chromium.launch(channel=os.environ.get("PLAYWRIGHT_CHANNEL"))
        for options, names in (((), [name for name in wanted if name != "failure" and name not in LARGE]), (("--lost",), [name for name in wanted if name == "failure"]), (("--large",), [name for name in wanted if name in LARGE])):
            if not names:
                continue
            server = demo(f"{folder}/{'large' if '--large' in options else 'demo'}", *options)
            try:
                page = browser.new_context(viewport={"width": 1440, "height": 900}, timezone_id="UTC", locale="en-GB", device_scale_factor=2000 / 1440, reduced_motion="reduce").new_page()
                page.set_default_timeout(15000)
                page.route(lambda address: "/stats/" in address, readings)
                page.goto(SITE + "/")
                page.fill("#id_username", "demo")
                page.fill("#id_password", "demo")
                page.click("#btn-signin")
                page.wait_for_selector("#navbar")
                for name in names:
                    try:
                        take(Camera(page), name)
                        print(name, flush=True)
                    except Exception as error:
                        failed.append(name)
                        print(f"{name}: {str(error).splitlines()[0]}", flush=True)
            finally:
                server.terminate()
                server.wait()
    if failed:
        sys.exit(f"Not taken: {', '.join(failed)}")


if __name__ == "__main__":
    main()
