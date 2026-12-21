"""Admin dashboard page against the MOCK API: tiles, signup bars, tables, filter, CSV escaping, the 404 state and accessibility."""

import datetime as dt
from pathlib import Path

from a11y import audit, axe_audit
from mockapi import MockApi

OVERVIEW = {
    "accounts_total": 1234,
    "accounts_verified": 1100,
    "accounts_by_tier": {"free": 1000, "edu": 200, "paid": 34},
    "signups_by_day": [
        {"day": (dt.date(2026, 1, 1) + dt.timedelta(days=i)).isoformat(), "count": i % 5} for i in range(30)
    ],
    "active_users_7d": 80,
    "active_users_30d": 300,
    "projects_total": 410,
    "compounds_total": 2200,
    "predictions_total": 9100,
    "predictions_by_endpoint": {"logd": 6000, "ames": 3100},
    "jobs_by_kind_state_30d": [
        {"kind": "predict", "state": "failed", "count": 2},
        {"kind": "predict", "state": "succeeded", "count": 40},
    ],
}
NASTY = '=HYPERLINK("x")@example.org'
USERS = {
    "users": [
        {
            "email": "ann@example.org",
            "joined_at": "2026-01-02T10:00:00Z",
            "email_verified": True,
            "tier": "free",
            "projects": 2,
            "compounds": 5,
            "predictions": 9,
            "last_active": "2026-01-05T08:00:00Z",
        },
        {
            "email": "bob@example.edu",
            "joined_at": "2026-01-01T10:00:00Z",
            "email_verified": False,
            "tier": "edu",
            "projects": 0,
            "compounds": 0,
            "predictions": 0,
            "last_active": None,
        },
        {
            "email": NASTY,
            "joined_at": "2026-01-03T10:00:00Z",
            "email_verified": True,
            "tier": "paid",
            "projects": 1,
            "compounds": 1,
            "predictions": 1,
            "last_active": None,
        },
        {
            "email": 'q"uote@example.org',
            "joined_at": "2026-01-04T10:00:00Z",
            "email_verified": True,
            "tier": "free",
            "projects": 1,
            "compounds": 1,
            "predictions": 1,
            "last_active": None,
        },
    ]
}


def open_page(make_page, status=200):
    api = MockApi()
    api.overrides[("GET", r"/admin/overview")] = (
        status,
        OVERVIEW if status == 200 else {"detail": "Not Found"},
        {},
    )
    api.overrides[("GET", r"/admin/users")] = (
        status,
        USERS if status == 200 else {"detail": "Not Found"},
        {},
    )
    pg = make_page(1280, 900, api=api)
    pg.goto(pg.base + "/admin.html")
    pg.wait_for_selector("#ad-view:not([hidden]), [data-state=empty]")
    return pg


def test_tiles_show_the_overview_numbers(make_page):
    pg = open_page(make_page)
    tiles = dict(
        zip(
            pg.locator(".ad-tile dt").all_inner_texts(),
            pg.locator(".ad-tile dd").all_inner_texts(),
            strict=True,
        )
    )
    assert tiles == {
        "Accounts": "1,234",
        "Verified": "1,100",
        "Active 7 days": "80",
        "Active 30 days": "300",
        "Projects": "410",
        "Compounds": "2,200",
        "Predictions": "9,100",
    }
    assert pg.title() == "Admin | Metis"


def test_signup_chart_has_one_bar_per_day(make_page):
    pg = open_page(make_page)
    assert pg.locator(".ad-bar").count() == 30
    assert pg.get_attribute(".ad-bar >> nth=4", "title") == "2026-01-05: 4"


def test_summary_tables(make_page):
    pg = open_page(make_page)
    assert pg.locator("table[aria-label='Accounts by tier'] tbody tr").all_inner_texts() == [
        "free\t1,000",
        "edu\t200",
        "paid\t34",
    ]
    assert pg.locator("table[aria-label='Predictions by model'] tbody tr").all_inner_texts() == [
        "logd\t6,000",
        "ames\t3,100",
    ]
    assert pg.locator("table[aria-label='Jobs, last 30 days'] tbody tr").count() == 2


def test_accounts_table_and_filter(make_page):
    pg = open_page(make_page)
    rows = pg.locator("table[aria-label=Accounts] tbody tr")
    assert rows.count() == 4
    assert rows.nth(1).inner_text().split("\t") == [
        "bob@example.edu",
        "2026-01-01",
        "No",
        "edu",
        "0",
        "0",
        "0",
        "None",
    ]
    pg.fill("#ad-filter", "EXAMPLE.EDU")
    assert rows.count() == 1 and pg.inner_text("#ad-count") == "1 of 4"


def test_csv_escapes_formulas_and_quotes(make_page):
    pg = open_page(make_page)
    with pg.expect_download() as dl:
        pg.click("#ad-csv")
    assert dl.value.suggested_filename == "metis_admin_accounts.csv"
    lines = Path(dl.value.path()).read_bytes().decode().split("\r\n")
    assert (
        lines[0]
        == '"email","joined_at","email_verified","tier","projects","compounds","predictions","last_active"'
    )
    assert any(ln.startswith('"\'=HYPERLINK(""x"")@example.org",') for ln in lines)
    assert any(ln.startswith('"q""uote@example.org",') for ln in lines)
    assert len(lines) == 6 and lines[-1] == ""


def test_not_found_shows_only_the_state_box(make_page):
    pg = open_page(make_page, status=404)
    assert pg.inner_text("main").strip() == "Not found."
    assert pg.locator("#ad-view").is_hidden()


def test_accessibility_and_mobile_layout(make_page):
    pg = open_page(make_page)
    assert audit(pg) == []
    assert axe_audit(pg) == []
    pg.set_viewport_size({"width": 375, "height": 800})
    assert pg.evaluate("document.documentElement.scrollWidth <= window.innerWidth")
    assert pg.errors == []


def test_page_runs_under_the_real_content_security_policy(make_hpage):
    pg = open_page(make_hpage)
    assert pg.locator(".ad-tile").count() == 7 and pg.locator(".ad-bar").count() == 30
    assert pg.errors == []
