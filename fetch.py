"""Daily run: read the playlist, match new songs, record plays, rank by plays gained."""
import csv, json, os, re, sys, urllib.request
from datetime import date, datetime, timedelta, timezone

SPOTIFY_ACTOR = "automation-lab~spotify-track-play-count-scraper"
PLAYLIST_ID = "OLAK5uy_ndXLe9NXleVXZiPlURIIlyGGqSmO90f2k"
TOP = 20
START = "2027-01-01"          # readings before this date are saved but not ranked
HARARE = timezone(timedelta(hours=2))
FIELDS = ["time", "video_id", "url", "plays"]

def apify(actor, body):
    """Run an Apify actor and return its results. Charge is capped per run."""
    req = urllib.request.Request(
        f"https://api.apify.com/v2/acts/{actor.replace('/', '~')}/run-sync-get-dataset-items?maxTotalChargeUsd=0.2",
        data=json.dumps(body).encode(),
        headers={"Content-Type": "application/json",
                 "Authorization": "Bearer " + os.environ["APIFY_TOKEN"]})
    with urllib.request.urlopen(req, timeout=330) as r:
        return json.load(r)

def norm(text):
    return re.sub(r"[^a-z0-9]", "", text.lower())

def parse(video):
    """Turn a YouTube title into (song title, main artist)."""
    text = re.sub(r"[\(\[][^\)\]]*[\)\]]", " ", video["title"])
    text = re.sub(r"(?i)official\s*(music)?\s*(video|audio|visuali[sz]er)?", " ", text)
    channel = (video.get("channel") or {}).get("name") or video.get("channelName") or ""
    left, sep, right = text.partition("-")
    if not sep and channel:                              # "Artist Song" with no dash
        text = re.sub("(?i)" + re.escape(channel.strip()), " ", text)
    artist, title = (left, right) if sep else (channel, text)
    main = lambda s: re.split(r"(?i)\s(?:ft\.?|feat\.?|x|&)\s|,", s.strip())[0].strip()
    return main(title), main(artist)

def matches(row, video):
    """Accept only if an artist and the title both show up on YouTube."""
    channel = (video.get("channel") or {}).get("name", "")
    seen = norm(video["title"] + " " + channel)
    artist_ok = any(norm(a) and norm(a) in seen for a in row.get("artistNames", []))
    return artist_ok and norm(row.get("trackName", "")) in seen

def playlist():
    """Current video ids, in order, from the free YouTube Data API."""
    url = ("https://www.googleapis.com/youtube/v3/playlistItems?part=snippet&maxResults=50"
           f"&playlistId={PLAYLIST_ID}&key={os.environ['YOUTUBE_API_KEY']}")
    with urllib.request.urlopen(url, timeout=60) as r:
        items = json.load(r)["items"]
    videos = {}
    for item in items:
        s = item["snippet"]
        channel = s.get("videoOwnerChannelTitle")        # missing on private or deleted videos
        if channel:
            i = s["resourceId"]["videoId"]
            videos[i] = {"id": i, "title": s["title"], "channel": {"name": channel.strip()}}
    if not videos:
        sys.exit("Playlist returned nothing; stopping so no bad data is saved")
    ids = list(videos)[:TOP]
    return ids, videos

def add_new(ids, videos, songs):
    """Search Spotify once for songs that have no link yet."""
    queries = {}
    for i in ids:
        if i in videos and songs.get(i, {}).get("status") in (None, "not_found"):
            title, artist = parse(videos[i])
            songs[i] = {"title": title, "artist": artist, "url": "", "released": "", "status": "not_found"}
            queries[f"{title} - {artist}"] = i
    if not queries:
        return
    rows = apify(SPOTIFY_ACTOR, {"searchQueries": list(queries), "searchType": "track",
                                 "maxTracks": len(queries)})
    for row in rows:
        i = queries.get(row.get("searchQuery"))
        if not i or not row.get("trackUrl"):
            continue
        ok = matches(row, videos[i])
        songs[i].update(url=row["trackUrl"], released=row.get("releaseDate", ""),
                        status="ok" if ok else "check")
        if not ok:
            print("CHECK:", videos[i]["title"], "->", row.get("trackName"), row.get("artistNames"))

def record(ids, songs):
    links = {songs[i]["url"]: i for i in ids if songs.get(i, {}).get("status") == "ok"}
    rows = apify(SPOTIFY_ACTOR, {"spotifyUrls": list(links), "maxTracks": len(links)})
    for r in rows:                                   # keep featured artists for the page
        if r.get("trackUrl") in links:
            songs[links[r["trackUrl"]]]["names"] = r.get("artistNames", [])
    now = datetime.now(HARARE).isoformat(timespec="seconds")
    new = [{"time": now, "video_id": links[r["trackUrl"]], "url": r["trackUrl"], "plays": r["playCount"]}
           for r in rows if r.get("trackUrl") in links and r.get("playCount") is not None]
    if not new:
        sys.exit("No play counts came back; nothing saved")
    exists = os.path.exists("data/plays.csv")
    with open("data/plays.csv", "a", newline="") as f:
        w = csv.DictWriter(f, FIELDS)
        if not exists:
            w.writeheader()
        w.writerows(new)
    print(f"Saved {len(new)} of {len(links)} play counts")

def gains(old, new, per=24):
    """Plays gained per `per` hours, for songs present in both readings of the same link."""
    out = {}
    for i, b in new.items():
        a = old.get(i)
        if a and a["url"] == b["url"]:
            hours = (datetime.fromisoformat(b["time"]) - datetime.fromisoformat(a["time"])).total_seconds() / 3600
            out[i] = round((int(b["plays"]) - int(a["plays"])) * per / hours)
    return out

def save_youtube(ids):
    """Keep every day's playlist order."""
    exists = os.path.exists("data/youtube.csv")
    with open("data/youtube.csv", "a", newline="") as f:
        w = csv.writer(f)
        if not exists:
            w.writerow(["time", "pos", "video_id"])
        now = datetime.now(HARARE).isoformat(timespec="seconds")
        w.writerows([now, n, i] for n, i in enumerate(ids, 1))

def day(text):
    d = date.fromisoformat(text) if isinstance(text, str) else text
    return f"{d.day} {d:%B %Y}"

def week_label(k):
    first = date.fromisoformat(START) + timedelta(weeks=k)
    last = first + timedelta(days=6)
    left = str(first.day) if first.month == last.month else f"{first.day} {first:%B}"
    return f"Week of {left} to {day(last)}"

def week_of(text):
    return (date.fromisoformat(text) - date.fromisoformat(START)).days // 7

def rows(order, older, songs, extra):
    """Chart rows with movement, appearances and peak. `older` is earlier charts, oldest first."""
    out = []
    previous = older[-1] if older else []
    for n, i in enumerate(order, 1):
        every = older + [order]
        out.append({**songs.get(i, {"title": i, "artist": "", "url": "", "status": "not_found"}),
                    "id": i, "pos": n,
                    "move": previous.index(i) + 1 - n if i in previous else None,
                    "new": bool(previous) and i not in previous,
                    "count": sum(i in c for c in every),
                    "peak": min(c.index(i) + 1 for c in every if i in c),
                    **extra(i)})
    return out

def spotify_chart(ids, songs, marks, total, per):
    """marks: the readings that bound each period, oldest first."""
    history = [gains(x, y, per) for x, y in zip(marks, marks[1:])]
    orders = [sorted(g, key=g.get, reverse=True) for g in history]
    today = history[-1] if history else {}
    before = history[-2] if len(history) > 1 else {}
    order = sorted((i for i in ids if i in today), key=today.get, reverse=True)
    ranked = rows(order, orders[:-1], songs, lambda i: {
        "streams": today[i], "change": today[i] - before[i] if i in before else None,
        "total": total.get(i)})
    why = {"check": "check", "not_found": "n/a"}
    rest = [{**songs.get(i, {"title": i, "artist": "", "url": "", "status": "not_found"}),
             "id": i, "pos": None, "note": why.get(songs.get(i, {}).get("status", "not_found"), ""),
             "total": total.get(i)} for i in ids if i not in today]
    return ranked + rest

def story(i, song, sp, yt, readings, year):
    """Plain sentences about one song since 1 January of `year`.
    sp and yt map a date to that day's chart (list of ids)."""
    since = f"1 January {year}"
    name = song.get("title", i)
    out = []
    if song.get("released"):
        out.append(f"{name} by {song.get('artist', '')} was released on {day(song['released'])}.")
    for label, charts in (("Spotify daily chart", sp), ("YouTube trending list", yt)):
        on = [(d, c.index(i) + 1) for d, c in sorted(charts.items()) if i in c]
        if not on:
            out.append(f"It has not appeared on the {label} since {since}.")
            continue
        best = min(p for _, p in on)
        best_day = next(d for d, p in on if p == best)
        out.append(f"It entered the {label} at number {on[0][1]} on {day(on[0][0])}.")
        out.append(f"Its highest position there is number {best}, first reached on {day(best_day)}. "
                   f"Days on it: {len(on)}." + (f" Days at number 1: {sum(p == 1 for _, p in on)}." if best == 1 else ""))
        latest = max(charts)
        out.append(f"Latest position: number {on[-1][1]}." if on[-1][0] == latest
                   else f"It was last there on {day(on[-1][0])}.")
    if readings:
        first, last = readings[0], readings[-1]
        gained = int(last["plays"]) - int(first["plays"])
        if len(readings) > 1:
            out.append(f"Spotify plays gained since {day(first['time'][:10])}: {gained:,}.")
        out.append(f"Total Spotify plays: {int(last['plays']):,}.")
    return out

def build(ids, songs):
    days, total, lists, every = {}, {}, {}, []
    with open("data/plays.csv") as f:
        for r in csv.DictReader(f):
            total[r["video_id"]] = int(r["plays"])          # latest lifetime count
            every.append(r)
            if r["time"][:10] >= START:
                days.setdefault(r["time"][:10], {})[r["video_id"]] = r   # last reading of the day wins
    with open("data/youtube.csv") as f:
        for r in csv.DictReader(f):
            lists.setdefault(r["time"][:10], {}).setdefault(r["time"], []).append(r["video_id"])
    lists = {d: runs[max(runs)] for d, runs in lists.items()}   # last run of the day

    now = datetime.now(HARARE)
    dates = sorted(days)
    first_week = day(date.fromisoformat(START) + timedelta(weeks=1))

    # Spotify daily and weekly (a week runs from one start-day reading to the next)
    starts = {}
    for d in dates:
        starts.setdefault(week_of(d), d)
    weeks = sorted(starts)
    spotify = {
        "daily": {"label": day(dates[-1]) if len(dates) > 1 else "First daily chart: 2 January 2027",
                  "rows": spotify_chart(ids, songs, [days[d] for d in dates], total, 24)},
        "weekly": {"label": week_label(weeks[-2]) if len(weeks) > 1 else "First weekly chart: " + first_week,
                   "rows": spotify_chart(ids, songs, [days[starts[w]] for w in weeks], total, 168)
                           if len(weeks) > 1 else []}}

    # YouTube daily: playlist order. Weekly: average position over a finished week.
    charted = [d for d in sorted(lists) if d >= START]
    older = [lists[d] for d in charted if d < now.date().isoformat()]
    daily = rows(lists[max(lists)], older, songs, lambda i: {})
    by_week = {}
    for d in charted:
        if week_of(d) < week_of(now.date().isoformat()):
            by_week.setdefault(week_of(d), []).append(lists[d])
    orders = []
    for w in sorted(by_week):
        found = by_week[w]
        score = lambda i: sum(o.index(i) + 1 if i in o else len(o) + 1 for o in found) / len(found)
        orders.append(sorted({i for o in found for i in o}, key=score))
    youtube = {
        "daily": {"label": day(max(lists)), "rows": daily},
        "weekly": {"label": week_label(max(by_week)) if by_week else "First weekly chart: " + first_week,
                   "rows": rows(orders[-1], orders[:-1], songs, lambda i: {}) if orders else []}}

    # History of each song on the page, since 1 January of the current year
    year = max(now.year, int(START[:4]))
    since = f"{year}-01-01"
    sp_days = {}
    for a, b in zip(dates, dates[1:]):
        if b >= since:
            g = gains(days[a], days[b])
            sp_days[b] = sorted(g, key=g.get, reverse=True)
    yt_days = {d: c for d, c in lists.items() if d >= since and d >= START}
    shown = {r["id"] for src in (spotify, youtube) for view in src.values() for r in view["rows"]}
    stories = {i: story(i, songs.get(i, {}), sp_days, yt_days,
                        [r for r in every if r["video_id"] == i and r["time"][:10] >= since], year)
               for i in shown}

    chart = {"updated": f"{day(now.date())}, {now:%H:%M}", "spotify": spotify, "youtube": youtube,
             "stories": stories}
    with open("data/chart.json", "w") as f:
        json.dump(chart, f, indent=1, ensure_ascii=False)

def main():
    with open("data/tracks.json") as f:
        tracks = json.load(f)
    ids, videos = playlist()
    add_new(ids, videos, tracks["songs"])
    tracks["playlist"] = ids
    with open("data/tracks.json", "w") as f:       # save matches before the next paid call
        json.dump(tracks, f, indent=1, ensure_ascii=False)
    record(ids, tracks["songs"])
    save_youtube(ids)
    with open("data/tracks.json", "w") as f:
        json.dump(tracks, f, indent=1, ensure_ascii=False)
    build(ids, tracks["songs"])

if __name__ == "__main__":
    main()
