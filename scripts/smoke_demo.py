"""Check a local, seeded demo. --exercise writes one review to a fresh demo only."""
from __future__ import annotations

import argparse
import time

import httpx


def require(condition: bool, message: str) -> None:
    if not condition:
        raise RuntimeError(message)


def verify(client: httpx.Client, *, exercise: bool) -> None:
    def get(path: str) -> dict:
        return client.get(path).raise_for_status().json()

    def post(path: str, **payload) -> dict:
        return client.post(path, json=payload).raise_for_status().json()

    require(get("/health").get("ok"), "Service is not healthy")
    require("type=\"module\"" in client.get("/").raise_for_status().text, "Missing browser entry point")
    for asset in ("app.js", "app.css", "js/visits.js"):
        client.get("/static/" + asset).raise_for_status()
    me = get("/api/me")
    require(me["demo"] and me["user"]["role"] == "CRC", "Expected default demo coordinator")
    require(len(get("/api/users")["users"]) == 8, "Missing demo identities")
    study = "/api/studies/GCP-2026-001"
    visits = get(study + "/visits")["visits"]
    visit = next(v for v in visits if v["subject"] == "S007" and v["seq"] == 3)
    print("OK: application shell, assets, identities and synthetic visits")
    if not exercise:
        return
    require(not me["model_configured"] and me["permission_mode"] == "confirm",
            "--exercise requires an offline demo in confirm mode")
    require(not visit["qc"], "This visit already has a QC report. Use a fresh demo.")
    path = "/api/visits/" + str(visit["id"])
    job = post(path + "/qc")["job"]
    deadline = time.monotonic() + 30
    while time.monotonic() < deadline:
        progress = get("/api/jobs/" + job)
        if progress["status"] != "running":
            break
        time.sleep(0.25)
    require(progress["status"] == "done", "QC did not finish")
    report = get(path)["qc"]
    findings = {f["rule"]: f for f in report["findings"]}
    require(set(findings) == {"R-011", "R-012", "R-013"}, "Unexpected offline findings")
    require(report["model"] == "本地规则" and not report["error"], "Unexpected provider use")
    proposal = "/api/proposals/" + str(findings["R-011"]["proposal_id"])
    require(get(proposal)["status"] == "待审阅", "Missing proposal")
    crc = post(proposal + "/act", op="accept", ack=True)
    require(crc["status"] == "待签署" and not crc["can_act"], "CRC must not issue a query")
    post("/api/session", user_id="u-zhao-dm")
    result = post(proposal + "/act", op="accept", ack=True)
    require(result["status"] == "已核验", "The approved query was not verified")
    query_code = result["final"]["query_code"]
    query = next(q for q in get(study + "/queries")["queries"] if q["code"] == query_code)
    require(query["subject"] == "S007" and query["status"] == "待回复", "Wrong query state")
    require(any(e["action"] == "回读核验通过" for e in result["history"]), "No verification history")
    print(f"OK: three offline findings, CRC review, DM signature, {query_code} and audit history")


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--port", type=int, default=8088)
    parser.add_argument("--exercise", action="store_true", help="Write proposals and approve one mock query")
    args = parser.parse_args()
    with httpx.Client(base_url=f"http://127.0.0.1:{args.port}", timeout=10, trust_env=False) as client:
        verify(client, exercise=args.exercise)


if __name__ == "__main__":
    main()
