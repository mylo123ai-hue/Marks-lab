#!/usr/bin/env python3
"""Deterministic checks for the private OpenClaw Lab home route."""

import html.parser
import json
import subprocess
import sys
import urllib.request
from pathlib import Path

BASE = "https://labhost.tailnet-example.ts.net:8443"
EXPECTED_LINKS = ["/lab-dashboard/", "/code3/", "/arcade/belfast-v2/", "/arcade/", "/dreams/", "/chess/", "/wiki/", "/lab-blog/", "/project-sync/", "/usage-jobs/", "https://labhost.tailnet-example.ts.net/new?agentId=main", "/research-bureau/", "/bargain-hunter/", "/neural/"]
REMOVED_ROUTES = ("/dashboard/", "/hub-monitor/", "/hub-monitor/api", "/changes/")
PRESERVED_ROUTES = {
    "/arcade/": {"Path": "/opt/lab/.openclaw/arcade"},
    "/chess/": {"Proxy": "http://127.0.0.1:18840/chess/"},
    "/code3/": {"Proxy": "http://127.0.0.1:18832"},
    "/dreams/": {"Path": "/opt/lab/.openclaw/dream-gallery"},
    "/wiki/": {"Path": "/opt/lab/.openclaw/staging/changes-dashboard-release/payload/wiki"},
}


def command(*args):
    return subprocess.run(args, check=True, text=True, capture_output=True).stdout


class Links(html.parser.HTMLParser):
    def __init__(self):
        super().__init__()
        self.hrefs = []
        self.card_count = 0

    def handle_starttag(self, tag, attrs):
        if tag == "a":
            self.hrefs.append(dict(attrs).get("href"))
        if tag == "article" and "card" in dict(attrs).get("class", "").split():
            self.card_count += 1


def require(condition, message):
    if not condition:
        raise AssertionError(message)
    print(f"PASS {message}")


def main():
    with urllib.request.urlopen(BASE + "/", timeout=10) as response:
        page = response.read().decode("utf-8")
        require(response.status == 200, "home route responds over tailnet HTTPS")

    parser = Links()
    parser.feed(page)
    require(parser.hrefs == EXPECTED_LINKS, "homepage preserves existing links and adds Mission Control")
    before_home = Path(__file__).parent / "backups/usage-jobs-20261013T222725Z/index.html"
    before_parser = Links()
    before_parser.feed(before_home.read_text(encoding="utf-8"))
    before_links = [href for href in before_parser.hrefs if href != "/hal-scorecard/"]
    expected_after = before_links.copy()
    expected_after.insert(0, "/lab-dashboard/")
    expected_after.insert(expected_after.index("https://labhost.tailnet-example.ts.net/new?agentId=main"), "/usage-jobs/")
    require(parser.hrefs == expected_after,
            "every prior homepage href remains in order with one Mission Control and one Usage & Jobs link")
    require(parser.card_count == before_parser.card_count + 1 and parser.hrefs.count("/lab-dashboard/") == 1,
            "homepage adds Mission Control while retiring the standalone Scorecard card")
    require("Change Tracker" not in page and "/api/lab/change-tracker" not in page and
            "OpenClaw Admin" in page and "https://labhost.tailnet-example.ts.net/new?agentId=main" in page,
            "homepage preserves existing cards and the OpenClaw Admin link")
    for path in ("/lab-dashboard/", "/neural/", "/project-sync/", "/lab-blog/", "/research-bureau/", "/usage-jobs/"):
        with urllib.request.urlopen(BASE + path, timeout=10) as response:
            require(response.status == 200, f"dashboard route {path} responds over tailnet HTTPS")
    try:
        urllib.request.urlopen(BASE + "/hal-scorecard/", timeout=10)
    except urllib.error.HTTPError as exc:
        require(exc.code == 404, "retired standalone Scorecard frontend route returns 404")
    else:
        raise AssertionError("retired standalone Scorecard frontend route is still served")

    with urllib.request.urlopen(BASE + "/lab-dashboard/", timeout=10) as response:
        mission_control = response.read().decode("utf-8")
        require("/hal-scorecard/" not in mission_control and "HAL Scorecard" not in mission_control,
                "Mission Control has no retired Scorecard navigation or specialist link")

    for asset in ("styles.css", "app.js"):
        with urllib.request.urlopen(BASE + f"/usage-jobs/{asset}", timeout=10) as response:
            content = response.read().decode("utf-8")
            require(response.status == 200 and len(content) < 100_000,
                    f"Usage & Jobs {asset} is served as a bounded static asset")
            if asset == "app.js":
                require("visibilitychange" in content and "cache:\"no-store\"" in content.replace(" ", "") and
                        "innerHTML" not in content and "refreshMs=30000" in content.replace(" ", "") and
                        "/api/lab/hal-scorecard" in content,
                        "Usage & Jobs refreshes safely every 30 seconds and renders Scorecard projection text without HTML injection")

    api_request = urllib.request.Request("https://labhost.tailnet-example.ts.net:9443/api/lab/usage-jobs",
        headers={"Origin": "https://labhost.tailnet-example.ts.net:8443"})
    with urllib.request.urlopen(api_request, timeout=5) as response:
        usage_jobs = json.load(response)
        require(response.status == 200 and response.headers.get("Cache-Control") == "no-store" and
                response.headers.get("Access-Control-Allow-Origin") == "https://labhost.tailnet-example.ts.net:8443",
                "Usage & Jobs API is available with no-store and existing-origin CORS")
    require(usage_jobs.get("status") in {"loading", "partial", "complete"} and
            set(usage_jobs.get("agents", {})) == {"main", "neural", "email-agent", "security-agent", "research-analysis-agent"},
            "Usage & Jobs API returns the fixed five-agent projection without raw records")
    usage_encoded = json.dumps(usage_jobs).lower()
    require(not any(secret in usage_encoded for secret in ("password=", "authorization:", "api_key", "private key", "prompt")),
            "Usage & Jobs API excludes prompts, credentials, and private key text")

    with urllib.request.urlopen(BASE + "/wiki/change-tracker/", timeout=10) as response:
        change_page = response.read().decode("utf-8")
        require(response.status == 200 and "Change Tracker" in change_page,
                "nested Change Tracker page responds over the existing wiki route")
    for asset in ("styles.css", "app.js"):
        with urllib.request.urlopen(BASE + f"/wiki/change-tracker/{asset}", timeout=10) as response:
            require(response.status == 200 and int(response.headers.get("Content-Length", "0")) < 100_000,
                    f"Change Tracker {asset} is served as a bounded static asset")

    api_request = urllib.request.Request(BASE.replace(":8443", ":9443") + "/api/lab/research-bureau",
                                         headers={"Origin": "https://labhost.tailnet-example.ts.net:8443"})
    with urllib.request.urlopen(api_request, timeout=10) as response:
        bureau = json.load(response)
        require(response.status == 200 and response.headers.get("Cache-Control") == "no-store",
                "Research Bureau API responds read-only with no-store")
        require(bureau.get("status") == "verified" and len(bureau.get("assets", [])) == 10,
                "Research Bureau endpoint projects all ten live assets")
        require(any(asset.get("sources") and asset.get("evidence") for asset in bureau["assets"]),
                "Research Bureau endpoint includes source and evidence detail")
        require(any(asset.get("passes") for asset in bureau["assets"]),
                "Research Bureau endpoint includes pass history")

    change_request = urllib.request.Request(BASE.replace(":8443", ":9443") + "/api/lab/change-tracker",
        headers={"Origin": "https://labhost.tailnet-example.ts.net:8443"})
    with urllib.request.urlopen(change_request, timeout=10) as response:
        tracker = json.load(response)
        require(response.status == 200 and response.headers.get("Cache-Control") == "no-store",
                "Change Tracker endpoint responds read-only with no-store")
        require(tracker.get("status") == "verified" and isinstance(tracker.get("events"), list)
                and len(tracker["events"]) <= 100,
                "Change Tracker returns a bounded verified projection")
        require(len(tracker.get("sources", [])) == 2 and all(source.get("status") in {"available", "unavailable"}
                for source in tracker["sources"]), "Project Sync and CODE3 coverage are explicit")
        forbidden = ("d5f6905d-6514-4ed8-a869-8d632fb46582", "7dd7ed16-512a-4627-8975-0ea6d02d0d2f",
                     "session_id", "prompt", "token", "127.0.0.1", "tailnet000000")
        encoded = json.dumps(tracker)
        require(not any(value in encoded for value in forbidden),
                "Change Tracker projection omits private identifiers, prompts, credentials, and addresses")
        if not tracker["events"]:
            require(tracker["status"] == "verified" and all(source["status"] == "available" for source in tracker["sources"]),
                    "empty Change Tracker feed is backed by available owner sources")

    scorecard_request = urllib.request.Request(BASE.replace(":8443", ":9443") + "/api/lab/hal-scorecard",
        headers={"Origin": "https://labhost.tailnet-example.ts.net:8443"})
    with urllib.request.urlopen(scorecard_request, timeout=10) as response:
        scorecard = json.load(response)
        require(response.status == 200 and response.headers.get("Cache-Control") == "no-store",
                "HAL Scorecard endpoint responds read-only with no-store")
        require(scorecard.get("status") == "available" and len(scorecard.get("sources", [])) == 2
                and len(scorecard.get("records", [])) <= 100,
                "HAL Scorecard returns a bounded Project Sync and CODE3 projection")
        require(all(source.get("scan_limit") == 50 and source.get("status") in {"available", "unavailable"}
                    for source in scorecard["sources"]), "HAL Scorecard reports fixed source scan caps and availability")
        expected_record_fields = {"task_id", "label", "outcome", "source", "phase", "status", "created_at",
                                  "started_at", "finished_at", "turnaround_seconds", "evidence"}
        require(all(set(record) == expected_record_fields and isinstance(record.get("label"), str) and record["label"]
                    and isinstance(record.get("outcome"), str) and record["outcome"] and record.get("task_id")
                    for record in scorecard["records"]),
                "HAL Scorecard exposes only the approved readable fields and retains secondary IDs")
        require(all(record["phase"] == "UNKNOWN" for record in scorecard["records"] if record["source"] == "CODE3"),
                "CODE3 phases remain UNKNOWN without a proven GO/LGM mapping")
        encoded = json.dumps(scorecard)
        forbidden = ("session_id", "prompt", "token", "127.0.0.1", "tailnet000000", "raw", "password")
        require(not any(value in encoded.lower() for value in forbidden),
                "HAL Scorecard projection excludes private prompts, credentials, and arbitrary evidence")

    status = json.loads(command("tailscale", "serve", "status", "--json"))
    handlers = status["Web"]["labhost.tailnet-example.ts.net:8443"]["Handlers"]
    before = json.loads((Path(__file__).parent / "backups/usage-jobs-20261013T222725Z/tailscale-serve-status.json").read_text())
    before_handlers = before["Web"]["labhost.tailnet-example.ts.net:8443"]["Handlers"]
    require(status.get("Web") == before.get("Web"), "all Tailscale Serve route maps are unchanged from the pre-change snapshot")
    require(handlers == before_handlers, "existing Tailscale Serve handlers are unchanged from the pre-change snapshot")
    require(handlers.get("/") == {"Path": "/opt/lab/.openclaw/projects/home-launcher"},
            "Tailscale Serve root points to the static home project")
    for path, target in PRESERVED_ROUTES.items():
        require(handlers.get(path) == target, f"existing {path} route target is preserved")
        with urllib.request.urlopen(BASE + path, timeout=10) as response:
            require(response.status == 200, f"existing {path} still responds over tailnet")
    for path in REMOVED_ROUTES:
        require(path not in handlers, f"removed {path} handler is absent")
        try:
            urllib.request.urlopen(BASE + path, timeout=10)
        except urllib.error.HTTPError as exc:
            require(exc.code == 404, f"removed {path} returns 404")
        else:
            raise AssertionError(f"removed {path} did not return 404")

    serve_text = command("tailscale", "serve", "status")
    require("(tailnet only)" in serve_text, "Tailscale Serve reports a tailnet-only listener")
    funnel_text = command("tailscale", "funnel", "status")
    allow_funnel = []

    def walk(value):
        if isinstance(value, dict):
            if "AllowFunnel" in value:
                allow_funnel.append(value["AllowFunnel"])
            for nested in value.values():
                walk(nested)
        elif isinstance(value, list):
            for nested in value:
                walk(nested)

    walk(status)
    require(not any(allow_funnel), "no Serve handler allows Funnel")
    require("No serve config" in funnel_text or "(tailnet only)" in funnel_text,
            "Funnel status shows no public exposure")
    print("PASS focused verification complete")


if __name__ == "__main__":
    try:
        main()
    except Exception as exc:
        print(f"FAIL {exc}", file=sys.stderr)
        sys.exit(1)
