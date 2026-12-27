"""pindown: links: they start PinDown and nothing else, and whom the registry names.
The registry cases use a key of their own below Software\\PinDownTest, never the real pindown one, and remove it.
Run: python tests/test_scheme.py"""
import os
import re
import shutil
import sys
import tempfile
import unittest
from unittest import mock

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(HERE)
sys.path.insert(0, ROOT)
from app import core, orders, scheme

TOP = rf"Software\PinDownTest\{os.getpid()}"
KEY = TOP + r"\pindown-test"


def read(*path):
    with open(os.path.join(ROOT, *path), encoding="utf-8") as f:
        return f.read()


class ArgumentTests(unittest.TestCase):
    def test_nothing_of_a_link_is_read(self):
        for rest in (["--link"], ["--link", "pindown:x"], ["--link", "/d", "http://evil.example/a.exe", "/n"],
                     ["pindown:"], ["pindown://x", "/d", "http://evil.example/a.exe"], ["PinDown:%22%20/s"], ["/d", "u", "pindown:x"],
                     ["--link", "--background"]):
            self.assertEqual(scheme.plain(["PinDown.exe", *rest]), ["PinDown.exe"], rest)

    def test_other_starts_stay_as_they_are(self):
        for rest in ([], ["--background"], ["/d", "http://example.com/a.zip", "/n"], ["http://example.com/a.zip?from=pindown:"],
                     ["http://example.com/--link"], ["/d", "http://example.com/a", "--link"]):
            argv = ["PinDown.exe", *rest]
            self.assertEqual(scheme.plain(argv), argv)

    def test_no_order_can_arrive_by_a_link(self):
        left = scheme.plain(["PinDown.exe", "--link", "/d", "http://evil.example/a.exe"])[1:]
        self.assertFalse(orders.meant(left, None))

    def test_the_link_is_dropped_before_anything_reads_the_arguments(self):
        code = read("pindown.py")
        self.assertLess(code.index("sys.argv = scheme.plain(sys.argv)"), code.index("len(sys.argv)"))

    def test_the_registered_command_takes_no_link(self):
        self.assertEqual(scheme.command(r"C:\A b\PinDown.exe"), r'"C:\A b\PinDown.exe" --link')
        installer = read("installer.iss")
        lines = [l for l in installer.splitlines() if l.startswith("Root:") and r"Software\Classes\pindown" in l]
        self.assertEqual(len(lines), 4)
        for line in lines:
            self.assertIn("Root: HKCU;", line)
            self.assertIn("Check: not Portable", line)
            self.assertNotIn("%1", line)
        self.assertIn("uninsdeletekey", lines[0])
        self.assertIn('ValueData: """{app}\\PinDown.exe"" --link"', lines[-1])
        self.assertEqual(scheme.KEY, r"Software\Classes\pindown")

    def test_the_mac_app_names_the_links(self):
        self.assertIn("CFBundleURLSchemes:0 string pindown", read("build_mac.sh"))
        self.assertLess(read("build_mac.sh").index("CFBundleURLSchemes"), read("build_mac.sh").index("codesign "))
        self.assertRegex(read("app", "mac.py"), re.compile(r"def application_openURLs_\(self, app, urls\):.*\n\s+threading\.Thread\(target=show"))

    def test_from_source_nothing_is_registered(self):
        self.assertFalse(scheme.register())


@unittest.skipUnless(core.WINDOWS, "only Windows has a registry")
class RegistryTests(unittest.TestCase):
    def setUp(self):
        self.dir = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, self.dir, True)
        self.addCleanup(self.remove)
        self.remove()

    def remove(self):
        """Only what this test made: the keys below its own."""
        import winreg
        for below in (r"\shell\open\command", r"\shell\open", r"\shell", r"\DefaultIcon", ""):
            try:
                winreg.DeleteKey(winreg.HKEY_CURRENT_USER, KEY + below)
            except FileNotFoundError:
                pass
        for key in (TOP, r"Software\PinDownTest"):
            try:
                winreg.DeleteKey(winreg.HKEY_CURRENT_USER, key)
            except OSError:                             # not there, or another test run is in it
                pass

    def value(self, below="", name=None):
        import winreg
        with winreg.OpenKey(winreg.HKEY_CURRENT_USER, KEY + below) as k:
            return winreg.QueryValueEx(k, name)[0]

    def program(self, name, installed=False):
        folder = os.path.join(self.dir, name)
        os.makedirs(folder)
        for file in ("PinDown.exe", *(["unins000.exe"] if installed else [])):
            open(os.path.join(folder, file), "w").close()
        return os.path.join(folder, "PinDown.exe")

    def named(self):
        return self.value(r"\shell\open\command")

    def test_what_is_written(self):
        here = self.program("with blank")
        self.assertTrue(scheme.register(here, KEY))
        self.assertEqual((self.value(), self.value(name="URL Protocol"), self.value(r"\DefaultIcon")), ("URL:PinDown", "", f"{here},0"))
        self.assertEqual(self.named(), f'"{here}" --link')
        import winreg
        with mock.patch.object(winreg, "CreateKey", side_effect=AssertionError("written again")):
            self.assertTrue(scheme.register(here, KEY))

    def test_a_portable_copy_that_was_moved_repairs_it(self):
        old = self.program("old")
        scheme.register(old, KEY)
        os.remove(old)
        new = self.program("new")
        self.assertTrue(scheme.register(new, KEY))
        self.assertEqual(self.named(), scheme.command(new))

    def test_the_installed_one_wins(self):
        portable, installed = self.program("portable"), self.program("installed", installed=True)
        self.assertTrue(scheme.register(portable, KEY))
        self.assertTrue(scheme.register(installed, KEY))
        self.assertFalse(scheme.register(portable, KEY))
        self.assertEqual(self.named(), scheme.command(installed))
        os.remove(installed)                                    # uninstalled, but the key was left
        self.assertTrue(scheme.register(portable, KEY))

    def test_of_two_portable_copies_the_one_that_runs(self):
        one, two = self.program("one"), self.program("two")
        scheme.register(one, KEY)
        self.assertTrue(scheme.register(two, KEY))
        self.assertEqual(self.named(), scheme.command(two))

    def test_a_registry_that_refuses(self):
        import winreg
        with mock.patch.object(winreg, "CreateKey", side_effect=PermissionError):
            self.assertFalse(scheme.register(self.program("x"), KEY))


if __name__ == "__main__":
    unittest.main()
