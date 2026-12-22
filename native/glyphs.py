"""Makes Glyphs.cs: the few characters the floating ball needs, as large grey-scale pictures of the two fonts.

GDI+ cannot pick a weight of a variable font, and the ball should not depend on files next to the DLL.
Run it again only when the characters or the weight change (needs Pillow): python native/glyphs.py
"""
import base64
import os
import struct
import zlib

from PIL import Image, ImageDraw, ImageFont

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
EM = 120                    # pixels per font size; the ball never draws larger than about 70
PAD = 2


def font(name, weight):
    f = ImageFont.truetype(os.path.join(ROOT, "app", "ui", "fonts", name), EM)
    f.set_variation_by_axes([weight])
    return f


LATIN, CHINESE = font("Inter.woff2", 640), font("SourceHanSansCN-VF.otf.woff2", 600)
data = b""
for face, characters in ((LATIN, "0123456789.%KMGBTsminhd/"), (CHINESE, "分钟秒小时天")):
    for c in characters:
        # Drawn from the baseline, so that all of them share one line.
        x0, y0, x1, y1 = (int(v) for v in face.getbbox(c, anchor="ls"))
        w, h = x1 - x0 + 2 * PAD, y1 - y0 + 2 * PAD
        im = Image.new("L", (w, h))
        ImageDraw.Draw(im).text((PAD - x0, PAD - y0), c, fill=255, font=face, anchor="ls")
        data += struct.pack("<HhhhhH", ord(c), w, h, x0 - PAD, y0 - PAD, round(face.getlength(c))) + im.tobytes()
packed = base64.b64encode(zlib.compress(data, 9)[2:-4]).decode()        # bare deflate, as .NET reads it
lines = [packed[i:i + 150] for i in range(0, len(packed), 150)]
with open(os.path.join(ROOT, "native", "Glyphs.cs"), "w", encoding="utf-8", newline="\n") as out:
    out.write("// Made by glyphs.py from Inter and Source Han Sans (SIL Open Font License). Do not edit.\n"
              "namespace PinDown\n{\n    static class Glyphs\n    {\n"
              f"        public const int Em = {EM};\n        public const string Data =\n")
    out.write(" +\n".join(f'            "{x}"' for x in lines) + ";\n    }\n}\n")
print(len(data), "bytes,", len(packed), "packed")
