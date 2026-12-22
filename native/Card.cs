// Slides the small card in from the right edge of the screen and out again, like the notifications of Windows.
using System;
using System.Diagnostics;
using System.Runtime.InteropServices;
using System.Threading;

namespace PinDown
{
    public static class Card
    {
        /// For tests: everything is shifted by this many pixels, out of the visible desktop.
        public static int Away;
        public static bool? ForceCalm, ForceClip;
        /// For tests: called with every position (x, visible width).
        public static Action<int, int> Trace;

        const double InTime = .38, OutTime = .28;
        static readonly object gate = new object();
        static IntPtr window;
        static bool inside, running, cut;
        static int order;

        public static void In(long handle) { Go(handle, true); }
        public static void Out(long handle) { Go(handle, false); }
        public static bool Moving { get { lock (gate) return running; } }

        static void Go(long handle, bool to)
        {
            lock (gate)
            {
                window = new IntPtr(handle); inside = to; order++;
                if (running) return;                        // the movement under way turns round by itself
                running = true;
                new Thread(Run) { IsBackground = true, Name = "PinDown card" }.Start();
            }
        }

        static void Run()
        {
            int seen = -1, edge = 0, home = 0, top = 0, width = 0, height = 0, right = 0;
            double x = 0, from = 0, speed = 0, start = 0, time = 1, scale = 1;
            bool to = false, clip = false, fresh = false;
            var w = IntPtr.Zero;
            var clock = Stopwatch.StartNew();
            while (true)
            {
                bool news;
                lock (gate)
                {
                    news = order != seen;
                    seen = order; to = inside; w = window;
                }
                if (news)
                {
                    try { SetThreadDpiAwarenessContext(GetWindowDpiAwarenessContext(w)); } catch (EntryPointNotFoundException) { }
                    Ball.Rect r;
                    var m = new Ball.MonitorInfo { size = Marshal.SizeOf(typeof(Ball.MonitorInfo)) };
                    if (!GetWindowRect(w, out r) || !GetMonitorInfo(MonitorFromPoint(0, 1), ref m)) { if (End(seen)) return; continue; }
                    scale = Math.Max(96, GetDpiForWindow(w)) / 96.0;
                    int gap = (int)Math.Round(16 * scale);
                    width = r.Right - r.Left; height = r.Bottom - r.Top;
                    right = m.work.Right; home = right - width - gap; top = m.work.Bottom - height - gap;
                    edge = right + (int)(14 * scale);       // the shadow has to be gone too
                    // Another screen (or a taskbar) on the right: cut the card off where this one ends.
                    clip = ForceClip ?? Clips(m.all.Right, m.work.Right, top + height / 2);
                    bool shown = IsWindowVisible(w);
                    if (!shown && !to) { if (End(seen)) return; continue; }
                    fresh = !shown;
                    if (fresh) { x = edge; speed = 0; }
                    else if (start == 0) { x = r.Left - Away; speed = 0; }
                    int calmOn;
                    bool calm = ForceCalm ?? SystemParametersInfo(0x1042, 0, out calmOn, 0) && calmOn == 0;
                    from = x;
                    double part = Math.Abs((to ? home : edge) - from) / Math.Max(1.0, edge - home);
                    time = calm ? 0 : (to ? InTime : OutTime) * Math.Max(.45, Math.Min(1, Math.Sqrt(part)));
                    if (part < .002 && Math.Abs(speed) < 1) time = 0;
                    start = clock.Elapsed.TotalSeconds;
                    if (fresh)
                    {
                        if (calm) x = home;
                        Cut(w, clip && !calm, right, x, width, height, scale);
                        // on top, but without taking the keyboard away from what the user is doing
                        SetWindowPos(w, new IntPtr(-1), (int)Math.Round(x) + Away, top, 0, 0, 0x1 | 0x10 | 0x40);
                    }
                }
                double now = clock.Elapsed.TotalSeconds - start, u = time <= 0 ? 1 : Math.Min(1, now / time), goal = to ? home : edge, last = x;
                // A movement that is turned round keeps its speed for a moment: no jerk.
                x = Place(from, goal, speed, time, u, to, fresh);
                // Cut before a step to the right and after a step to the left: never a pixel too far.
                if (clip && x > last) Cut(w, true, right, x, width, height, scale);
                if (!SetWindowPos(w, IntPtr.Zero, (int)Math.Round(x) + Away, top, 0, 0, 0x1 | 0x4 | 0x10)) { if (End(seen)) return; start = 0; continue; }
                if (clip && x <= last) Cut(w, u < 1 || !to, right, x, width, height, scale);
                if (Trace != null) Trace((int)Math.Round(x), clip ? right - (int)Math.Round(x) : width);
                if (u >= 1)
                {
                    if (!to) { ShowWindow(w, 0); Cut(w, false, 0, 0, 0, 0, 1); }
                    speed = 0; start = 0;
                    if (End(seen)) return;
                    continue;
                }
                if (DwmFlush() != 0) Thread.Sleep(8);
                bool turn;
                lock (gate) turn = order != seen;
                if (turn)
                {
                    double e = .001, u2 = Math.Min(1, u + e);
                    speed = (Place(from, goal, speed, time, u2, to, fresh) - x) / Math.Max(1e-6, (u2 - u) * time);
                }
            }
        }

        static bool End(int seen)
        {
            lock (gate)
            {
                if (order != seen) return false;
                running = false;
                return true;
            }
        }

        /// The place at the share u of the time.
        public static double Place(double from, double to, double speed, double time, double u, bool coming, bool fresh)
        {
            double k = !coming ? Curve(u, .4, 0, .72, .3) : fresh ? Curve(u, .22, .72, 0, 1) : Curve(u, .4, 0, .2, 1);
            return from + (to - from) * k + speed * time * u * (1 - u) * (1 - u);
        }

        static double Curve(double u, double x1, double y1, double x2, double y2)
        {
            if (u <= 0) return 0;
            if (u >= 1) return 1;
            double lo = 0, hi = 1, t = u;
            for (int i = 0; i < 24; i++)
            {
                double v = 3 * (1 - t) * (1 - t) * t * x1 + 3 * (1 - t) * t * t * x2 + t * t * t;
                if (v < u) lo = t; else hi = t;
                t = (lo + hi) / 2;
            }
            return 3 * (1 - t) * (1 - t) * t * y1 + 3 * (1 - t) * t * t * y2 + t * t * t;
        }

        static bool Clips(int screenRight, int workRight, int y)
        {
            return workRight < screenRight || MonitorFromPoint((long)(uint)(screenRight + 2) | (long)y << 32, 0) != IntPtr.Zero;
        }

        static void Cut(IntPtr w, bool on, int right, double x, int width, int height, double scale)
        {
            if (!on)
            {
                if (cut) SetWindowRgn(w, IntPtr.Zero, true);
                cut = false;
                return;
            }
            cut = true;
            int seen = Math.Max(0, Math.Min(width, right - (int)Math.Round(x))), round = (int)(16 * scale);
            var shape = CreateRoundRectRgn(0, 0, width + 1, height + 1, round, round);
            var part = CreateRectRgn(0, 0, seen, height);
            CombineRgn(shape, shape, part, 1);
            DeleteObject(part);
            SetWindowRgn(w, shape, true);                   // the region belongs to the window now
        }

        [DllImport("user32.dll")] static extern bool SetWindowPos(IntPtr w, IntPtr after, int x, int y, int cx, int cy, int flags);
        [DllImport("user32.dll")] static extern bool ShowWindow(IntPtr w, int how);
        [DllImport("user32.dll")] static extern bool IsWindowVisible(IntPtr w);
        [DllImport("user32.dll")] static extern bool GetWindowRect(IntPtr w, out Ball.Rect r);
        [DllImport("user32.dll")] static extern int GetDpiForWindow(IntPtr w);
        [DllImport("user32.dll")] static extern IntPtr GetWindowDpiAwarenessContext(IntPtr w);
        [DllImport("user32.dll")] static extern IntPtr SetThreadDpiAwarenessContext(IntPtr c);
        [DllImport("user32.dll")] static extern IntPtr MonitorFromPoint(long point, int flags);
        [DllImport("user32.dll")] static extern bool GetMonitorInfo(IntPtr m, ref Ball.MonitorInfo i);
        [DllImport("user32.dll")] static extern bool SystemParametersInfo(int what, int a, out int value, int c);
        [DllImport("user32.dll")] static extern int SetWindowRgn(IntPtr w, IntPtr region, bool draw);
        [DllImport("gdi32.dll")] static extern IntPtr CreateRoundRectRgn(int a, int b, int c, int d, int rx, int ry);
        [DllImport("gdi32.dll")] static extern IntPtr CreateRectRgn(int a, int b, int c, int d);
        [DllImport("gdi32.dll")] static extern int CombineRgn(IntPtr to, IntPtr a, IntPtr b, int how);
        [DllImport("gdi32.dll")] static extern bool DeleteObject(IntPtr o);
        [DllImport("dwmapi.dll")] static extern int DwmFlush();
    }
}
