"""The pages in WebKit, the engine of Safari, driven by WebKitGTK's own WebDriver: they open without a script error, fit the window and do what a
click asks. Run with MOLNHEIM_WEBKIT_TESTS=1, a display (xvfb-run) and the package webkit2gtk-driver, which brings the browser."""
import json
import os
import shutil
import socket
import subprocess
import tempfile
import time
from glob import glob
from unittest import skipUnless
from unittest.mock import patch
from urllib.error import HTTPError, URLError
from urllib.request import ProxyHandler, Request, build_opener

from accounts.models import UserAttributes
from django.conf import settings
from django.http import HttpResponse
from django.test import override_settings, tag
from django.urls import reverse

from operations.models import Operation
from vrtManager.connection import wvmConnect

from .test_browser import CHECK, PANEL as PANEL_FRAME, PagesCase

NOTES = """window.scriptErrors = [];
addEventListener("error", event => event.message && scriptErrors.push(event.message));
addEventListener("unhandledrejection", event => scriptErrors.push(String(event.reason)));
addEventListener("securitypolicyviolation", event => scriptErrors.push(`refused: ${event.violatedDirective} ${event.blockedURI}`));"""
PANEL = f"document.querySelector({json.dumps(PANEL_FRAME)})"


def noted(get_response):
    """Puts a script before the others of a page that keeps their errors: this WebDriver does not tell them"""
    def middleware(request):
        if request.path == "/script-errors.js":
            return HttpResponse(NOTES, content_type="text/javascript")
        response = get_response(request)
        if not response.streaming and response.get("Content-Type", "").startswith("text/html"):
            response.content = response.content.replace(b"<head>", b'<head><script src="/script-errors.js"></script>', 1)
            if "Content-Length" in response:
                response["Content-Length"] = len(response.content)
        return response
    return middleware


class WebKit:
    """The few words of the WebDriver protocol that the tests need"""
    KEY = "element-6066-11e4-a52e-4f735466cecf"

    def __init__(self, port):
        self.driver, self.open = f"http://127.0.0.1:{port}", build_opener(ProxyHandler({})).open
        self.session = ""
        browser = (glob("/usr/lib*/*/webkit2gtk-4.1/MiniBrowser") + glob("/usr/lib*/*/webkitgtk-6.0/MiniBrowser") + [shutil.which("MiniBrowser") or ""])[0]
        options = {"webkitgtk:browserOptions": {"binary": browser, "args": ["--automation"]}}
        for _try in range(50):
            try:
                self.session = "/session/" + self.ask("POST", "/session", {"capabilities": {"alwaysMatch": options}})["sessionId"]
                return
            except (URLError, ConnectionError):
                time.sleep(.2)
        raise AssertionError("WebKitWebDriver did not start")

    def ask(self, method, path, body=None):
        request = Request(self.driver + self.session + path, method=method, headers={"Content-Type": "application/json"},
                          data=json.dumps(body or {}).encode() if method == "POST" else None)
        try:
            with self.open(request, timeout=60) as answer:
                return json.load(answer)["value"]
        except HTTPError as error:
            value = json.load(error)["value"]
            raise AssertionError(f"{path}: {value['error']} {value['message']}") from error

    def run(self, script, *args):
        return self.ask("POST", "/execute/sync", {"script": script, "args": args})

    def element(self, selector):
        return self.ask("POST", "/element", {"using": "css selector", "value": selector})[self.KEY]

    def click(self, selector):
        """Clicks as soon as the element can be: it may still be moving, or be replaced meanwhile"""
        for patience in range(50, -1, -1):
            try:
                return self.ask("POST", f"/element/{self.element(selector)}/click")
            except AssertionError:
                if not patience:
                    raise
                time.sleep(.1)

    def type(self, selector, text):
        self.ask("POST", f"/element/{self.element(selector)}/value", {"text": text})


@tag("processes")
@skipUnless(os.getenv("MOLNHEIM_WEBKIT_TESTS") == "1", "MOLNHEIM_WEBKIT_TESTS=1 runs them")
@override_settings(ALLOWED_HOSTS=["*"], MIDDLEWARE=["molnheim.tests.test_webkit.noted", *settings.MIDDLEWARE])
class WebKitTests(PagesCase):
    def setUp(self):
        super().setUp()
        with socket.socket() as free:
            free.bind(("127.0.0.1", 0))
            port = free.getsockname()[1]
        home = tempfile.TemporaryDirectory(ignore_cleanup_errors=True)
        self.addCleanup(home.cleanup)
        driver = subprocess.Popen(["WebKitWebDriver", f"--port={port}"], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                                  env={**os.environ, "XDG_DATA_HOME": home.name, "XDG_CACHE_HOME": home.name})
        self.addCleanup(driver.wait)
        self.addCleanup(driver.terminate)
        self.web = WebKit(port)
        self.addCleanup(self.web.ask, "DELETE", "")

    def look(self, name):
        theme, width, height = self.LOOKS[name]
        UserAttributes.objects.update_or_create(user=self.user, defaults={"theme": theme})
        self.web.ask("POST", "/window/rect", {"width": width, "height": height})

    def sign_in(self):
        self.go(reverse("accounts:login"))
        self.web.type("#id_username", "browser")
        self.web.type("#id_password", "pw")
        self.web.click("#btn-signin")
        self.until("document.querySelector('#navbar')")

    def go(self, path):
        self.web.ask("POST", "/url", {"url": "about:blank"})  # a fragment alone would load nothing
        self.web.ask("POST", "/url", {"url": self.live_server_url + path})

    def until(self, true):
        for _look in range(100):
            if self.web.run(f"return Boolean({true})"):
                return
            time.sleep(.1)
        self.fail("never true: " + true)

    def test_the_pages(self):
        self.look("light")
        self.sign_in()
        for name in ("light", "dark", "phone"):
            self.look(name)
            for path in self.pages():
                with self.subTest(look=name, path=path):
                    self.go(path)
                    time.sleep(.4)
                    found = self.web.run(f"return ({CHECK})()")
                    self.assertEqual({key: value for key, value in found.items() if value}, {})
                    self.assertEqual(self.web.run("return window.scriptErrors"), [])

    @patch("vrtManager.hostdetails.wvmHostDetails.get_memory_usage", return_value={"total": 8 << 30, "usage": 2 << 30, "percent": 25})
    @patch.object(wvmConnect, "get_machine_types", return_value=["pc"])  # the test driver has neither
    def test_a_vm_is_made_step_by_step(self, *_):
        self.look("light")
        self.sign_in()
        self.go(reverse("instances:index") + "?site=Site&customer=Example&cluster=Main")
        self.web.click("a.btn[data-vm-panel][href*='new=1']")
        self.until(PANEL)
        self.web.ask("POST", "/frame", {"id": {self.web.KEY: self.web.element(PANEL_FRAME)}})
        self.until("document.querySelector('#AddInstance :checked')")
        self.web.click("#AddInstance button")
        self.until("document.querySelector('#next:enabled')")
        self.web.click("#next")
        self.until("document.querySelector('#vm_name')")
        for field, value in (("#vm_name", "beside"), ("#vm_hdd_size", "1"), ("[name=vcpu_mode]", "host-passthrough")):
            self.until(f"document.querySelector('{field}').getClientRects().length")
            self.web.run("const field = document.querySelector(arguments[0]); field.value = arguments[1];"
                         "field.dispatchEvent(new Event('change', {bubbles: true}))", field, value)
            self.web.click("[data-next]")
        self.web.click("[name=create]")
        for _look in range(100):
            if made := Operation.objects.filter(kind="instance.create").first():
                break
            time.sleep(.1)
        self.assertEqual(made and made.params["name"], "beside")

    def test_graphs_are_drawn(self):
        self.look("light")
        self.sign_in()
        self.go(reverse("overview", args=[self.host.pk]))
        self.until("""[...document.querySelectorAll('canvas')].some(canvas => canvas.width && canvas.getClientRects().length
            && canvas.getContext('2d').getImageData(0, 0, canvas.width, canvas.height).data.some(Boolean))""")
