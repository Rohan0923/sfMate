"""Draws sfMate's own logo (no school marks): a gold speech bubble with an 'sM' monogram, and an 'sfMate' wordmark."""
import sys
from PIL import Image, ImageDraw, ImageFilter, ImageFont

FONT, OUT = sys.argv[1], sys.argv[2]
BROWN, BROWN_DEEP = (62, 37, 27), (40, 23, 16)
GOLD, GOLD_LIGHT, CREAM = (178, 122, 63), (214, 160, 92), (250, 247, 242)

def font(size, weight=800):
    f = ImageFont.truetype(FONT, size)
    f.set_variation_by_axes([weight])
    return f

def gradient(size, top, bottom):
    g = Image.new("RGB", (1, size[1]))
    for y in range(size[1]):
        t = y / (size[1] - 1)
        g.putpixel((0, y), tuple(round(a + (b - a) * t) for a, b in zip(top, bottom)))
    return g.resize(size)

def bubble_mask(w, h, scale=4):
    """A rounded speech bubble with a tail at the bottom left, drawn large then shrunk for smooth edges."""
    m = Image.new("L", (w * scale, h * scale), 0)
    d = ImageDraw.Draw(m)
    W, H, S = w * scale, h * scale, scale
    body_h = int(H * 0.80)
    d.rounded_rectangle([0, 0, W, body_h], radius=int(body_h * 0.42), fill=255)
    d.polygon([(int(W * 0.20), body_h - 4 * S), (int(W * 0.44), body_h - 4 * S), (int(W * 0.12), H)], fill=255)
    return m.resize((w, h), Image.LANCZOS)

def draw_mark(size):
    """The bubble with 'sM' inside, on a transparent square."""
    img = Image.new("RGBA", (size, size), (0, 0, 0, 0))
    bw, bh = int(size * 0.86), int(size * 0.74)
    x0, y0 = (size - bw) // 2, int(size * 0.12)
    mask = bubble_mask(bw, bh)
    shadow = Image.new("RGBA", (size, size), (0, 0, 0, 0))
    shadow.paste((0, 0, 0, 90), (x0, y0 + size // 40), mask)
    img = Image.alpha_composite(img, shadow.filter(ImageFilter.GaussianBlur(size / 60)))
    fill = gradient((bw, bh), GOLD_LIGHT, GOLD).convert("RGBA")
    layer = Image.new("RGBA", (size, size), (0, 0, 0, 0))
    layer.paste(fill, (x0, y0), mask)
    img = Image.alpha_composite(img, layer)
    d = ImageDraw.Draw(img)
    f = font(int(bh * 0.62), 800)
    text = "sM"
    l, t, r, b = d.textbbox((0, 0), text, font=f)
    body_h = int(bh * 0.80)
    d.text((x0 + (bw - (r - l)) / 2 - l, y0 + (body_h - (b - t)) / 2 - t), text, font=f, fill=BROWN)
    return img

# App icon: 1024x1024, square, no transparency (iOS rounds the corners itself)
icon = gradient((1024, 1024), BROWN, BROWN_DEEP).convert("RGBA")
mark = draw_mark(760)
icon.alpha_composite(mark, ((1024 - 760) // 2, (1024 - 760) // 2 + 30))
icon.convert("RGB").save(f"{OUT}/icon-1024.png")

# Wordmark: the bubble mark + "sfMate" (gold "sf", brown "Mate"), transparent background, for headers and the website
H = 400
f = font(300, 800)
probe = ImageDraw.Draw(Image.new("RGBA", (10, 10)))
sf_w = probe.textlength("sf", font=f)
mate_w = probe.textlength("Mate", font=f)
mark_size = 330
GAP = 34   # room for the top of the italic "f" so it doesn't touch the "M"
W = int(mark_size + 40 + sf_w + GAP + mate_w + 60)
word = Image.new("RGBA", (W, H), (0, 0, 0, 0))
word.alpha_composite(draw_mark(mark_size), (0, (H - mark_size) // 2 + 10))
d = ImageDraw.Draw(word)
ascent, descent = f.getmetrics()
y = (H - (ascent + descent)) // 2 + 20
x = mark_size + 40
d.text((x, y), "sf", font=f, fill=GOLD)
d.text((x + sf_w + GAP, y), "Mate", font=f, fill=BROWN)
word = word.crop(word.getbbox())
word.save(f"{OUT}/wordmark.png")

# Previews: the wordmark on the site's cream background, and the icon with iOS-style rounded corners
prev = Image.new("RGBA", (word.width + 120, word.height + 120), CREAM + (255,))
prev.alpha_composite(word, (60, 60))
prev.convert("RGB").save(f"{OUT}/preview-wordmark-on-cream.png")
rounded = Image.new("L", (1024 * 4, 1024 * 4), 0)
ImageDraw.Draw(rounded).rounded_rectangle([0, 0, 1024 * 4, 1024 * 4], radius=225 * 4, fill=255)
r = Image.new("RGBA", (1024, 1024), (0, 0, 0, 0))
r.paste(Image.open(f"{OUT}/icon-1024.png"), (0, 0), rounded.resize((1024, 1024), Image.LANCZOS))
bg = Image.new("RGBA", (1184, 1184), (235, 235, 240, 255)); bg.alpha_composite(r, (80, 80))
bg.convert("RGB").save(f"{OUT}/preview-icon-rounded.png")
print("icon", Image.open(f"{OUT}/icon-1024.png").size, Image.open(f"{OUT}/icon-1024.png").mode, "| wordmark", word.size)
