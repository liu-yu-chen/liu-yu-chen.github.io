"""Refresh the public Shenzhen–Hong Kong land-border forecast."""
import argparse
import csv
from concurrent.futures import ThreadPoolExecutor
from datetime import date, datetime, timedelta, timezone
from io import StringIO
import json
from pathlib import Path
import re
from urllib.parse import urljoin

from bs4 import BeautifulSoup
import numpy as np
import requests
from requests.adapters import HTTPAdapter
from urllib3.util.retry import Retry

from official_context import BRANDHK, WARNINGS, government_events, weather_risk
from verification import compare_releases, normal_arrivals, previous_issues, save_ledger

ROOT = Path(__file__).resolve().parents[2]
BASE = Path(__file__).resolve().parent
TARGET = ROOT / "data/border_forecast.json"
IMMD = "https://www.immd.gov.hk/opendata/eng/transport/immigration_clearance/statistics_on_daily_passenger_traffic.csv"
HKO = "https://data.weather.gov.hk/weatherAPI/opendata/weather.php?dataType=fnd&lang=sc"
METEO = "https://api.open-meteo.com/v1/forecast"
HKCEC = "https://www.hkcec.com/en/event-calendar"
AWE = "https://www.asiaworld-expo.com/en-us/whats-on/upcoming-events/"
SWITCH = date(2026, 10, 12)
START = date(2023, 3, 1)
DAY = timedelta(days=1)
HK_TIME = timezone(timedelta(hours=8))
PORTS = (
    ("Lo Wu", "羅湖 / Luohu"),
    ("Lok Ma Chau Spur Line", "福田 / Futian"),
    ("Heung Yuen Wai", "蓮塘 / Liantang"),
    ("Shenzhen Bay", "深圳灣 / Shenzhen Bay"),
    ("Man Kam To", "文錦渡 / Wenjindu"),
    ("Huanggang", "皇崗走廊 / Huanggang corridor"),
)
DIRECTIONS = ("Arrival", "Departure")
CALENDAR = json.loads((BASE / "holidays.json").read_text(encoding="utf-8"))
HOLIDAYS = {region: {date.fromisoformat(x) for x in CALENDAR[region]} for region in ("hk", "cn", "makeup")}


def request(url, params=None, retries=1):
    with requests.Session() as session:
        retry = Retry(total=retries, backoff_factor=1, status_forcelist=(429, 500, 502, 503, 504))
        session.mount("https://", HTTPAdapter(max_retries=retry))
        response = session.get(url, params=params, timeout=(8, 20))
        response.raise_for_status()
        return response


def days(first, last):
    return [first + n * DAY for n in range((last - first).days + 1)]


def passenger_panel(raw, today):
    indexed = {}
    controls = {port for port, _ in PORTS} | {"Lok Ma Chau"}
    for row in csv.DictReader(StringIO(raw)):
        control = row["Control Point"]
        direction = row["Arrival / Departure"]
        if control not in controls or direction not in DIRECTIONS:
            continue
        day = datetime.strptime(row["Date"], "%d-%m-%Y").date()
        if not START <= day < today:
            continue
        key = (day, control, direction)
        total = int(row["Total"])
        if key in indexed or total < 0:
            raise ValueError(f"Invalid official observation {key}")
        indexed[key] = total
    last_observed = max(key[0] for key in indexed)
    observed = []
    for day in days(START, last_observed):
        keys = []
        for port, _ in PORTS:
            for direction in DIRECTIONS:
                names = [port]
                if port == "Huanggang" and day <= SWITCH:
                    names = ["Lok Ma Chau"] if day < SWITCH else ["Lok Ma Chau", port]
                keys.append([(day, control, direction) for control in names])
        if not all(key in indexed for group in keys for key in group):
            # A partially published final day should not become a training observation.
            if day == last_observed:
                break
            raise ValueError(f"Missing observation inside the history on {day}")
        observed.append([sum(indexed[key] for key in group) for group in keys])
    return days(START, START + (len(observed) - 1) * DAY), np.asarray(observed)


def calendar_features(day):
    angle = 2 * np.pi * (day.timetuple().tm_yday - 1) / 365.25
    features = [1, *(day.weekday() == n for n in range(1, 7)), np.sin(angle), np.cos(angle)]
    for region in ("hk", "cn"):
        holidays = HOLIDAYS[region]
        features.extend((
            day in holidays,
            day + DAY in holidays and day not in holidays,
            day - DAY in holidays and day not in holidays,
        ))
    return [*features, day in HOLIDAYS["makeup"]]


def predict(dates, observed, future):
    """Calendar ridge with recent-level adjustment and corridor regime change."""
    x = np.asarray([calendar_features(day) for day in dates], dtype=float)
    xf = np.asarray([calendar_features(day) for day in future], dtype=float)
    y = np.log1p(observed)
    ages = np.arange(len(dates) - 1, -1, -1)
    weights = np.exp2(-ages / 240)
    penalty = np.diag([0, *([4] * (x.shape[1] - 1))])
    xtw = x.T * weights
    coefficients = np.linalg.solve(xtw @ x + penalty, xtw @ y)
    expected = xf @ coefficients
    residue = y - x @ coefficients
    recent = min(len(dates), 28)
    residual_shift = np.median(residue[-recent:], axis=0)
    if dates[-1] > SWITCH:
        post_opening = min(recent, (dates[-1] - SWITCH).days)
        # The old checkpoint weekday profile does not determine the new corridor profile.
        for weekday in range(7):
            matching = [i for i in range(-post_opening, 0) if dates[i].weekday() == weekday]
            if matching:
                mask = np.asarray([day.weekday() == weekday for day in future])
                expected[mask, -2:] = np.median(y[matching, -2:] - x[matching, 9:] @ coefficients[9:, -2:], axis=0)
                # Preserve the holiday adjustment estimated from the historical corridor.
                expected[mask, -2:] += xf[mask, 9:] @ coefficients[9:, -2:]
        residual_shift[-2:] = 0
    return np.maximum(0, np.rint(np.expm1(expected + residual_shift))).astype(int)


def evaluate(dates, observed):
    origins, errors = [], []
    for end in range(len(dates) - 30 - 11 * 7, len(dates) - 29, 7):
        future = dates[end:end + 30]
        pred = predict(dates[:end], observed[:end], future).sum(axis=1)
        naive = np.tile(observed[end - 7:end].sum(axis=1), 5)[:30]
        actual = observed[end:end + 30].sum(axis=1)
        errors.append(np.column_stack((abs(pred - actual), abs(naive - actual), actual)))
        origins.append(dates[end - 1].isoformat())
    scores = np.stack(errors)

    def wape(block):
        return [round(float(block[:, :, n].sum() / block[:, :, 2].sum() * 100), 2) for n in (0, 1)]

    return {"origins": origins, "days7_wape": wape(scores[:, :7]), "days30_wape": wape(scores)}


def arrivals_backtest(dates, observed):
    # Mimic forecast target = issue date + 1, with typical actual cutoff = issue date - 1.
    # Evaluate a fixed one-day-ahead issue forecast on each recent observed date.
    rows = []
    for i in range(max(58, len(dates) - 30), len(dates)):
        sample_dates, sample = dates[:i-1], observed[:i-1]
        target = dates[i]
        forecast = int(predict(sample_dates, sample, [target])[0, ::2].sum())
        actual = int(observed[i, ::2].sum())
        baseline = int(observed[i-7, ::2].sum())
        rows.append((forecast, baseline, actual, target.isoformat()))
    total = sum(r[2] for r in rows)
    return {"n": len(rows), "cutoff_lag": 1,
            "first": dates[-len(rows)].isoformat(), "last": dates[-1].isoformat(),
            "rows": [{"date": r[3], "forecast": r[0], "actual": r[2], "error": r[0] - r[2]}
                     for r in reversed(rows[-7:])],
            "wape": [round(sum(abs(r[j] - r[2]) for r in rows) / total * 100, 2)
                     for j in (0, 1)] if total else []}


def ordinary(day):
    return day > SWITCH and all(d not in HOLIDAYS[k]
        for k in ("hk", "cn", "makeup") for d in (day - DAY, day, day + DAY))


def current_warnings():
    try:
        result = request(WARNINGS, retries=0).json()
        if not isinstance(result, dict):
            raise ValueError("Invalid weather warnings response")
        titles = [w["name"] for w in result.values()
                  if isinstance(w, dict) and w.get("actionCode") != "CANCEL" and w.get("name")]
        return {"available": True, "titles": titles, "url": "https://www.hko.gov.hk/en/wxinfo/climat/warndb/warndb1.shtml"}
    except (requests.RequestException, ValueError, KeyError):
        return {"available": False, "titles": [], "url": WARNINGS}


def weather(today):
    utc8 = "Asia/Hong_Kong"
    entries = {}
    statuses = {}
    try:
        hko = request(HKO).json()
        rows = hko["weatherForecast"]
        if not today - DAY <= datetime.fromisoformat(hko["updateTime"]).date() <= today:
            raise ValueError("stale Hong Kong Observatory forecast")
        entries["hk"] = {
            datetime.strptime(item["forecastDate"], "%Y%m%d").date(): {
                "min": item["forecastMintemp"]["value"], "max": item["forecastMaxtemp"]["value"],
                "description": item["forecastWeather"],
            }
            for item in rows
        }
        statuses["hk_weather"] = {"provider": "HKO", "url": HKO, "available": bool(rows)}
    except (requests.RequestException, ValueError, KeyError) as error:
        print(f"HKO: {type(error).__name__}", flush=True)
    for city, coordinate in (("hk", (22.32, 114.17)), ("sz", (22.54, 114.06))):
        if city in entries:
            continue
        statuses[f"{city}_weather"] = {"provider": "Open-Meteo", "url": "https://open-meteo.com/", "available": False}
        try:
            payload = request(METEO, params={
                "latitude": coordinate[0], "longitude": coordinate[1], "timezone": utc8,
                "forecast_days": 9, "daily": "temperature_2m_min,temperature_2m_max,precipitation_probability_max,precipitation_sum,weather_code",
            }).json()["daily"]
            if date.fromisoformat(payload["time"][0]) != today:
                raise ValueError("stale Open-Meteo forecast")
            entries[city] = {
                date.fromisoformat(day): {"min": lo, "max": hi, "rain_probability": rain, "precipitation_mm": mm, "code": code}
                for day, lo, hi, rain, mm, code in zip(payload["time"], payload["temperature_2m_min"],
                    payload["temperature_2m_max"], payload["precipitation_probability_max"],
                    payload["precipitation_sum"], payload["weather_code"], strict=True)
            }
            statuses[f"{city}_weather"]["available"] = bool(entries[city])
        except (requests.RequestException, ValueError, KeyError) as error:
            print(f"{city} weather: {type(error).__name__}", flush=True)
    return entries, statuses


def event_rows(source, start, end):
    if source == AWE:
        soup = BeautifulSoup(request(source).content, "html.parser", from_encoding="utf-8")
        cards = soup.select("a.event-filter-tab-text")
        if not cards:
            raise ValueError("AWE event calendar layout changed")
        for card in cards:
            label = card.select_one(".event-filter-tab-date").get_text(" ", strip=True)
            match = re.fullmatch(r"(?:(\d{1,2})\s*[-–]\s*)?(\d{1,2}) ([A-Za-z]{3} \d{4})", label)
            if match:
                first, last, month = match.groups()
                yield (datetime.strptime(f"{first or last} {month}", "%d %b %Y").date(),
                       datetime.strptime(f"{last} {month}", "%d %b %Y").date(),
                       card.h3.get_text(" ", strip=True), urljoin(source, card["href"].split("?")[0]))
    else:
        params = {"field_event_start_date_value": start.strftime("%d-%m-%Y"),
                  "field_event_end_date_value": end.strftime("%d-%m-%Y")}
        url = source
        for _ in range(8):
            soup = BeautifulSoup(request(url, params=params).content, "html.parser", from_encoding="utf-8")
            if not soup.select_one(".view-event-calendar"):
                raise ValueError("HKCEC event calendar layout changed")
            for item in soup.select(".event-detail .event-title"):
                label = item.get_text(" ", strip=True)
                dates = re.findall(r"\d{2}/\d{2}/\d{4}", label)
                if dates:
                    yield (datetime.strptime(dates[0], "%d/%m/%Y").date(),
                           datetime.strptime(dates[-1], "%d/%m/%Y").date(),
                           label.split(dates[0], 1)[0].strip(), source)
            more = soup.select_one("a[rel=next]")
            if more is None:
                break
            url, params = urljoin(url, more["href"]), None
        else:
            raise ValueError("HKCEC pagination did not finish")


def fetch_events(start, end):
    statuses, items = {}, []
    for name, source in (("HKCEC", HKCEC), ("AsiaWorld-Expo", AWE)):
        statuses[name] = {"url": source, "available": False}
        try:
            records = set(event_rows(source, start, end))
            items.extend((a, b, name, title, url) for a, b, title, url in records if a <= end and b >= start)
            statuses[name]["available"] = True
        except (requests.RequestException, ValueError, AttributeError, KeyError) as error:
            print(f"{name}: {type(error).__name__}", flush=True)
    for first, last, venue, title, url in json.loads((BASE / "verified_events.json").read_text(encoding="utf-8")):
        a, b = date.fromisoformat(first), date.fromisoformat(last)
        if a <= end and b >= start:
            items.append((a, b, venue, title, url))
    notices, available = government_events(request, start, end, start - DAY)
    statuses["Brand Hong Kong"] = {"url": BRANDHK, "available": available}
    statuses["HKTB (selected verified events)"] = {"url": "https://www.discoverhongkong.com/eng/events.html", "available": True}
    # Prefer the curated Transport Department notice if the same expo appears in the feed.
    for notice in notices:
        a, b, _, title, _ = notice
        if not any(a == x[0] and b == x[1] and "Brands and Products Expo" in title
                   and "Brands and Products Expo" in x[3] for x in items):
            items.append(notice)
    return sorted(set(items)), statuses


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--official-csv", type=Path, help="Locally saved official CSV for reproducible preview")
    parser.add_argument("--archive", type=Path, help="Save validated downloaded official CSV")
    parser.add_argument("--as-of", type=date.fromisoformat)
    parser.add_argument("--preview-only", action="store_true", help="Do not update the public forecast ledger")
    args = parser.parse_args()
    now = datetime.now(HK_TIME)
    today = args.as_of or now.date()
    if (today + 31 * DAY).year > 2027:
        raise ValueError("Update the verified Hong Kong and mainland holiday calendars")
    raw = args.official_csv.read_text(encoding="utf-8-sig") if args.official_csv else request(IMMD, retries=2).content.decode("utf-8-sig")
    dates, observed = passenger_panel(raw, today)
    cutoff = dates[-1]
    delay = (today - cutoff).days
    if not args.official_csv and delay > 3:
        raise ValueError(f"Official observations are {delay} days old ({cutoff})")
    if not args.official_csv and TARGET.exists():
        previous = json.loads(TARGET.read_text(encoding="utf-8"))
        if cutoff < date.fromisoformat(previous["observed_through"]):
            raise ValueError(f"Official data regressed from {previous['observed_through']} to {cutoff}")
    if args.archive:
        args.archive.write_text(raw, encoding="utf-8-sig")
    start = today + DAY
    end = today + 30 * DAY
    next_monday = today + (7 - today.weekday()) * DAY
    future = days(start, end)
    preview = bool(args.official_csv or args.as_of or args.preview_only)
    with ThreadPoolExecutor(max_workers=4) as pool:
        wx_task = pool.submit(weather, today)
        event_task = pool.submit(fetch_events, start, end)
        warnings_task = pool.submit(current_warnings) if not args.as_of else None
        ledger_task = pool.submit(previous_issues, ROOT, BASE, request, preview)
        wx, wx_status = wx_task.result()
        events, event_status = event_task.result()
        warnings = warnings_task.result() if warnings_task else None
        releases = ledger_task.result()
    prediction = predict(dates, observed, future)
    usual = normal_arrivals(dates, observed, future, ordinary)
    output = {
        "as_of": today.isoformat(), "observed_through": cutoff.isoformat(), "observation_lag_days": delay,
        "input_is_archive": bool(args.official_csv), "stale": delay > 3, "next_week": next_monday.isoformat(),
        "ports": [name for _, name in PORTS], "backtest": evaluate(dates, observed),
        "quality": {"retrospective": arrivals_backtest(dates, observed),
                    "released": compare_releases(releases, today, dates, observed),
                    "ledger": not preview},
        "active_warnings": warnings,
        "sources": {"passengers": IMMD, "weather": wx_status, "events": event_status, "holidays": CALENDAR["sources"]},
        "recent_actual": [{"date": d.isoformat(), "counts": v.tolist(), "total": int(v.sum())}
                          for d, v in zip(dates[-30:], observed[-30:], strict=True)],
        "forecast": [
            {"date": d.isoformat(), "counts": v.tolist(), "total": int(v.sum()),
             "usual_arrivals": b, "arrival_delta": int(v[::2].sum()) - b if b else None,
             "arrival_delta_pct": round((int(v[::2].sum()) - b) * 100 / b, 1) if b else None,
             "risks": {k: weather_risk(k, values[d]) for k, values in wx.items()
                       if d in values and weather_risk(k, values[d])},
             "hk_holiday": d in HOLIDAYS["hk"], "cn_holiday": d in HOLIDAYS["cn"],
             "weather": {k: values[d] for k, values in wx.items() if d in values},
             "events": [{"venue": venue, "title": title, "url": url}
                        for a, b, venue, title, url in events if a <= d <= b]}
            for d, v, b in zip(future, prediction, usual, strict=True)
        ],
    }
    output["highlights"] = sorted((x for x in output["forecast"] if (x["arrival_delta"] or 0) > 0),
                                  key=lambda x: (-x["arrival_delta_pct"], x["date"]))[:3]
    output["awaiting_actual"] = [d.isoformat() for d in days(cutoff + DAY, today)]
    issue = {"issued": today.isoformat(), "cutoff": cutoff.isoformat(),
             "arrivals": prediction[:, ::2].sum(axis=1).tolist()}
    save_ledger(ROOT, releases, issue, not preview)
    temporary = TARGET.with_suffix(".tmp")
    temporary.write_text(json.dumps(output, ensure_ascii=False, separators=(",", ":")) + "\n", encoding="utf-8")
    temporary.replace(TARGET)
    print(f"Official cutoff {cutoff}; forecast {start} to {end}; WAPE {output['backtest']}")


if __name__ == "__main__":
    main()
