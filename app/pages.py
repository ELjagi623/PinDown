"""The pages behind the windows cost memory: each belongs to a browser with half a dozen processes. While nobody looks at them
they are let go, and made again when they are needed. Windows only, with Edge WebView2; elsewhere everything here does nothing."""
import ctypes
import os
import shutil
import tempfile
import threading
import time


class Pages:
    def __init__(self):
        self.lock, self.turn = threading.RLock(), threading.RLock()
        self.gone = set()               # windows that have no page at the moment
        self.trouble = []               # when pages crashed lately

    @staticmethod
    def _kit():
        """What pywebview makes its pages with, or None."""
        try:
            from webview.platforms import winforms
            return winforms if winforms.renderer == "edgechromium" and winforms.Chromium.EdgeChrome else None
        except Exception:
            return None

    @staticmethod
    def _on_ui(window, f):
        """Run it in the thread of the windows and wait. Trouble comes back as an exception."""
        from System import Action
        trouble = []

        def run():
            try:
                f()
            except Exception as e:
                trouble.append(e)
        window.native.Invoke(Action(run))
        if trouble:
            raise trouble[0]

    def rest(self, window, broken=False):
        """Let the page of a hidden window go. Returns whether it is gone."""
        with self.lock:
            if window in self.gone:
                return True
            if not self._kit() or not window.native or not (broken or window.events.loaded.is_set()):
                return False
            try:
                self._on_ui(window, lambda: window.native.browser.webview.Dispose())
            except Exception:
                return False
            self.gone.add(window)
            for e in (window.events.loaded, window.events.before_load, window.events._pywebviewready):
                e.clear()
            return True

    def wake(self, window, wait=20):
        """Make sure that the window has its page. Returns whether it is ready within `wait` seconds."""
        if not window.frameless:
            return self._make(window, wait)
        # The card. Windows gives a page that is not on the screen hardly any time, so on a busy computer it would take ages to
        # load. It loads outside the screen, as at the start of PinDown.
        with self.turn:
            aside = window in self.gone and self._aside(window, True)
            done = self._make(window, wait)
            if aside:
                self._aside(window, False)
            return done

    @staticmethod
    def _aside(window, show):
        """Returns False if the card is on the screen already: then it stays where it is."""
        user, handle = ctypes.windll.user32, ctypes.c_void_p(window.native.Handle.ToInt64())
        # A browser that is made in a window which WinForms takes for hidden never draws anything: an empty card. Only
        # ShowWindow tells WinForms that the window is shown, SetWindowPos does not.
        if show and user.IsWindowVisible(handle):
            user.SendMessageW(handle, 0x18, 1, 0)       # WM_SHOWWINDOW: it is on the screen, WinForms has to know
            return False
        user.SetWindowPos(handle, None, -12000, 0, 0, 0, 0x15)     # same size and order, not activated
        user.ShowWindow(handle, 8 if show else 0)                  # shown without taking the keyboard, or hidden
        return True

    def _make(self, window, wait):
        with self.lock:
            if window in self.gone:
                kit = self._kit()

                def make():
                    form = window.native
                    form.browser = kit.Chromium.EdgeChrome(form, window, kit.cache_dir)
                    form.webview = form.browser.webview
                    window.events.before_show.set()         # whoever prepares a new page does so now
                try:
                    self._on_ui(window, make)
                except Exception:
                    return False
                self.gone.discard(window)
        return window.events.loaded.wait(wait) if wait else window.events.loaded.is_set()

    def renew(self, window):
        """The browser behind this page has crashed or did not start. Without a new page the window would stay empty."""
        now = time.time()
        with self.lock:
            self.trouble = [t for t in self.trouble if now - t < 60] + [now]
            if len(self.trouble) > 8 or window in self.gone:        # it does not get better by trying again and again
                return
            again = len(self.trouble) - 1
        time.sleep(min(again, 5))               # at once the first time, then with more and more patience
        with self.lock:
            if not self.rest(window, broken=True):
                return
        self.wake(window, wait=20 if window.frameless else 0)

    @staticmethod
    def ask(window, code, seconds=3):
        """`evaluate_js` that cannot hang when the page is just ending or has crashed: then None."""
        answer = []

        def run():
            try:
                answer.append(window.evaluate_js(code))
            except Exception:
                pass
        t = threading.Thread(target=run, daemon=True)
        t.start()
        t.join(seconds)
        return answer[0] if answer else None

    def folder(self):
        """Where the browser keeps its files while PinDown runs."""
        kit = self._kit()
        return kit and kit._state["private_mode"] and kit.cache_dir or ""

    def close(self):
        """At the end: the folder of the browser goes too. pywebview tries it once, while the browser is still using it.
        On a busy computer the browser needs longer than anybody should wait; the next start tidies up then."""
        folder = self.folder()
        for _ in range(8 if folder else 0):
            if tidy(folder):
                return
            time.sleep(0.3)


def tidy(folder):
    """Delete the folder of a browser that has ended. Nothing else: only one that pywebview made among the temporary files."""
    if os.path.dirname(folder) != tempfile.gettempdir() or not os.path.basename(folder).startswith("tmp") or \
            set(os.listdir(folder) if os.path.isdir(folder) else []) - {"EBWebView"}:
        return True
    shutil.rmtree(folder, ignore_errors=True)
    return not os.path.exists(folder)
