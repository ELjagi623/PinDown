# SPDX-License-Identifier: AGPL-3.0-or-later
"""What the program window can ask about netdisks (`Pan`, a part of window.Api), and the window in which the user signs in on a
netdisk's own page. That page is a foreign one: it gets no `js_api` and cannot send anything to PinDown. PinDown only looks at
where it is, at its cookies and at what an expression says; it never fills in or clicks anything."""
import json
import sys
import threading
import urllib.parse

import webview

from .. import core
from . import KEYS, accounts, engine, find, provider, providers, read, write

MAC = sys.platform == "darwin"
SIZE, LEAST = (1040, 740), (420, 520)
_BLANK = "<!DOCTYPE html><meta charset=utf-8>"


class _Page:
    """What `Provider.credential` sees of the window."""

    def __init__(self, window):
        self._window = window

    @property
    def url(self):
        return self._window.get_current_url() or ""

    def cookies(self):
        """[{"name", "value", "domain", "path", "secure"}] of the page that is shown, also those that scripts can't read."""
        if MAC:
            return _mac_cookies(self._window)
        return [{"name": name, "value": c.value, "domain": c["domain"], "path": c["path"] or "/", "secure": bool(c["secure"])}
                for jar in self._window.get_cookies() or [] for name, c in jar.items()]

    def js(self, code):
        # Without `eval`, which many sites forbid.
        found = self._window.run_js(f"(function(){{try{{return JSON.stringify(({code.strip().rstrip(';')}\n))}}catch(e){{return null}}}})()")
        return json.loads(found) if isinstance(found, str) else None

    def goto(self, url):
        if url.lower().startswith(("https://", "http://")):
            self._window.load_url(url)


def _mac_cookies(window):
    from PyObjCTools import AppHelper
    from webview.platforms import cocoa
    found, done = [], threading.Event()

    def take(cookies):
        try:
            found.extend({"name": str(c.name()), "value": str(c.value()), "domain": str(c.domain()), "path": str(c.path()),
                          "secure": bool(c.isSecure())} for c in cookies)
        finally:
            done.set()
    store = cocoa.BrowserView.instances[window.uid].datastore.httpCookieStore()
    AppHelper.callAfter(store.getAllCookies_, take)
    done.wait(10)
    host = urllib.parse.urlsplit(window.get_current_url() or "").hostname or ""
    return [c for c in found if ("." + host).endswith("." + c["domain"].lstrip("."))]


def _clear_profile(view, done):
    """Windows, in the thread of the windows: cookies, localStorage and all else that sites have kept. The pages of PinDown keep
    nothing there."""
    from System import Action
    from System.Threading.Tasks import Task
    from Microsoft.Web.WebView2.Core import CoreWebView2BrowsingDataKinds
    view.CoreWebView2.Profile.ClearBrowsingDataAsync(CoreWebView2BrowsingDataKinds.AllProfile).ContinueWith(Action[Task](lambda task: done()))


def _put_cookies(window, cookies):
    """Give the window of a check the sign-in that is kept. If that fails, the user signs in there."""
    done = threading.Event()
    try:
        if MAC:
            from Foundation import NSHTTPCookie
            from PyObjCTools import AppHelper
            from webview.platforms import cocoa
            store = cocoa.BrowserView.instances[window.uid].datastore.httpCookieStore()

            def put():
                try:
                    for c in cookies:
                        wanted = {"Name": c["name"], "Value": c["value"], "Domain": c["domain"], "Path": c.get("path") or "/"}
                        if c.get("secure"):
                            wanted["Secure"] = "TRUE"
                        cookie = NSHTTPCookie.cookieWithProperties_(wanted)
                        if cookie:
                            store.setCookie_completionHandler_(cookie, None)
                finally:
                    done.set()
            AppHelper.callAfter(put)
        elif core.WINDOWS:
            from System import Action

            def put():
                try:
                    manager = window.native.browser.webview.CoreWebView2.CookieManager
                    for c in cookies:
                        try:
                            cookie = manager.CreateCookie(c["name"], c["value"], c["domain"], c.get("path") or "/")
                            cookie.IsSecure = bool(c.get("secure"))
                            manager.AddOrUpdateCookie(cookie)
                        except Exception:       # one that the browser does not take
                            pass
                finally:
                    done.set()
            window.native.Invoke(Action(put))
        else:
            return
        done.wait(5)
    except Exception:
        pass


def forget_sites(window):
    """Take out of the browser what sites have kept, by way of a window that is there. If that fails, the next sign-in window
    does it, which begins with this."""
    try:
        if MAC:
            from Foundation import NSDate
            from PyObjCTools import AppHelper
            from webview.platforms import cocoa
            import WebKit
            store = cocoa.BrowserView.instances[window.uid].datastore
            AppHelper.callAfter(store.removeDataOfTypes_modifiedSince_completionHandler_, WebKit.WKWebsiteDataStore.allWebsiteDataTypes(),
                                NSDate.dateWithTimeIntervalSince1970_(0), lambda: None)
        elif core.WINDOWS:
            from System import Action
            window.native.Invoke(Action(lambda: _clear_profile(window.native.browser.webview, lambda: None)))
    except Exception:                   # the page is gone, or an old browser
        pass


class Login:
    """The window with the netdisk's own sign-in page. It is asked about once a second whether somebody is signed in; then
    `signed(login, cred)` is called. `stay`: the site wants something more of the user, so the window is left open until they
    close it. `ended(login)` is called when the user closes it. The user can close it at any time.

    `cookies`: the kept sign-in, put into the window for a check. Then nobody is asked whether somebody is signed in; what the
    browser holds is noted in `seen` instead."""

    def __init__(self, netdisk, title, colour, signed, url="", stay=False, ended=None, cookies=()):
        self.key, self.provider, self._signed, self.url, self.stay = netdisk.key, netdisk, signed, url or netdisk.login_url, stay
        self.done, self.closed, self._ready, self._ended = False, threading.Event(), threading.Event(), ended
        self.cookies, self.seen, self.settling, self.error = list(cookies), [], False, None     # settling: `ended` is at work
        # Blank at first: what an earlier sign-in has left must go, or the site would take it for a new one.
        self.window = webview.create_window(title, html=_BLANK, width=SIZE[0], height=SIZE[1], min_size=LEAST, background_color=colour)
        self.window.events.closed += self._closed
        threading.Thread(target=self._run, daemon=True).start()

    def _closed(self, *_):
        by_user = not self.closed.is_set()
        self.closed.set()
        if by_user and self._ended:
            self.settling = True
            threading.Thread(target=self._ended, args=(self,), daemon=True).start()

    def show(self):
        try:
            self.window.show()
            self.window.restore()
        except Exception:               # it is just closing
            pass

    def close(self):
        self.closed.set()
        try:
            self.window.destroy()
        except Exception:               # closed already
            pass

    def _prepare(self):
        if MAC:
            forget_sites(self.window)           # pywebview does it too for every new window
        if MAC or not core.WINDOWS:
            self._ready.set()
            return
        from System import Action

        def prepare():
            try:
                browser = self.window.native.browser
                view = browser.webview
                # Sign-in by way of another site (QQ, WeChat) wants a real second window that can answer to this one, not the
                # user's own browser, where pywebview sends such windows.
                browser.on_new_window_request = lambda sender, args: None

                def ready(*_):
                    try:
                        view.CoreWebView2.Settings.IsWebMessageEnabled = False      # no way to PinDown at all
                        _clear_profile(view, self._ready.set)
                    except Exception:
                        self._ready.set()
                if view.CoreWebView2 is None:       # after pywebview's own handler, which sets the above to True
                    view.CoreWebView2InitializationCompleted += ready
                else:
                    ready()
            except Exception:
                self._ready.set()
        try:
            self.window.native.Invoke(Action(prepare))
        except Exception:
            self._ready.set()

    def _run(self):
        try:
            self.window.events.shown.wait(10)
            self._prepare()
            self._ready.wait(15)
            if self.closed.is_set():
                return
            if self.cookies:
                _put_cookies(self.window, self.cookies)
            self.window.load_url(self.url)
        except Exception as e:
            if not self.closed.is_set():
                self.error = {"key": "pan_failed", "values": {"detail": type(e).__name__}}
            self.close()
            return
        page, last = _Page(self.window), None
        while not self.closed.wait(1):
            try:
                if self.cookies:
                    self.seen = page.cookies() or self.seen
                    continue
                cred = self.provider.credential(page)
            except Exception:           # the page is between two addresses, or the site does not answer
                continue
            if cred and isinstance(cred, dict) and not self.closed.is_set():
                if cred != last:
                    self._signed(self, cred)
                    last = cred
                if not self.stay:
                    return


def _answer(work):
    """What the page gets: the result, or {"error": ...} like everywhere else in window.Api."""
    try:
        return work()
    except core.UserError as e:
        return {"error": {"key": e.key, "values": e.values}}
    except Exception as e:
        return {"error": {"key": "pan_failed", "values": {"detail": type(e).__name__}}}


class Pan:
    """A part of `window.Api`. Names without _ are for the pages."""

    _login = None               # the sign-in window, the last one that was opened

    def _begin_pan(self):
        self._codes, self._pan_lock = {}, threading.Lock()      # share address -> extraction code that was seen beside it

    def _pan_name(self, netdisk):
        return netdisk.name_zh if self._settings["language"] == "zh" else netdisk.name_en

    def _pan_shares(self, text):
        """The shares in a text. The codes written beside them are remembered: the address alone goes into the box for links."""
        try:
            shares = find(str(text))
        except Exception:               # never in the way of the clipboard or of other links
            return []
        for s in shares:
            if s.code:
                self._codes = {**dict(list(self._codes.items())[-100:]), s.url: s.code}
        return shares

    def _pan_share(self, share):
        """{"key", "url", "code"} of a Share."""
        key = share.provider if isinstance(share.provider, str) else share.provider.key
        return {"key": key, "url": share.url, "code": share.code or self._codes.get(share.url, "")}

    def _pan_of(self, link):
        """The same for one link, or None if it is no netdisk share."""
        link = str(link).strip()
        if not link or link.lower().startswith("netdisk://") or any(c.isspace() for c in link):
            return None
        shares = self._pan_shares(link if "://" in link else "https://" + link)
        return self._pan_share(shares[0]) if shares else None

    def _pan_copied(self, text):
        """A netdisk share was copied: offer it. Returns whether the text was one."""
        try:
            shares = self._pan_shares(text)
            if not shares:
                return False
            found = self._pan_share(shares[0])
            if found["url"] != self._own:
                self._pan_offer(found)
            return True
        except Exception:               # the clipboard must go on being watched
            return False

    def _pan_offer(self, found):
        """Ask whether the files of this share, {"key", "url", "code"}, are to be looked at."""
        from ..window import OFFER
        name = self._pan_name(provider(found["key"]))
        self._ready_card()
        self._offer = {"state": "netdisk", "link": found["url"], "code": found["code"], "key": found["key"], "title": name}
        self._pop("offer", OFFER, **self._offer)

    def _pan_offered(self, url):
        """The offer for this share has been taken up."""
        if self._offer and self._offer.get("state") == "netdisk" and self._offer.get("link") == url:
            self._offer = None

    def pan_list(self):
        return [{"key": k, "name": self._pan_name(p), "signed": accounts.signed(k), "account": accounts.account(k) if accounts.signed(k) else ""}
                for k in KEYS if (p := providers().get(k))]

    def pan_clipboard(self):
        """All that is in the clipboard: the code of a share stands beside its link."""
        from ..window import _clipboard
        return (_clipboard() or "")[:5000]

    def pan_open(self, text):
        """The netdisk share in a pasted text."""
        def answer():
            shares = self._pan_shares(text)
            found = self._pan_share(shares[0]) if shares else self._pan_of(text)
            if not found:
                raise core.UserError("bad_link")
            self._pan_offered(found["url"])
            return {"name": self._pan_name(provider(found["key"])), "share": True, **found}
        return _answer(answer)

    def pan_files(self, key, url, code, folder):
        """The files of a share, or of the user's own netdisk if `url` is "". `folder`: the "ref" of one, None for the top."""
        def answer():
            netdisk = provider(key)
            share = engine.share_of(netdisk, url, code or self._codes.get(url, ""))
            items = engine.listing(netdisk, share, read(folder)[2] if folder else None)
            return {"items": [{"id": i.id, "name": i.name, "size": i.size, "folder": i.folder, "ref": write(key, share, i)} for i in items]}
        return _answer(answer)

    def pan_download(self, key, url, code, refs, folder_path=None):
        """One download for each chosen file or folder, into `folder_path` on this computer or where downloads go. Returns like `add`."""
        def answer():
            netdisk = provider(key)
            if not refs or not all(str(r).startswith(f"netdisk://{key}/") for r in refs):
                raise core.UserError("bad_link")
            if netdisk.login_url and not accounts.signed(key):         # a share can be seen without, but not downloaded
                raise core.UserError("pan_login")
            self._pan_offered(url)
            return self.add_all([str(r) for r in refs], folder_path or None)
        return _answer(answer)

    # signing in and out

    def _pan_signing(self):
        """Is the sign-in window open?"""
        return bool(self._login) and not self._login.closed.is_set()

    def _pan_check_page(self, key):
        """Where this netdisk wants to see that a person is there, as it said last, or else as a stopped download noted it."""
        if engine.verify.get(key):
            return engine.verify[key]
        with self._list.lock:
            urls = [str((t["error"].get("values") or {}).get("url", "")) for t in self._list.tasks if t["status"] == "error"
                    and (t["error"] or {}).get("key") == "pan_verify" and t["link"].startswith(f"netdisk://{key}/")]
        return next((u for u in urls if u.startswith("https://")), "")

    def pan_login(self, key, check=False):
        """Open the netdisk's own page in a window of its own, to sign in, or (`check`) where it wants to see that a person is
        there. Only one at a time."""
        def answer():
            netdisk = provider(key)
            if not netdisk.login_url:
                raise core.UserError("pan_failed", detail=key)
            with self._pan_lock:
                if self._pan_signing():
                    if self._login.key == key:
                        self._login.show()
                        return {}
                    self._login.close()
                # Every new page of PinDown takes all cookies out of the browser, so the card gets its page before.
                if self._corner and self._corner in self._pages.gone:
                    self._pages.wake(self._corner)
                from ..window import LOOKS, _dress
                dark = self._dark()
                stay = bool(check) and accounts.signed(key)
                cookies = []
                if stay:
                    try:
                        cookies = netdisk.browser_cookies(accounts.session(key))
                    except Exception:                   # a sign-in of an unexpected form: the user signs in again
                        pass
                login = self._login = Login(netdisk, self._pan_name(netdisk), LOOKS[dark][0], self._pan_signed_in,
                                            self._pan_check_page(key) if check else "", stay,
                                            self._pan_checked if check else None, cookies)
            login.window.events.shown.wait(10)
            _dress(login.window, dark=dark)
            return {}
        return _answer(answer)

    def _pan_signed_in(self, login, cred):
        try:
            try:
                accounts.put(login.key, cred)
            except Exception as e:          # the window must not just vanish
                login.error = {"key": "pan_failed", "values": {"detail": type(e).__name__}}
                return
            self._pan_drop(login.key)
            try:
                accounts.name(login.key, str(engine.call(login.provider, login.provider.account) or ""))
            except Exception:               # the name is only shown
                pass
            if not login.stay:
                login.done = True
                self._pan_resume(login.key, "pan_login", "pan_verify")
        finally:
            if not login.stay:
                login.close()

    def _pan_checked(self, login):
        """The user has closed the window of a check."""
        try:
            if login.seen:
                try:
                    login.provider.keep_cookies(accounts.session(login.key), login.seen)
                except Exception:               # the sign-in stays as it was
                    pass
            self._pan_drop(login.key)
            self._pan_resume(login.key, "pan_verify", "pan_login")
        finally:
            login.settling = False

    def _pan_drop(self, key):
        """Somebody has signed in or out: what was looked up before holds addresses, cookies and failures of before."""
        engine.forget(key)
        with self._list.lock:
            for link in [k for k in self._list.found if k.startswith(f"netdisk://{key}/")]:
                del self._list.found[link]

    def _pan_resume(self, key, *why):
        """What stopped for want of this goes on."""
        with self._list.lock:
            waiting = [t["id"] for t in self._list.tasks if t["status"] == "error" and (t["error"] or {}).get("key") in why
                       and t["link"].startswith(f"netdisk://{key}/")]
        if waiting:
            self._list.resume(waiting)

    def pan_login_state(self):
        """Asked while the user signs in: {"key": of the open window or "", "done": somebody has just signed in}, and "error"
        if the window has closed for a fault."""
        login = self._login
        if not login or login.closed.is_set() and not login.done and not login.settling:
            error = login and login.error
            return {"key": "", "done": False, **({"error": error} if error else {})}
        return {"key": login.key, "done": login.done}

    def pan_logout(self, key):
        if self._login and self._login.key == key:
            self._login.done = False
            self._login.close()
        accounts.forget(key)
        self._pan_drop(key)
        if not self._pan_signing() and self._main and self._main not in self._pages.gone:
            threading.Thread(target=forget_sites, args=(self._main,), daemon=True).start()
        return {}
