"""Deleting an MD prep job from the page: confirm first, show the server's refusal, and reset the page on success."""

import json

from test_mdprep_a11y import JOB, MdPrepMock, _page, _prepared


class DeletingMock(MdPrepMock):
    """Adds DELETE /mdprep/jobs/{id}: 204, or the server's 409 `busy` refusal."""

    def __init__(self, refuse=False, **kw):
        super().__init__(**kw)
        self.refuse = refuse

    def respond(self, route):
        req = route.request
        if req.method == "DELETE" and req.url.split("?")[0].endswith(f"/api/mdprep/jobs/{JOB}"):
            self.calls.append(("DELETE", f"/mdprep/jobs/{JOB}"))
            if self.refuse:
                msg = "A simulation is running for this job. Stop it first, then delete the job."
                return route.fulfill(
                    status=409,
                    body=json.dumps({"detail": {"code": "busy", "message": msg}}),
                    headers={"content-type": "application/json"},
                )
            return route.fulfill(status=204, body="")
        return super().respond(route)


def _deletes(pg):
    return [c for c in pg.md.calls if c[0] == "DELETE"]


def test_delete_asks_first_and_cancel_keeps_the_job(make_page):
    pg = _page(make_page, mock=DeletingMock())
    _prepared(pg)
    pg.click("#delete-prep")
    pg.click("#cd-cancel")
    assert not _deletes(pg) and pg.is_visible("#results-panel") and "job=" in pg.url


def test_confirmed_delete_removes_the_job_and_resets_the_page(make_page):
    pg = _page(make_page, mock=DeletingMock())
    _prepared(pg)
    pg.click("#delete-prep")
    pg.click("#cd-ok")
    pg.wait_for_selector("#results-panel", state="hidden")
    assert len(_deletes(pg)) == 1
    assert pg.is_hidden("#run-panel") and "job=" not in pg.url
    assert "Job deleted" in pg.inner_text("#prep-msg")


def test_a_refusal_is_shown_and_the_job_stays(make_page):
    pg = _page(make_page, mock=DeletingMock(refuse=True))
    _prepared(pg)
    pg.click("#delete-prep")
    pg.click("#cd-ok")
    pg.wait_for_function("document.getElementById('prep-msg').textContent.includes('Stop it first')")
    assert pg.is_visible("#results-panel") and pg.is_visible("#delete-prep")
