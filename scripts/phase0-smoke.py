#!/usr/bin/env python3
"""Prism phase-zero integration probe. Does not submit content or open login sessions."""
import argparse
import time
import uuid

import httpx

PLATFORMS = {
    "douyin": {"douyin"},
    "xiaohongshu": {"xiaohongshu"},
    "bilibili": {"bilibili"},
    "wechat": {"wechat", "wechat_mp"},
    "channels": {"channels", "tencent"},
}
PREVIEWS = (
    "preview_note_douyin", "preview_xiaohongshu", "preview_note_xiaohongshu",
    "preview_note_wechat_mp", "preview_video_channels",
)


def check(condition, reason):
    if not condition:
        raise RuntimeError(reason)


def crawl(client, platform, account):
    # Never pass an empty list: the server would select all accounts.
    check(isinstance(account, str) and account.strip(), "missing account")
    root = "/api/v1/official-data/crawler/"
    response = client.post(root + "run", json={"platform": platform, "account_ids": [account]})
    job = response.raise_for_status().json()["data"]
    deadline = time.monotonic() + 180
    while job["status"] == "running" and time.monotonic() < deadline:
        time.sleep(0.5)
        job = client.get(root + "status/" + job["job_id"]).raise_for_status().json()["data"]
    check(job["status"] != "running", "timeout, check job status before retrying")
    return job


def probe(client):
    for port in (7000, 7001):
        response = client.get(f"http://127.0.0.1:{port}/health")
        response.raise_for_status()
        print(port, response.json()["status"])
    for path in ["account", "publish/matrix", "analytics", "official-data"]:
        page = client.get("http://127.0.0.1:3000/" + path)
        check(page.status_code == 200, f"{path} HTTP {page.status_code}")
        print(path, "HTTP 200")
    root = "/api/v1/tool-catalog/"
    # This tool can publish if preview=False. Retrieve its schema only.
    schema = client.get(root + "publish_video_to_douyin").raise_for_status().json()
    check("preview" in schema["result"]["parameters"]["properties"], "missing video preview option")
    print("douyin video: preview schema present, no invocation")
    for name in PREVIEWS:
        response = client.post(root + name, json={})
        check(response.status_code == 400 and "account_file" in response.json().get("detail", ""),
              name + " did not reject missing account as expected")
        print(name, "rejected empty request")
    for platform in PLATFORMS:
        for path in ("accounts", "works", "daily"):
            r = client.get("/api/v1/official-data/" + path, params={"platform": platform})
            check(r.raise_for_status().json()["success"], platform + " query failed")
        job = crawl(client, platform, "missing-" + uuid.uuid4().hex)
        result = job["result"]
        check(job["status"] == "failed" and result["total_accounts"] == 0 and result["errors"],
              platform + " unexpected result for nonexistent account")
        print(platform, "3 queries OK, nonexistent account rejected")


def collect_one(client, platform):
    response = client.get("/api/v1/accounts/", params={"limit": 1000}).raise_for_status().json()
    check(response["total"] == len(response["items"]), "account list incomplete")
    matches = [a for a in response["items"] if a["platform"] in PLATFORMS[platform]]
    check(len(matches) == 1, f"{platform}: expected exactly one bound account, got {len(matches)}")
    record = matches[0]
    job = crawl(client, platform, record.get("account_id") or record.get("id"))
    result = job["result"] or {}
    check(result.get("total_accounts") == result.get("success_accounts") == 1,
          platform + " collection failed, check local app")
    receipt = result["results"][0]["receipt"]
    print(platform, "works:", receipt["works"]["total"], "daily:", receipt["daily"]["total"],
          "synced:", receipt["syncedAnalytics"])
    if not receipt["works"]["total"]:
        print("No posts returned. Collection of work metrics remains unverified.")


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--collect", choices=PLATFORMS,
                        help="Opt in to read one bound creator account and save its metrics locally.")
    args = parser.parse_args()
    try:
        with httpx.Client(base_url="http://127.0.0.1:7000", trust_env=False, timeout=65) as api:
            if args.collect:
                collect_one(api, args.collect)
            else:
                probe(api)
    except RuntimeError as exc:
        raise SystemExit(str(exc)) from None
    except (httpx.HTTPError, KeyError, ValueError, TypeError, IndexError) as exc:
        raise SystemExit(f"{type(exc).__name__}: check local services and logs") from None
