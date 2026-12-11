"""Keep genuine released arrivals separate from rolling retrospective tests."""
from datetime import date, timedelta
import json
from pathlib import Path

import numpy as np
import requests

DAY = timedelta(days=1)
LEDGER_PATH = Path("static/files/border-arrivals-issues.json")
LEDGER_URL = "https://liu-yu-chen.github.io/files/border-arrivals-issues.json"


def normal_arrivals(dates, observed, targets, is_ordinary):
    """Median of the latest eight ordinary occurrences of each weekday."""
    totals = observed[:, ::2].sum(axis=1)
    ordinary = {weekday: [] for weekday in range(7)}
    for day, count in zip(reversed(dates), reversed(totals), strict=True):
        matches = ordinary[day.weekday()]
        if len(matches) < 8 and is_ordinary(day):
            matches.append(int(count))
    return [int(round(float(np.median(ordinary[d.weekday()]))))
            if len(ordinary[d.weekday()]) >= 3 else None for d in targets]


def validate_issue(issue):
    issued = date.fromisoformat(issue["issued"])
    cutoff = date.fromisoformat(issue["cutoff"])
    if cutoff >= issued or len(issue["arrivals"]) != 30 or any(
            type(n) is not int or n < 0 for n in issue["arrivals"]):
        raise ValueError("Invalid arrival forecast issue")
    return issued


def previous_issues(root, base, request, use_local=False):
    seed = json.loads((base / "published_seed.json").read_text(encoding="utf-8"))
    if use_local:
        return seed
    try:
        # Bypass a just-deployed cached response. The ledger only becomes available
        # from the site after a successful deployment, unlike the workflow cache.
        from time import time_ns
        response = request(LEDGER_URL, params={"v": time_ns()}, retries=2)
    except requests.HTTPError as error:
        if error.response is not None and error.response.status_code == 404:
            return seed  # First rollout, before this static asset exists.
        raise
    payload = response.json()
    if payload["schema"] != 1 or not isinstance(payload["issues"], list) or not payload["issues"]:
        raise ValueError("Invalid published arrival forecast ledger")
    return [*seed, *payload["issues"]]


def compare_releases(issues, today, dates, observed):
    indexed = {validate_issue(i): i for i in issues}
    actual = dict(zip(dates, observed[:, ::2].sum(axis=1).tolist(), strict=True))
    by_lead = []
    for lead in (1, 3, 7):
        rows = []
        for issued, issue in sorted(indexed.items(), reverse=True):
            target = issued + lead * DAY
            if target in actual:
                pred = issue["arrivals"][lead - 1]
                rows.append({"date": target.isoformat(), "issued": issued.isoformat(),
                             "forecast": pred, "actual": actual[target], "error": pred - actual[target]})
        denominator = sum(row["actual"] for row in rows)
        by_lead.append({"lead": lead, "n": len(rows), "rows": rows[:14],
                        "wape": round(sum(abs(row["error"]) for row in rows) / denominator * 100, 2)
                        if denominator else None})
    return by_lead


def save_ledger(root, releases, new, publish):
    if not publish:
        return
    # Earliest released issue for each issue date remains frozen on rebuild.
    # Retain the latest 120 distinct issue dates.
    indexed = {}
    for issue in [*releases, new]:
        indexed.setdefault(validate_issue(issue), issue)
    records = [indexed[d] for d in sorted(indexed)[-120:]]
    path = root / LEDGER_PATH
    temp = path.with_suffix(".tmp")
    temp.write_text(json.dumps({"schema": 1, "issues": records},
                               ensure_ascii=False, separators=(",", ":")) + "\n", encoding="utf-8")
    temp.replace(path)
