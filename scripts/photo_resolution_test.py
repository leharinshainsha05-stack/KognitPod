#!/usr/bin/env python3
"""Which pendant camera do we need? Takes ONE real phone photo and shows what the AI can read when the same photo has only
the resolution of each candidate camera. Run it with your real keys in .env (the mock AI returns canned text).

    pip install pillow
    python scripts/photo_resolution_test.py board.jpg
    python scripts/photo_resolution_test.py page.jpg --kind textbook --out photo_test

How to take the test photo (this is what makes the result meaningful):
  * Sit in your real seat and use the phone's normal 1x camera (no zoom), held at chest height like the pendant would be.
  * Frame the whole board the way a pendant would see it. For a textbook, hold the page at normal reading distance.
  * Light as it really is in class (no flash).

Each variant is saved as a file so you can look at it, and its text is printed so you can compare what the AI could read.
"""
import argparse
import io
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from PIL import Image, ImageOps  # noqa: E402

from app.providers import get_llm  # noqa: E402
from app.providers.llm_models import BoardOut  # noqa: E402

# (label, max width, max height, centre-crop fraction). A crop simulates a narrower (telephoto) lens at the same sensor size.
VARIANTS = [
    ("A  OV2640 UXGA 1600x1200", 1600, 1200, 1.0),
    ("B  OV5640 QSXGA 2592x1944 (5 MP)", 2592, 1944, 1.0),
    ("C  OV2640 with a narrower lens (centre 60%)", 1600, 1200, 0.6),
    ("D  VGA 640x480 (worst case)", 640, 480, 1.0),
]


def make_variant(img: Image.Image, w: int, h: int, crop: float, quality: int = 80) -> bytes:
    im = img.copy()  # thumbnail() works in place: never shrink the original for the next variant
    if crop < 1.0:
        cw, ch = int(im.width * crop), int(im.height * crop)
        left, top = (im.width - cw) // 2, (im.height - ch) // 2
        im = im.crop((left, top, left + cw, top + ch))
    im.thumbnail((w, h), Image.LANCZOS)  # never enlarges: a phone photo smaller than the sensor stays as it is
    buf = io.BytesIO()
    im.convert("RGB").save(buf, "JPEG", quality=quality)
    return buf.getvalue()


def main() -> None:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("photo")
    ap.add_argument("--kind", default="whiteboard", help="whiteboard | slide | textbook | notes")
    ap.add_argument("--out", default="photo_test", help="folder for the variant files")
    args = ap.parse_args()

    img = ImageOps.exif_transpose(Image.open(args.photo))
    print(f"Original: {img.width}x{img.height}\n")
    out = Path(args.out)
    out.mkdir(exist_ok=True)
    llm = get_llm()
    for label, w, h, crop in VARIANTS:
        data = make_variant(img, w, h, crop)
        name = out / (label.split("  ")[0] + ".jpg")
        name.write_bytes(data)
        actual = Image.open(io.BytesIO(data)).size
        print("=" * 78)
        print(f"{label}   -> {actual[0]}x{actual[1]}, {len(data) // 1024} KB   ({name})")
        try:
            res = llm.run("board", {"subject": None, "kind_hint": args.kind}, BoardOut, images=[(data, "image/jpeg")])
            text = res.text.strip()
            print(f"AI read {len(text)} characters:\n{text[:900] or '(nothing)'}")
        except Exception as e:  # noqa: BLE001: a script, show the reason and carry on
            print(f"AI call failed: {e}")
    print("\nCompare the variants. The cheapest camera whose text you are happy with is the one to choose.")


if __name__ == "__main__":
    main()