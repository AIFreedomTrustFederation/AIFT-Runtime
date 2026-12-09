"""Bounded, public-only Federation evidence. No credentials, prompts or model calls."""
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timezone
import http.client
import json
import re
import threading
import time

ORG = "AIFreedomTrustFederation"
REPOS = ("AI-Freedom-Trust", "AIFT-Genesis", "AIFT-OS", "AIFT-Runtime",
         "AIFT-Forge", "VPS", "www.aifreedomtrust.com")
SCHEMA = "aift.federation.public-evidence.v1"
SHA = re.compile(r"^[a-f0-9]{40}$")
MAX_BYTES = 2 * 1024 * 1024
# Unauthenticated GitHub REST: 60 requests/hour per IP. A refresh makes up to 3 requests for each of
# the 7 repositories (21), so a 30-minute cache keeps continuous use at <= 42 requests per hour.
DEFAULT_TTL = 1800
# GitHub's primary window is one hour, so a genuine reset is never further away than that. A
# secondary-limit Retry-After is honoured up to the same bound. Anything else is not trusted.
MAX_HOLD = 3600
_EPOCH = re.compile(r"[0-9]{1,10}")   # ASCII digits only; 10 digits reach year 2286
_SECONDS = re.compile(r"[0-9]{1,5}")
_CAUGHT = (OSError, ValueError, KeyError, TypeError, http.client.HTTPException)


def parse_reset(value, now):
    """A primary-limit reset epoch only if it is ASCII decimal, in the future and within MAX_HOLD."""
    if not isinstance(value, str) or not _EPOCH.fullmatch(value):
        return None
    epoch = int(value)
    return epoch if now < epoch <= now + MAX_HOLD else None


def parse_retry_after(value, now):
    """Secondary-limit Retry-After in delta-seconds (1..MAX_HOLD) as an epoch; HTTP-dates are not trusted."""
    if not isinstance(value, str) or not _SECONDS.fullmatch(value):
        return None
    seconds = int(value)
    return int(now) + seconds if 0 < seconds <= MAX_HOLD else None


class RateLimited(ValueError):
    """GitHub refused the request because of a rate limit.

    ``primary``: the per-IP hourly quota is used up (403/429 with x-ratelimit-remaining 0).
    ``secondary``: an abuse/concurrency limit (403 with Retry-After, or 429). ``reset_epoch`` is a
    validated epoch or None, in which case callers back off for one cache period instead.
    """

    def __init__(self, reset_epoch, kind="primary"):
        super().__init__("GitHub rate limit reached")
        self.reset_epoch = reset_epoch
        self.kind = kind


def fetch(path):
    # Fixed HTTPS host; no redirects, credentials, user input or proxy forwarding.
    conn = http.client.HTTPSConnection("api.github.com", timeout=5)
    try:
        conn.request("GET", path, headers={"User-Agent": "AIFT-Runtime-evidence/1",
                     "Accept": "application/vnd.github+json",
                     "X-GitHub-Api-Version": "2022-11-28"})
        response = conn.getresponse()
        if response.status in (403, 429):
            now = time.time()
            if response.getheader("x-ratelimit-remaining") == "0":
                raise RateLimited(parse_reset(response.getheader("x-ratelimit-reset"), now), "primary")
            retry = response.getheader("retry-after")
            if retry is not None or response.status == 429:
                raise RateLimited(parse_retry_after(retry, now), "secondary")
        if response.status != 200:
            raise ValueError("GitHub HTTP " + str(response.status))
        data = response.read(MAX_BYTES + 1)
        if len(data) > MAX_BYTES:
            raise ValueError("GitHub response exceeds limit")
        try:
            return json.loads(data)
        except RecursionError:  # deeply nested JSON: a bounded refusal, never a crash
            raise ValueError("GitHub response nested too deeply") from None
    finally:
        conn.close()


def repository_evidence(repo, get=fetch):
    if repo not in REPOS:
        raise ValueError("repository not allowlisted")
    base = f"/repos/{ORG}/{repo}"
    url = f"https://github.com/{ORG}/{repo}"
    row = {"repository": repo, "source": url, "main_sha": None,
           "pull_requests": None, "workflow_runs": None, "errors": []}

    def limited(exc):
        # Never let a malformed or out-of-range reset abort the report.
        epoch = exc.reset_epoch if type(exc.reset_epoch) is int and exc.reset_epoch > 0 else None
        try:
            when = datetime.fromtimestamp(epoch, timezone.utc).isoformat() if epoch else "unknown"
        except (OverflowError, OSError, ValueError):
            epoch, when = None, "unknown"
        row["rate_limited_until"] = epoch
        if getattr(exc, "kind", "primary") == "secondary":
            row["errors"].append(f"GitHub secondary rate limit; retry after {when}")
        else:
            row["errors"].append(f"GitHub rate limit reached (unauthenticated: 60 requests/hour per IP); resets {when}")

    try:
        sha = get(base + "/branches/main")["commit"]["sha"]
        if not isinstance(sha, str) or not SHA.fullmatch(sha):
            raise ValueError("invalid commit")
        row["main_sha"] = sha
    except RateLimited as exc:
        limited(exc)
        return row
    except _CAUGHT:
        row["errors"].append("main unavailable")
    try:
        prs = get(base + "/pulls?state=open&base=main&per_page=100")
        if not isinstance(prs, list) or len(prs) > 100:
            raise ValueError("invalid pulls")
        nums = [p["number"] for p in prs]
        if any(type(n) is not int or n <= 0 for n in nums):
            raise ValueError("invalid pull number")
        row["pull_requests"] = {"numbers": nums, "possibly_truncated": len(nums) == 100}
    except RateLimited as exc:
        limited(exc)
        return row
    except _CAUGHT:
        row["errors"].append("pull requests unavailable")
    if row["main_sha"]:
        try:
            result = get(base + "/actions/runs?head_sha=" + row["main_sha"] + "&branch=main&per_page=30")
            runs = result["workflow_runs"]
            total = result["total_count"]
            if not isinstance(runs, list) or len(runs) > 30 or type(total) is not int or total < len(runs):
                raise ValueError("invalid workflow list")
            safe = []
            for run in runs:
                if run["head_sha"] != row["main_sha"] or run["head_branch"] != "main":
                    raise ValueError("wrong head")
                if type(run["id"]) is not int or run["id"] <= 0:
                    raise ValueError("invalid run ID")
                status = run["status"]
                conclusion = run["conclusion"]
                if status not in ("queued", "in_progress", "completed", "requested", "waiting", "pending"):
                    raise ValueError("unknown workflow status")
                if conclusion not in (None, "success", "failure", "neutral", "cancelled", "skipped",
                                      "timed_out", "action_required", "stale", "startup_failure"):
                    raise ValueError("unknown conclusion")
                safe.append({"id": run["id"], "status": status, "conclusion": conclusion})
            row["workflow_runs"] = {"runs": safe, "total": total, "truncated": total > len(safe)}
        except RateLimited as exc:
            limited(exc)
        except _CAUGHT:
            row["errors"].append("exact-main workflow runs unavailable")
    return row


class PublicEvidence:
    """One refresh at a time; short-lived cache limits API use. No disk persistence."""
    def __init__(self, get=fetch, ttl=DEFAULT_TTL, clock=time.monotonic, wall=time.time):
        self.get = get
        self.ttl = ttl
        self.lock = threading.Lock()
        self.clock, self.wall = clock, wall
        self.snapshot = None
        self.when = 0
        self.hold_until = 0.0  # wall-clock epoch: no GitHub requests before the rate-limit reset

    def report(self):
        with self.lock:
            fresh = self.clock() - self.when < self.ttl
            held = self.wall() < self.hold_until
            if self.snapshot is not None and (fresh or held):
                return {**self.snapshot, "cached": True}
            with ThreadPoolExecutor(max_workers=7) as pool:
                rows = list(pool.map(lambda repo: repository_evidence(repo, self.get), REPOS))
            self.snapshot = {"schema": SCHEMA, "observed_at": datetime.now(timezone.utc).isoformat(),
                             "scope": "seven allowlisted public repositories; main only",
                             "repositories": rows, "cached": False,
                             "limitations": ["No private repositories, deployment or device acceptance.",
                                             "Workflow runs are observations, not required-check or release approval."]}
            now = self.wall()
            resets = [r["rate_limited_until"] for r in rows
                      if type(r.get("rate_limited_until")) is int and now < r["rate_limited_until"] <= now + MAX_HOLD]
            limited = [r for r in rows if "rate_limited_until" in r]
            if limited:
                # Back off until every applicable deadline has passed: each validated reset, plus one
                # cache period for any repository whose reset was missing or not trusted.
                deadlines = list(resets)
                if any(r["rate_limited_until"] not in resets for r in limited):
                    deadlines.append(now + self.ttl)
                self.hold_until = max(deadlines)
                self.snapshot["rate_limited_until"] = int(self.hold_until)
            self.when = self.clock()
            return self.snapshot
