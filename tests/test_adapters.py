"""The other connections of this computer: which may take part, and that nothing ever leaves through a wrong one.

No second adapter is needed. The decision is checked with what Windows and macOS say about many kinds of adapters, partly noted
from real ones. For downloads, a second address of this computer stands for the other adapter, and the server limits each address,
as such networks do. Run: python tests/test_adapters.py"""
import dataclasses
import hashlib
import http.server
import os
import random
import re
import socket
import sys
import tempfile
import threading
import time
import unittest
from unittest import mock

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
from app import adapters as A, core, net, wireless  # noqa: E402

MAC = sys.platform == "darwin"
HERE = "127.0.0.1" if MAC else "127.0.0.2"      # a Mac has no second address without a setting
DATA = random.Random(3).randbytes(6_000_000)
CABLE = A.Facts("cable", 5, "10.8.0.20", "10.8.0.1", True, True, "cable", "PCI", "8086", "e1dexpress", "a0b1c2d3e4f5", "cc03d9603061", b"5\0\0\0", True)
WIFI = dataclasses.replace(CABLE, key="wifi", index=6, address="10.9.0.20", gateway="10.9.0.1", medium="wifi", chip="14c3", driver="mtkwlex")
DONGLE = dataclasses.replace(CABLE, key="dongle", bus="USB", chip="0bda", driver="rtux64w10")
_costs_nothing = bytes.fromhex("2b000000000000000000000000000000")


class Site(http.server.BaseHTTPRequestHandler):
    """Every address gets so many bytes per second, however many connections it has."""
    protocol_version, rate = "HTTP/1.1", 1_500_000
    turn, asked, gate, page = {}, {}, threading.Lock(), None

    def log_message(self, *a):
        pass

    def do_GET(self):
        who = self.client_address[0]
        if self.path == "/probe":
            status, body = Site.page
            Site.turn["probes"] = Site.turn.get("probes", 0) + 1
            self.send_response(status)
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            return self.wfile.write(body)
        m = re.fullmatch(r"bytes=(\d+)-(\d+)", self.headers.get("Range") or f"bytes=0-{len(DATA) - 1}")
        lo, hi = int(m[1]), min(int(m[2]), len(DATA) - 1)
        self.send_response(206)
        self.send_header("Content-Range", f"bytes {lo}-{hi}/{len(DATA)}")
        self.send_header("Content-Length", str(hi - lo + 1))
        self.end_headers()
        for i in range(lo, hi + 1, 16384):
            part = DATA[i:min(i + 16384, hi + 1)]
            with Site.gate:
                Site.turn[who] = max(Site.turn.get(who, 0), time.time()) + len(part) / Site.rate
                wait = Site.turn[who] - time.time()
                Site.asked[who] = Site.asked.get(who, 0) + len(part)
            time.sleep(max(wait, 0))
            self.wfile.write(part)


class Quiet(http.server.ThreadingHTTPServer):
    request_queue_size, daemon_threads = 64, True

    def server_bind(self):
        http.server.socketserver.TCPServer.server_bind(self)
        self.server_name, self.server_port = self.server_address[:2]

    def handle_error(self, *a):
        pass


server = Quiet(("127.0.0.1", 0), Site)
threading.Thread(target=server.serve_forever, daemon=True).start()
BASE = f"http://127.0.0.1:{server.server_port}"


def wait(what, seconds=10):
    end = time.time() + seconds
    while not what() and time.time() < end:
        time.sleep(.02)
    return what()


class Decision(unittest.TestCase):
    def test_real_connections(self):
        for f in (CABLE, WIFI, DONGLE, dataclasses.replace(CABLE, dhcp="fixed"), dataclasses.replace(WIFI, bus="USB", chip="0e8d"),
                  dataclasses.replace(CABLE, dhcp=_costs_nothing), dataclasses.replace(DONGLE, chip="17ef", driver="rtu53cx22x64")):
            self.assertEqual(A.doubt(f), "", f)

    def test_whatever_may_cost(self):
        """Each of them differs in one point only, so that every single check is needed."""
        change = dataclasses.replace
        for f, why in ((change(DONGLE, chip="04e8", driver="usbrndis6"), "phone"),                  # a Galaxy, as noted from a real one
                       (change(DONGLE, driver="usbrndis6"), "phone"),
                       (change(DONGLE, chip="05ac", driver="netaapl64"), "phone"),                  # an iPhone
                       (change(DONGLE, chip="18d1", driver="UsbNcm"), "device"),                    # a Pixel
                       (change(DONGLE, chip="12d1", driver="ewusbnet"), "device"),                  # a modem that says it is a cable
                       (change(CABLE, chip="17cb"), "device"),                                      # and one inside
                       (change(CABLE, bus="BTH"), "device"), (change(CABLE, bus="ROOT"), "device"), (change(CABLE, bus=""), "device"),
                       (change(WIFI, bus="ROOT"), "device"), (change(WIFI, bus=""), "device"), (change(WIFI, medium=""), "kind"),
                       (change(WIFI, dhcp=b"+\0\0\0\x0f\0\0\0ANDROID_METERED\0"), "hotspot"),
                       (change(CABLE, dhcp=b"+\0\0\0\x0f\0\0\0ANDROID_METERED\0"), "hotspot"),      # a phone with a network socket
                       (change(WIFI, address="172.20.10.3", gateway="172.20.10.1"), "hotspot"),
                       (change(WIFI, address="192.168.43.7", gateway="192.168.43.1"), "hotspot"),
                       (change(WIFI, address="192.168.137.7", gateway="192.168.137.1"), "hotspot"),
                       (change(WIFI, router="3ae4c10b2277"), "router"), (change(WIFI, router=""), "router"),
                       (change(WIFI, dhcp=b""), "dhcp"), (change(WIFI, dhcp=None), "dhcp"), (change(WIFI, free=False), "metered"),
                       (change(WIFI, up=False), "off"), (change(CABLE, real=False), "virtual"), (change(CABLE, mac="00155d010203"), "virtual"),
                       (change(CABLE, mac=""), "virtual"), (change(CABLE, gateway="0.0.0.0"), "address"), (change(CABLE, gateway=""), "address"),
                       (change(CABLE, address="169.254.3.4"), "address"), (A.Facts("x", 1), "virtual")):
            self.assertEqual(A.doubt(f), why, f)

    def test_the_way_out(self):
        """The one that the system uses is the computer itself. With a VPN nobody takes part."""
        vpn = A.Facts("vpn", 9, "10.0.0.2", real=False, up=True)
        phone = dataclasses.replace(DONGLE, key="phone", address="192.168.13.88", chip="04e8", driver="usbrndis6")
        all = [CABLE, WIFI, vpn, phone]
        names = lambda *outs: {f.key for f in A.others(all, set(outs)).values()}
        self.assertEqual(names(CABLE.address), {"wifi"})
        self.assertEqual(names(WIFI.address), {"cable"})
        self.assertEqual(names(phone.address), {"cable", "wifi"})
        for outs in ((vpn.address,), (CABLE.address, vpn.address), (CABLE.address, WIFI.address), ("",), (CABLE.address, ""), ("198.18.0.1",), ()):
            self.assertEqual(names(*outs), set(), outs)

    @unittest.skipUnless(core.WINDOWS or MAC, "Windows and Mac")
    def test_this_computer(self):
        """What the system really says here. Programs that look like a cable are told apart, and DHCP is not taken for a typed address."""
        found = A.system(all=True)
        self.assertTrue(found)
        for f in found:
            why = A.doubt(f)
            if core.WINDOWS and f.up and f.real and f.medium:
                typed = not A._value(rf"Services\Tcpip\Parameters\Interfaces\{f.key}", "EnableDHCP", 1)
                self.assertEqual(f.dhcp == "fixed", typed)
            if not why:
                self.assertTrue(f.real and f.free and f.bus and f.router and f.gateway)
        self.assertEqual({f.device for f in A.others(found, A._outs()).values()} - {f.device for f in found if not A.doubt(f)}, set())

    def test_what_a_mac_says(self):
        """In the form of `ifconfig -v`, `ipconfig getpacket` and `arp`."""
        out = "\n".join((
            "lo0: flags=8049<UP,LOOPBACK,RUNNING,MULTICAST> mtu 16384 index 1", "\teflags=10000000<ECN_ENABLE>", "\tinet 127.0.0.1 netmask 0xff000000",
            "en0: flags=8863<UP,BROADCAST,SMART,RUNNING,SIMPLEX,MULTICAST> mtu 1500 index 14", "\teflags=412008c0<ACCEPT_RTADV,TXSTART,NOACKPRI,ECN_ENABLE>",
            "\tether a0:b1:c2:3:e4:f5", "\tinet 10.9.0.20 netmask 0xffffff00 broadcast 10.9.0.255", "\tstatus: active", "\ttype: Wi-Fi",
            "en7: flags=8863<UP,BROADCAST,SMART,RUNNING,SIMPLEX,MULTICAST> mtu 1500 index 21", "\teflags=40080080<TXSTART,ECN_ENABLE,EXPENSIVE>",
            "\tether a0:b1:c2:03:e4:f6", "\tinet 172.20.10.4 netmask 0xfffffff0 broadcast 172.20.10.15", "\tstatus: active", "\ttype: Ethernet",
            "en8: flags=8863<UP> mtu 1500 index 22", "\tinet 10.8.0.20 netmask 0xffffff00", "\tstatus: active", "\ttype: Ethernet",
            "utun4: flags=8051<UP> mtu 1380 index 23", "\teflags=1<X>", "\tinet 100.64.0.3 --> 100.64.0.3 netmask 0xffffffff"))
        got = {f.key: f for f in A._mac_read(out)}
        self.assertEqual([(f.index, f.address, f.real, f.up, f.medium, f.free) for f in got.values()],
                         [(1, "127.0.0.1", False, False, "", True), (14, "10.9.0.20", True, True, "wifi", True),
                          (21, "172.20.10.4", True, True, "cable", False), (22, "10.8.0.20", True, True, "cable", False),
                          (23, "100.64.0.3", False, False, "", True)])
        self.assertEqual(got["en0"].mac, "a0b1c203e4f5")
        self.assertIn(A.SHARED, A._mac_dhcp("vendor_specific (opaque): \n0000  41 4e 44 52 4f 49 44 5f  4d 45 54 45 52 45 44     ...............\n"))
        self.assertEqual(A._mac_dhcp(""), b"")
        with mock.patch.object(A, "_run", lambda *c: "? (10.9.0.1) at 0:11:22:3:4:5 on en0 ifscope [ethernet]\n"):
            self.assertEqual(A._mac_router(dataclasses.replace(WIFI, key="en0", gateway="10.9.0.1")), "001122030405")


class Work(unittest.TestCase):
    """A second address of this computer stands for the other adapter."""

    def setUp(self):
        self.there = dataclasses.replace(WIFI, address=HERE, index=1)
        self.now = {self.there.device: self.there}
        self.name = self.there.device
        self.nic = A.Adapters(lambda: dict(self.now))
        Site.asked, Site.turn, Site.page, Site.rate = {}, {}, (200, b"fine"), 1_500_000
        self.tmp = tempfile.TemporaryDirectory()
        core.helpers[:], core.together = [self.nic], False
        for p in (mock.patch.object(A, "LOCAL_OK", True), mock.patch.object(A, "SETTLE", 0), mock.patch.object(net, "PROBES", [(BASE + "/probe", 200, b"fine")] * 3),
                  mock.patch.object(net, "proxy", lambda url: None), mock.patch.object(core, "find_phones", lambda: ([], "phone_none")),
                  mock.patch.object(core, "PIECE_MIN", 262144), mock.patch.object(core, "PIECE_MAX", 262144)):
            p.start()
            self.addCleanup(p.stop)

    def tearDown(self):
        core.helpers.clear()
        self.nic.close()
        self.tmp.cleanup()

    def begin(self, mode="always"):
        d = core.Download([core.RemoteFile(BASE + "/file.bin", "file.bin", len(DATA))], self.tmp.name, mode)
        d.start()
        self.addCleanup(d.stop)
        return d

    def check(self, d, seconds=60):
        d.thread.join(seconds)
        self.assertEqual((d.stage, d.error), ("finished", None))
        with open(os.path.join(self.tmp.name, "file.bin"), "rb") as f:
            self.assertEqual(hashlib.sha256(f.read()).digest(), hashlib.sha256(DATA).digest())

    def ready(self):
        self.assertTrue(wait(lambda: self.nic.look()[0] == [self.name]))

    def test_both_together_are_faster(self):
        """Where each address is limited, the second one brings its own share, in the file and in the list of devices."""
        Site.rate = 750_000
        self.ready()
        began, d = time.time(), self.begin()
        self.assertTrue(wait(lambda: d.snapshot()["bytes"].get(self.name)))
        self.assertEqual(core.find_devices(), ([self.name], "phone_ready"))
        self.assertEqual((core.about(self.name)["name"], core.about(self.name)["kind"]), ("Wi-Fi adapter", "nic"))
        self.check(d)
        took, useful = time.time() - began, d.snapshot()["useful"]
        self.assertGreater(useful[self.name], len(DATA) * .3)
        self.assertEqual(sum(useful.values()), len(DATA))
        if not MAC:
            self.assertLess(took, len(DATA) / Site.rate * .8)
            self.assertGreater(Site.asked[HERE], len(DATA) * .3)
            self.assertGreater(Site.asked["127.0.0.1"], len(DATA) * .3)

    def test_only_when_it_is_worth_it(self):
        Site.rate = 20_000_000
        self.ready()
        d = self.begin("auto")
        self.check(d)
        self.assertNotIn(self.name, d.snapshot()["bytes"])

    def test_it_begins_to_cost(self):
        """Its connections end at once, nothing more is asked, and the download goes on. Afterwards it takes part again."""
        Site.rate = 250_000
        self.ready()
        d = self.begin()
        self.assertTrue(wait(lambda: d.snapshot()["bytes"].get(self.name, 0) > 200_000))
        self.now = {}
        self.assertTrue(wait(lambda: all(s.fileno() < 0 for s in list(self.nic.held)), 5), "the connections are still open")
        self.assertTrue(wait(lambda: not d.snapshot()["phones"], 6))
        before = d.snapshot()["bytes"][self.name]
        time.sleep(1)
        self.assertEqual(d.snapshot()["bytes"][self.name], before)
        self.assertEqual(d.stage, "downloading")
        self.now = {self.name: self.there}
        self.assertTrue(wait(lambda: d.snapshot()["bytes"][self.name] > before, 10), "it did not come back")
        Site.rate = 8_000_000
        self.check(d)

    def test_another_network(self):
        """The same adapter in another network is another connection: the old ones end, and its internet is proven anew."""
        self.ready()
        s = self.nic.road(self.name)("127.0.0.1", server.server_port)
        self.assertEqual(s.getsockname()[0], HERE)
        self.now = {self.name: dataclasses.replace(self.there, gateway="10.7.0.1")}
        s.settimeout(6)
        try:
            self.assertEqual(s.recv(1), b"")
        except TimeoutError:
            self.fail("still open")
        except OSError:
            pass
        s.close()
        with self.assertRaises(OSError):
            self.nic.dial(self.name, "127.0.0.1", server.server_port)
        with mock.patch.object(A, "SETTLE", 1):
            asked = Site.turn.get("probes", 0)
            self.assertEqual(self.nic.look()[0], [])
            time.sleep(.3)
            self.nic.look()
            self.assertEqual(Site.turn.get("probes", 0), asked, "used before it was clear what it is")
            time.sleep(1)
        self.ready()

    def test_only_with_internet(self):
        for page in ((302, b"login"), (200, b"<html>Please sign in"), (503, b"")):
            Site.page = page
            self.assertEqual(self.nic.look(), ([], "phone_none"))
            self.assertTrue(wait(lambda: not self.nic.proof[self.name]["busy"]))
            self.assertEqual(self.nic.look(), ([], "phone_none"))
            self.nic.proof.clear()
        self.nic.look()
        wait(lambda: not self.nic.proof[self.name]["busy"])
        Site.page = 200, b"fine"
        self.nic.proof[self.name]["next"] = 0
        self.ready()
        self.nic.used[self.name], self.nic.proof[self.name]["next"], Site.page = time.monotonic(), 0, (503, b"")
        self.assertEqual(self.nic.look()[0], [self.name], "who is at work is not sent away")
        self.nic.used.clear()
        self.assertTrue(wait(lambda: not self.nic.look()[0]))

    def test_proxies(self):
        self.ready()
        with mock.patch.object(net, "proxy", lambda url: "http://127.0.0.1:7890"):
            self.assertEqual(self.nic.look()[0], [])
            self.assertFalse(self.nic.fits(self.name, BASE + "/file.bin", None))
        self.assertTrue(self.nic.fits(self.name, BASE + "/file.bin", None))
        self.assertFalse(self.nic.fits(self.name, "ftp://127.0.0.1/file.bin", None))

    def test_only_the_internet(self):
        """Another network may have another device at the same private address."""
        with mock.patch.object(A, "LOCAL_OK", False):
            for host in ("192.168.1.10", "10.0.0.5", "127.0.0.1", "198.18.0.7", "169.254.1.1", "224.0.0.1", "100.64.0.1"):
                A._hosts.clear()
                self.assertEqual(A.addresses(host), [], host)
            self.assertEqual(A.addresses("1.1.1.1"), ["1.1.1.1"])
        A._hosts.clear()

    def test_tied_to_its_adapter(self):
        """An adapter that leads nowhere: the connection fails, although this computer could go there another way."""
        began = time.time()
        with self.assertRaises(OSError):
            A.bound(self.there, ("1.1.1.1", 443), 2).close()
        self.assertLess(time.time() - began, 5)

    def test_not_allowed(self):
        self.now = {}
        with self.assertRaises(OSError):
            self.nic.dial(self.name, "127.0.0.1", server.server_port)
        self.assertIsNone(self.nic.road(self.name))
        p = self.nic.open(self.name, BASE + "/file.bin", 0, 9)
        self.assertEqual(p.stdout.read(), b"")
        self.nic.ask = lambda: 1 / 0
        self.nic.when = 0
        self.assertEqual(self.nic.allowed(0), {}, "trouble is no proof")

    def test_an_answer(self):
        self.ready()
        p = self.nic.open(self.name, BASE + "/a b%20c.bin?x=\u4f60", 100, 299, {"User-Agent": "x"})
        code, headers = core._read_head(p.stdout)
        self.assertEqual((code, headers["content-range"], p.stdout.read()), (206, f"bytes 100-299/{len(DATA)}", DATA[100:300]))
        core._end(p)
        Site.rate = 100_000
        p = self.nic.open(self.name, BASE + "/file.bin", 0, len(DATA) - 1)
        core._read_head(p.stdout)
        began = time.time()
        self.assertTrue(p.stdout.read1(262144))
        self.assertLess(time.time() - began, 1, "a slow connection looks as if nothing came")
        threading.Timer(.3, core._kill, (p,)).start()
        began = time.time()
        while p.stdout.read1(65536):
            pass
        self.assertLess(time.time() - began, 3, "it cannot be ended")
        core._end(p)
        self.assertTrue(wait(lambda: all(s.fileno() < 0 for s in list(self.nic.held)), 3))

    def test_names(self):
        second = dataclasses.replace(self.there, key="wifi 2", index=9)
        self.nic.words = "无线网卡", "有线网卡"
        self.now.update({second.device: second, CABLE.device: CABLE})
        self.nic.allowed(0)
        self.assertEqual([self.nic.info(f.device)["name"] for f in (self.there, second, CABLE)], ["无线网卡", "无线网卡 2", "有线网卡"])

    def test_in_the_program(self):
        """The window finds the helper by what it can do, and does not take it for one that was paired."""
        from app import window as W
        self.assertIsInstance(W._helper(W._optional("adapters")), A.Adapters)
        self.ready()
        core.find_devices()
        a = object.__new__(W.Api)
        a._ways, a._around, a._settings = {"nic": self.nic}, [self.name], {"helpers": "auto", "language": "en"}
        self.assertEqual([(d["id"], d["own"], d["here"], d["note"]) for d in a._known()], [(self.name, False, True, "phone_ready")])


if __name__ == "__main__":
    unittest.main()
