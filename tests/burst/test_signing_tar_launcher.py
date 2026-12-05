import os
import tarfile
import time

import pytest
from burst_support import SECRET

from backend.burst import settings, signing, tarsafe
from backend.burst.launcher import BurstError, FakeLauncher, StaticLauncher


# ---------------- signing ----------------
def _headers(method="POST", path="/v1/predict", body=b"{}", now=None):
    return signing.sign(SECRET, method, path, signing.body_sha256(body), now)


def test_a_fresh_signed_request_verifies_once():
    h, n = _headers(), signing.NonceCache()
    assert signing.verify(SECRET, "POST", "/v1/predict", h, n) is None
    assert signing.verify(SECRET, "POST", "/v1/predict", h, n) == "replayed"


@pytest.mark.parametrize(
    ("method", "path"), [("GET", "/v1/predict"), ("POST", "/v1/mdprep/prepare"), ("POST", "/v1/predict/")]
)
def test_a_signature_is_bound_to_method_and_path(method, path):
    assert signing.verify(SECRET, method, path, _headers(), signing.NonceCache()) == "bad_signature"


def test_method_case_is_normalised_but_nothing_else():
    assert signing.verify(SECRET, "post", "/v1/predict", _headers(), signing.NonceCache()) is None


def test_a_tampered_body_hash_or_wrong_secret_fails():
    h = _headers()
    h[signing.H_SHA] = signing.body_sha256(b"other")
    assert signing.verify(SECRET, "POST", "/v1/predict", h, signing.NonceCache()) == "bad_signature"
    assert (
        signing.verify(b"x" * 40, "POST", "/v1/predict", _headers(), signing.NonceCache()) == "bad_signature"
    )


def test_stale_and_future_requests_are_refused():
    now = time.time()
    n = signing.NonceCache()
    assert signing.verify(SECRET, "POST", "/v1/predict", _headers(now=now - 120), n, now) == "stale"
    assert signing.verify(SECRET, "POST", "/v1/predict", _headers(now=now + 120), n, now) == "stale"


@pytest.mark.parametrize("drop", [signing.H_TS, signing.H_NONCE, signing.H_SHA, signing.H_SIG])
def test_missing_headers_are_unsigned(drop):
    h = _headers()
    del h[drop]
    assert signing.verify(SECRET, "POST", "/v1/predict", h, signing.NonceCache()) == "unsigned"


def test_old_nonces_are_forgotten_so_the_cache_stays_small():
    n = signing.NonceCache()
    n.add("a", 0)
    assert n.add("b", 10 * signing.SKEW_S) and "a" not in n._seen


# ---------------- tarsafe ----------------
def _tar(path, members):
    with tarfile.open(path, "w") as tf:
        for m, data in members:
            if data is None:
                tf.addfile(m)
            else:
                import io

                m.size = len(data)
                tf.addfile(m, io.BytesIO(data))


def _ti(name, type_=tarfile.REGTYPE, link=""):
    ti = tarfile.TarInfo(name)
    ti.type, ti.linkname = type_, link
    return ti


def test_round_trip_and_only(tmp_path):
    src = tmp_path / "src"
    (src / "run").mkdir(parents=True)
    (src / "a.txt").write_text("a")
    (src / "run" / "b.txt").write_text("b")
    tarsafe.pack_dir(src, tmp_path / "all.tar")
    tarsafe.pack_dir(src, tmp_path / "some.tar", only={"run/b.txt"})
    out = tmp_path / "out"
    out.mkdir()
    assert tarsafe.extract_safe(tmp_path / "all.tar", out, 1000) == 2
    assert (out / "a.txt").read_text() == "a" and (out / "run" / "b.txt").read_text() == "b"
    some = tmp_path / "some"
    some.mkdir()
    tarsafe.extract_safe(tmp_path / "some.tar", some, 1000)
    assert not (some / "a.txt").exists() and (some / "run" / "b.txt").exists()


def test_pack_refuses_symlinks(tmp_path):
    src = tmp_path / "src"
    src.mkdir()
    os.symlink("/etc/passwd", src / "link")
    with pytest.raises(tarsafe.UnsafeArchive):
        tarsafe.pack_dir(src, tmp_path / "x.tar")


@pytest.mark.parametrize(
    "member",
    [
        _ti("../escape.txt"),
        _ti("/abs.txt"),
        _ti("a/../../escape.txt"),
        _ti("sym", tarfile.SYMTYPE, "/etc/passwd"),
        _ti("hard", tarfile.LNKTYPE, "a"),
        _ti("dev", tarfile.CHRTYPE),
        _ti("fifo", tarfile.FIFOTYPE),
    ],
)
def test_extract_refuses_unsafe_members(tmp_path, member):
    _tar(tmp_path / "bad.tar", [(member, b"x" if member.type == tarfile.REGTYPE else None)])
    dest = tmp_path / "dest"
    dest.mkdir()
    with pytest.raises(tarsafe.UnsafeArchive):
        tarsafe.extract_safe(tmp_path / "bad.tar", dest, 1000)
    assert not (tmp_path / "escape.txt").exists() and not (tmp_path.parent / "escape.txt").exists()


def test_extract_caps_bytes_and_members(tmp_path):
    _tar(tmp_path / "big.tar", [(_ti("a"), b"x" * 100), (_ti("b"), b"x" * 100)])
    dest = tmp_path / "d"
    dest.mkdir()
    with pytest.raises(tarsafe.UnsafeArchive, match="too large"):
        tarsafe.extract_safe(tmp_path / "big.tar", dest, 150)
    with pytest.raises(tarsafe.UnsafeArchive, match="too many"):
        tarsafe.extract_safe(tmp_path / "big.tar", dest, 10_000, max_files=1)


# ---------------- launcher ----------------
def test_the_worker_starts_on_first_use_and_stops_only_when_idle_and_unleased():
    t = [1000.0]
    lz = FakeLauncher(clock=lambda: t[0])
    with lz.lease():
        assert lz.running and lz.starts == 1
        t[0] += 10_000
        assert lz.maybe_stop(idle_s=600) is False  # a job holds it
    assert lz.maybe_stop(idle_s=600) is False  # just used
    t[0] += 601
    assert lz.maybe_stop(idle_s=600) is True and lz.stops == 1 and not lz.running
    with lz.lease():
        pass
    assert lz.starts == 2


def test_a_failed_start_raises_a_fixed_code_and_nothing_is_marked_running():
    lz = FakeLauncher(fail="boot_timeout")
    with pytest.raises(BurstError) as e, lz.lease():
        pass
    assert e.value.code == "boot_timeout" and not lz.running and lz._active == 0


def test_a_static_worker_is_never_stopped():
    lz = StaticLauncher("http://127.0.0.1:9", clock=lambda: 0.0)
    assert lz.maybe_stop(now=10**9, idle_s=60) is False and lz.running


# ---------------- settings ----------------
def test_settings_defaults_and_validation(monkeypatch):
    monkeypatch.delenv("METIS_BURST_MODE", raising=False)
    assert settings.mode() == "off" and not settings.enabled()
    monkeypatch.setenv("METIS_BURST_MODE", "nope")
    with pytest.raises(settings.BurstConfigError):
        settings.mode()
    monkeypatch.setenv("METIS_BURST_SECRET", "short")
    with pytest.raises(settings.BurstConfigError):
        settings.secret()
    monkeypatch.setenv("METIS_BURST_IDLE_S", "5")
    with pytest.raises(settings.BurstConfigError):
        settings.idle_s()


@pytest.mark.parametrize(
    ("url", "ok"),
    [
        ("https://worker.example.org", True),
        ("https://worker.example.org:8443", True),
        ("http://127.0.0.1:9000", True),
        ("http://worker.example.org", False),
        ("https://user:pw@worker.example.org", False),
        ("https://worker.example.org/path", False),
        ("ftp://x", False),
        ("", False),
    ],
)
def test_worker_url_must_be_https_unless_loopback(monkeypatch, url, ok):
    monkeypatch.setenv("METIS_BURST_WORKER_URL", url)
    if ok:
        assert settings.worker_url() == url
    else:
        with pytest.raises(settings.BurstConfigError):
            settings.worker_url()


def test_extracted_files_are_never_group_writable_whatever_the_umask(tmp_path):
    src = tmp_path / "src"
    (src / "run").mkdir(parents=True)
    (src / "run" / "model.bin").write_text("x")
    os.chmod(src / "run" / "model.bin", 0o777)  # noqa: S103 - the hostile mode under test
    tarsafe.pack_dir(src, tmp_path / "a.tar")
    out = tmp_path / "out"
    out.mkdir()
    old = os.umask(0o002)
    try:
        tarsafe.extract_safe(tmp_path / "a.tar", out, 1000)
    finally:
        os.umask(old)
    assert oct((out / "run" / "model.bin").stat().st_mode & 0o777) == "0o644"
    assert oct((out / "run").stat().st_mode & 0o777) == "0o755"
