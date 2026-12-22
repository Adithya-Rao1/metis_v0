"""Blog page (web/blog.html) and scripts/add_blog_post.py: cards come from web/blog/posts.json, one entry per Medium post."""

import importlib.util
import json
import re
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[2]
POSTS = ROOT / "web" / "blog" / "posts.json"
spec = importlib.util.spec_from_file_location("add_blog_post", ROOT / "scripts" / "add_blog_post.py")
add_blog_post = importlib.util.module_from_spec(spec)
spec.loader.exec_module(add_blog_post)
URL = "https://medium.com/@someone/a-test-post-0123456789ab"


def test_every_entry_links_to_medium_and_its_image_exists():
    posts = json.loads(POSTS.read_text())
    assert posts and len({p["slug"] for p in posts}) == len(posts)
    for p in posts:
        assert re.fullmatch(r"https://medium\.com/@[\w.]+/[a-z0-9-]+-[0-9a-f]{12}", p["url"]), p["url"]
        assert p["title"].strip()
        if p.get("image"):
            assert (ROOT / "web" / p["image"]).is_file()


@pytest.fixture()
def blog(tmp_path, monkeypatch):
    monkeypatch.setattr(add_blog_post, "BLOG", tmp_path)
    return tmp_path


def _add(*extra, date="2026-02-01", title="Title"):
    return add_blog_post.main([URL, "--title", title, "--date", date, "--description", "About it", *extra])


def test_adding_a_post_writes_the_entry_and_copies_the_image(blog, tmp_path):
    img = tmp_path / "card.png"
    img.write_bytes(b"png")
    assert _add("--image", str(img)) == 0
    [p] = json.loads((blog / "posts.json").read_text())
    assert p == {"slug": "a-test-post", "title": "Title", "date": "2026-02-01", "description": "About it", "url": URL, "image": "blog/img/a-test-post.png"}
    assert (blog / "img" / "a-test-post.png").read_bytes() == b"png"


def test_adding_the_same_post_again_updates_it_and_newest_comes_first(blog):
    _add()
    _add(title="New title")
    add_blog_post.main(["https://medium.com/@someone/older-one-0123456789cd", "--title", "Older", "--date", "2025-01-01", "--description", "d"])
    posts = json.loads((blog / "posts.json").read_text())
    assert [p["title"] for p in posts] == ["New title", "Older"]


@pytest.mark.parametrize("url", ["http://medium.com/@a/x-post-0123456789ab", "https://example.com/@a/x-post-0123456789ab", "https://medium.com.evil.io/@a/x-post-0123456789ab"])
def test_only_https_medium_links_are_accepted(blog, url):
    with pytest.raises(SystemExit):
        add_blog_post.main([url, "--title", "t", "--date", "2026-01-01", "--description", "d"])


def test_the_cards_show_image_title_date_and_description(make_page, tmp_path):
    pg = make_page()
    posts = [{"slug": "one", "title": "First", "date": "2026-03-05", "description": "About the first", "url": URL, "image": "blog/img/one.png"},
             {"slug": "two", "title": "Second", "url": URL.replace("a-test", "b-test")}]
    pg.route("**/blog/posts.json", lambda r: r.fulfill(json=posts))
    pg.route("**/blog/img/one.png", lambda r: r.fulfill(status=200, content_type="image/svg+xml", body="<svg xmlns='http://www.w3.org/2000/svg' width='4' height='3'/>"))
    pg.goto(pg.base + "/blog.html")
    pg.wait_for_selector(".blog-card")
    cards = pg.locator(".blog-card")
    assert cards.count() == 2
    first = cards.nth(0)
    assert first.locator("h2 a").inner_text() == "First" and first.locator("h2 a").get_attribute("href") == URL
    assert first.locator("h2 a").get_attribute("target") == "_blank" and "noopener" in first.locator("h2 a").get_attribute("rel")
    assert first.locator("time").inner_text() == "Mar 5, 2026" and first.locator("p").inner_text() == "About the first"
    assert first.locator("img").count() == 1 and cards.nth(1).locator("img").count() == 0
    assert pg.errors == []
