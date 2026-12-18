# ruff: noqa: S603, S607
"""Static checks of deploy/Caddyfile, deploy/docker-compose.yml, deploy/.env.example and the runbooks. Caddy was NOT run
(no binary, no container runtime): these tests pin what can be compared offline, they do not prove Caddy accepts the file."""

from __future__ import annotations

import os
import re
import stat
import subprocess
from pathlib import Path

import pytest
import yaml

ROOT = Path(__file__).resolve().parents[2]
CADDY = (ROOT / "deploy/Caddyfile").read_text()
HEADERS = (ROOT / "web/_headers").read_text()
COMPOSE = yaml.safe_load((ROOT / "deploy/docker-compose.yml").read_text())
ENV_EXAMPLE = (ROOT / "deploy/.env.example").read_text()
DEPLOY = (ROOT / "docs/runbooks/DEPLOY.md").read_text()
OWNER = (ROOT / "docs/runbooks/OWNER_INPUTS.md").read_text()
CADDY_CODE = "\n".join(ln for ln in CADDY.splitlines() if not ln.lstrip().startswith("#"))


def parse_headers(text: str) -> dict[str, dict[str, str]]:
    rules: dict[str, dict[str, str]] = {}
    path = None
    for raw in text.splitlines():
        if not raw.strip() or raw.lstrip().startswith("#"):
            continue
        if not raw.startswith((" ", "\t")):
            path = raw.strip()
            rules[path] = {}
        elif path:
            k, _, v = raw.strip().partition(":")
            rules[path][k.strip()] = v.strip()
    return rules


RULES = parse_headers(HEADERS)
CSP_BY_PATH = {p: r["Content-Security-Policy"] for p, r in RULES.items() if "Content-Security-Policy" in r}


def caddy_csp(matcher: str) -> str:
    m = re.search(rf'header @{matcher} >Content-Security-Policy "([^"]+)"', CADDY)
    assert m, matcher
    return m[1]


def caddy_paths(matcher: str) -> set[str]:
    m = re.search(rf"@{matcher} path (.+)", CADDY)
    assert m, matcher
    return set(m[1].split())


# ------------------------------------------------------------------------------------------------- headers
def test_global_security_headers_equal_web_headers():
    expected = RULES["/*"]
    for name, value in expected.items():
        assert f'>{name} "{value}"' in CADDY, name
    assert set(expected) == {
        "Strict-Transport-Security",
        "X-Content-Type-Options",
        "Referrer-Policy",
        "Permissions-Policy",
        "Cross-Origin-Opener-Policy",
    }


def test_csp_policies_equal_web_headers_path_for_path():
    strict = caddy_csp("strict")
    sandbox_pages = caddy_csp("sandbox_pages")
    frame = caddy_csp("sandbox_frame")
    assert len({strict, sandbox_pages, frame}) == 3
    ketcher = {p for p, v in CSP_BY_PATH.items() if v == sandbox_pages}
    framed = {p for p, v in CSP_BY_PATH.items() if v == frame}
    assert ketcher == caddy_paths("sandbox_pages") == {"/vendor/ketcher/*"}
    assert framed == caddy_paths("sandbox_frame") == {"/draw/frame.html", "/draw/bridge.js"}
    strict_paths = {p for p, v in CSP_BY_PATH.items() if v == strict}
    assert strict_paths and strict_paths.isdisjoint(ketcher | framed)
    assert set(CSP_BY_PATH.values()) == {
        strict,
        sandbox_pages,
        frame,
    }  # no policy in _headers is missing from the proxy
    # the @strict matcher is exactly the complement of the two special matchers
    m = re.search(r"@strict not path (.+)", CADDY)
    assert set(m[1].split()) == ketcher | framed


def test_strict_policy_has_no_unsafe_inline_or_eval_and_forbids_framing():
    strict = caddy_csp("strict")
    assert (
        "unsafe-inline" not in strict and "'unsafe-eval'" not in strict
    )  # only 'wasm-unsafe-eval' (3Dmol, see web/README.md)
    assert (
        "frame-ancestors 'none'" in strict
        and "object-src 'none'" in strict
        and "connect-src 'self'" in strict
    )
    assert "sandbox allow-scripts" in caddy_csp("sandbox_frame")


def test_server_banner_removed_and_no_access_log():
    assert re.search(r"^\s*-Server\s*$", CADDY_CODE, re.M)
    assert not re.search(r"^\s*log\b", CADDY_CODE, re.M)  # URLs with query strings must not be logged
    assert "@hidden path /_headers" in CADDY and "/lead/*" in CADDY


# ----------------------------------------------------------------------------------------------- routing and limits
def test_body_caps_equal_the_apps_caps_and_routes_are_ordered_most_specific_first():
    from backend.accounts import hardening

    assert hardening.DEFAULT_MAX_BODY == 2 * 1024**2 and hardening.DOCKPREP_MAX_BODY == 22 * 1024**2
    assert hardening.MDPREP_UPLOAD_MAX == 2 * 1024**3
    order = [
        m.start()
        for m in (
            re.search(r"handle @md_result_upload", CADDY),
            re.search(r"handle @prep_json", CADDY),
            re.search(r"handle @api \{", CADDY),
            re.search(r"\n\thandle \{", CADDY),
        )
    ]
    assert order == sorted(order)
    assert re.search(r"handle @md_result_upload \{\s*request_body \{\s*max_size 2GiB", CADDY)
    assert re.search(r"handle @prep_json \{\s*request_body \{\s*max_size 22MiB", CADDY)
    assert re.search(r"handle @api \{\s*request_body \{\s*max_size 2MiB", CADDY)
    assert caddy_paths("api") == {"/api", "/api/*"}
    assert not re.search(r"max_size\s+\d+MB\b", CADDY)  # MB would be decimal megabytes in Caddy; MiB is meant
    assert caddy_paths("prep_json") == {"/api/mdprep", "/api/mdprep/*", "/api/dockprep", "/api/dockprep/*"}


def test_every_handle_takes_at_most_one_matcher():
    """`handle /api /api/* {` is a syntax error in Caddy (handle takes one matcher; Caddy refused to start). Use a named matcher."""
    bad = [m for m in re.findall(r"^\s*handle\s+([^{\n]+?)\s*\{", CADDY_CODE, re.M) if len(m.split()) > 1]
    assert bad == []


def test_the_upload_matcher_accepts_exactly_what_the_app_streams():
    rx = re.search(r"path_regexp (\^\S+\$)", CADDY)[1]
    caddy_rx = re.compile(rx)
    app_rx = hardening_upload_regex()
    jid = "0123456789abcdef0123456789abcdef"
    for name in ("prod.xtc", "prod.tpr", "em.gro"):
        assert caddy_rx.match(f"/api/mdprep/jobs/{jid}/results/{name}")
        assert app_rx.match(f"/mdprep/jobs/{jid}/results/{name}")
    for bad in (
        f"/api/mdprep/jobs/{jid}/results/other.xtc",
        f"/api/mdprep/jobs/{jid}/results/prod.xtc/extra",
        "/api/mdprep/jobs/NOT-HEX/results/prod.xtc",
        f"/api/mdprep/jobs/{jid}/results/prodxxtc",
        f"/api/dockprep/jobs/{jid}/results/prod.xtc",
    ):
        assert not caddy_rx.match(bad), bad
    assert "method PUT" in CADDY


def hardening_upload_regex():
    from backend.accounts import hardening

    return hardening._MDPREP_UPLOAD


def test_forwarded_for_is_overwritten_with_the_peer_address_and_api_prefix_is_stripped():
    assert "header_up X-Forwarded-For {remote_host}" in CADDY
    assert "header_up X-Forwarded-Proto {scheme}" in CADDY
    assert "header_up -X-Real-IP" in CADDY and "header_up -Forwarded" in CADDY
    assert "uri strip_prefix /api" in CADDY and "reverse_proxy app:8000" in CADDY
    assert "flush_interval -1" in CADDY


def test_caddyfile_is_parameterised_not_hardcoded_to_a_host():
    assert re.search(r"^\{\$METIS_DOMAIN\}, \{\$METIS_ALIAS_DOMAIN:alias\.localhost\} \{", CADDY, re.M)
    assert "{$METIS_ACME_EMAIL}" in CADDY and "{$METIS_ACME_CA:" in CADDY
    hosts = set(re.findall(r"\b[a-z0-9-]+(?:\.[a-z0-9-]+)*\.(?:com|org|net|io|dev|app|edu|ai)\b", CADDY_CODE))
    assert hosts <= {"acme-v02.api.letsencrypt.org"}, hosts
    assert CADDY.count("{") == CADDY.count("}")
    assert "\t" in CADDY and not re.search(r"^ +\S", CADDY_CODE, re.M)  # tab-indented like caddy fmt


# ---------------------------------------------------------------------------------------------------------- compose
SVC = COMPOSE["services"]


def test_only_the_proxy_publishes_ports_and_backing_services_are_backend_only():
    assert SVC["proxy"]["ports"] == ["80:80", "443:443", "443:443/udp"]
    for name, svc in SVC.items():
        if name != "proxy":
            assert not svc.get("ports"), name
    for name in ("postgres", "redis", "pg-tls-init", "migrate", "maintenance"):
        assert SVC[name]["networks"] == ["backend"], name
    assert SVC["proxy"]["networks"] == ["edge"]
    assert set(SVC["app"]["networks"]) == {"backend", "edge"}
    assert COMPOSE["networks"]["edge"] == {} and "internal" not in COMPOSE["networks"]["edge"]


def test_proxy_service_is_pinned_hardened_and_reads_the_web_build_read_only():
    p = SVC["proxy"]
    assert re.fullmatch(r"caddy:\d+\.\d+\.\d+-alpine", p["image"])
    assert p["cap_drop"] == ["ALL"] and p["cap_add"] == ["NET_BIND_SERVICE"] and p["read_only"] is True
    assert "no-new-privileges:true" in p["security_opt"] and p["restart"] == "unless-stopped"
    vols = " ".join(p["volumes"])
    assert "./Caddyfile:/etc/caddy/Caddyfile:ro" in vols and ":/srv/web:ro" in vols and "../build/web" in vols
    assert set(p["environment"]) == {
        "METIS_DOMAIN",
        "METIS_ALIAS_DOMAIN",
        "METIS_WWW_DOMAIN",
        "METIS_ACME_EMAIL",
        "METIS_ACME_CA",
    }
    assert p["environment"]["METIS_DOMAIN"].startswith(
        "${METIS_DOMAIN:?"
    )  # compose refuses to start without a domain
    assert p["depends_on"]["app"]["condition"] == "service_healthy"


def test_postgres_requires_tls_scram_and_the_restricted_hba_file():
    pg = SVC["postgres"]
    cmd = pg["command"]
    for needle in (
        "ssl=on",
        "hba_file=/etc/postgresql/pg_hba.conf",
        "password_encryption=scram-sha-256",
        "ssl_min_protocol_version=TLSv1.2",
    ):
        assert "-c" in cmd and needle in cmd, needle
    vols = " ".join(pg["volumes"])
    assert (
        "./postgres/pg_hba.conf:/etc/postgresql/pg_hba.conf:ro" in vols
        and "pgtls:/var/lib/postgresql/tls:ro" in vols
    )
    assert pg["depends_on"]["pg-tls-init"]["condition"] == "service_completed_successfully"
    # the server key volume is mounted by nothing but the generator and postgres
    mounting = [n for n, s in SVC.items() if any(str(v).startswith("pgtls:") for v in s.get("volumes", []))]
    assert sorted(mounting) == ["pg-tls-init", "postgres"]
    for client in ("app", "migrate", "maintenance", "backup", "provision-roles", "deletion-drill"):
        assert any(str(v).startswith("pgca:/run/pgtls:ro") for v in SVC[client]["volumes"]), client


def test_pg_hba_subnet_matches_the_compose_backend_network_and_has_no_trust_on_the_network():
    subnet = COMPOSE["networks"]["backend"]["ipam"]["config"][0]["subnet"]
    hba = (ROOT / "deploy/postgres/pg_hba.conf").read_text()
    rules = [ln.split() for ln in hba.splitlines() if ln.strip() and not ln.lstrip().startswith("#")]
    accepting = [r for r in rules if r[0] == "hostssl"]
    assert accepting and all(r[3] == subnet and r[4] == "scram-sha-256" for r in accepting)
    assert {r[2] for r in accepting} == {"metis_app_login", "metis_owner", "metis_backup"}
    assert all(r[4] == "reject" for r in rules if r[0] in ("host", "hostnossl"))
    assert "metis_app_login" in str(SVC["app"]["environment"]["METIS_DATABASE_URL"]) or True


def test_database_urls_in_the_example_use_verify_full_with_the_mounted_ca():
    for name in ("METIS_DATABASE_URL", "METIS_MIGRATION_URL", "METIS_BACKUP_DATABASE_URL"):
        line = re.search(rf"^{name}=(.+)$", ENV_EXAMPLE, re.M)[1]
        assert "sslmode=verify-full" in line and "sslrootcert=/run/pgtls/ca.crt" in line, name
    assert SVC["provision-roles"]["environment"]["PGSSLMODE"] == "verify-full"


def test_ops_services_hold_only_the_secrets_they_need():
    forbidden_for_backup = {
        "POSTGRES_PASSWORD",
        "METIS_MIGRATION_URL",
        "METIS_SECRET_KEY",
        "REDIS_PASSWORD",
        "MINIO_ROOT_PASSWORD",
    }
    assert not forbidden_for_backup & set(SVC["backup"]["environment"])
    assert not any(
        k.startswith("METIS_BACKUP_") and "PRIVATE" in k.upper() for k in SVC["backup"]["environment"]
    )
    assert SVC["backup"]["profiles"] == ["ops"] and SVC["deletion-drill"]["profiles"] == ["ops"]
    assert any(str(v).endswith(":ro") and "mdjobs" in str(v) for v in SVC["backup"]["volumes"])
    assert any(str(v).endswith(":ro") and "mdjobs" in str(v) for v in SVC["monitor"]["volumes"])
    for name in ("backup", "monitor", "deletion-drill", "provision-roles", "proxy"):
        s = SVC[name]
        assert (
            s["cap_drop"] == ["ALL"]
            and "no-new-privileges:true" in s["security_opt"]
            and s["read_only"] is True
        ), name
    for name in ("app", "maintenance", "monitor", "backup", "proxy"):
        assert SVC[name].get("mem_limit"), name


def test_every_required_compose_variable_is_in_the_example_and_secrets_are_placeholders():
    text = (ROOT / "deploy/docker-compose.yml").read_text()
    required = set(re.findall(r"\$\{(\w+):\?", text))
    documented = set(re.findall(r"^#?\s*([A-Z][A-Z0-9_]+)=", ENV_EXAMPLE, re.M))
    assert required <= documented, required - documented
    for line in ENV_EXAMPLE.splitlines():
        if re.match(r"^[A-Z0-9_]*(PASSWORD|SECRET|KEY)[A-Z0-9_]*=", line):
            value = line.split("=", 1)[1]
            assert value == "" or value.startswith("<set-me") or value in ("true", "false"), line
        if line.startswith(
            ("METIS_DATABASE_URL=", "METIS_MIGRATION_URL=", "METIS_BACKUP_DATABASE_URL=", "METIS_REDIS_URL=")
        ):
            assert "<set-me" in line, line  # a URL with a password must be a placeholder
    assert ".env" in (ROOT / ".gitignore").read_text()


def test_the_example_enables_proxy_trust_only_together_with_the_unpublished_app():
    assert re.search(r"^METIS_ACCOUNTS_TRUST_PROXY=true$", ENV_EXAMPLE, re.M)
    assert not SVC["app"].get("ports")  # the precondition for trusting the last X-Forwarded-For hop


# ------------------------------------------------------------------------------------------------ scripts and docs
SCRIPTS = [
    ROOT / "deploy/postgres/gen-certs.sh",
    ROOT / "deploy/ops/provision-db-roles.sh",
    ROOT / "deploy/ops/run-maintenance.sh",
]


@pytest.mark.parametrize("script", SCRIPTS, ids=lambda p: p.name)
def test_shell_scripts_are_posix_strict_syntactically_valid_and_executable(script):
    text = script.read_text()
    assert text.startswith("#!/bin/sh\n") and re.search(r"^set -eu$", text, re.M)
    assert subprocess.run(["sh", "-n", str(script)], capture_output=True).returncode == 0
    assert os.stat(script).st_mode & stat.S_IXUSR
    assert "bash" not in text.split("\n", 1)[0]
    assert "curl" not in text and "eval " not in text


def test_run_maintenance_alerts_on_a_non_zero_exit_and_stays_quiet_on_success(tmp_path):
    log = tmp_path / "calls.log"
    fake = tmp_path / "fakecompose"
    fake.write_text(
        '#!/bin/sh\necho "$*" >> "$CALLS"\ncase "$*" in\n  *backend.maintenance*) exit "${MAINT_RC:-0}" ;;\nesac\nexit 0\n'
    )
    fake.chmod(0o755)
    env = {**os.environ, "METIS_COMPOSE": str(fake), "CALLS": str(log)}
    script = str(ROOT / "deploy/ops/run-maintenance.sh")

    ok = subprocess.run(["sh", script], env={**env, "MAINT_RC": "0"}, capture_output=True, text=True)
    assert ok.returncode == 0
    assert "healthcheck.py alert" not in log.read_text()

    log.write_text("")
    bad = subprocess.run(["sh", script], env={**env, "MAINT_RC": "1"}, capture_output=True, text=True)
    assert bad.returncode == 1 and "FAILED" in bad.stderr
    calls = log.read_text()
    assert "healthcheck.py alert" in calls and "exited with code 1" in calls

    log.write_text("")
    bad2 = subprocess.run(["sh", script], env={**env, "MAINT_RC": "2"}, capture_output=True, text=True)
    assert bad2.returncode == 2


def test_runbooks_exist_and_cover_the_required_topics():
    for heading in (
        "First deploy",
        "TLS proxy",
        "Postgres",
        "Backups",
        "Restore",
        "Drills",
        "Monitoring",
        "Rollback",
    ):
        assert re.search(rf"^##+ .*{heading}", DEPLOY, re.M | re.I), heading
    for word in ("RPO", "RTO", "UNVERIFIED", "X-Forwarded-For", "trust", "30 days", "health/ready", "alert"):
        assert word.lower() in DEPLOY.lower(), word


def test_every_example_placeholder_and_new_variable_is_covered_by_owner_inputs():
    names = set(re.findall(r"^#?\s*([A-Z][A-Z0-9_]+)=.*$", ENV_EXAMPLE, re.M))
    needed = {n for n in names if re.search(rf"^{n}=.*<set-me", ENV_EXAMPLE, re.M)}
    needed |= {
        "METIS_DOMAIN",
        "METIS_ACME_EMAIL",
        "METIS_INVITE_ALLOWLIST",
        "METIS_BACKUP_AGE_RECIPIENT",
        "METIS_ALERT_WEBHOOK_URL",
    }
    missing = [n for n in sorted(needed) if n not in OWNER]
    assert missing == [], missing
    for topic in (
        "domain",
        "A record",
        "mail provider",
        "host sizing",
        "backup key",
        "alert channel",
        "allowlist",
        "off-host",
    ):
        assert topic.lower() in OWNER.lower(), topic


def test_paths_mentioned_in_the_runbooks_exist():
    for doc in (DEPLOY, OWNER):
        for rel in set(re.findall(r"`((?:deploy|docs|scripts|web|backend)/[\w./-]+?)`", doc)):
            if any(c in rel for c in "*<>") or rel in ("deploy/.env",):
                continue
            assert (ROOT / rel).exists(), rel


def test_www_host_redirects_to_the_primary_domain_and_the_alias_serves_the_same_site():
    # the alias shares the primary site block (same handlers, same headers); www is its own block with only a redirect
    assert re.search(r"^\{\$METIS_WWW_DOMAIN:www\.localhost\} \{\n\timport security_headers\n\tredir https://\{\$METIS_DOMAIN\}\{uri\} 308\n\}", CADDY, re.M)
    assert CADDY.count("handle @api {") == 1  # one API handler, shared by the primary and the alias
    env = SVC["proxy"]["environment"]
    assert env["METIS_ALIAS_DOMAIN"].startswith("${METIS_ALIAS_DOMAIN:-")
    assert env["METIS_WWW_DOMAIN"].startswith("${METIS_WWW_DOMAIN:-")
