"""Contact page: a signed-out visitor fills the form and it posts to /contact."""
from mockapi import MockApi


def test_contact_form_posts_the_message(make_page):
    api = MockApi(signed_in=False)
    pg = make_page(1280, 800, api=api)
    pg.goto(pg.base + "/contact.html")
    assert pg.locator("a[href='mailto:adithya@metis-bio.com']").count() == 1
    pg.fill("#ct-name", "Ada Lovelace")
    pg.fill("#ct-email", "ada@example.org")
    pg.fill("#ct-subject", "Pilot")
    pg.fill("#ct-message", "We would like to try Metis.")
    pg.click("#ct-send")
    pg.wait_for_function("document.getElementById('ct-msg').textContent.startsWith('Message sent')")
    sent = [c for c in api.calls if c[1] == "/contact"]
    assert sent and sent[0][2]["email"] == "ada@example.org" and sent[0][2]["website"] == ""
    assert pg.input_value("#ct-name") == ""


def test_contact_form_checks_fields_before_sending(make_page):
    api = MockApi(signed_in=False)
    pg = make_page(1280, 800, api=api)
    pg.goto(pg.base + "/contact.html")
    pg.fill("#ct-email", "nope")
    pg.click("#ct-send")
    assert "Fill in" in pg.inner_text("#ct-msg")
    assert not [c for c in api.calls if c[1] == "/contact"]


def test_home_contact_buttons_lead_to_the_contact_page(make_page):
    pg = make_page(1280, 800)
    pg.goto(pg.base + "/index.html")
    hrefs = pg.eval_on_selector_all("a", "els => els.map(a => a.getAttribute('href'))")
    assert "#contact" not in hrefs and hrefs.count("contact.html") >= 3
