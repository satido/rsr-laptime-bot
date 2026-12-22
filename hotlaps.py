
"""Print Grid-and-Go, GO Setups and HYMO GT-Sprint and IMSA hotlaps, grouped by class.

Install: pip install requests beautifulsoup4
Run:     python3 hotlaps.py
"""
import contextlib
import math
import pathlib
import re
import sys

import requests
from bs4 import BeautifulSoup

URL = "https://grid-and-go.com/iracing-setups/"
SERIES = ("GT-Sprint", "IMSA")
TIME = re.compile(r"\d{1,2}:\d{2}\.\d{3}")
CAR = re.compile(r"/iracing-setups/([^/#?]+)/?$")


def seconds(t):
    m, s = t.split(":")
    return int(m) * 60 + float(s)


def lap_time(link):
    """Climb from a car link until a lap time shows up, without leaving its row."""
    node = link
    while node is not None:
        if len(node.find_all("a", href=CAR)) > 1:
            return None
        found = TIME.search(node.get_text(" ", strip=True))
        if found:
            return found.group()
        node = node.parent
    return None


def parse(html):
    soup = BeautifulSoup(html, "html.parser")
    wanted = {s.lower(): s for s in SERIES}
    series, car_class, by_car = None, None, False
    laps, classes = {s: {} for s in SERIES}, {}

    for el in soup.find_all(["h1", "h2", "h3", "h4", "a"]):
        if el.name != "a":
            text = el.get_text(" ", strip=True)
            if text.lower() == "setups by car":
                by_car, series = True, None
            elif by_car:
                car_class = text
            else:
                series = wanted.get(text.lower())
            continue
        match = CAR.search(el.get("href", ""))
        if not match:
            continue
        slug = match.group(1)
        if by_car:
            classes[slug] = car_class
        elif series:
            t = lap_time(el)
            best = laps[series].get(slug)
            # a car can be listed twice: keep its fastest time
            if t and (not best or seconds(t) < seconds(best[1])):
                laps[series][slug] = (el.get_text(" ", strip=True), t)

    result = {}
    for s, cars in laps.items():
        groups = {}
        for slug, (name, t) in cars.items():
            groups.setdefault(classes.get(slug, "Other"), []).append((name, t))
        for rows in groups.values():
            rows.sort(key=lambda r: seconds(r[1]))
        result[s] = groups
    return result


def track_names(html):
    """The track is the first text under each series heading."""
    soup = BeautifulSoup(html, "html.parser")
    wanted = {s.lower(): s for s in SERIES}
    tracks = {}
    for heading in soup.find_all(["h1", "h2", "h3", "h4"]):
        series = wanted.get(heading.get_text(" ", strip=True).lower())
        if not series or series in tracks:
            continue
        for text in heading.find_all_next(string=True):
            if heading in text.parents or not text.strip():
                continue
            if not text.find_parent("a"):
                tracks[series] = text.strip()
            break
    return tracks


def fetch():
    r = requests.get(URL, timeout=30, headers={"User-Agent": "hotlap-discord-bot"})
    r.raise_for_status()
    r.encoding = "utf-8"
    data = parse(r.text)
    if not all(data.values()):
        # keep a copy of the page so the parser can be fixed
        pathlib.Path("page.html").write_text(r.text, encoding="utf-8")
        print("Warning: a series came back empty. Page saved to page.html")
    return data, track_names(r.text)


def current_week():
    """Read the season and race week from the Grid-and-Go page."""
    r = requests.get(URL, timeout=30, headers={"User-Agent": "hotlap-discord-bot"})
    r.raise_for_status()
    text = BeautifulSoup(r.text, "html.parser").get_text(" ")
    season = re.search(r"20(\d\d)\s+Season\s+(\d)", text)
    week = re.search(r"Week\s+(\d+)\s+setups", text)
    if not season or not week:
        raise RuntimeError("Could not find the season and week on Grid-and-Go")
    return int(season[1]), int(season[2]), int(week[1])


def parse_go(html, week):
    """Fastest GO Setups lap per car, only for the requested (year, season, week)."""
    soup = BeautifulSoup(html, "html.parser")
    label = re.compile(r"(\d{2})\s*S\s*(\d)\s*W\s*(\d{1,2})")
    best, rows, timed = {}, 0, 0
    for tr in soup.find_all("tr"):
        cells = tr.find_all(["th", "td"])
        if not cells:
            continue
        rows += 1
        # find things by what they look like, not by column number
        texts = [c.get_text(" ", strip=True) for c in cells]
        times = [TIME.search(c.get_text("", strip=True)) for c in cells]
        t = next((m for m in times if m), None)
        car_class = next((x for x in texts if x in ("GT3", "GTP", "LMP2")), None)
        name = next((a.get_text(" ", strip=True) for a in cells[0].find_all("a")
                     if a.get_text(strip=True)), None)
        if not (t and car_class and name):
            continue
        timed += 1
        w = label.search(" ".join(texts))
        if not w or tuple(map(int, w.groups())) != week:
            continue
        key = (car_class, name)
        lap = t.group().removeprefix("0")
        if key not in best or seconds(lap) < seconds(best[key]):
            best[key] = lap
    if not best:
        print(f"  GO debug: {rows} table rows, {timed} readable, 0 matching week {week}")
    groups = {}
    for (car_class, name), lap in sorted(best.items(), key=lambda item: seconds(item[1])):
        groups.setdefault(car_class, []).append((name, lap))
    return groups


def fetch_go():
    year, season, week = current_week()
    data = {}
    for series in SERIES:
        r = requests.get(
            "https://gosetups.gg/laptimes/",
            params={"season": f"{year}S{season}", "series": series.replace("-", " "), "week": f"Week {week}"},
            timeout=30,
            headers={"User-Agent": "hotlap-discord-bot"},
        )
        r.raise_for_status()
        r.encoding = "utf-8"
        groups = parse_go(r.text, (year, season, week))
        # GT Sprint is GT3 only: other classes mean the site ignored the series filter
        if series == "GT-Sprint" and set(groups) - {"GT3"}:
            print("Warning: GO Setups ignored the series filter, so GT-Sprint was skipped")
            groups = {}
        if not groups:
            name = f"go_{series}.html"
            pathlib.Path(name).write_text(r.text, encoding="utf-8")
            print(f"Warning: no GO times for {series}. Page saved to {name}")
        data[series] = groups
    return data


HYMO_API = "https://api.hymosetups.com/api/v1/products/search"


def hymo_items(year):
    """Every iRacing setup HYMO lists for this year, across all result pages."""
    items, page, last = [], 1, 1
    while page <= last:
        r = requests.post(
            HYMO_API,
            json={"category_id": 1, "year": year, "page": page, "per_page": 100},
            timeout=30,
            headers={"Accept": "application/json", "User-Agent": "hotlap-discord-bot"},
        )
        r.raise_for_status()
        data = r.json()["data"]
        items += data["items"]
        last = data["pagination"]["last_page"]
        page += 1
    return items


def track_words(name):
    """The words that identify a track, for matching names across sites."""
    skip = {"circuit", "international", "raceway", "speedway", "motorsport",
            "park", "course", "the", "de", "di"}
    return set(re.findall(r"[^\W_]+", name.lower())) - skip


def same_track(a, b):
    a, b = track_words(a), track_words(b)
    return bool(a and b) and (a <= b or b <= a)


def pick_hymo(items, season, week, tracks):
    """Fastest lap per car for the current race week, grouped by series and class."""
    items = [i for i in items if i["season"]["season_num"] == season]
    result = {}
    for series in SERIES:
        wanted = series.replace("-", " ").lower()
        in_series = [i for i in items if i["series"]["name"].lower() == wanted]
        rows = [i for i in in_series if same_track(tracks.get(series, ""), i["track"]["name"])]
        if not rows:
            # HYMO's week IDs skip numbers, so take the Nth one this series has
            ids = sorted({i["week"] for i in in_series})
            if week <= len(ids):
                rows = [i for i in in_series if i["week"] == ids[week - 1]]
        best = {}
        for i in rows:
            if not i["lap_time"]:
                continue
            key = (i["car_class"]["name"].split("/")[0], i["car"]["name"])
            lap = i["lap_time"].removeprefix("0")
            if key not in best or seconds(lap) < seconds(best[key]):
                best[key] = lap
        groups = {}
        for (car_class, name), lap in sorted(best.items(), key=lambda item: seconds(item[1])):
            groups.setdefault(car_class, []).append((name, lap))
        result[series] = groups
    return result


def fetch_hymo(tracks):
    year, season, week = current_week()
    items = hymo_items(2000 + year)
    data = pick_hymo(items, season, week, tracks)
    if not all(data.values()):
        names = sorted({i["series"]["name"] for i in items})
        print(f"Warning: a HYMO series is empty. {len(items)} setups received, series: {names}")
    return data


CLASS_ORDER = ("GTP", "LMP2", "GT3")


def class_name(name):
    """Give each source's class label the same short name."""
    upper = name.upper()
    if "LMDH" in upper:
        return "GTP"
    return next((c for c in CLASS_ORDER if c in upper), name)


def show(gng, tracks, go, hymo):
    for series in SERIES:
        track = tracks.get(series, "track not found")
        print(f"\n=== {series} - {track} ===")
        sources = []
        for prefix, data in (("HYMO", hymo), ("GO", go), ("GNG", gng)):
            groups = {}
            for name, rows in data.get(series, {}).items():
                groups.setdefault(class_name(name), []).extend(rows)
            sources.append((prefix, groups))
        found = {c for _, groups in sources for c in groups}
        if not found:
            print("\n  No times yet")
        order = [c for c in CLASS_ORDER if c in found] + sorted(found - set(CLASS_ORDER))
        for car_class in order:
            print(f"\n{car_class}:")
            for prefix, groups in sources:
                print(f"\n  {prefix}:")
                rows = sorted(groups.get(car_class, []), key=lambda r: seconds(r[1]))
                if not rows:
                    print("      no times yet")
                for i, (name, t) in enumerate(rows, 1):
                    print(f"  {i:>4}. {t}  {name}")


def markdown(gng, tracks, go, hymo):
    """Discord layout, with a bolt on the fastest lap of each source's class list."""
    for series in SERIES:
        print(f"## {series} | {tracks.get(series, 'track not found')}")
        sources = []
        for prefix, data in (("HYMO", hymo), ("GO", go), ("GNG", gng)):
            groups = {}
            for name, rows in data.get(series, {}).items():
                groups.setdefault(class_name(name), []).extend(rows)
            sources.append((prefix, groups))
        found = {c for _, groups in sources for c in groups}
        if not found:
            print("*No times yet*")
        order = [c for c in CLASS_ORDER if c in found] + sorted(found - set(CLASS_ORDER))
        for car_class in order:
            print(f"### {car_class}")
            for prefix, groups in sources:
                print(f"**{prefix}**")
                rows = sorted(groups.get(car_class, []), key=lambda r: seconds(r[1]))
                if not rows:
                    print("*No times yet*")
                for i, (name, t) in enumerate(rows, 1):
                    bolt = " ⚡" if car_class != "LMP2" and t == rows[0][1] else ""
                    print(f"{i}. `{t}` {name}{bolt}")


# how much each source counts in the combined rating (raise one to trust it more)
WEIGHTS = {"HYMO": 1.6, "GO": 0.0, "GNG": 0.8}
# the sites spell car names differently, but GT3 and GTP have one car per brand
BRANDS = ("acura", "aston", "audi", "bmw", "cadillac", "corvette", "ferrari", "ford",
          "lamborghini", "mclaren", "mercedes", "porsche")


def car_key(name):
    lower = name.lower().replace("chevrolet", "corvette").replace("mustang", "ford")
    return next((b for b in BRANDS if b in lower), lower)


def top_five(data, series, car_class):
    """Rank cars fairly even when the sites don't all list the same ones."""
    laps, names = {}, {}
    for source, results in data.items():
        for label, rows in results.get(series, {}).items():
            if class_name(label) != car_class:
                continue
            for name, t in rows:
                key = car_key(name)
                names.setdefault(key, name)
                site = laps.setdefault(source, {})
                site[key] = min(math.log(seconds(t)), site.get(key, math.inf))
    sources = len(laps)
    if not sources:
        return [], 0
    cars = {key for site in laps.values() for key in site}
    # Each lap is treated as car pace + site conditions. Solving both together
    # means a site that skips a fast car no longer makes its other cars look better.
    offset = dict.fromkeys(laps, 0.0)
    for _ in range(200):
        pace = {}
        for key in cars:
            found = [(site[key] - offset[s], WEIGHTS[s]) for s, site in laps.items() if key in site]
            pace[key] = sum(v * w for v, w in found) / sum(w for _, w in found)
        for s, site in laps.items():
            offset[s] = sum(site[k] - pace[k] for k in site) / len(site)
    count = {key: sum(key in site for site in laps.values()) for key in cars}
    ranked = [key for key in cars if count[key] >= min(2, sources)]
    if not ranked:
        return [], sources
    fastest = min(pace[key] for key in ranked)
    scores = [(max(0, 100 - (math.exp(pace[k] - fastest) - 1) * 100 * 10), count[k], names[k])
              for k in ranked]
    scores.sort(key=lambda row: (-row[0], -row[1], row[2]))
    return scores[:5], sources


def combined(gng, go, hymo):
    data = {"HYMO": hymo, "GO": go, "GNG": gng}
    print("## Combined Ratings:")
    for series, car_class in (("IMSA", "GTP"), ("IMSA", "GT3"), ("GT-Sprint", "GT3")):
        print(f"### {series} - {car_class}")
        rows, sources = top_five(data, series, car_class)
        if not rows:
            print("*Not enough times yet*")
            continue
        for medal, (score, count, name) in zip(("🥇", "🥈", "🥉", "4️⃣", "5️⃣"), rows):
            print(f"{medal} {name}: **{score:.1f}** ({count}/{sources} sites)")


def load():
    gng, tracks, go, hymo = {}, {}, {}, {}
    try:
        gng, tracks = fetch()
    except requests.RequestException as exc:
        print("Could not load Grid-and-Go:", exc)
    try:
        go = fetch_go()
    except (requests.RequestException, RuntimeError) as exc:
        print("Could not load GO Setups:", exc)
    try:
        hymo = fetch_hymo(tracks)
    except (requests.RequestException, RuntimeError, KeyError, ValueError) as exc:
        print("Could not load HYMO:", exc)
    return gng, tracks, go, hymo


if __name__ == "__main__":
    if "--discord" in sys.argv:
        sys.stdout.reconfigure(encoding="utf-8")
        # keep warnings out of the Discord message; they go to the terminal
        with contextlib.redirect_stdout(sys.stderr):
            results = load()
        markdown(*results)
        gng, _, go, hymo = results
        combined(gng, go, hymo)
    else:
        show(*load())
