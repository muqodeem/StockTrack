"""Draw a sample paper bin card for the demo, with one arithmetic slip on purpose.

python scripts/make_sample_bincard.py  ->  frontend/public/sample-bincard.png
"""
from datetime import date, timedelta
from pathlib import Path
import random

from PIL import Image, ImageDraw, ImageFilter, ImageFont

OUT = Path(__file__).resolve().parents[1] / "frontend" / "public" / "sample-bincard.png"
rng = random.Random(3)


def font(size: int, hand: bool = False):
    names = ["segoepr.ttf", "comic.ttf", "Inkfree.ttf"] if hand else ["arialbd.ttf", "DejaVuSans-Bold.ttf"]
    for n in names:
        try:
            return ImageFont.truetype(n, size)
        except OSError:
            continue
    return ImageFont.load_default()


def main() -> None:
    w, h = 1100, 820
    img = Image.new("RGB", (w, h), (246, 240, 222))
    d = ImageDraw.Draw(img)
    title, head, hand = font(34), font(22), font(30, hand=True)
    d.text((40, 30), "STORE BIN CARD", font=title, fill=(40, 40, 60))
    d.text((40, 85), "Item:", font=head, fill=(40, 40, 60))
    d.text((120, 76), "Amoxicillin 500mg caps", font=hand, fill=(20, 40, 120))
    d.text((640, 85), "Unit: caps", font=head, fill=(40, 40, 60))
    cols = [40, 230, 420, 590, 760, 1060]
    labels = ["Date", "From / To", "Received", "Issued", "Balance"]
    y0, row_h = 150, 72
    for x, lab in zip(cols, labels):
        d.text((x + 10, y0 + 18), lab, font=head, fill=(40, 40, 60))
    for i in range(9):
        d.line([(40, y0 + i * row_h), (1060, y0 + i * row_h)], fill=(120, 120, 140), width=2)
    for x in cols:
        d.line([(x, y0), (x, y0 + 8 * row_h)], fill=(120, 120, 140), width=2)

    today = date.today()
    rows = [  # date, note, received, issued, balance (the 4th balance is wrong on purpose: should be 360)
        (today - timedelta(days=6), "Bal b/f", "", "", "420"),
        (today - timedelta(days=5), "OPD", "", "60", "360"),
        (today - timedelta(days=4), "CMS delivery", "200", "", "560"),
        (today - timedelta(days=3), "Paeds", "", "200", "380"),
        (today - timedelta(days=2), "OPD", "", "45", "335"),
        (today - timedelta(days=1), "Ward B", "", "30", "305"),
    ]
    for i, (dt, note, rec, iss, bal) in enumerate(rows, start=1):
        y = y0 + i * row_h + 14 + rng.randint(-4, 4)
        for x, txt in zip(cols, [dt.strftime("%d/%m"), note, rec, iss, bal]):
            d.text((x + 14 + rng.randint(-3, 3), y), txt, font=hand, fill=(20, 40, 120))
    img = img.rotate(-1.2, expand=False, fillcolor=(230, 225, 210)).filter(ImageFilter.GaussianBlur(0.6))
    OUT.parent.mkdir(parents=True, exist_ok=True)
    img.save(OUT)
    print(OUT)


if __name__ == "__main__":
    main()
