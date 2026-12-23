// The picture of the floating ball: a glass ball with water, and a drop of colour for every device that helps.
// Everything is computed per pixel here, because GDI+ has no soft light, no liquid and no soft edges on glass.
// Units: 1 = radius of the ball inside the ball, "dip" (1/96 inch) elsewhere. y points down.
using System;
using System.Collections.Generic;
using System.Globalization;
using System.IO;
using System.IO.Compression;

namespace PinDown
{
    /// What the program tells the ball.
    public sealed class BallNews
    {
        public double Speed, Fraction = -1, Left = -1;
        public bool Paused, Chinese;
        public readonly List<string> Names = new List<string>();
        public readonly List<int> Colors = new List<int>();
        public readonly List<double> Speeds = new List<double>();

        /// First line: speed, fraction, seconds left, paused, language. Then one line per device: colour, speed, name.
        public static BallNews Read(string text)
        {
            var n = new BallNews();
            var lines = text.Split('\n');
            var f = lines[0].Split('\t');
            n.Speed = Number(f[0], 0); n.Fraction = Number(f[1], -1); n.Left = Number(f[2], -1);
            n.Paused = f[3] == "1"; n.Chinese = f[4] == "zh";
            for (int i = 1; i < lines.Length; i++)
            {
                f = lines[i].Split('\t');
                int c;
                if (f.Length < 3 || !int.TryParse(f[0].TrimStart('#'), NumberStyles.HexNumber, CultureInfo.InvariantCulture, out c)) continue;
                n.Colors.Add(c & 0xFFFFFF); n.Speeds.Add(Number(f[1], 0)); n.Names.Add(f[2]);
            }
            return n;
        }

        static double Number(string s, double otherwise)
        {
            double v;
            return double.TryParse(s, NumberStyles.Float, CultureInfo.InvariantCulture, out v) && !double.IsNaN(v) && !double.IsInfinity(v) ? v : otherwise;
        }
    }

    public sealed class BallScene
    {
        public const float Radius = 38, Space = 146;        // dip: the ball, and the square picture around it
        public const int MostHelpers = 5;

        struct Spring
        {
            public float X, V, To;
            public Spring(float x) { X = x; V = 0; To = x; }
            public void Step(float h, float stiff, float damp) { V += ((To - X) * stiff - V * damp) * h; X += V * h; }
            public bool Still { get { return Math.Abs(To - X) < .002f && Math.Abs(V) < .01f; } }
        }

        struct Lab
        {
            public float L, A, B;
            public Lab(float l, float a, float b) { L = l; A = a; B = b; }
        }

        sealed class Helper
        {
            public string Key;
            public Lab Color;
            public int Rgb;
            public float Speed, Share, Bond, Alpha, Wait, Age;
            public Spring Angle, Far, Size;
            public bool Leaving, Touched;
            public float Drop = -1;                         // a drop on its way through the bridge: 0..1
        }

        struct Falling { public float X, Y, VX, VY, Size; public Lab Color; public int Rgb; public bool On; }
        struct Blot { public float X, Y, Age, Strength; public Lab Color; public bool On; }
        struct Ring { public float X, Y, Age; public int Rgb; public bool On; }
        struct Bubble { public float X, Y, Size, Phase; public bool On; }

        public int Side;                                    // pixels
        public int[] Px;                                    // premultiplied ARGB
        public bool Calm;                                   // the user wants no motion
        /// For a dark desktop: smoked glass, deeper water and pale digits.
        public bool Dark { get { return dark; } set { if (dark != value) { dark = value; layersKey = ""; sinceColors = 1; } } }
        bool dark;
        public float Slot = 1;                              // helpers sit on the right (1) or the left (-1)

        float dip, mid;
        int[] still, over;                                  // what does not move: shadow and glass, light on the glass
        byte[] body, tank, ink, halo;                       // coverage of the ball, of the water space in it, of the text, the text blurred
        int[] front, back;                                  // height of the two edges of the surface per column, 1/256 px
        string layersKey = "", inkKey = "";
        int inkX0, inkX1, inkY0, inkY1;
        int[] cell, part;                                   // where a column lies in the field of colours
        int[] from, to;                                     // first and last column of the ball per row

        readonly List<Helper> helpers = new List<Helper>();
        readonly Falling[] falling = new Falling[12];
        readonly Blot[] blots = new Blot[8];
        readonly Ring[] rings = new Ring[4];
        readonly Bubble[] bubbles = new Bubble[5];
        readonly Random dice = new Random(7);
        const int Columns = 48;
        readonly float[] rise = new float[Columns], speedUp = new float[Columns];

        Spring grow = new Spring(0), hover = new Spring(0), tilt = new Spring(0), squash = new Spring(0);
        float squashX = 1, squashY;                         // direction of the squash
        float clock, level = 1.05f, calmness, shown, own = 1, green, done = -1, unknown;
        Lab blue = ToLab(0x0A84FF), leaf = new Lab(.74f, -.175f, .125f);
        BallNews news = new BallNews();
        bool leaving, begun;
        float age;
        string big = "", small = "", bigOver = "", smallOver = "";
        float sinceColors = 1;

        public BallScene(double scale) { Resize(scale); }

        public void Resize(double scale)
        {
            dip = (float)scale;
            Side = (int)Math.Ceiling(Space * scale / 2) * 2;
            mid = Side / 2f;
            Px = new int[Side * Side]; still = new int[Side * Side]; over = new int[Side * Side];
            body = new byte[Side * Side]; tank = new byte[Side * Side]; ink = new byte[Side * Side]; halo = new byte[Side * Side];
            front = new int[Side]; back = new int[Side];
            layersKey = inkKey = "";
            inkX0 = inkY0 = Side; inkX1 = inkY1 = -1;
            cell = new int[Side]; part = new int[Side];
            from = new int[Side]; to = new int[Side];
        }

        // ---- what happens

        public void Tell(BallNews n)
        {
            bool first = !begun;
            begun = true; leaving = false; news = n;
            if (done >= 0) done = -1;                       // something new started while the ball said goodbye
            grow.To = 1;
            if (Calm) grow = new Spring(1);
            double all = 0;
            foreach (var s in n.Speeds) all += s;
            if (n.Colors.Count > 0) blue = ToLab(n.Colors[0]);
            var seen = new HashSet<string>();
            for (int i = 1; i < n.Colors.Count && i <= MostHelpers; i++)
            {
                string key = n.Colors[i].ToString("X6") + n.Names[i];
                if (!seen.Add(key)) continue;
                var h = helpers.Find(o => o.Key == key);
                if (h == null)
                {
                    h = new Helper { Key = key, Color = ToLab(n.Colors[i]), Rgb = n.Colors[i], Far = new Spring(67), Size = new Spring(4), Wait = .5f };
                    // Devices that are there from the start fly in one after the other, once the ball has grown.
                    h.Age = first ? -.75f - .22f * i : -.12f * i;
                    helpers.Add(h);
                    Arrange();
                    h.Angle.X = h.Angle.To + .95f;
                }
                if (h.Leaving) { h.Leaving = false; h.Touched = false; }
                h.Speed = (float)n.Speeds[i];
            }
            foreach (var h in helpers) if (!seen.Contains(h.Key)) h.Leaving = true;
            Arrange();
            Words(first);
        }

        public void Finish()
        {
            if (!begun || leaving || done >= 0) return;
            done = 0;
            news.Paused = false;
            foreach (var h in helpers) h.Leaving = false;
        }

        public void Leave() { leaving = true; grow.To = 0; }

        public void Hover(bool on) { hover.To = on ? 1 : 0; if (Calm) hover = new Spring(hover.To); }

        /// The window was moved: the water keeps where it was. In pixels per second, sudden change.
        public void Push(double change)
        {
            if (Calm) return;
            tilt.V = Clamp(tilt.V + (float)change / (Radius * dip) * .55f, -9, 9);
        }

        public bool Gone { get { return begun && (leaving || done > 0) && grow.To == 0 && grow.X < .03f; } }
        public bool InProgress { get { return begun && !leaving && done < 0; } }

        /// Something quick is going on that deserves the full frame rate.
        public bool Quick
        {
            get
            {
                if (done >= 0 || leaving || !grow.Still || !hover.Still || Math.Abs(tilt.V) > .25f || !squash.Still) return true;
                foreach (var h in helpers) if (h.Leaving || h.Bond < .95f || Math.Abs(h.Far.V) > 6 || Math.Abs(h.Angle.V) > .1f) return true;
                foreach (var r in rings) if (r.On) return true;
                return false;
            }
        }

        /// Nothing moves at all (paused, or no motion wanted): the last picture stays right.
        public bool Resting
        {
            get
            {
                if (Quick) return false;
                if (Math.Abs(LevelGoal() - level) > .002f) return false;
                return Calm || calmness > .995f;
            }
        }

        void Words(bool first)
        {
            string b, s, bo = "", so = "";
            double mb = Math.Max(news.Speed, 0) / 1e6;
            if (mb >= 999.5) { b = (mb / 1000).ToString("0.00", CultureInfo.InvariantCulture); s = "GB/s"; }
            else { b = mb.ToString(mb >= 99.95 ? "0" : "0.0", CultureInfo.InvariantCulture); s = "MB/s"; }
            if (news.Fraction >= 0)
            {
                bo = (int)Math.Min(100, Math.Floor(news.Fraction * 100 + 1e-6)) + "%";
                double l = news.Left;
                if (l >= 0 && l < 360000 && !news.Paused)
                {
                    double hours = l / 3600;
                    if (l < 59.5) so = Math.Max(1, Math.Round(l)) + (news.Chinese ? " 秒" : " s");
                    else if (l < 3570) so = Math.Round(l / 60) + (news.Chinese ? " 分钟" : " min");
                    else so = hours.ToString(hours < 9.95 ? "0.#" : "0", CultureInfo.InvariantCulture) + (news.Chinese ? " 小时" : " h");
                }
            }
            big = b; small = s; bigOver = bo; smallOver = so;
        }

        /// Places the helpers side by side on the upper edge, on the side that faces the middle of the screen.
        void Arrange()
        {
            int n = 0, i = 0;
            foreach (var h in helpers) if (!h.Leaving) n++;
            foreach (var h in helpers)
                if (!h.Leaving) h.Angle.To = .84f + (i++ - (n - 1) / 2f) * Math.Min(.66f, 2.5f / Math.Max(1, n - 1));
        }

        float LevelGoal()
        {
            if (done >= 0) return 1.12f;
            return news.Fraction < 0 ? .5f : .085f + .80f * (float)Math.Min(1, news.Fraction);
        }

        // ---- motion

        public void Step(double seconds)
        {
            float dt = (float)Math.Min(Math.Max(seconds, 0), .1);
            sinceColors += dt;
            if (Calm) { Settle(dt); return; }
            int n = Math.Max(1, (int)Math.Ceiling(dt * 120));
            for (int i = 0; i < n; i++) Sub(dt / n);
        }

        void Settle(float dt)
        {
            level = Math.Min(LevelGoal(), 1.12f);
            sinceColors = 1;
            tilt = squash = new Spring(0);
            Array.Clear(rings, 0, rings.Length); Array.Clear(falling, 0, falling.Length); Array.Clear(blots, 0, blots.Length); Array.Clear(bubbles, 0, bubbles.Length);
            Array.Clear(rise, 0, rise.Length); Array.Clear(speedUp, 0, speedUp.Length);
            calmness = news.Paused ? 1 : 0; unknown = news.Fraction < 0 ? 1 : 0;
            float all = (float)Math.Max(news.Speed, 1);
            own = 1;
            for (int i = helpers.Count - 1; i >= 0; i--)
            {
                var h = helpers[i];
                if (h.Leaving) { helpers.RemoveAt(i); continue; }
                h.Share = Clamp(h.Speed / all, 0, 1); h.Alpha = h.Bond = 1; h.Touched = true;
                h.Angle = new Spring(h.Angle.To); h.Far = new Spring(42.6f); h.Size = new Spring(7.6f);
                own -= h.Share;
            }
            own = Math.Max(own, 0);
            if (done >= 0) { done += dt; green = 1; helpers.Clear(); if (done > 1.8f) grow = new Spring(0); }
            else green = 0;
            if (leaving) grow = new Spring(0);
        }

        void Sub(float h)
        {
            bool stalled = news.Paused || news.Speed <= 0 && done < 0;
            Ease(ref calmness, stalled ? 1 : 0, h, stalled ? 1.6f : 3);
            Ease(ref unknown, news.Fraction < 0 && done < 0 ? 1 : 0, h, 2);
            clock += h * (1 - calmness);
            grow.Step(h, grow.To > 0 ? 190 : 120, grow.To > 0 ? 17 : 22);
            hover.Step(h, 260, 27);
            squash.Step(h, 420, 13);
            tilt.Step(h, 46, 2.6f);
            Ease(ref shown, (float)news.Speed, h, 3);
            // The ball begins as a drop, full of water. While it grows the water settles, then it follows the download.
            age += h;
            if (grow.X > .4f || done >= 0) Ease(ref level, LevelGoal(), h, done >= 0 ? 4.2f : age < 2 ? 3.4f : 1.9f);

            Ripple(h);
            MoveHelpers(h);
            MoveDrops(h);
            for (int i = 0; i < rings.Length; i++) if (rings[i].On && (rings[i].Age += h) > .8f) rings[i].On = false;
            for (int i = 0; i < blots.Length; i++) if (blots[i].On && (blots[i].Age += h) > 3.2f) blots[i].On = false;

            if (done >= 0)
            {
                float before = done;
                done += h;
                green = Smooth((done - .18f) / .75f);
                if (before < .98f && done >= .98f) { squash.V += 1.1f; squashX = 0; squashY = 1; }
                if (done > 2.35f) grow.To = 0;
            }
            else Ease(ref green, 0, h, 6);
        }

        /// Waves that run over the surface after something fell in: a string of 48 points.
        void Ripple(float h)
        {
            float pull = 16f * Columns * Columns / 4f * h, sum = 0;
            float fade = (float)Math.Exp(-h * (2.4f + 5 * calmness));
            for (int i = 0; i < Columns; i++)
            {
                float l = rise[Math.Max(i - 1, 0)], r = rise[Math.Min(i + 1, Columns - 1)];
                speedUp[i] = (speedUp[i] + (l + r - 2 * rise[i]) * pull * .8f) * fade;
            }
            for (int i = 0; i < Columns; i++) { rise[i] += speedUp[i] * h; sum += rise[i]; }
            for (int i = 0; i < Columns; i++) rise[i] = Clamp(rise[i] - sum / Columns, -.16f, .16f);
        }

        void Splash(float x, float strength)
        {
            float at = (x + 1) / 2 * (Columns - 1);
            for (int i = 0; i < Columns; i++)
            {
                float d = (i - at) / 2.6f;
                speedUp[i] += strength * (float)((1 - d * d) * Math.Exp(-d * d / 2));
            }
        }

        void MoveHelpers(float h)
        {
            float all = 1;
            foreach (var p in helpers) if (!p.Leaving) all += p.Speed;
            all = Math.Max(all, (float)news.Speed);
            float mine = 1;
            for (int i = helpers.Count - 1; i >= 0; i--)
            {
                var p = helpers[i];
                p.Age += h;
                float share = p.Leaving || p.Age < 0 || !p.Touched ? 0 : Clamp(p.Speed / all, 0, 1);
                Ease(ref p.Share, share, h, 1.5f);
                mine -= p.Share;
                if (p.Age < 0) continue;
                p.Angle.Step(h, 26, 9);
                if (done >= 0)                              // everybody swims into the ball
                {
                    p.Far.To = 22; p.Size.To = done > .12f ? 0 : 7;
                    p.Far.Step(h, 90, 15); p.Size.Step(h, 60, 15);
                    Ease(ref p.Bond, 0, h, 9);
                    if (p.Far.X < 36) Ease(ref p.Alpha, 0, h, 11);
                    if (p.Size.X < .8f) { helpers.RemoveAt(i); Splash(0, .3f); }
                    continue;
                }
                p.Far.To = p.Leaving ? 69 : 42.6f + .6f * (float)Math.Sin(clock * 1.5f + i * 2);
                p.Size.To = p.Leaving ? 4.5f : 6.7f + 2.4f * (float)Math.Sqrt(p.Share);
                if (p.Leaving) p.Far.Step(h, 20, 6); else p.Far.Step(h, 62, p.Touched ? 11 : 8);
                p.Size.Step(h, 90, 14);
                Ease(ref p.Alpha, p.Leaving && p.Far.X > 56 ? 0 : 1, h, p.Leaving ? 9 : 7);
                if (p.Leaving) Ease(ref p.Bond, 0, h, 4.5f);
                else if (p.Touched) Ease(ref p.Bond, 1, h, 9);
                if (!p.Leaving && !p.Touched && p.Far.X < Radius + p.Size.X + 1)
                {
                    float x, y;
                    Direction(p, out x, out y);
                    p.Touched = true;
                    Add(x, y, p.Rgb);
                    Splash(x * .7f, 1.5f);
                    squashX = x; squashY = y; squash.V -= 1.5f;
                    AddBlot(x * .6f, y * .6f, 1.5f, p.Color);
                }
                if (p.Leaving && p.Alpha < .02f) { helpers.RemoveAt(i); continue; }

                if (p.Drop >= 0)
                {
                    p.Drop += h / .55f;
                    if (p.Drop >= 1) { Release(p); p.Drop = -1; }
                }
                else if (p.Touched && !p.Leaving && p.Bond > .9f && p.Speed > 0 && grow.X > .9f && calmness < .5f && (p.Wait -= h) < 0)
                {
                    p.Drop = 0;
                    // 1 MB/s: a drop every 2 s. 100 MB/s: two per second.
                    p.Wait = Clamp(1.9f - .72f * (float)Math.Log10(1 + p.Speed / 1e6), .12f, 2.4f) * (.75f + .5f * (float)dice.NextDouble());
                }
            }
            Ease(ref own, Math.Max(mine, 0), h, 4);
        }

        void Direction(Helper p, out float x, out float y)
        {
            float a = p.Angle.X * Slot;
            x = (float)Math.Sin(a); y = -(float)Math.Cos(a);
        }

        void Release(Helper p)
        {
            float x, y;
            Direction(p, out x, out y);
            if (y * .8f > SurfaceAt(x * .8f)) { AddBlot(x * .72f, y * .72f, .8f, p.Color); return; }
            for (int i = 0; i < falling.Length; i++)
                if (!falling[i].On)
                {
                    falling[i] = new Falling { On = true, X = x * .84f, Y = y * .84f, VX = -x * .55f, VY = Math.Max(-y * .35f, .1f), Size = 2.5f, Color = p.Color, Rgb = p.Rgb };
                    return;
                }
        }

        void MoveDrops(float h)
        {
            for (int i = 0; i < falling.Length; i++)
            {
                if (!falling[i].On) continue;
                falling[i].VY += 3.4f * h;
                falling[i].X += falling[i].VX * h; falling[i].Y += falling[i].VY * h;
                if (falling[i].Y > SurfaceAt(falling[i].X) || falling[i].Y > .95f)
                {
                    falling[i].On = false;
                    Splash(falling[i].X, .75f);
                    AddBlot(falling[i].X, falling[i].Y + .1f, 1, falling[i].Color);
                }
            }
            for (int i = 0; i < bubbles.Length; i++)
            {
                if (bubbles[i].On)
                {
                    bubbles[i].Y -= (.26f + bubbles[i].Size * .16f) * h * (1 - calmness);
                    if (bubbles[i].Y < SurfaceAt(bubbles[i].X) + .05f) bubbles[i].On = false;
                }
                else if (calmness < .3f && done < 0 && dice.NextDouble() < h * .28)
                    bubbles[i] = new Bubble { On = true, X = (float)dice.NextDouble() * 1.1f - .55f, Y = .84f, Size = .9f + (float)dice.NextDouble() * 1.1f, Phase = i * 2 };
            }
        }

        float SurfaceAt(float x)
        {
            int i = (int)Clamp((x + 1) / 2 * (Columns - 1), 0, Columns - 1);
            return 1 - 2 * level + tilt.X * x + rise[i];
        }

        void AddBlot(float x, float y, float strength, Lab color)
        {
            int oldest = 0;
            for (int i = 0; i < blots.Length; i++)
            {
                if (!blots[i].On) { oldest = i; break; }
                if (blots[i].Age > blots[oldest].Age) oldest = i;
            }
            blots[oldest] = new Blot { On = true, X = x, Y = y, Strength = strength, Color = color };
        }

        void Add(float x, float y, int rgb)
        {
            for (int i = 0; i < rings.Length; i++)
                if (!rings[i].On) { rings[i] = new Ring { On = true, X = x, Y = y, Rgb = rgb }; return; }
        }

        // ---- picture

        /// Draws the present state into Px.
        public void Render()
        {
            float size = Math.Max(grow.X, 0) * (1 + .115f * hover.X);
            if (size < .02f) { Array.Clear(Px, 0, Px.Length); return; }
            float r = Radius * dip * size;
            Layers(r, Clamp(squash.X, -.09f, .09f));
            Array.Copy(still, Px, Px.Length);
            float seen = Smooth((grow.X - .55f) / .4f);
            if (Quick || sinceColors >= .06f) { Colors(); sinceColors = 0; }        // they change slowly
            Surface(r);
            Water(r);
            Inside(r, size);
            Light();
            Goo(r, size);
            float text = seen * (done >= 0 ? 1 - Smooth(done / .3f) : 1);
            if (news.Paused && calmness > .02f && hover.X < .5f) PauseSign(r, seen * (1 - 2 * hover.X) * calmness);
            Text(r, size, text);
            if (done > .55f) Check(r, Smooth((done - .55f) / .42f));
            if (grow.X < .3f)                               // the smallest sizes fade instead of ending as a dot
            {
                int k = (int)(256 * Smooth(grow.X / .3f));
                for (int i = 0; i < Px.Length; i++)
                    if (Px[i] != 0) Px[i] = ((int)((uint)Px[i] >> 24) * k >> 8) << 24 | ((Px[i] >> 16 & 255) * k >> 8) << 16 | ((Px[i] >> 8 & 255) * k >> 8) << 8 | (Px[i] & 255) * k >> 8;
            }
        }

        /// The parts that only change with size and shape.
        void Layers(float r, float flat)
        {
            string key = r.ToString("0.0") + "|" + flat.ToString("0.000") + "|" + squashX.ToString("0.00") + "|" + squashY.ToString("0.00");
            if (key == layersKey) return;
            layersKey = key;
            Array.Clear(still, 0, still.Length); Array.Clear(over, 0, over.Length);
            Array.Clear(body, 0, body.Length); Array.Clear(tank, 0, tank.Length);
            float reach = r * 1.12f + 12 * dip, wall = 1.7f * dip * Math.Min(1, r / (Radius * dip));
            int first = Math.Max(0, (int)(mid - reach)), last = Math.Min(Side, (int)(mid + reach) + 1);
            for (int y = 0; y < Side; y++) { from[y] = Side; to[y] = -1; }
            float along = 1 / (1 + flat), across = 1 / (1 - flat);
            for (int y = first; y < last; y++)
                for (int x = first; x < last; x++)
                {
                    float px = x + .5f - mid, py = y + .5f - mid;
                    float a = px * squashX + py * squashY, b = -px * squashY + py * squashX;
                    a *= along; b *= across;
                    float ux = (a * squashX - b * squashY) / r, uy = (a * squashY + b * squashX) / r;
                    float q = (float)Math.Sqrt(ux * ux + uy * uy), d = (q - 1) * r;
                    int i = y * Side + x;
                    float cover = Clamp(.5f - d, 0, 1);

                    // shadow: a soft one below, and a fine one that holds the edge on white
                    float sy = uy - .085f, sd = Math.Max(0, ((float)Math.Sqrt(ux * ux + sy * sy) - .965f) * r / dip);
                    float shade = .24f * (float)Math.Exp(-sd * sd / 34) + .20f * (float)Math.Exp(-Math.Max(d, 0) * Math.Max(d, 0) / (.9f * dip * dip));
                    shade *= 1 - cover;
                    int p = Pack(18, 34, 66, shade);
                    if (cover > 0)
                    {
                        float k = q * q, g = k * k;
                        p = Over(p, dark ? Mix(0x454D5A, 0x20262F, Clamp(g * .8f + uy * .2f, 0, 1)) : Mix(0xFFFFFF, 0xC9D8EB, Clamp(g * .8f + uy * .2f, 0, 1)), (.93f + .05f * g) * cover);
                    }
                    still[i] = p;
                    if (cover <= 0) continue;
                    if (x < from[y]) from[y] = x;
                    to[y] = x;
                    body[i] = (byte)(cover * 255 + .5f);
                    tank[i] = (byte)(Clamp(.5f - (d + wall), 0, 1) * 255 + .5f);

                    // Light on the glass. It comes from the upper left; some of it comes back from the lower right.
                    float dir = q > .001f ? (-ux * .62f - uy * .78f) / q : 0;
                    int o = 0;
                    float edge = Smooth((q - .55f) / .45f);
                    o = Over(o, 0x0B2350, .24f * edge * edge * (.75f - .25f * dir) * cover);
                    float gx = ux + .36f, gy = uy + .50f;           // broad soft glow, turned along the edge
                    float ga = gx * .81f - gy * .58f, gb = gx * .58f + gy * .81f;
                    o = Over(o, 0xFFFFFF, (dark ? .24f : .46f) * (float)Math.Exp(-(ga * ga / .075f + gb * gb / .016f)) * cover);
                    float line = (d + 1.25f * dip) / (.72f * dip);  // fine bright line just inside the edge
                    float rim = (float)Math.Exp(-line * line);
                    float up = Math.Max(0, dir), down = Math.Max(0, -dir);
                    o = Over(o, 0xFFFFFF, (dark ? .62f : 1) * rim * (.30f + .70f * up * up + .50f * down * down * down) * cover);
                    float low = (q - .87f) / .085f;                 // light gathered at the lower right
                    o = Over(o, 0xFFFFFF, .30f * (float)Math.Exp(-low * low) * down * down * down * cover);
                    over[i] = o;
                }
        }

        // The colour of the water: a coarse field of 18 x 18 points, smoothed when drawn.
        const int Grid = 18;
        readonly int[] fieldR = new int[Grid * Grid], fieldG = new int[Grid * Grid], fieldB = new int[Grid * Grid];

        void Colors()
        {
            float surface = 1 - 2 * level, t = clock;
            int count = 0;
            foreach (var h in helpers)
            {
                if (count == MostHelpers + 1) break;
                float x, y;
                Direction(h, out x, out y);
                float turn = .55f * (float)Math.Sin(t * .45f + count * 1.9f), c = (float)Math.Cos(turn), s = (float)Math.Sin(turn);
                plumeX[count] = (x * c - y * s) * .55f;
                plumeY[count] = Math.Max((x * s + y * c) * .55f, Math.Min(surface + .24f, .72f));
                plumeW[count] = h.Share; plumeC[count] = h.Color;
                count++;
            }
            for (int j = 0; j < Grid; j++)
                for (int i = 0; i < Grid; i++)
                {
                    float x = (i + .5f) * 2 / Grid - 1, y = (j + .5f) * 2 / Grid - 1, q = x * x + y * y;
                    float w = .06f + own, sum = w;
                    float L = blue.L * w, A = blue.A * w, B = blue.B * w, strong = Chroma(blue) * w;
                    for (int n = 0; n < count; n++)
                    {
                        float dx = x - plumeX[n], dy = y - plumeY[n];
                        w = plumeW[n] * (.22f + 2.3f * (float)Math.Exp(-(dx * dx + dy * dy) / .46f));
                        Take(ref L, ref A, ref B, ref strong, ref sum, plumeC[n], w);
                    }
                    for (int n = 0; n < blots.Length; n++)
                    {
                        if (!blots[n].On) continue;
                        float age = blots[n].Age, wide = .03f + .10f * age, dx = x - blots[n].X, dy = y - blots[n].Y - .10f * age;
                        w = blots[n].Strength * 1.5f * (1 - age / 3.2f) * Math.Min(1, age * 8) * (float)Math.Exp(-(dx * dx + dy * dy) / wide);
                        Take(ref L, ref A, ref B, ref strong, ref sum, blots[n].Color, w);
                    }
                    if (green > 0)
                    {
                        float g = Smooth((green * 2.6f - (float)Math.Sqrt(x * x + (y - 1) * (y - 1))) / .55f);
                        w = g * sum * 40;
                        Take(ref L, ref A, ref B, ref strong, ref sum, leaf, w);
                    }
                    L /= sum; A /= sum; B /= sum; strong /= sum;
                    // Opposite colours would meet in grey. Keep the mixture as colourful as its parts.
                    float now = (float)Math.Sqrt(A * A + B * B) + 1e-4f, keep = 1 + .75f * (Math.Min(strong / now, 2.2f) - 1);
                    A *= keep; B *= keep;
                    // The water is bright, so that the dark digits are easy to read at every level. Only the green of the end is deep.
                    float sunny = Math.Max(0, B - .25f * A) / (now * keep + .02f);      // dark yellow would look dirty
                    float light = .775f - .045f * y - .15f * (1 - .75f * Math.Min(1, sunny)) * Smooth((y - .42f) / .6f) - .10f * q * q;
                    if (dark) light -= .20f;                // the digits are pale then
                    if (green > 0) light += (.70f - .07f * y - .10f * q * q - light) * green;
                    L = light + (L - .65f) * .25f;
                    L += caustic[j * Grid + i];
                    L += .034f * (float)(Math.Sin(3.1f * x + 1.7f * y + t * .8f) * Math.Sin(2.3f * y - 1.4f * x - t * .55f));
                    if (unknown > .01f)
                    {
                        float a = (float)Math.Atan2(y - .1f, x), rr = (float)Math.Log(q + .06f);
                        L += unknown * .062f * (float)Math.Sin(2 * a + 1.5f * rr - 1.5f * t) * Math.Min(1, q * 3);
                    }
                    float grey = 1 - .86f * calmness * (1 - green);
                    A *= grey; B *= grey;
                    int rgb = ToRgb(L, A, B), at = j * Grid + i;
                    fieldR[at] = rgb >> 16; fieldG[at] = rgb >> 8 & 255; fieldB[at] = rgb & 255;
                }
        }

        static readonly float[] caustic = MakeCaustic();
        static float[] MakeCaustic()
        {
            var c = new float[Grid * Grid];
            for (int j = 0; j < Grid; j++)
                for (int i = 0; i < Grid; i++)
                {
                    float gx = (i + .5f) * 2 / Grid - 1.20f, gy = (j + .5f) * 2 / Grid - 1.62f;
                    c[j * Grid + i] = .115f * (float)Math.Exp(-(gx * gx / .32f + gy * gy / .10f));
                }
            return c;
        }

        readonly float[] plumeX = new float[16], plumeY = new float[16], plumeW = new float[16];
        readonly Lab[] plumeC = new Lab[16];

        static float Chroma(Lab c) { return (float)Math.Sqrt(c.A * c.A + c.B * c.B); }

        static void Take(ref float L, ref float A, ref float B, ref float strong, ref float sum, Lab c, float w)
        {
            L += c.L * w; A += c.A * w; B += c.B * w; strong += Chroma(c) * w; sum += w;
        }

        /// Seen slightly from above, the surface is an ellipse: a far edge and a near edge, both with waves.
        void Surface(float r)
        {
            float l = 1 - 2 * level, half = (float)Math.Sqrt(Math.Max(0, 1 - l * l)), t = clock, inner = Math.Max(half - .02f, .001f);
            float lively = (.020f + .020f * Clamp((float)Math.Log10(1 + shown / 1e6) / 2, 0, 1)) * (1 - calmness) * Smooth(half * 2) * (Calm ? 0 : 1);
            float deep = .135f * half;
            for (int x = 0; x < Side; x++)
            {
                float u = (x + .5f - mid) / r;
                if (u < -1.1f || u > 1.1f) { front[x] = back[x] = int.MaxValue / 2; continue; }
                float k = u / inner, arc = (float)Math.Sqrt(Math.Max(0, 1 - k * k)) * deep;
                float at = Clamp((u + 1) / 2 * (Columns - 1), 0, Columns - 1.001f);
                int i = (int)at;
                float wave = rise[i] + (rise[i + 1] - rise[i]) * (at - i), plane = l + tilt.X * u;
                float f = plane + arc + wave + lively * (float)(Math.Sin(4.6f * u + 2.3f * t) + .55f * Math.Sin(8.3f * u - 1.7f * t + 1));
                float b = plane - arc + wave * .6f + lively * .9f * (float)(Math.Sin(4.1f * u - 1.9f * t + 2.2f) + .5f * Math.Sin(7.4f * u + 1.3f * t));
                if (b > f - .004f) b = f - .004f;
                front[x] = (int)((f * r + mid) * 256); back[x] = (int)((b * r + mid) * 256);
            }
        }

        void Water(float r)
        {
            float step = Grid / (2 * r);
            int glowDeep = (int)(9 * dip * 256), lineDeep = (int)(1.5f * dip * 256);
            for (int x = 0; x < Side; x++)
            {
                float gx = Clamp((x + .5f - mid + r) * step - .5f, 0, Grid - 1.001f);
                cell[x] = (int)gx; part[x] = (int)((gx - (int)gx) * 256);
            }
            for (int y = 0; y < Side; y++)
            {
                if (to[y] < 0) continue;
                float gy = Clamp((y + .5f - mid + r) * step - .5f, 0, Grid - 1.001f);
                int j = (int)gy, fy = (int)((gy - j) * 256), y256 = y * 256 + 256, row = y * Side, up = j * Grid, low = up + Grid;
                for (int i = 0; i < Grid; i++)
                {
                    lineR[i] = fieldR[up + i] * 256 + (fieldR[low + i] - fieldR[up + i]) * fy;
                    lineG[i] = fieldG[up + i] * 256 + (fieldG[low + i] - fieldG[up + i]) * fy;
                    lineB[i] = fieldB[up + i] * 256 + (fieldB[low + i] - fieldB[up + i]) * fy;
                }
                for (int x = from[y], end = to[y]; x <= end; x++)
                {
                    int db = y256 - back[x];
                    if (db <= 0) continue;
                    int m = tank[row + x];
                    if (m == 0) continue;
                    int i = cell[x], f = part[x];
                    int cr = lineR[i] * 256 + (lineR[i + 1] - lineR[i]) * f >> 16, cg = lineG[i] * 256 + (lineG[i + 1] - lineG[i]) * f >> 16, cb = lineB[i] * 256 + (lineB[i + 1] - lineB[i]) * f >> 16;
                    int df = y256 - front[x], below = df - 128;
                    // lighten: how much white; less in the dark. The surface itself is pale, the near edge has a bright line and a glow below it.
                    int lighten = 0, alpha = 250;
                    if (below < glowDeep)
                    {
                        if (df <= 0) { lighten = 104; alpha = 214; }
                        else
                        {
                            if (below < 0) below = 0;
                            lighten = (glowDeep - below) * 44 / glowDeep;
                            if (below < lineDeep) lighten += (lineDeep - below) * 78 / lineDeep;
                            if (df < 256) { lighten = 104 + ((lighten - 104) * df >> 8); alpha = 214 + (36 * df >> 8); }
                        }
                        if (dark) lighten = lighten * 5 >> 3;
                        cr += (255 - cr) * lighten >> 8; cg += (255 - cg) * lighten >> 8; cb += (255 - cb) * lighten >> 8;
                        if (db < 256) alpha = alpha * db >> 8;
                    }
                    if (m < 255) alpha = alpha * m / 255;
                    Px[row + x] = Lay(Px[row + x], cr, cg, cb, alpha);
                }
            }
        }

        readonly int[] lineR = new int[Grid], lineG = new int[Grid], lineB = new int[Grid];

        /// Falling drops, bubbles and the rings of light when a device joins.
        void Inside(float r, float size)
        {
            float d = dip * size;
            for (int i = 0; i < falling.Length; i++)
                if (falling[i].On)
                {
                    float fast = Clamp(falling[i].VY * .16f, 0, .45f);
                    Pearl(mid + falling[i].X * r, mid + falling[i].Y * r, falling[i].Size * d * (1 - fast * .35f), falling[i].Size * d * (1 + fast), falling[i].Rgb, 1, true);
                }
            for (int i = 0; i < bubbles.Length; i++)
                if (bubbles[i].On)
                {
                    float y = bubbles[i].Y, born = Clamp((.84f - y) * 6, 0, 1), x = bubbles[i].X * (1 - .25f * Math.Max(0, y)) + .025f * (float)Math.Sin(y * 9 + bubbles[i].Phase);
                    if (x * x + y * y < .85f) Pearl(mid + x * r, mid + y * r, bubbles[i].Size * d, bubbles[i].Size * d, 0xFFFFFF, .42f * born * (1 - green), false);
                }
            for (int i = 0; i < rings.Length; i++)
            {
                if (!rings[i].On) continue;
                float age = rings[i].Age / .8f, far = (1 - (1 - age) * (1 - age)) * 2.15f, wide = .10f + .16f * age, power = .85f * (1 - age) * (1 - age);
                int cr = 255 + ((rings[i].Rgb >> 16) - 255) / 2, cg = 255 + ((rings[i].Rgb >> 8 & 255) - 255) / 2, cb = 255 + ((rings[i].Rgb & 255) - 255) / 2;
                for (int y = 0; y < Side; y++)
                    for (int x = from[y]; x <= to[y]; x++)
                    {
                        int m = tank[y * Side + x];
                        if (m == 0) continue;
                        float dx = (x + .5f - mid) / r - rings[i].X, dy = (y + .5f - mid) / r - rings[i].Y;
                        float k = ((float)Math.Sqrt(dx * dx + dy * dy) - far) / wide;
                        if (k > 2 || k < -3) continue;
                        if (k < 0) k *= .6f;                // a longer tail behind the ring
                        int a = (int)(m * power * (float)Math.Exp(-k * k));
                        if (a > 0) Px[y * Side + x] = Lay(Px[y * Side + x], cr, cg, cb, a);
                    }
            }
        }

        /// A small drop (solid) or bubble (hollow).
        void Pearl(float cx, float cy, float rx, float ry, int rgb, float alpha, bool solid)
        {
            int x0 = Math.Max(0, (int)(cx - rx - 1)), x1 = Math.Min(Side - 1, (int)(cx + rx + 1)), y0 = Math.Max(0, (int)(cy - ry - 1)), y1 = Math.Min(Side - 1, (int)(cy + ry + 1));
            for (int y = y0; y <= y1; y++)
                for (int x = x0; x <= x1; x++)
                {
                    float u = (x + .5f - cx) / rx, v = (y + .5f - cy) / ry, q = (float)Math.Sqrt(u * u + v * v);
                    float cover = Clamp(.5f - (q - 1) * Math.Min(rx, ry), 0, 1) * alpha * (body[y * Side + x] / 255f);
                    if (cover <= 0) continue;
                    if (!solid) cover *= .35f + .65f * Math.Min(1, q * q);
                    float s = solid ? Clamp(.62f - .75f * (float)Math.Sqrt((u + .35f) * (u + .35f) + (v + .4f) * (v + .4f)), 0, .6f) : 0;
                    int c = s > 0 ? Mix(rgb, 0xFFFFFF, s) : rgb;
                    Px[y * Side + x] = Over(Px[y * Side + x], c, cover);
                }
        }

        void Light()
        {
            for (int y = 0; y < Side; y++)
                for (int i = y * Side + from[y], end = y * Side + to[y]; i <= end; i++)
                {
                    int o = over[i];
                    if (o != 0) Px[i] = LayReady(Px[i], o);
                }
        }

        /// The drops of the helpers and the liquid bridges that connect them with the ball.
        void Goo(float r, float size)
        {
            float d = dip * size;
            for (int n = 0; n < helpers.Count; n++)
            {
                var p = helpers[n];
                if (p.Age < 0 || p.Alpha <= .01f || p.Size.X <= .3f) continue;
                float dx, dy;
                Direction(p, out dx, out dy);
                float far = p.Far.X * d, own = p.Size.X * d, cx = mid + dx * far, cy = mid + dy * far;
                float soft = (1 + 5f * p.Bond) * d;
                // a drop inside the bridge makes it swell
                float at = 0, bead = 0, bx = 0, by = 0;
                if (p.Drop >= 0)
                {
                    float go = p.Drop * p.Drop * (3 - 2 * p.Drop);
                    at = far + (r * .84f - far) * go; bead = (2.2f + 1.5f * (float)Math.Sin(Math.PI * go)) * d;
                    bx = mid + dx * at; by = mid + dy * at;
                }
                float wide = own + Math.Max(soft * .6f, 8 * d) + 2;
                int x0 = Math.Max(0, (int)Math.Min(cx - wide, mid + dx * r * .74f - wide * .8f)), x1 = Math.Min(Side - 1, (int)Math.Max(cx + wide, mid + dx * r * .74f + wide * .8f) + 1);
                int y0 = Math.Max(0, (int)Math.Min(cy - wide, mid + dy * r * .74f - wide * .8f)), y1 = Math.Min(Side - 1, (int)Math.Max(cy + wide, mid + dy * r * .74f + wide * .8f) + 1);
                float reachOut = own + Math.Max(soft, 8 * d);
                int bright = Mix(p.Rgb, 0xFFFFFF, .42f), dim = Mix(p.Rgb, 0x001030, .20f);
                for (int y = y0; y <= y1; y++)
                    for (int x = x0; x <= x1; x++)
                    {
                        float px = x + .5f, py = y + .5f, ax = px - mid, ay = py - mid, ex = px - cx, ey = py - cy, square = ex * ex + ey * ey;
                        if (square > reachOut * reachOut && (bead <= 0 || Math.Abs(px - bx) > 14 * d || Math.Abs(py - by) > 14 * d)) continue;
                        float ball = (float)Math.Sqrt(ax * ax + ay * ay) - r, q = (float)Math.Sqrt(square), drop = q - own;
                        if (bead > 0)
                        {
                            float hx = px - bx, hy = py - by, b = (float)Math.Sqrt(hx * hx + hy * hy) - bead, m = Math.Max(4 * d - Math.Abs(b - drop), 0);
                            drop = Math.Min(b, drop) - m * m / (16 * d);
                        }
                        float mix = Math.Max(soft - Math.Abs(ball - drop), 0), all = Math.Min(ball, drop) - mix * mix / (4 * soft);
                        float cover = Clamp(.5f - all, 0, 1);
                        if (cover <= 0) continue;
                        // Outside the ball it is all liquid. Inside, the colour melts away around the bridge.
                        float inner = Clamp(1 - Math.Max(0, drop) / (8f * d), 0, 1);
                        inner = inner * inner * (3 - 2 * inner);
                        float solid = ball >= 0 ? 1 : 1 + (inner - 1) * Smooth(-ball / (3.2f * d));
                        if (drop > 0) solid *= Smooth((1 - drop / soft) * 1.6f);
                        if (solid <= .004f) continue;
                        float u = ex / own, v = ey / own, k = Math.Min(q / own, 1.3f);
                        float s = Clamp(.30f + .34f * (u * .5f + v * .75f) * Math.Min(1, k), 0, 1);     // glows from below, like a lit jelly
                        int c = Mix(p.Rgb, bright, s);
                        if (k > .6f) c = Mix(c, dim, Clamp((k - .6f) * 1.1f, 0, .5f) * (1 - .6f * Smooth((v + u * .5f) * 1.2f)));
                        float hx1 = u + .32f, hy1 = v + .40f, ha = hx1 * .81f - hy1 * .58f, hb = hx1 * .58f + hy1 * .81f;
                        float glint = ha * ha / .085f + hb * hb / .032f, shine = glint > 4 ? 0 : .92f * (float)Math.Exp(-glint);
                        if (shine > .02f) c = Mix(c, 0xFFFFFF, shine);
                        Px[y * Side + x] = Over(Px[y * Side + x], c, cover * solid * p.Alpha);
                    }
            }
        }

        // ---- text and signs

        sealed class Glyph { public int W, H, X, Y, Step; public int[] Sum; }
        static readonly Dictionary<char, Glyph> glyphs = LoadGlyphs();

        static Dictionary<char, Glyph> LoadGlyphs()
        {
            var all = new Dictionary<char, Glyph>();
            using (var packed = new DeflateStream(new MemoryStream(Convert.FromBase64String(Glyphs.Data)), CompressionMode.Decompress))
            using (var open = new MemoryStream())
            {
                packed.CopyTo(open);
                open.Position = 0;
                var r = new BinaryReader(open);
                while (open.Position < open.Length)
                {
                    char c = (char)r.ReadUInt16();
                    var g = new Glyph { W = r.ReadInt16(), H = r.ReadInt16(), X = r.ReadInt16(), Y = r.ReadInt16(), Step = r.ReadUInt16() };
                    // Sums of everything above and to the left: the mean of any rectangle is then four look-ups.
                    g.Sum = new int[(g.W + 1) * (g.H + 1)];
                    for (int y = 1; y <= g.H; y++)
                    {
                        int line = 0;
                        for (int x = 1; x <= g.W; x++) { line += r.ReadByte(); g.Sum[y * (g.W + 1) + x] = g.Sum[(y - 1) * (g.W + 1) + x] + line; }
                    }
                    all[c] = g;
                }
            }
            return all;
        }

        static float Sum(Glyph g, float x, float y)
        {
            if (x <= 0 || y <= 0) return 0;
            if (x > g.W) x = g.W;
            if (y > g.H) y = g.H;
            int i = (int)x, j = (int)y, w = g.W + 1, i2 = i < g.W ? i + 1 : i, j2 = j < g.H ? j + 1 : j;
            float fx = x - i, fy = y - j;
            float a = g.Sum[j * w + i], b = g.Sum[j * w + i2], c = g.Sum[j2 * w + i], d = g.Sum[j2 * w + i2];
            return a + (b - a) * fx + (c - a) * fy + (a - b - c + d) * fx * fy;
        }

        static float Width(string s, float size)
        {
            float w = 0;
            for (int i = 0; i < s.Length; i++) w += Step(s[i]);
            return (w - Tight * (s.Length - 1)) * size / Glyphs.Em;
        }

        const float Tight = Glyphs.Em * .025f;              // the letters stand a little closer than in running text

        static float Step(char c)
        {
            if (c == ' ') return Glyphs.Em * .16f;
            Glyph g;
            return glyphs.TryGetValue(c, out g) ? g.Step : 0;
        }

        /// Adds a centred line to the ink; y is the baseline.
        void Line(string s, float size, float y, float alpha)
        {
            if (s.Length == 0 || alpha <= .01f) return;
            float k = Glyphs.Em / size, x = mid - Width(s, size) / 2;
            for (int n = 0; n < s.Length; n++)
            {
                Glyph g;
                float step = Step(s[n]);
                if (glyphs.TryGetValue(s[n], out g))
                {
                    float left = x + (g.X + (step - g.Step) / 2) / k, top = y + g.Y / k;
                    int x0 = Math.Max(0, (int)left), x1 = Math.Min(Side - 1, (int)(left + g.W / k) + 1), y0 = Math.Max(0, (int)top), y1 = Math.Min(Side - 1, (int)(top + g.H / k) + 1);
                    for (int py = y0; py <= y1; py++)
                        for (int px = x0; px <= x1; px++)
                        {
                            float gx = (px - left) * k, gy = (py - top) * k;
                            float a = Sum(g, gx + k, gy + k) - Sum(g, gx, gy + k) - Sum(g, gx + k, gy) + Sum(g, gx, gy);
                            int v = (int)(a / (k * k) * alpha + .5f);
                            if (v <= 0) continue;
                            v += ink[py * Side + px];
                            ink[py * Side + px] = (byte)(v > 255 ? 255 : v);
                        }
                    inkX0 = Math.Min(inkX0, x0); inkX1 = Math.Max(inkX1, x1); inkY0 = Math.Min(inkY0, y0); inkY1 = Math.Max(inkY1, y1);
                }
                x += (step - Tight) / k;
            }
        }

        void Text(float r, float size, float alpha)
        {
            if (alpha <= .01f) return;
            float h = bigOver.Length > 0 ? Smooth(hover.X) : 0, plain = news.Paused ? 0 : 1;
            string key = r.ToString("0.0") + "|" + h.ToString("0.00") + "|" + plain + big + "|" + small + "|" + bigOver + "|" + smallOver;
            if (key != inkKey)
            {
                inkKey = key;
                if (inkX1 >= inkX0) for (int y = inkY0; y <= inkY1; y++) Array.Clear(ink, y * Side + inkX0, inkX1 - inkX0 + 1);
                inkX0 = inkY0 = Side; inkX1 = inkY1 = -1;
                // At rest the baselines lie on whole pixels, which keeps the digits crisp on ordinary screens.
                float d = dip * size, slide = 7 * d;
                bool rests = h == 0 || h == 1;
                float one = 6.0f * d, two = 17.4f * d;
                if (rests) { one = (float)Math.Round(one); two = (float)Math.Round(two); }
                Line(big, Fit(big, 25) * d, mid + one - slide * h, (1 - h) * plain);
                Line(small, 9.8f * d, mid + two - slide * h, (1 - h) * plain * .86f);
                bool alone = smallOver.Length == 0;
                Line(bigOver, Fit(bigOver, 23.5f) * d, mid + (alone ? one + 3 * d : one) + slide * (1 - h), h);
                Line(smallOver, 10.6f * d, mid + two + slide * (1 - h), h * .92f);
                Halo(Math.Max(1, (int)Math.Round(1.5f * d)));
            }
            // a soft light around the digits lifts them off the water
            int grown = haloWide, hx0 = Math.Max(0, inkX0 - grown), hx1 = Math.Min(Side - 1, inkX1 + grown), hy1 = Math.Min(Side - 1, inkY1 + grown);
            for (int y = Math.Max(0, inkY0 - grown); y <= hy1; y++)
                for (int x = hx0; x <= hx1; x++)
                {
                    int i = y * Side + x, a = halo[i];
                    if (a == 0) continue;
                    float wet = Clamp((y * 256 + 256 - back[x]) / 256f, 0, 1);
                    if (wet > 0) Px[i] = Over(Px[i], dark ? 0x06142C : 0xFFFFFF, a * alpha * wet * .55f / 255f * (body[i] / 255f));
                }
            for (int y = inkY0; y <= inkY1; y++)
                for (int x = inkX0; x <= inkX1; x++)
                {
                    int i = y * Side + x, a = ink[i];
                    if (a == 0) continue;
                    Px[i] = Ink(Px[i], a * alpha / 255f);
                }
        }

        int haloWide;
        int[] sums = new int[0];

        /// The ink, blurred twice with a square of the given reach.
        void Halo(int reach)
        {
            Array.Clear(halo, 0, halo.Length);
            haloWide = 2 * reach;
            if (inkX1 < inkX0) return;
            int x0 = Math.Max(0, inkX0 - haloWide), x1 = Math.Min(Side - 1, inkX1 + haloWide), y0 = Math.Max(0, inkY0 - haloWide), y1 = Math.Min(Side - 1, inkY1 + haloWide);
            int w = x1 - x0 + 1, h = y1 - y0 + 1, area = (2 * reach + 1) * (2 * reach + 1);
            if (sums.Length < (w + 1) * (h + 1)) sums = new int[(w + 1) * (h + 1)];
            for (int pass = 0; pass < 2; pass++)
            {
                var source = pass == 0 ? ink : halo;
                Array.Clear(sums, 0, w + 1);
                for (int y = 1; y <= h; y++) sums[y * (w + 1)] = 0;
                for (int y = 0; y < h; y++)
                    for (int x = 0, line = 0; x < w; x++)
                    {
                        line += source[(y + y0) * Side + x + x0];
                        sums[(y + 1) * (w + 1) + x + 1] = sums[y * (w + 1) + x + 1] + line;
                    }
                for (int y = 0; y < h; y++)
                    for (int x = 0; x < w; x++)
                    {
                        int a = Math.Max(0, x - reach), b = Math.Min(w, x + reach + 1), c = Math.Max(0, y - reach) * (w + 1), d = Math.Min(h, y + reach + 1) * (w + 1);
                        halo[(y + y0) * Side + x + x0] = (byte)((sums[d + b] - sums[d + a] - sums[c + b] + sums[c + a]) / area);
                    }
            }
        }

        float Fit(string s, float size)
        {
            float w = Width(s, size);
            return w > 59 ? size * 59 / w : size;
        }

        /// One colour for all signs, whatever the water does behind them.
        int Ink(int under, float a) { return Over(under, dark ? 0xF7FAFF : 0x10203F, a); }

        void PauseSign(float r, float alpha)
        {
            float d = r / Radius, x1 = 5.2f * d, tall = 7.5f * d, thick = 2.5f * d;
            for (int y = (int)(mid - 12 * d); y <= mid + 12 * d; y++)
                for (int x = (int)(mid - 10 * d); x <= mid + 10 * d; x++)
                {
                    float dx = Math.Abs(x + .5f - mid) - x1, dy = Math.Max(Math.Abs(y + .5f - mid) - tall, 0);
                    float cover = Clamp(.5f + thick - (float)Math.Sqrt(dx * dx + dy * dy), 0, 1);
                    if (cover > 0) Px[y * Side + x] = Ink(Px[y * Side + x], cover * alpha);
                }
        }

        void Check(float r, float part)
        {
            float d = r / Radius, thick = 2.7f * d;
            float ax = -13.5f * d, ay = .8f * d, bx = -4.2f * d, by = 10 * d, cx = 14 * d, cy = -10 * d;
            const float First = .34f;                       // share of the short stroke
            float p1 = Math.Min(1, part / First), p2 = Clamp((part - First) / (1 - First), 0, 1);
            float ex = ax + (bx - ax) * p1, ey = ay + (by - ay) * p1, fx = bx + (cx - bx) * p2, fy = by + (cy - by) * p2;
            for (int y = (int)(mid - 15 * d); y <= mid + 15 * d; y++)
                for (int x = (int)(mid - 19 * d); x <= mid + 19 * d; x++)
                {
                    float px = x + .5f - mid, py = y + .5f - mid, far = ToLine(px, py, ax, ay, ex, ey);
                    if (p2 > 0) far = Math.Min(far, ToLine(px, py, bx, by, fx, fy));
                    float cover = Clamp(.5f + thick - far, 0, 1), dark = Clamp(1 - (ToLine(px, py - 1.2f * d, ax, ay, ex, ey) - thick) / (3 * d), 0, 1);
                    if (cover > 0) Px[y * Side + x] = Over(Px[y * Side + x], 0xFFFFFF, cover * Math.Min(1, part * 8));
                }
        }

        static float ToLine(float px, float py, float ax, float ay, float bx, float by)
        {
            float dx = bx - ax, dy = by - ay, k = Clamp(((px - ax) * dx + (py - ay) * dy) / (dx * dx + dy * dy + 1e-6f), 0, 1);
            float x = px - ax - dx * k, y = py - ay - dy * k;
            return (float)Math.Sqrt(x * x + y * y);
        }

        // ---- arithmetic

        static float Clamp(float v, float lo, float hi) { return v < lo ? lo : v > hi ? hi : v; }
        static float Smooth(float v) { v = v < 0 ? 0 : v > 1 ? 1 : v; return v * v * (3 - 2 * v); }
        static void Ease(ref float v, float to, float h, float rate) { v += (to - v) * (1 - (float)Math.Exp(-h * rate)); }

        static int Mix(int a, int b, float k)
        {
            int w = (int)(k * 256);
            int r = (a >> 16) + (((b >> 16) - (a >> 16)) * w >> 8), g = (a >> 8 & 255) + (((b >> 8 & 255) - (a >> 8 & 255)) * w >> 8), l = (a & 255) + (((b & 255) - (a & 255)) * w >> 8);
            return r << 16 | g << 8 | l;
        }

        static int Pack(int r, int g, int b, float a)
        {
            return (int)(a * 255 + .5f) << 24 | (int)(r * a + .5f) << 16 | (int)(g * a + .5f) << 8 | (int)(b * a + .5f);
        }

        static int Over(int under, int rgb, float a) { return Lay(under, rgb >> 16, rgb >> 8 & 255, rgb & 255, (int)(a * 255 + .5f)); }

        /// Puts a colour with alpha 0..255 on a premultiplied pixel.
        static int Lay(int under, int r, int g, int b, int a)
        {
            if (a >= 255) return -16777216 | r << 16 | g << 8 | b;
            int rest = 255 - a, ua = (under >> 24 & 255) * rest + 255 * a, ur = (under >> 16 & 255) * rest + r * a, ug = (under >> 8 & 255) * rest + g * a, ub = (under & 255) * rest + b * a;
            return (ua * 257 + 32896 >> 16) << 24 | (ur * 257 + 32896 >> 16) << 16 | (ug * 257 + 32896 >> 16) << 8 | (ub * 257 + 32896 >> 16);
        }

        static int LayReady(int under, int top)
        {
            int rest = 255 - (top >> 24 & 255);
            int a = (top >> 24 & 255) + ((under >> 24 & 255) * rest * 257 + 32896 >> 16), r = (top >> 16 & 255) + ((under >> 16 & 255) * rest * 257 + 32896 >> 16);
            int g = (top >> 8 & 255) + ((under >> 8 & 255) * rest * 257 + 32896 >> 16), b = (top & 255) + ((under & 255) * rest * 257 + 32896 >> 16);
            return (a > 255 ? 255 : a) << 24 | (r > 255 ? 255 : r) << 16 | (g > 255 ? 255 : g) << 8 | (b > 255 ? 255 : b);
        }

        static readonly byte[] gamma = MakeGamma();
        static byte[] MakeGamma()
        {
            var t = new byte[4097];
            for (int i = 0; i <= 4096; i++)
            {
                double v = i / 4096.0;
                t[i] = (byte)Math.Round(255 * (v <= .0031308 ? 12.92 * v : 1.055 * Math.Pow(v, 1 / 2.4) - .055));
            }
            return t;
        }

        static Lab ToLab(int rgb)
        {
            double r = Open(rgb >> 16 & 255), g = Open(rgb >> 8 & 255), b = Open(rgb & 255);
            double l = Math.Pow(.4122214708 * r + .5363325363 * g + .0514459929 * b, 1 / 3.0), m = Math.Pow(.2119034982 * r + .6806995451 * g + .1073969566 * b, 1 / 3.0),
                   s = Math.Pow(.0883024619 * r + .2817188376 * g + .6299787005 * b, 1 / 3.0);
            return new Lab((float)(.2104542553 * l + .7936177850 * m - .0040720468 * s), (float)(1.9779984951 * l - 2.4285922050 * m + .4505937099 * s),
                           (float)(.0259040371 * l + .7827717662 * m - .8086757660 * s));
        }

        static double Open(int v) { double c = v / 255.0; return c <= .04045 ? c / 12.92 : Math.Pow((c + .055) / 1.055, 2.4); }

        static int ToRgb(float L, float A, float B)
        {
            float l = L + .3963377774f * A + .2158037573f * B, m = L - .1055613458f * A - .0638541728f * B, s = L - .0894841775f * A - 1.2914855480f * B;
            l = l * l * l; m = m * m * m; s = s * s * s;
            return Close(4.0767416621f * l - 3.3077115913f * m + .2309699292f * s) << 16 | Close(-1.2684380046f * l + 2.6097574011f * m - .3413193965f * s) << 8
                | Close(-.0041960863f * l - .7034186147f * m + 1.7076147010f * s);
        }

        static int Close(float v) { return gamma[v <= 0 ? 0 : v >= 1 ? 4096 : (int)(v * 4096 + .5f)]; }
    }
}
