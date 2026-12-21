"""Migration 0010: the admin functions are callable by the app role only, return counts and account facts, and leave RLS intact."""

import psycopg
import pytest

FUNCTIONS = ("admin_overview()", "admin_users()")


def add_user(su, email, deleted=False):
    return su.execute(
        "INSERT INTO app_user (email_lower, password_hash, email_verified_at, deleted_at) "
        "VALUES (%s, %s, now(), CASE WHEN %s THEN now() END) RETURNING id",
        (email, "$2b$12$" + "a" * 53, deleted),
    ).fetchone()[0]


def add_project(su, owner, name):
    return su.execute(
        "INSERT INTO project (owner_id, name) VALUES (%s, %s) RETURNING id", (owner, name)
    ).fetchone()[0]


@pytest.mark.parametrize("fn", FUNCTIONS)
def test_app_role_can_execute(app, su, fn):
    uid = add_user(su, "a@example.org")
    assert app.as_user(uid).execute(f"SELECT * FROM {fn}").fetchall() is not None


def test_app_role_cannot_call_the_helper(app, su):
    with pytest.raises(psycopg.errors.InsufficientPrivilege):
        app.as_user(None).execute("SELECT * FROM admin_user_activity()")


@pytest.mark.parametrize("fn", FUNCTIONS)
@pytest.mark.parametrize("role", ["metis_readonly", "metis_auth", "metis_janitor", "metis_operator"])
def test_other_roles_cannot_execute(su, fn, role):
    assert su.execute("SELECT has_function_privilege(%s, %s, 'EXECUTE')", (role, fn)).fetchone()[0] is False


@pytest.mark.parametrize("fn", (*FUNCTIONS, "admin_user_activity()"))
def test_functions_are_owned_by_the_narrow_role_and_pin_search_path(su, fn):
    owner, definer, cfg = su.execute(
        "SELECT pg_get_userbyid(proowner), prosecdef, proconfig::text FROM pg_proc WHERE oid = %s::regprocedure",
        (fn,),
    ).fetchone()
    assert owner == "metis_admin_reader" and "search_path=pg_catalog" in cfg
    assert definer == (fn != "admin_user_activity()")


def test_rls_still_hides_other_users_rows_from_the_app_role(app, su):
    a, b = add_user(su, "a@example.org"), add_user(su, "b@example.org")
    add_project(su, b, "someone else")
    conn = app.as_user(a)
    assert conn.execute("SELECT count(*) FROM project").fetchone()[0] == 0
    assert conn.execute("SELECT (admin_overview()->>'projects_total')::int").fetchone()[0] == 1
    conn.rollback()


def test_reader_role_has_no_content_column_privileges(su):
    for table, column in [
        ("project", "name"),
        ("compound", "smiles"),
        ("compound", "label"),
        ("prediction", "value"),
        ("note", "body"),
        ("app_user", "password_hash"),
    ]:
        assert (
            su.execute(
                "SELECT has_column_privilege('metis_admin_reader', %s, %s, 'SELECT')", (table, column)
            ).fetchone()[0]
            is False
        ), (table, column)
    assert (
        su.execute("SELECT has_table_privilege('metis_admin_reader', 'project', 'INSERT')").fetchone()[0]
        is False
    )


def test_metis_auth_gained_nothing(su):
    for table in ("project", "prediction", "job"):
        assert (
            su.execute("SELECT has_table_privilege('metis_auth', %s, 'SELECT')", (table,)).fetchone()[0]
            is False
        )


def test_deleted_users_are_excluded_from_the_list(app, su):
    live = add_user(su, "live@example.org")
    add_user(su, "gone@example.org", deleted=True)
    rows = app.as_user(live).execute("SELECT email FROM admin_users()").fetchall()
    assert rows == [("live@example.org",)]
