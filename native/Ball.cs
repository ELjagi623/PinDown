// The floating ball while something downloads: a small window of its own, drawn by BallScene, on its own thread.
// All functions return at once and may be called from any thread.
using System;
using System.Collections.Generic;
using System.Diagnostics;
using System.Runtime.InteropServices;
using System.Threading;

namespace PinDown
{
    public static class Ball
    {
        // ---- called by the program

        /// Called with "open", "pause", "hide" or "moved" (then with the place of the centre). Comes from another thread.
        public static Action<string, int, int> Event;
        /// Words of the menu: open, pause all, hide.
        public static string[] Words = { "Open PinDown", "Pause all", "Hide" };
        /// Whether the program is dark at the moment.
        public static volatile bool Dark;
        /// For tests: everything is shifted by this many pixels, out of the visible desktop.
        public static int Away;
        public static double ForceScale;
        public static bool? ForceCalm;

        static readonly object gate = new object();
        static readonly AutoResetEvent wake = new AutoResetEvent(false);
        static Thread thread;
        static BallNews news;
        static bool finish, leave, close, moved, dismissed;
        static int newX, newY;
        static long lastNews;

        public static void Update(string text)
        {
            var n = BallNews.Read(text);
            lock (gate)
            {
                // After "Hide" the ball stays away until these downloads are over.
                if (dismissed && Now() - lastNews > 6) dismissed = false;
                lastNews = Now();
                if (dismissed) return;
                news = n; finish = leave = false;
                if (thread == null)
                {
                    close = false;
                    thread = new Thread(Run) { IsBackground = true, Name = "PinDown ball" };
                    thread.SetApartmentState(ApartmentState.STA);
                    thread.Start();
                }
            }
            wake.Set();
        }

        public static void Finish()
        {
            lock (gate) { news = null; finish = true; dismissed = false; }
            wake.Set();
        }

        public static void Hide()
        {
            lock (gate) { news = null; leave = true; }
            wake.Set();
        }

        /// Where the centre of the ball belongs, in pixels of the whole desktop.
        public static void Place(int x, int y)
        {
            lock (gate) { newX = x; newY = y; moved = true; }
            wake.Set();
        }

        public static void Close()
        {
            Thread t;
            lock (gate) { t = thread; close = true; Event = null; }
            wake.Set();
            if (t != null) t.Join(1000);
        }

        /// Handle of the window, the time spent on drawing (ms) and the number of pictures: for tests.
        public static long Window { get { return window.ToInt64(); } }
        public static double Busy;
        public static int Frames;
        public static string LastError = "";
        public static BallScene Scene { get { return scene; } }

        static long Now() { return Stopwatch.GetTimestamp() / Stopwatch.Frequency; }

        static void Tell(string what, int x, int y)
        {
            var e = Event;
            if (e != null) ThreadPool.QueueUserWorkItem(o => { try { e(what, x, y); } catch (Exception) { } });
        }

        // ---- the window

        const float Margin = 14;                            // dip between the ball and the edge of the screen
        const string Class = "PinDown.Ball";
        static IntPtr window, memory, bitmap, bits, previous, timer;
        static int bitmapSide;
        static WndProc procedure;
        static uint taskbarCreated;
        static BallScene scene;
        static double x, y, goalX, goalY, dpi = 1;          // centre, in pixels
        static bool placed, snapping, visible, blocked, down, dragging, tracking, inMenu, repaint, battery, calm;
        static double grabX, grabY, startX, startY, lastDragX, lastSpeed;
        static long lastTime, lastDrag, lastCheck = -100, lastFrame;

        static void Run()
        {
            try { SetThreadDpiAwarenessContext(new IntPtr(-4)); } catch (EntryPointNotFoundException) { }
            try
            {
                Open();
                Loop();
            }
            catch (Exception e) { LastError = e.ToString(); }
            finally
            {
                Free();
                lock (gate) thread = null;
            }
        }

        static void Open()
        {
            procedure = Handle;
            var c = new WndClass { size = Marshal.SizeOf(typeof(WndClass)), procedure = procedure, instance = GetModuleHandle(null), name = Class, cursor = LoadCursor(IntPtr.Zero, new IntPtr(32649)) };
            RegisterClassEx(ref c);
            taskbarCreated = RegisterWindowMessage("TaskbarCreated");
            // layered, no button on the taskbar, on top, never takes the keyboard
            window = CreateWindowEx(0x80000 | 0x80 | 0x8 | 0x8000000, Class, "PinDown", unchecked((int)0x80000000), 0, 0, 1, 1, IntPtr.Zero, IntPtr.Zero, c.instance, IntPtr.Zero);
            if (window == IntPtr.Zero) throw new InvalidOperationException("no window");
            timer = CreateWaitableTimerEx(IntPtr.Zero, null, 2, 0x1F0003);              // precise
            if (timer == IntPtr.Zero) timer = CreateWaitableTimerEx(IntPtr.Zero, null, 0, 0x1F0003);
        }

        static void Free()
        {
            if (window != IntPtr.Zero) DestroyWindow(window);
            if (memory != IntPtr.Zero) { SelectObject(memory, previous); DeleteDC(memory); }
            if (bitmap != IntPtr.Zero) DeleteObject(bitmap);
            if (timer != IntPtr.Zero) CloseHandle(timer);
            UnregisterClass(Class, GetModuleHandle(null));
            window = memory = bitmap = timer = IntPtr.Zero;
            bitmapSide = 0; visible = false; scene = null;
        }

        static void Loop()
        {
            var handles = new[] { wake.SafeWaitHandle.DangerousGetHandle(), timer };
            while (true)
            {
                Message m;
                while (PeekMessage(out m, IntPtr.Zero, 0, 0, 1)) { TranslateMessage(ref m); DispatchMessage(ref m); }
                double wait = -1;                           // ms until the next picture; below 0: nothing to do
                try
                {
                    if (!Orders()) return;
                    wait = Frame();
                }
                catch (Exception e) { LastError = e.ToString(); Vanish(); }     // the next news starts a new ball
                if (wait >= 0)
                {
                    long due = -Math.Max(1, (long)(wait * 10000));
                    SetWaitableTimer(timer, ref due, 0, IntPtr.Zero, IntPtr.Zero, false);
                }
                MsgWaitForMultipleObjectsEx(wait >= 0 ? 2 : 1, handles, unchecked((int)0xFFFFFFFF), 0x4FF, 4);
            }
        }

        /// Takes over what other threads asked for.
        static bool Orders()
        {
            BallNews n; bool f, l, go; int gx, gy; long age;
            lock (gate)
            {
                if (close) return false;
                n = news; f = finish; l = leave; go = moved; gx = newX; gy = newY; age = Now() - lastNews;
                news = null; finish = leave = moved = false;
            }
            if (go && !down) { x = gx; y = gy; placed = true; Keep(true); }
            if (n != null)
            {
                if (scene == null || !visible && scene.Gone) Begin();
                scene.Dark = Dark;
                scene.Tell(n);
                repaint = true;
            }
            if (scene != null && visible)
            {
                if (f) scene.Finish();
                // The program went silent: do not stay on the screen with an old number.
                if ((l || age > 25) && scene.InProgress) scene.Leave();
            }
            else if ((f || l) && scene != null) scene = null;
            return true;
        }

        static void Begin()
        {
            Look();
            if (!placed)
            {
                var area = AreaAt(0, 0, true);
                dpi = ScaleAt(area.Left + 1, area.Top + 1);
                x = 1e7; y = area.Bottom - 280 * dpi;
                placed = true;
            }
            Keep(true);
            scene = new BallScene(dpi) { Calm = calm };
            Side();
            snapping = false; lastTime = 0;
        }

        /// Settings of the system that may change at any time.
        static void Look()
        {
            int on;
            calm = ForceCalm ?? SystemParametersInfo(0x1042, 0, out on, 0) && on == 0;
            if (scene != null) scene.Calm = calm;
            repaint = true;
        }

        // ---- one picture

        static double Frame()
        {
            if (scene == null) return -1;
            long now = Stopwatch.GetTimestamp();
            if (now - lastCheck > Stopwatch.Frequency)
            {
                lastCheck = now;
                PowerStatus p;
                battery = GetSystemPowerStatus(out p) && p.line == 0;
                bool was = blocked;
                blocked = Away == 0 && FullScreen();
                if (blocked && visible) { ShowWindow(window, 0); visible = false; }
                if (was && !blocked) repaint = true;
            }
            if (scene.Gone) { Vanish(); return -1; }
            double dt = lastTime == 0 ? 1 / 60.0 : (now - lastTime) / (double)Stopwatch.Frequency;
            if (blocked)                                    // nobody sees it: only keep up with what happens
            {
                lastTime = now;
                scene.Step(dt);
                if (!scene.InProgress) { Vanish(); return -1; }
                return 1000;
            }
            // Smooth when something happens, frugal while the water just rolls along.
            double pace = scene.Quick || down || snapping ? 1000 / 60.0 : battery ? 50 : 1000 / 30.0;
            double since = (now - lastFrame) * 1000.0 / Stopwatch.Frequency;
            if (since < pace - 1.5 && !repaint) return pace - since;
            lastTime = now; lastFrame = now;
            if (snapping)
            {
                double k = 1 - Math.Exp(-Math.Min(dt, .05) * 14), before = x;
                x += (goalX - x) * k; y += (goalY - y) * k;
                scene.Push((x - before) / Math.Max(dt, .001) * .06);
                if (Math.Abs(goalX - x) + Math.Abs(goalY - y) < .6) { x = goalX; y = goalY; snapping = false; Report(); }
            }
            bool resting = scene.Resting && !repaint && visible && !snapping;
            scene.Step(dt);
            if (resting && scene.InProgress) return 400;
            repaint = false;
            scene.Render();
            Present();
            Busy += (Stopwatch.GetTimestamp() - now) * 1000.0 / Stopwatch.Frequency; Frames++;
            return Math.Max(1, pace - (Stopwatch.GetTimestamp() - now) * 1000.0 / Stopwatch.Frequency);
        }

        static void Vanish()
        {
            if (visible) ShowWindow(window, 0);
            visible = false; scene = null; down = dragging = false;
        }

        static void Present()
        {
            int side = scene.Side;
            if (side != bitmapSide)
            {
                if (memory == IntPtr.Zero) memory = CreateCompatibleDC(IntPtr.Zero);
                else { SelectObject(memory, previous); DeleteObject(bitmap); }
                var info = new BitmapInfo { size = 40, width = side, height = -side, planes = 1, bits = 32 };
                bitmap = CreateDIBSection(IntPtr.Zero, ref info, 0, out bits, IntPtr.Zero, 0);
                previous = SelectObject(memory, bitmap);
                bitmapSide = side;
            }
            Marshal.Copy(scene.Px, 0, bits, side * side);
            var at = Corner();
            var size = new Point2 { X = side, Y = side };
            var zero = new Point2();
            var blend = new Blend { alpha = 255, format = 1 };
            UpdateLayeredWindow(window, IntPtr.Zero, ref at, ref size, memory, ref zero, 0, ref blend, 2);
            if (!visible)
            {
                visible = true;
                SetWindowPos(window, new IntPtr(-1), 0, 0, 0, 0, 0x1 | 0x2 | 0x10 | 0x40);
            }
        }

        static Point2 Corner()
        {
            return new Point2 { X = (int)Math.Round(x) - scene.Side / 2 + Away, Y = (int)Math.Round(y) - scene.Side / 2 };
        }

        // ---- place

        static double ScaleAt(double px, double py)
        {
            if (ForceScale > 0) return ForceScale;
            int a = 96, b;
            try { GetDpiForMonitor(MonitorFromPoint(new Point2 { X = (int)px, Y = (int)py }, 2), 0, out a, out b); } catch (Exception) { }
            return Math.Max(a, 96) / 96.0;
        }

        static Rect AreaAt(double px, double py, bool main)
        {
            var i = new MonitorInfo { size = Marshal.SizeOf(typeof(MonitorInfo)) };
            GetMonitorInfo(MonitorFromPoint(main ? new Point2() : new Point2 { X = Limit(px), Y = Limit(py) }, main ? 1 : 2), ref i);
            return i.work;
        }

        static int Limit(double v) { return (int)Math.Max(-32000, Math.Min(32000, v)); }

        /// The nearest place where the whole ball is on a screen.
        public static double[] Fit(double px, double py, int left, int top, int right, int bottom, double scale)
        {
            double keep = (BallScene.Radius + Margin) * scale;
            return new[] { Math.Max(left + keep, Math.Min(right - keep, px)), Math.Max(top + keep, Math.Min(bottom - keep, py)) };
        }

        static void Keep(bool atOnce)
        {
            var a = AreaAt(x, y, false);
            dpi = ScaleAt((a.Left + a.Right) / 2.0, (a.Top + a.Bottom) / 2.0);
            var p = Fit(x, y, a.Left, a.Top, a.Right, a.Bottom, dpi);
            if (atOnce) { x = p[0]; y = p[1]; }
            else if (Math.Abs(p[0] - x) + Math.Abs(p[1] - y) > .5) { goalX = p[0]; goalY = p[1]; snapping = true; }
            if (scene != null && scene.Side != (int)Math.Ceiling(BallScene.Space * dpi / 2) * 2) { scene.Resize(dpi); repaint = true; }
            Side();
        }

        /// Helpers sit on the side that faces the middle of the screen.
        static void Side()
        {
            if (scene == null) return;
            var a = AreaAt(x, y, false);
            double middle = (a.Left + a.Right) / 2.0, dead = (a.Right - a.Left) * .04;
            if (x > middle + dead) scene.Slot = -1; else if (x < middle - dead) scene.Slot = 1;
        }

        static void Report() { Tell("moved", (int)Math.Round(x), (int)Math.Round(y)); }

        // ---- mouse

        static bool OnBall(double sx, double sy)
        {
            double dx = sx - x, dy = sy - y, r = (BallScene.Radius + 8) * dpi;
            return dx * dx + dy * dy < r * r;
        }

        static void Press(double sx, double sy)
        {
            if (!OnBall(sx, sy)) return;
            down = true; dragging = false; snapping = false;
            startX = sx; startY = sy; grabX = sx - x; grabY = sy - y;
            lastDragX = x; lastSpeed = 0; lastDrag = Stopwatch.GetTimestamp();
            SetCapture(window);
        }

        static void Drag(double sx, double sy)
        {
            if (!down)
            {
                bool on = OnBall(sx, sy);
                if (scene != null) scene.Hover(on);
                if (!tracking)
                {
                    var t = new Track { size = Marshal.SizeOf(typeof(Track)), flags = 2, window = window };
                    tracking = TrackMouseEvent(ref t);
                }
                return;
            }
            if (!dragging && Math.Abs(sx - startX) + Math.Abs(sy - startY) < 5 * dpi) return;
            if (!dragging) { dragging = true; if (scene != null) scene.Hover(false); }
            double old = dpi;
            x = sx - grabX; y = sy - grabY;
            // the monitor under the pointer counts, so that the ball changes over in one go
            var a = AreaAt(sx, sy, false);
            double s = ScaleAt((a.Left + a.Right) / 2.0, (a.Top + a.Bottom) / 2.0);
            if (s != old && scene != null)
            {
                grabX *= s / old; grabY *= s / old;
                dpi = s; scene.Resize(s); repaint = true;
                x = sx - grabX; y = sy - grabY;
            }
            Side();
            long now = Stopwatch.GetTimestamp();
            double dt = (now - lastDrag) / (double)Stopwatch.Frequency;
            if (dt > .004)
            {
                double speed = (x - lastDragX) / dt;
                if (scene != null) scene.Push((speed - lastSpeed) * .5);
                lastSpeed = speed; lastDragX = x; lastDrag = now;
            }
            if (visible && !repaint) { var c = Corner(); SetWindowPos(window, IntPtr.Zero, c.X, c.Y, 0, 0, 0x1 | 0x4 | 0x10); }
        }

        static void Release(bool click)
        {
            if (!down) return;
            down = false;
            ReleaseCapture();
            if (!dragging) { if (click) Tell("open", 0, 0); return; }
            dragging = false;
            if (scene != null) scene.Push(-lastSpeed * .5);
            // Close to an edge it settles at a small distance. Anywhere else it stays where it was put.
            var a = AreaAt(x + grabX, y + grabY, false);
            double near = (BallScene.Radius + Margin + 26) * dpi, keep = (BallScene.Radius + Margin) * dpi;
            goalX = x - a.Left < near ? a.Left + keep : a.Right - x < near ? a.Right - keep : x;
            goalY = y - a.Top < near ? a.Top + keep : a.Bottom - y < near ? a.Bottom - keep : y;
            if (calm) { x = goalX; y = goalY; repaint = true; Report(); }
            else snapping = true;
        }

        static void Menu(int sx, int sy)
        {
            if (inMenu) return;
            inMenu = true;
            var menu = CreatePopupMenu();
            var before = GetForegroundWindow();
            try
            {
                AppendMenu(menu, 0, new IntPtr(1), Words[0]);
                AppendMenu(menu, 0, new IntPtr(2), Words[1]);
                AppendMenu(menu, 0x800, IntPtr.Zero, null);
                AppendMenu(menu, 0, new IntPtr(3), Words[2]);
                // Without this a click elsewhere would not close the menu.
                SetForegroundWindow(window);
                SetTimer(window, new IntPtr(1), 30, IntPtr.Zero);       // the water goes on while the menu is open
                int chosen = TrackPopupMenuEx(menu, 0x100 | 0x80 | 0x2, sx, sy, window, IntPtr.Zero);
                KillTimer(window, new IntPtr(1));
                if (chosen != 1 && before != IntPtr.Zero && GetForegroundWindow() == window) SetForegroundWindow(before);
                Choose(chosen);
            }
            finally { DestroyMenu(menu); inMenu = false; }
        }

        /// 1 open, 2 pause all, 3 hide
        public static void Choose(int entry)
        {
            if (entry == 1) Tell("open", 0, 0);
            else if (entry == 2) Tell("pause", 0, 0);
            else if (entry == 3)
            {
                lock (gate) { dismissed = true; news = null; leave = true; }
                wake.Set();
                Tell("hide", 0, 0);
            }
        }

        /// A film, a game or a presentation fills the screen the ball is on.
        static bool FullScreen()
        {
            int state;
            if (SHQueryUserNotificationState(out state) == 0 && (state == 3 || state == 4)) return true;
            var front = GetForegroundWindow();
            if (front == IntPtr.Zero || front == window || front == GetShellWindow()) return false;
            var here = MonitorFromPoint(new Point2 { X = Limit(x), Y = Limit(y) }, 2);
            if (MonitorFromWindow(front, 2) != here) return false;
            var name = new System.Text.StringBuilder(64);
            GetClassName(front, name, 64);
            var n = name.ToString();
            if (n == "WorkerW" || n == "Progman" || n.StartsWith("Shell_") || n.StartsWith("Windows.UI.Core") || n == "XamlExplorerHostIslandWindow" || n == "MultitaskingViewFrame") return false;
            Rect r;
            var i = new MonitorInfo { size = Marshal.SizeOf(typeof(MonitorInfo)) };
            if (!GetWindowRect(front, out r) || !GetMonitorInfo(here, ref i)) return false;
            return !IsZoomed(front) && r.Left <= i.all.Left && r.Top <= i.all.Top && r.Right >= i.all.Right && r.Bottom >= i.all.Bottom;
        }

        static IntPtr Handle(IntPtr w, uint message, IntPtr wp, IntPtr lp)
        {
            try
            {
                switch (message)
                {
                    case 0x21: return new IntPtr(3);        // a click does not activate
                    case 0x200: case 0x201: case 0x202: case 0x205:
                        var p = new Point2 { X = (short)(lp.ToInt64() & 0xFFFF), Y = (short)(lp.ToInt64() >> 16 & 0xFFFF) };
                        ClientToScreen(w, ref p);
                        double sx = p.X - Away, sy = p.Y;
                        if (message == 0x200) Drag(sx, sy);
                        else if (message == 0x201) Press(sx, sy);
                        else if (message == 0x202) Release(true);
                        else if (OnBall(sx, sy)) Menu(p.X, p.Y);
                        return IntPtr.Zero;
                    case 0x2A3: tracking = false; if (scene != null) scene.Hover(false); return IntPtr.Zero;
                    case 0x215: Release(false); return IntPtr.Zero;
                    case 0x113: Orders(); Frame(); return IntPtr.Zero;
                    case 0x2E0:                             // other scaling
                        if (!dragging && scene != null) Keep(false);
                        return IntPtr.Zero;
                    case 0x7E: case 0x1A:                   // screens, taskbar or settings changed
                        Look();
                        if (scene != null && !dragging) Keep(false);
                        break;
                    case 0x218: repaint = true; break;      // back from sleep
                }
                if (message == taskbarCreated && taskbarCreated != 0 && visible) SetWindowPos(w, new IntPtr(-1), 0, 0, 0, 0, 0x1 | 0x2 | 0x10);
            }
            catch (Exception e) { LastError = e.ToString(); }
            return DefWindowProc(w, message, wp, lp);
        }

        // ---- Windows

        delegate IntPtr WndProc(IntPtr window, uint message, IntPtr wp, IntPtr lp);
        struct Point2 { public int X, Y; }
        internal struct Rect { public int Left, Top, Right, Bottom; }
        struct Blend { public byte op, flags, alpha, format; }
        struct PowerStatus { public byte line, flag, percent, saver; public int left, full; }
        struct Message { public IntPtr window; public uint message; public IntPtr wp, lp; public uint time; public Point2 at; public uint more; }
        struct Track { public int size, flags; public IntPtr window; public int time; }
        struct BitmapInfo { public int size, width, height; public short planes, bits; public int packing, bytes, dx, dy, used, important, colors; }
        internal struct MonitorInfo { public int size; public Rect all, work; public int flags; }
        [StructLayout(LayoutKind.Sequential, CharSet = CharSet.Unicode)]
        struct WndClass { public int size, style; public WndProc procedure; public int more, extra; public IntPtr instance, icon, cursor, brush; public string menu, name; public IntPtr small; }

        [DllImport("user32.dll", CharSet = CharSet.Unicode)] static extern ushort RegisterClassEx(ref WndClass c);
        [DllImport("user32.dll", CharSet = CharSet.Unicode)] static extern bool UnregisterClass(string name, IntPtr instance);
        [DllImport("user32.dll", CharSet = CharSet.Unicode)] static extern IntPtr CreateWindowEx(int ex, string c, string title, int style, int x, int y, int w, int h, IntPtr parent, IntPtr menu, IntPtr instance, IntPtr data);
        [DllImport("user32.dll", CharSet = CharSet.Unicode)] static extern IntPtr DefWindowProc(IntPtr w, uint m, IntPtr wp, IntPtr lp);
        [DllImport("user32.dll")] static extern bool DestroyWindow(IntPtr w);
        [DllImport("user32.dll", CharSet = CharSet.Unicode)] static extern bool PeekMessage(out Message m, IntPtr w, uint from, uint to, uint how);
        [DllImport("user32.dll")] static extern bool TranslateMessage(ref Message m);
        [DllImport("user32.dll", CharSet = CharSet.Unicode)] static extern IntPtr DispatchMessage(ref Message m);
        [DllImport("user32.dll")] static extern int MsgWaitForMultipleObjectsEx(int count, IntPtr[] handles, int ms, int mask, int flags);
        [DllImport("user32.dll", CharSet = CharSet.Unicode)] static extern uint RegisterWindowMessage(string name);
        [DllImport("user32.dll")] static extern IntPtr LoadCursor(IntPtr instance, IntPtr name);
        [DllImport("user32.dll")] static extern bool UpdateLayeredWindow(IntPtr w, IntPtr screen, ref Point2 at, ref Point2 size, IntPtr source, ref Point2 from, int key, ref Blend blend, int flags);
        [DllImport("user32.dll")] static extern bool SetWindowPos(IntPtr w, IntPtr after, int x, int y, int cx, int cy, int flags);
        [DllImport("user32.dll")] static extern bool ShowWindow(IntPtr w, int how);
        [DllImport("user32.dll")] static extern IntPtr SetThreadDpiAwarenessContext(IntPtr c);
        [DllImport("user32.dll")] static extern IntPtr MonitorFromPoint(Point2 p, int flags);
        [DllImport("user32.dll")] static extern IntPtr MonitorFromWindow(IntPtr w, int flags);
        [DllImport("user32.dll")] static extern bool GetMonitorInfo(IntPtr m, ref MonitorInfo i);
        [DllImport("shcore.dll")] static extern int GetDpiForMonitor(IntPtr m, int kind, out int a, out int b);
        [DllImport("user32.dll")] static extern bool SystemParametersInfo(int what, int a, out int value, int c);
        [DllImport("user32.dll")] static extern bool ClientToScreen(IntPtr w, ref Point2 p);
        [DllImport("user32.dll")] static extern IntPtr SetCapture(IntPtr w);
        [DllImport("user32.dll")] static extern bool ReleaseCapture();
        [DllImport("user32.dll")] static extern bool TrackMouseEvent(ref Track t);
        [DllImport("user32.dll")] static extern IntPtr CreatePopupMenu();
        [DllImport("user32.dll", CharSet = CharSet.Unicode)] static extern bool AppendMenu(IntPtr menu, int flags, IntPtr id, string text);
        [DllImport("user32.dll")] static extern bool DestroyMenu(IntPtr menu);
        [DllImport("user32.dll")] static extern int TrackPopupMenuEx(IntPtr menu, int flags, int x, int y, IntPtr w, IntPtr p);
        [DllImport("user32.dll")] static extern bool SetForegroundWindow(IntPtr w);
        [DllImport("user32.dll")] static extern IntPtr GetForegroundWindow();
        [DllImport("user32.dll")] static extern IntPtr GetShellWindow();
        [DllImport("user32.dll")] static extern IntPtr SetTimer(IntPtr w, IntPtr id, int ms, IntPtr f);
        [DllImport("user32.dll")] static extern bool KillTimer(IntPtr w, IntPtr id);
        [DllImport("user32.dll")] static extern bool GetWindowRect(IntPtr w, out Rect r);
        [DllImport("user32.dll")] static extern bool IsZoomed(IntPtr w);
        [DllImport("user32.dll", CharSet = CharSet.Unicode)] static extern int GetClassName(IntPtr w, System.Text.StringBuilder s, int n);
        [DllImport("shell32.dll")] static extern int SHQueryUserNotificationState(out int state);
        [DllImport("gdi32.dll")] static extern IntPtr CreateCompatibleDC(IntPtr dc);
        [DllImport("gdi32.dll")] static extern bool DeleteDC(IntPtr dc);
        [DllImport("gdi32.dll")] static extern IntPtr SelectObject(IntPtr dc, IntPtr o);
        [DllImport("gdi32.dll")] static extern bool DeleteObject(IntPtr o);
        [DllImport("gdi32.dll")] static extern IntPtr CreateDIBSection(IntPtr dc, ref BitmapInfo i, int usage, out IntPtr bits, IntPtr section, int offset);
        [DllImport("kernel32.dll", CharSet = CharSet.Unicode)] static extern IntPtr GetModuleHandle(string name);
        [DllImport("kernel32.dll", CharSet = CharSet.Unicode)] static extern IntPtr CreateWaitableTimerEx(IntPtr a, string name, int flags, int access);
        [DllImport("kernel32.dll")] static extern bool SetWaitableTimer(IntPtr t, ref long due, int period, IntPtr f, IntPtr arg, bool resume);
        [DllImport("kernel32.dll")] static extern bool CloseHandle(IntPtr h);
        [DllImport("kernel32.dll")] static extern bool GetSystemPowerStatus(out PowerStatus p);
    }
}
