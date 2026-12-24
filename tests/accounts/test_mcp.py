"""Hosted MCP endpoint: bearer-only, JSON-RPC, tools run as the token's owner under its scopes."""

import json

import pytest
from fastapi.testclient import TestClient

from backend.agentapi import router as mcp_router
from backend.agentapi import tools
from backend.projects.routes import router as projects_router


@pytest.fixture
def mapp(app, factory):
    from backend.jobs import deps

    app.dependency_overrides[deps.get_factory] = lambda: factory
    app.include_router(mcp_router)
    app.include_router(projects_router)
    return app


def _token(client, scopes=("read",)):
    r = client.post("/account/tokens", {"name": "agent", "scopes": list(scopes)})
    assert r.status_code == 201, r.text
    return r.json()["token"]


def _rpc(app, raw, method, params=None, rid=1):
    c = TestClient(app, base_url="https://testserver", headers={"Authorization": f"Bearer {raw}"} if raw else {})
    return c.post("/mcp", json={"jsonrpc": "2.0", "id": rid, "method": method, "params": params or {}})


def _call(app, raw, tool, /, **args):
    r = _rpc(app, raw, "tools/call", {"name": tool, "arguments": args})
    assert r.status_code == 200
    return r.json()["result"]


def test_no_token_or_a_cookie_session_alone_gets_401(client, mapp):
    client.signup_login()
    assert _rpc(mapp, None, "tools/list").status_code == 401
    assert client.post("/mcp", {"jsonrpc": "2.0", "id": 1, "method": "tools/list"}).status_code == 401


def test_initialize_and_list_describe_every_tool(client, mapp):
    client.signup_login()
    raw = _token(client)
    init = _rpc(mapp, raw, "initialize").json()["result"]
    assert init["serverInfo"]["name"] == "metis" and "tools" in init["capabilities"]
    listed = _rpc(mapp, raw, "tools/list").json()["result"]["tools"]
    assert {t["name"] for t in listed} == set(tools.BY_NAME)
    assert all(t["inputSchema"]["type"] == "object" and ("data" in t["description"] or t["name"] == "get_user_messages") for t in listed)
    assert _rpc(mapp, raw, "nope").json()["error"]["code"] == -32601
    assert _rpc(mapp, raw, "notifications/initialized", rid=None).status_code in (200, 202)


def test_a_write_token_creates_and_lists_projects_through_tools(client, mapp):
    client.signup_login()
    raw = _token(client, ("read", "write"))
    made = _call(mapp, raw, "create_project", name="EGFR")
    assert made["isError"] is False
    listed = json.loads(_call(mapp, raw, "list_projects")["content"][0]["text"])
    assert any(p["name"] == "EGFR" for p in (listed if isinstance(listed, list) else listed.get("projects", [])))


def test_a_read_token_cannot_write_and_the_error_is_reported(client, mapp):
    client.signup_login()
    res = _call(mapp, _token(client), "create_project", name="x")
    assert res["isError"] is True and "403" in res["content"][0]["text"]


def test_bad_arguments_and_unknown_tools_never_reach_the_api(client, mapp):
    client.signup_login()
    raw = _token(client, ("read", "write", "run"))
    assert _call(mapp, raw, "get_project", project_id="../account")["isError"]
    assert _call(mapp, raw, "get_project")["isError"]
    assert _call(mapp, raw, "list_projects", extra=1)["isError"]
    assert _call(mapp, raw, "delete_account")["isError"]


def test_a_tool_runs_only_as_its_own_owner(client, client2, mapp):
    client.signup_login("a@example.com")
    client2.signup_login("b@example.com")
    pid = json.loads(_call(mapp, _token(client, ("read", "write")), "create_project", name="mine")["content"][0]["text"])["id"]
    other = _call(mapp, _token(client2), "get_project", project_id=pid)
    assert other["isError"] is True and "404" in other["content"][0]["text"]


def test_every_run_tool_is_classified_as_run_scope():
    from backend.accounts.deps import token_scope_needed

    for name, method, path, *_ in tools.TOOLS:
        need = token_scope_needed(method, path)
        assert need == ("read" if method == "GET" else need)
        if name in ("predict", "md_start_simulation", "qsar_predict"):
            assert need == "run", name


def test_the_user_queues_an_instruction_and_the_agent_receives_it_once(client, mapp):
    client.signup_login()
    raw = _token(client, ("read", "write"))
    assert client.post("/agent/messages", {"body": "stop and use gefitinib only"}).status_code == 201
    mine = client.get("/agent/messages").json()["messages"]
    assert mine[0]["body"] == "stop and use gefitinib only" and mine[0]["delivered"] is False
    first = json.loads(_call(mapp, raw, "get_user_messages")["content"][0]["text"])["messages"]
    assert [m["body"] for m in first] == ["stop and use gefitinib only"]
    assert json.loads(_call(mapp, raw, "get_user_messages")["content"][0]["text"])["messages"] == []
    assert client.get("/agent/messages").json()["messages"][0]["delivered"] is True


def test_an_agent_cannot_write_instructions_to_itself_or_read_other_users(client, client2, mapp):
    client.signup_login("a@example.com")
    client2.signup_login("b@example.com")
    raw = _token(client, ("read", "write", "run"))
    c = TestClient(mapp, base_url="https://testserver", headers={"Authorization": f"Bearer {raw}"})
    assert c.post("/agent/messages", json={"body": "x"}).status_code == 403
    client2.post("/agent/messages", {"body": "private to b"})
    assert json.loads(_call(mapp, raw, "get_user_messages")["content"][0]["text"])["messages"] == []


def test_the_activity_feed_lists_tool_calls_with_the_tool_name_and_no_bodies(client, mapp):
    client.signup_login()
    raw = _token(client, ("read", "write"))
    _call(mapp, raw, "create_project", name="secret-name")
    ev = client.get("/agent/activity").json()["events"]
    assert any(e["tool"] == "create_project" and e["method"] == "POST" and e["token"] == "agent" for e in ev)
    assert "secret-name" not in json.dumps(ev)
    assert client.get(f"/agent/activity?after={ev[-1]['id']}").json()["events"] == []


def test_a_saved_command_becomes_an_mcp_prompt_with_arguments(client, mapp):
    client.signup_login()
    raw = _token(client)
    assert client.http.put("/agent/commands", json={"name": "screen", "description": "Screen a set", "template": "Screen {{target}} compounds against {{endpoint}} and report the front."}, headers=client.h()).status_code == 200
    listed = _rpc(mapp, raw, "prompts/list").json()["result"]["prompts"]
    assert listed == [{"name": "screen", "description": "Screen a set", "arguments": [{"name": "target", "required": False}, {"name": "endpoint", "required": False}]}]
    got = _rpc(mapp, raw, "prompts/get", {"name": "screen", "arguments": {"target": "EGFR", "endpoint": "logd_oadmet"}}).json()["result"]
    assert got["messages"][0]["content"]["text"] == "Screen EGFR compounds against logd_oadmet and report the front."
    assert "error" in _rpc(mapp, raw, "prompts/get", {"name": "nope"}).json()


def test_commands_update_in_place_and_cap_at_thirty(client, mapp):
    client.signup_login()
    put = lambda n, t="x": client.http.put("/agent/commands", json={"name": n, "template": t}, headers=client.h())
    assert put("a", "one").status_code == 200 and put("a", "two").status_code == 200
    assert [c["template"] for c in client.get("/agent/commands").json()["commands"]] == ["two"]
    for i in range(29):
        assert put(f"c{i}").status_code == 200
    assert put("one-too-many").status_code == 409
    assert client.http.put("/agent/commands", json={"name": "Bad Name", "template": "x"}, headers=client.h()).status_code == 422


def test_knowledge_is_listed_searched_and_read_by_the_agent_but_written_only_by_the_person(client, client2, mapp):
    client.signup_login("a@example.com")
    client2.signup_login("b@example.com")
    raw = _token(client, ("read", "write", "run"))
    kid = client.post("/agent/knowledge", {"title": "Hinge notes", "body": "Met793 is the EGFR hinge residue; erlotinib H-bonds it."}).json()["id"]
    client2.post("/agent/knowledge", {"title": "Other", "body": "Met793 private to b"})
    res = _rpc(mapp, raw, "resources/list").json()["result"]["resources"]
    assert [r["name"] for r in res] == ["Hinge notes"]
    read = _rpc(mapp, raw, "resources/read", {"uri": res[0]["uri"]}).json()["result"]["contents"][0]
    assert "Met793" in read["text"]
    found = json.loads(_call(mapp, raw, "search_knowledge", q="hinge")["content"][0]["text"])["notes"]
    assert [n["id"] for n in found] == [kid] and "Met793" in found[0]["excerpt"]
    assert "private" not in json.dumps(found)
    assert json.loads(_call(mapp, raw, "read_knowledge", kid=kid)["content"][0]["text"])["title"] == "Hinge notes"
    c = TestClient(mapp, base_url="https://testserver", headers={"Authorization": f"Bearer {raw}"})
    assert c.post("/agent/knowledge", json={"title": "x", "body": "y"}).status_code == 403
    assert c.put("/agent/commands", json={"name": "x", "template": "y"}).status_code == 403
    assert client.delete(f"/agent/knowledge/{kid}").status_code == 204
    assert _rpc(mapp, raw, "resources/list").json()["result"]["resources"] == []


def test_connecting_with_a_valid_token_shows_up_as_an_initialize_event_and_a_bad_token_is_refused(client, mapp):
    client.signup_login()
    raw = _token(client)
    assert _rpc(mapp, raw, "initialize").status_code == 200
    ev = client.get("/agent/activity").json()
    assert ev["latest"] >= ev["events"][-1]["id"] and ev["events"][-1]["tool"] == "initialize"
    assert _rpc(mapp, "mts_notreal", "initialize").status_code == 401
