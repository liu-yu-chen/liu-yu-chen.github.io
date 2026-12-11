"""Conservative traffic and severe-weather context, not passenger multipliers."""
from datetime import date, datetime, timedelta
import re

from bs4 import BeautifulSoup
import requests

BRANDHK = "https://www.brandhk.gov.hk/en/mega-event/mega-events"
WARNINGS = "https://data.weather.gov.hk/weatherAPI/opendata/weather.php?dataType=warnsum&lang=en"
TITLES = re.compile(r"traffic (?:and transport )?arrangements|boundary.crossing|sports events committee awards", re.I)
MONTH = r"(?:January|February|March|April|May|June|July|August|September|October|November|December)"
SPAN = re.compile(rf"\b({MONTH}) (\d{{1,2}})(?:, (\d{{4}}))?\s+(?:to|through|until)\s+({MONTH}) (\d{{1,2}})(?:, (\d{{4}}))?", re.I)


def notice_dates(body, publication):
    """Only accept explicit month-first spans; skip ambiguous date mentions."""
    for a, b, y1, c, d, y2 in SPAN.findall(body):
        try:
            first = datetime.strptime(f"{a} {b} {y1 or publication.year}", "%B %d %Y").date()
            end_year = int(y2) if y2 else first.year + (datetime.strptime(c, "%B").month < first.month)
            last = datetime.strptime(f"{c} {d} {end_year}", "%B %d %Y").date()
        except ValueError:
            continue
        if first >= publication - timedelta(days=3) and first <= last <= first + timedelta(days=45):
            return first, last


def government_events(request, start, end, as_of):
    candidates = []
    try:
        soup = BeautifulSoup(request(BRANDHK, retries=0).content, "html.parser")
        nodes = soup.select('[data-cate="Press Releases"] .scroll-content-section__link__topic a')
        if not nodes:
            raise ValueError("No government press-release entries")
        for node in nodes:
            title = node.get_text(" ", strip=True)
            url = node.get("href", "")
            match = re.fullmatch(r"https://www\.info\.gov\.hk/gia/general/(\d{4})(\d{2})/(\d{2})/\w+\.html?", url)
            if match and TITLES.search(title):
                pub = date(*map(int, match.groups()))
                if as_of - timedelta(days=35) <= pub <= as_of:
                    candidates.append((pub, url, title))
    except (requests.RequestException, ValueError) as error:
        print(f"BrandHK: {type(error).__name__}", flush=True)
        return [], False
    events, available = [], True
    for pub, url, title in sorted(set(candidates), reverse=True)[:4]:
        try:
            soup = BeautifulSoup(request(url, retries=0).content, "html.parser")
            body = soup.select_one("#pressrelease")
            if body is None:
                body = soup.select_one("#contentBody")
            if body is None:
                available = False
                continue
            span = notice_dates(body.get_text(" ", strip=True)[:2000], pub)
            if span and span[0] <= end and span[1] >= start:
                events.append((*span, "HKSAR Government", title, url))
        except requests.RequestException as error:
            print(f"Government notice: {type(error).__name__}", flush=True)
            available = False
    return events, available


def weather_risk(city, wx):
    description = wx.get("description", "")
    if re.search(r"暴雨|大雨|狂风|烈风|台风|热带气旋|heavy rain|gale|typhoon|tropical cyclone", description, re.I):
        return "heavy"
    if re.search(r"雷暴|雷雨|thunder", description, re.I) or wx.get("code") in (95, 96, 99):
        return "thunder"
    if wx.get("code") in (65, 67, 82):
        return "heavy"
    if re.search(r"能见度较低|低能见度|雾|poor visibility|fog", description, re.I):
        return "visibility"
    rain = wx.get("precipitation_mm")
    if isinstance(rain, (int, float)) and rain >= 25:
        return "heavy"
    return None
