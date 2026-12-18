"""Preview QA web findings W1/W2 (no Lead Studio in shared code), W4, W5, W6, W7, W9, W11, W12."""
import re
from pathlib import Path

import pytest
from mockapi import MockApi

ROOT = Path(__file__).resolve().parents[2]
WEB = ROOT / "web"
NOTICES = (WEB / "js" / "notices.js").read_text()
BETA = re.search(r'BETA_NOTICE = "([^"]+)"', NOTICES).group(1)
PREDICTION = re.search(r'PREDICTION_NOTICE = "([^"]+)"', NOTICES).group(1)
LEAD = re.compile(r"\blead[/_ ]|lead_studio|leadStudio|LEAD_HREF|Lead Studio|/lead\b", re.I)


# ---------------- W1/W2: Lead Studio is absent from the shared files ----------------
def _shared_files():
    out = [p for p in (WEB / "js").glob("*.js")] + list(WEB.glob("*.html")) + list((WEB / "legal").glob("*.html")) + list((WEB / "css").glob("*.css"))
    return out + [WEB / "_headers", WEB / "README.md"]


def test_shared_web_files_do_not_mention_lead_studio():
    hits = {p.relative_to(WEB).as_posix(): LEAD.findall(p.read_text()) for p in _shared_files() if LEAD.search(p.read_text())}
    assert hits == {}


def test_lead_source_is_kept_and_still_excluded_from_the_build():
    assert (WEB / "lead" / "index.html").exists()
    assert "--exclude='./lead'" in (ROOT / "scripts" / "build_web.sh").read_text()


def test_nav_has_no_lead_link_even_when_the_server_says_lead_is_on(make_page):
    pg = make_page(1280, 800, api=MockApi(lead_studio=True))
    pg.goto(pg.base + "/app.html")
    pg.wait_for_selector("nav.nav a")
    pg.wait_for_load_state("networkidle")
    assert [a.strip() for a in pg.locator("nav.nav a").all_inner_texts()] == ["Projects", "Models", "Docking prep", "MD prep", "Account"]
    assert "lead" not in pg.inner_html("nav.nav").lower()
    # the nav reads /config only for optional pages (QSAR, shown only on qsar: true); it never reads lead_studio
    assert "lead_studio" not in (ROOT / "web" / "js" / "chrome.js").read_text()


def test_post_login_next_refuses_lead_pages(make_page):
    pg = make_page(1280, 800)
    pg.goto(pg.base + "/auth.html")
    got = pg.evaluate("import('/js/api.js').then(m => ['lead/index.html', 'lead/x.html', 'app.html', 'account.html'].map(m.safeNext))")
    assert got == ["app.html", "app.html", "app.html", "account.html"]


# ---------------- W4: honest sign-up wording ----------------
def test_signup_page_says_invite_only_with_a_selectable_contact_above_the_form(make_page):
    pg = make_page(1280, 800, api=MockApi(signed_in=False))
    pg.goto(pg.base + "/auth.html")
    box = pg.locator("[data-testid=invite-only]")
    assert "invite-only" in box.inner_text() and "adithya_rao@outlook.com" in box.inner_text()
    assert pg.locator("#contact-mail").get_attribute("href") == "mailto:adithya_rao@outlook.com"
    assert box.bounding_box()["y"] < pg.locator("#signup").bounding_box()["y"]


# ---------------- W5: beta banner and legal footer on every page ----------------
@pytest.mark.parametrize("path,up", [("index.html", ""), ("auth.html", ""), ("legal/terms.html", "../"), ("legal/privacy.html", "../"), ("legal/disclaimer.html", "../")])
def test_beta_banner_and_legal_footer_on_pages_without_the_app_bar(make_page, path, up):
    pg = make_page(1280, 800, api=MockApi(signed_in=False))
    pg.goto(pg.base + "/" + path)
    pg.wait_for_selector("[data-testid=beta-notice]")
    assert pg.inner_text("[data-testid=beta-notice]").strip() == BETA
    assert pg.locator("[data-testid=beta-notice]").is_visible() and pg.locator("footer.site-foot").is_visible()
    hrefs = pg.eval_on_selector_all("footer.site-foot a", "els => els.map(a => new URL(a.href).pathname)")
    assert hrefs == ["/legal/disclaimer.html", "/legal/terms.html", "/legal/privacy.html"]
    assert pg.locator("[data-testid=beta-notice]").count() == 1 and pg.locator("footer.site-foot").count() == 1
    if path != "index.html":  # the home page shows the links; the full paragraph lives on the disclaimer page
        assert "estimates" in pg.inner_text("footer.site-foot")


def test_home_banner_does_not_cover_the_logo_or_the_button(make_page):
    pg = make_page(1440, 900)
    pg.goto(pg.base + "/index.html")
    pg.wait_for_selector("[data-testid=beta-notice]")
    ban, logo, cta, foot = (pg.locator(s).bounding_box() for s in ("[data-testid=beta-notice]", ".logo", "#cta", "footer.site-foot"))
    assert logo["y"] >= ban["y"] + ban["height"] and cta["y"] + cta["height"] <= foot["y"]


# ---------------- W6: prediction notice on docking prep and MD prep ----------------
@pytest.mark.parametrize("path", ["docking.html", "mdprep.html"])
def test_prediction_notice_on_docking_and_md_prep(make_page, path):
    pg = make_page(1280, 800)
    pg.goto(pg.base + "/" + path)
    pg.wait_for_selector("[data-testid=prediction-notice]")
    assert pg.inner_text("[data-testid=prediction-notice]").strip() == PREDICTION
    assert pg.locator("main [data-testid=prediction-notice]").count() == 1


# ---------------- W7: privacy page drafts ----------------
def test_privacy_page_covers_md_rcsb_cookies_audit_and_invite_list_as_drafts():
    html = (WEB / "legal" / "privacy.html").read_text()
    for needle in ("14 days", "RCSB", "cookie", "10 hours", "Audit log", "Invite list"):
        assert needle in html, needle
    assert html.count("draft, pending counsel review") >= 5
    assert "[TBD]" in html  # placeholders for counsel are untouched


# ---------------- W9: confirm password ----------------
def test_verify_and_reset_refuse_mismatched_passwords_without_a_request(make_page):
    api = MockApi(signed_in=False)
    api.overrides[("POST", "/auth/reset")] = (200, {"status": "password_reset"}, {})
    pg = make_page(1280, 800, api=api)
    pg.goto(pg.base + "/auth.html?verify=" + "t" * 40)
    pg.fill("#vf-pass", "the password I chose")
    pg.fill("#vf-pass2", "the password I chos")
    pg.click("#verify-submit")
    assert "do not match" in pg.inner_text("#verify-msg")
    assert pg.get_attribute("#vf-pass2", "aria-invalid") == "true" and pg.evaluate("document.activeElement.id") == "vf-pass2"
    assert not [c for c in api.calls if c[1] == "/auth/verify"]
    pg.goto(pg.base + "/auth.html?reset=" + "r" * 40)
    pg.fill("#rp-pass", "a brand new passphrase")
    pg.fill("#rp-pass2", "a brand new passphrasX")
    pg.click("#reset button[type=submit]")
    assert "do not match" in pg.inner_text("#reset-msg") and pg.evaluate("document.activeElement.id") == "rp-pass2"
    assert not [c for c in api.calls if c[1] == "/auth/reset"]
    pg.fill("#rp-pass2", "a brand new passphrase")
    pg.click("#reset button[type=submit]")
    pg.wait_for_function("() => document.getElementById('reset-msg').textContent.includes('Password changed')")
    assert [c for c in api.calls if c[1] == "/auth/reset"][0][2]["password"] == "a brand new passphrase"
    assert pg.get_attribute("#rp-pass2", "aria-invalid") is None


# ---------------- W11: auth form accessibility ----------------
def test_login_error_is_an_alert_and_takes_focus(make_page):
    api = MockApi(signed_in=False)
    api.overrides[("POST", "/auth/login")] = (401, {"detail": "invalid_credentials"}, {})
    pg = make_page(1280, 800, api=api)
    pg.goto(pg.base + "/auth.html")
    pg.click("#tab-login")
    pg.fill("#li-email", "a@example.org")
    pg.fill("#li-pass", "wrong password here")
    pg.click("#login-submit")
    pg.wait_for_function("() => document.getElementById('login-msg').dataset.kind === 'error'")
    assert pg.get_attribute("#login-msg", "role") == "alert" and pg.get_attribute("#login-msg", "aria-live") == "assertive"
    assert pg.evaluate("document.activeElement.id") == "login-msg"
    assert pg.is_enabled("#login-submit") and pg.inner_text("#login-submit") == "Log in"


def test_field_error_sets_aria_invalid_describedby_and_focus(make_page):
    api = MockApi(signed_in=False)
    api.overrides[("POST", "/auth/register")] = (422, {"detail": [{"loc": ["body", "password"], "msg": "Password is too easy to guess", "type": "x"}]}, {})
    pg = make_page(1280, 800, api=api)
    pg.goto(pg.base + "/auth.html")
    pg.wait_for_function("() => document.getElementById('terms-version').textContent.includes('2026-01')")
    pg.fill("#su-email", "new@example.org")
    pg.fill("#su-pass", "password1234")
    pg.check("#accept")
    pg.click("#signup-submit")
    pg.wait_for_selector("#signup .field-error")
    assert pg.get_attribute("#su-pass", "aria-invalid") == "true"
    err_id = pg.get_attribute("#signup .field-error", "id")
    assert err_id in pg.get_attribute("#su-pass", "aria-describedby").split()
    assert pg.evaluate("document.activeElement.id") == "su-pass"
    pg.fill("#su-pass", "a different long passphrase")
    api.overrides.clear()
    pg.click("#signup-submit")
    pg.wait_for_function("() => document.getElementById('signup-msg').textContent.includes('invite list')")
    assert pg.get_attribute("#su-pass", "aria-invalid") is None and pg.get_attribute("#su-pass", "aria-describedby") is None


def test_disabled_buttons_explain_themselves(make_page):
    pg = make_page(1280, 800, api=MockApi(signed_in=False))
    pg.goto(pg.base + "/auth.html")
    pg.wait_for_function("() => document.getElementById('terms-version').textContent.includes('2026-01')")
    assert pg.is_disabled("#signup-submit") and pg.is_visible("#signup-hint") and "tick the box" in pg.inner_text("#signup-hint")
    assert pg.get_attribute("#signup-submit", "aria-describedby") == "signup-hint"
    assert pg.evaluate("getComputedStyle(document.getElementById('signup-submit')).borderStyle") == "dashed"
    pg.check("#accept")
    assert pg.is_enabled("#signup-submit") and not pg.is_visible("#signup-hint")


def test_empty_verify_password_marks_the_field_and_focuses_it(make_page):
    pg = make_page(1280, 800, api=MockApi(signed_in=False))
    pg.goto(pg.base + "/auth.html?verify=" + "t" * 40)
    pg.click("#verify-submit")
    assert pg.get_attribute("#vf-pass", "aria-invalid") == "true" and pg.evaluate("document.activeElement.id") == "vf-pass"
    assert pg.get_attribute("#verify-msg", "role") == "alert"


def test_build_leaves_out_the_developer_readme(tmp_path):
    import subprocess

    out = tmp_path / "web"
    subprocess.run([str(ROOT / "scripts" / "build_web.sh"), str(out)], check=True, capture_output=True)  # noqa: S603 - fixed in-repo script
    assert (out / "index.html").exists() and not (out / "README.md").exists()


def test_every_page_links_the_favicon():
    pages = sorted(WEB.glob("*.html")) + sorted((WEB / "legal").glob("*.html"))
    assert pages
    for page in pages:
        prefix = "../" if page.parent.name == "legal" else ""
        assert f'<link rel="icon" href="{prefix}assets/benzene.svg"' in page.read_text(), page.name


def test_md_prep_defaults_to_file_upload_while_pdb_fetch_is_off():
    html = (WEB / "mdprep.html").read_text()
    assert 'id="src-up" type="radio" name="src" value="upload" checked' in html
    assert 'id="src-pdb" type="radio" name="src" value="pdb" checked' not in html
    assert 'id="up" type="file" accept=".cif,.pdb,.ent" disabled' not in html
    assert 'placeholder="1M17" autocomplete="off" disabled' in html
