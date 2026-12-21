"""Smoke test against a running staging server: log in, advanced prepare on the 1M17-like fixture, bundle, protocol edit."""
import base64
import io
import json
import sys
import time
import zipfile
from pathlib import Path

import httpx

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "tests" / "dockprep"))
from _fixtures import build_1m17_like  # noqa: E402

state, port = Path(sys.argv[1]), sys.argv[2]
cred = json.loads((state / "credentials.json").read_text())
h = httpx.Client(base_url=f"http://127.0.0.1:{port}/api", timeout=60)
h.get("/auth/csrf")
hdr = lambda: {"X-CSRF-Token": h.cookies.get("metis_csrf", "")}  # noqa: E731
r = h.post("/auth/login", json={"email": cred["email"], "password": cred["password"]}, headers=hdr()); print("login", r.status_code)
pdb = build_1m17_like()
his = next((l[21], int(l[22:26])) for l in pdb.splitlines() if l.startswith("ATOM") and l[17:20] == "HIS")
spec = {"protonation": [{"chain": his[0], "resnum": his[1], "state": "HIP"}], "water": {"mode": "all"}, "ions": [],
        "protocol": {"equil": [{"ns": 0.01, "ensemble": "NVT", "restraint_fc": 500}, {"ns": 0.02, "ensemble": "NPT", "restraint_fc": 100}],
                     "thermostat": {"type": "nose-hoover", "tau_t_ps": 2.0}, "restraints": {"selection": "backbone"}, "seed": 11}}
body = {"file_b64": base64.b64encode(pdb.encode()).decode(), "filename": "1m17.pdb", "ligand": "AQ4",
        "ligand_smiles": "COCCOc1cc2ncnc(Nc3cccc(c3)C#C)c2cc1OCCOC", "prod_ns": 0.05, "advanced": spec}
r = h.post("/mdprep/jobs", json=body, headers=hdr()); print("create", r.status_code, r.text[:200]); jid = r.json()["id"]
t0 = time.time()
while True:
    j = h.get(f"/mdprep/jobs/{jid}").json()
    if j["state"] in ("done", "failed"): break
    time.sleep(5)
print("state", j["state"], f"{time.time()-t0:.0f}s", (j.get("result") or {}).get("refused") or j.get("error"))
z = zipfile.ZipFile(io.BytesIO(h.get(f"/mdprep/jobs/{jid}/bundle").content)); names = sorted(z.namelist()); print("bundle", names)
print("stages", z.read("stages.json").decode(), "| recipe has seed", json.loads(z.read("recipe.json"))["protocol"]["seed"])
print("eq1 tcoupl:", [l for l in z.read("eq1.mdp").decode().splitlines() if l.startswith("tcoupl")])
r = h.post(f"/mdprep/jobs/{jid}/protocol", json={"protocol": {"seed": 99, "restraints": {"selection": "none"}}}, headers=hdr()); print("edit", r.status_code, r.text)
z = zipfile.ZipFile(io.BytesIO(h.get(f"/mdprep/jobs/{jid}/bundle").content))
print("after edit stages", z.read("stages.json").decode(), "| gen_seed", [l for l in z.read("nvt.mdp").decode().splitlines() if "gen_seed" in l], "| define in nvt:", "define" in z.read("nvt.mdp").decode())
print("recipe", h.get(f"/mdprep/jobs/{jid}/recipe").json()["advanced"]["protocol"]["seed"])
