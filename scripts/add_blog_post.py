"""Add or update one entry of web/blog/posts.json from a Medium URL, copying its card image into web/blog/img/."""

import argparse
import json
import re
import shutil
import sys
from datetime import date
from pathlib import Path
from urllib.parse import urlparse

BLOG = Path(__file__).resolve().parents[1] / "web" / "blog"
IMAGE_TYPES = {".jpg", ".jpeg", ".png", ".webp"}
MAX_IMAGE = 600 * 1024


def slug_of(url: str) -> str:
    u = urlparse(url)
    if u.scheme != "https" or u.hostname not in {"medium.com", "www.medium.com"} and not u.hostname.endswith(".medium.com"):
        raise SystemExit("url must be an https://medium.com/... post link")
    last = u.path.rstrip("/").rsplit("/", 1)[-1]
    slug = re.sub(r"-[0-9a-f]{10,14}$", "", last)
    if not re.fullmatch(r"[a-z0-9-]{3,120}", slug):
        raise SystemExit(f"cannot derive a slug from {last!r}")
    return slug


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("url")
    ap.add_argument("--title", required=True)
    ap.add_argument("--date", required=True, help="YYYY-MM-DD")
    ap.add_argument("--description", required=True)
    ap.add_argument("--point", action="append", default=[], help="one bullet under the description; repeatable")
    ap.add_argument("--image", type=Path, help="local .jpg/.png/.webp, at most 600 KB")
    a = ap.parse_args(argv)
    date.fromisoformat(a.date)
    slug = slug_of(a.url)
    posts_file = BLOG / "posts.json"
    posts = json.loads(posts_file.read_text()) if posts_file.exists() else []
    entry = next((p for p in posts if p["slug"] == slug), None) or {"slug": slug}
    entry.update(title=a.title, date=a.date, description=a.description, url=a.url)
    if a.point:
        entry["points"] = a.point
    if a.image:
        ext = a.image.suffix.lower()
        if ext not in IMAGE_TYPES or not a.image.is_file() or a.image.stat().st_size > MAX_IMAGE:
            raise SystemExit("image must be an existing .jpg, .png or .webp of at most 600 KB")
        (BLOG / "img").mkdir(parents=True, exist_ok=True)
        shutil.copy(a.image, BLOG / "img" / f"{slug}{ext}")
        entry["image"] = f"blog/img/{slug}{ext}"
    if entry not in posts:
        posts.append(entry)
    posts.sort(key=lambda p: p.get("date", ""), reverse=True)
    posts_file.write_text(json.dumps(posts, indent=2, ensure_ascii=False) + "\n")
    print(f"{slug}: {len(posts)} posts")
    return 0


if __name__ == "__main__":
    sys.exit(main())
