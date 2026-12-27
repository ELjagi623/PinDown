"""The downloads of the computer on the phone: Board.java and Link.java themselves, on the Java of this computer, against board.py and
wireless.py over a real connection. Without a JDK only the Python half is tested.
Run: python tests/test_board.py"""
import glob
import json
import os
import shutil
import subprocess
import sys
import tempfile
import threading
import time
import types
import unittest

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.dirname(HERE))
from app import board, wireless as W

JAVA = os.path.join(os.environ.get("JAVA_HOME", ""), "bin")
SECRET = "https://example.com/secret/file.zip?key=1"


def java(name):
    """The JDK's program, or None. A Mac without a JDK has a java of its own that opens a window with an offer to install one."""
    return shutil.which(name, path=JAVA) or (shutil.which(name) if sys.platform != "darwin" else None)


def until(what, seconds=8):
    end = time.time() + seconds
    while not what() and time.time() < end:
        time.sleep(.02)
    return what()


class Run:
    """A running download, as in manager.py."""

    def __init__(self, live=False):
        self.speed, self.job = (3e6, 1e6, 75.4), types.SimpleNamespace(**({"finish": lambda: None} if live else {}))
        self.stopped = False

    def stage(self):
        return "pausing" if self.stopped else "downloading"


class List:
    """What board.py needs of the manager."""

    def __init__(self):
        self.lock, self.tasks, self.jobs, self.asked = threading.RLock(), [], {}, []
        self.wait = set()

    def add(self, id, status="running", live=False, **more):
        self.tasks.insert(0, {"id": id, "link": SECRET, "folder": "C:\\Secret", "title": id + " 文件.zip", "status": status, "done": 25, "size": 100, "error": None,
                              "source": "", "live": live, "start": None, "queue": "", "now": False, "took": 60, **more})
        if status == "running":
            self.jobs[id] = Run(live)
        return self.tasks[0]

    def held(self, t):
        return t["id"] in self.wait

    def moving(self):
        return any(t["status"] in ("waiting", "running") and not self.held(t) for t in self.tasks)

    def _change(self, what, ids, status):
        self.asked.append((what, ids))
        for t in self.tasks:
            if ids is None or t["id"] in ids:
                t["status"] = status
                self.jobs.pop(t["id"], None)

    def pause(self, ids=None):
        self._change("pause", ids, "paused")

    def resume(self, ids=None):
        self._change("go", ids, "waiting")

    def end(self, boards, id, status="finished", error=None):
        t = next(t for t in self.tasks if t["id"] == id)
        self.jobs.pop(id, None)
        t.update(status=status, error=error)
        boards.ended(dict(t))


class Phone:
    """tests/java/app/pindown/Talker.java"""
    classes = None

    @classmethod
    def build(cls):
        if not java("javac"):
            return False
        cls.classes = tempfile.mkdtemp()
        source = os.path.join(os.path.dirname(HERE), "android", "src", "app", "pindown")
        files = [os.path.join(source, n + ".java") for n in ("Keys", "Link", "Board")] + glob.glob(os.path.join(HERE, "java", "**", "*.java"), recursive=True)
        subprocess.run([java("javac"), "-nowarn", "-encoding", "UTF-8", "--release", "11", "-d", cls.classes, *files], check=True)
        return True

    def __init__(self, code):
        self.said, self.port = [], 0
        self.p = subprocess.Popen([java("java"), "-cp", self.classes, "app.pindown.Talker", code], stdin=subprocess.PIPE,
                                  stdout=subprocess.PIPE, text=True, encoding="utf-8", creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
        self.port = json.loads(self.p.stdout.readline())["port"]
        threading.Thread(target=self._read, daemon=True).start()

    def _read(self):
        for line in self.p.stdout:
            self.said.append(json.loads(line))

    def do(self, words):
        self.p.stdin.write(words + "\n")
        self.p.stdin.flush()

    @property
    def now(self):
        return next((s for s in reversed(self.said) if "board" in s), {"board": 0, "here": False, "jobs": [], "ends": []})

    def state(self, id):
        return next((j["state"] for j in self.now["jobs"] if j["id"] == id), None)

    @property
    def ends(self):
        return [e for s in self.said for e in s.get("ends", ())]

    def close(self):
        self.p.stdin.close()
        self.p.wait(10)
        self.p.stdout.close()


class Words(unittest.TestCase):
    def test_no_links(self):
        assert board._name("https://a.b/c?d=1 film.mp4") == "film.mp4" and board._name("magnet:?xt=urn film") == "film"
        assert board._name("Meta/llama: 1.2/3") == "Meta/llama: 1.2/3" and board._name("a\nb") == "a b"
        assert len(board._name("字" * 500)) == board.LONG and board._name("x" * 300 + ".zip").endswith(".zip")

    def test_size_of_a_report(self):
        """Link.java takes no message above 64 KB, and Chinese letters are six bytes each."""
        l = List()
        for i in range(200):
            l.add(f"{i:x}" * 4, "error", title="字" * 200, error={"key": "x", "values": {"detail": SECRET}})
        b = board.Boards(l, types.SimpleNamespace(names={}, boards={}, sees=None), lambda lang, e: "错" * 900 + str(e["values"]), lambda: True)
        b.close()
        jobs, all = b._jobs(True, "zh")
        assert len(json.dumps({"jobs": jobs, "all": all})) < 60000 and len(jobs) == board.MOST and all["more"] == 170 and all["go"] == 200
        assert "example.com" not in json.dumps(jobs)


class Boards(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        if not Phone.build():
            raise unittest.SkipTest("no JDK")

    @classmethod
    def tearDownClass(cls):
        shutil.rmtree(Phone.classes or "", ignore_errors=True)

    def setUp(self):
        self.folder = tempfile.mkdtemp()
        self.w = W.Wireless(os.path.join(self.folder, "phone.json"))
        self.w.air = False
        self.port, self.pace = W.PORT, dict(board.PACE)
        self.phone = Phone(self.w.keys.code)
        W.PORT = self.phone.port
        self.keys, self.list, self.on = self.w.next, List(), True
        board.PACE.update({2: .2, 1: .4})
        self.b = board.Boards(self.list, self.w, lambda lang, e: f"{lang}:{e['key']}:{e['values']}", lambda: self.on)
        self.meet()

    def tearDown(self):
        self.b.close()
        self.w.close()
        self.phone.close()
        W.PORT = self.port
        board.PACE.update(self.pace)
        shutil.rmtree(self.folder, ignore_errors=True)

    def meet(self):
        """What a knock leads to."""
        self.w._meet(self.keys, "127.0.0.1", "")

    def look(self, n):
        """The app is closed; the computer learns how much it still wants to know."""
        self.phone.do(f"look {n}")
        assert until(lambda: self.meet() or self.w.boards.get("phone1") == n), "the phone does not say what it wants"

    def test_list_and_orders(self):
        p, l = self.phone, self.list
        assert self.w.boards == {"phone1": -1} and p.now["board"] == 3 and not p.now["here"]
        l.add("old", "finished"), l.add("one"), l.add("bad", "error", error={"key": "disk_full", "values": {"size": "3 GB", "detail": SECRET}})
        l.add("sent", "finished", source="Phone")
        time.sleep(1.5)
        assert not p.now["here"], "nobody wants to know, but there is a connection"
        p.do("look 2")
        assert until(lambda: any(s.get("knock") == 2 for s in p.said))
        self.meet()
        assert until(lambda: p.state("one") == "run"), p.said[-3:]
        # The language is known after the first answer.
        assert until(lambda: any(j["error"].startswith("zh:disk_full") for j in p.now["jobs"]))
        assert [j["id"] for j in p.now["jobs"]] == ["one", "bad", "old"], p.now
        one = p.now["jobs"][0]
        assert one["title"] == "one 文件.zip" and one["speed"] == 4e6 and one["left"] == 75 and (one["done"], one["size"]) == (25, 100) and one["can"] == "pause"
        assert not any(w in json.dumps(p.said) for w in ("example.com", "Secret"))
        n = len(p.said)
        time.sleep(1.2)
        assert len(p.said) - n >= 2, "no live numbers"
        p.do("pause one")
        assert until(lambda: p.state("one") == "pause") and l.asked == [("pause", ["one"])] and p.now["go"] == 2
        p.do("go one")
        assert until(lambda: p.state("one") == "wait") and l.asked[-1] == ("go", ["one"])
        p.do("pause nonsense")
        l.wait.add(l.add("night", "waiting")["id"])
        l.add("tv", live=True), l.add("two")
        assert until(lambda: p.state("tv") == "run") and next(j for j in p.now["jobs"] if j["id"] == "tv")["can"] == ""
        p.do("pause")
        assert until(lambda: p.state("two") == "pause") and set(l.asked[-1][1]) == {"one", "two"}, l.asked     # not the broadcast, which would end
        p.do("go")
        assert until(lambda: l.asked[-1] == ("go", None))
        assert not any(set(a[1] or ()) - {"one", "two"} for a in l.asked)

    def test_quiet_phone(self):
        """With the screen off only what changes is sent, and the end is told once, also after a lost connection."""
        p, l = self.phone, self.list
        self.look(0)
        time.sleep(1.5)
        assert not p.now["here"], "a connection although nothing runs"
        l.add("one"), l.add("two")
        assert until(lambda: p.state("one") == "run"), "the phone did not hear of a download"
        time.sleep(.6)
        n = len(p.said)
        l.tasks[0]["done"] = 60
        time.sleep(1.5)
        assert len(p.said) == n, "numbers woke a sleeping phone"
        l.end(self.b, "one")
        assert until(lambda: p.ends) and p.ends == [{"title": "one 文件.zip", "good": True, "count": 1, "error": ""}]
        p.do("drop")
        assert until(lambda: not p.now["here"]) and until(lambda: p.now["here"], 12), "not connected again"
        p.do("pause two")
        assert until(lambda: p.state("two") == "pause")
        assert until(lambda: not p.now["here"], 10), "the connection stays although nothing runs"
        p.do("go two")                              # from the notification: there is no connection now
        assert until(lambda: any("knock" in s for s in p.said[-2:]))
        self.meet()
        assert until(lambda: l.asked[-1] == ("go", ["two"]))
        l.end(self.b, "two", "error", {"key": "file_error", "values": {"detail": "C:\\Secret", "x": 1}})
        assert until(lambda: len(p.ends) == 2, 12) and p.ends[1]["error"] == "zh:file_error:{'x': 1}" and not p.ends[1]["good"], p.ends
        assert until(lambda: not self.b.held, 10)

    def test_small_ones_and_switch(self):
        p, l = self.phone, self.list
        self.look(1)
        for i in range(4):
            l.add(f"f{i}", took=2)
        assert until(lambda: p.now["here"])
        for i in range(4):
            l.end(self.b, f"f{i}")
        assert until(lambda: p.ends) and [e["count"] for e in p.ends] == [4], p.ends
        l.add("more")
        assert until(lambda: p.state("more") == "run", 12)
        self.on = False
        assert until(lambda: p.now["board"] == 2 and not p.now["jobs"] and not self.b.held), "still told"
        p.do("pause more")
        time.sleep(1.5)
        self.meet()
        assert not l.asked and p.now["board"] == 2
        self.on = True
        self.meet()
        assert until(lambda: p.state("more") == "run", 12), "not on again"
        p.do("look -1")
        assert until(lambda: not p.now["here"] and not self.b.held)
        time.sleep(1.5)
        assert not p.now["here"], "connected although the phone wants nothing"

    def test_real_list(self):
        """With the real list of downloads and a real file: start, pause, continue and end, all seen on the phone."""
        import test_core as T
        from app import core, manager
        T.Site.delay, T.Site.cut, T.Site.expired, T.Site.wrong, T.Site.slow, T.Site.line = 0, 0.0, set(), False, 0, 0
        core.helpers[:], core.HOME = [], os.path.join(self.folder, "home")
        core.find_phones, core.wake = lambda: ([], "phone_none"), lambda s, asleep=False: None
        self.b.close()
        m = manager.Manager({"folder": self.folder, "sort": "off", "at_once": "3", "limit": "1"}, lambda t: self.b.ended(t))
        self.b = board.Boards(m, self.w, lambda lang, e: e["key"], lambda: True)
        p = self.phone
        try:
            self.look(1)
            m.look_up(T.BASE + "/file.bin")
            id = m.add(T.BASE + "/file.bin")["id"]
            assert until(lambda: any(0 < j["done"] < j["size"] for j in p.now["jobs"]), 15), p.now
            p.do("pause " + id)
            assert until(lambda: p.state(id) == "pause") and m._task(id)["status"] == "paused"
            m.set_limit("0")
            p.do("go")
            assert until(lambda: p.ends, 40) and p.ends[0]["title"] == "file.bin" and p.ends[0]["good"], p.now
            assert m._task(id)["status"] == "finished" and len(p.ends) == 1
        finally:
            m.set_limit("0")
            m.close()

    def test_private_window(self):
        """What comes from a private window of the browser reaches no phone, neither in the list nor when it ends."""
        from app import core, manager, window
        v = window._visitor({"private": True, "agent": "A", "referrer": "https://example.com/"})
        assert v.private and core.signed(SECRET, ("a", "b"), v)[1].private and not window._visitor({"private": "yes"}).private
        core.HOME = os.path.join(self.folder, "home")
        m = manager.Manager({"folder": self.folder, "sort": "off", "at_once": "0", "limit": "0"}, lambda t: None)
        try:
            for link, seen in ((SECRET, v), (SECRET + "2", None)):
                m.found[link] = "", [core.RemoteFile(link, link[-3:] + ".zip", 9)]
                if seen:
                    m.visitors[m.address(link)] = seen
                m.add(link)
            assert [t["private"] for t in m.tasks] == [False, True], m.tasks
            job = core.Download([core.RemoteFile(SECRET, "secret.zip", 9)], self.folder)
            assert job._title() == "secret.zip"
            job.nameless = True
            assert job._title() == "PinDown"
        finally:
            m.close()
        self.list.add("p", private=True)
        self.list.add("q")
        assert [j["id"] for j in self.b._jobs(True, "en")[0]] == ["q"]
        n = self.b.number
        self.list.end(self.b, "p")
        assert self.b.number == n

    def test_old_ones(self):
        """An old program does not say "board"; an old app does not answer with it."""
        p = self.phone
        self.b.close()
        real = self.w._hello
        self.w._hello = lambda: {k: v for k, v in real().items() if k != "board"}
        p.do("look 2")
        self.meet()
        assert until(lambda: p.now["board"] == 1), p.said
        assert W._look({"id": "x", "files": True}) is None and W._look({"board": True}) is None and W._look({"board": -1}) == -1
        self.w.boards["phone1"] = None
        assert not self.b._wanted("phone1", True)


if __name__ == "__main__":
    unittest.main()
