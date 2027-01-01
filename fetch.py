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

def artists():
    if not os.path.exists("zim_artists.txt"):           # only used to spot swapped names
        return []
    with open("zim_artists.txt", encoding="utf-8") as f:
        return [x.strip().lower() for x in f if x.strip() and not x.startswith("#")]

def named(text, names):
    """True if a listed artist appears in the text as whole words."""
    return any(re.search(r"(?<!\w)" + re.escape(n) + r"(?!\w)", text.lower()) for n in names)

def led_by(video, names):
    """True if the uploader or lead artist is one of these names; featured artists do not count."""
    channel = video.get("channel", {}).get("name", "")
    title = re.sub(r"[\(\[][^\)\]]*[\)\]]", " ", video["title"])
    leads = [re.split(r"(?i)\s(?:ft\.?|feat\.?)\s", part)[0] for part in re.split(r"[-–|:]", title)]
    return any(named(t, names) for t in [channel, *leads])

def fix_swaps(ids, videos, songs, names):
    """Put artist and title the right way round when a title was written 'Song - Artist'."""
    for i in ids:
        song = songs.get(i)
        if not song or i not in videos:
            continue
        who = names + [videos[i]["channel"]["name"].lower()]
        if named(song["title"], who) and not named(song["artist"], who):
            song["title"], song["artist"] = song["artist"], song["title"]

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
    ch = norm(channel)
    is_channel = lambda side: bool(ch and norm(main(side))) and (norm(main(side)) in ch or ch in norm(side))
    if sep and is_channel(title) and not is_channel(artist):   # uploaded as "Title - Artist"
        artist, title = title, artist
    return main(title), main(artist)

def unswap(song, row):
    """Use Spotify's answer to fix a title and artist that are the wrong way round."""
    names = [norm(a) for a in row.get("artistNames", [])]
    track = norm(row.get("trackName", ""))
    if track and norm(song["title"]) != track and (norm(song["artist"]) == track or norm(song["title"]) in names):
        artist = song["title"] if norm(song["title"]) in names else row["artistNames"][0]
        song["title"], song["artist"] = row["trackName"], artist

def matches(row, video):
    """Accept only if an artist and the title both show up on YouTube."""
    channel = (video.get("channel") or {}).get("name", "")
    seen = norm(video["title"] + " " + channel)
    artist_ok = any(norm(a) and norm(a) in seen for a in row.get("artistNames", []))
    return artist_ok and norm(row.get("trackName", "")) in seen

def playlist():
    """Current video ids, in order, from the free YouTube Data API."""
    url = ("https://www.googleapis.com/youtube/v3/playlistItems?part=snippet,contentDetails&maxResults=50"
           f"&playlistId={PLAYLIST_ID}&key={os.environ['YOUTUBE_API_KEY']}")
    with urllib.request.urlopen(url, timeout=60) as r:
        items = json.load(r)["items"]
    videos = {}
    for item in items:
        s = item["snippet"]
        channel = s.get("videoOwnerChannelTitle")        # missing on private or deleted videos
        if channel:
            i = s["resourceId"]["videoId"]
            uploaded = (item.get("contentDetails") or {}).get("videoPublishedAt", "")
            if uploaded:                                  # shown as the Harare date
                uploaded = datetime.fromisoformat(uploaded.replace("Z", "+00:00")).astimezone(HARARE).date().isoformat()
            videos[i] = {"id": i, "title": s["title"], "channel": {"name": channel.strip()}, "uploaded": uploaded}
    if not videos:
        sys.exit("Playlist returned nothing; stopping so no bad data is saved")
    return list(videos), videos

def add_new(ids, videos, songs):
    """Search Spotify once for songs that have no link yet."""
    queries = {}
    for i in ids:                                    # re-read names of unconfirmed songs
        if i in videos and songs.get(i, {}).get("status") == "check":
            songs[i]["title"], songs[i]["artist"] = parse(videos[i])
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
            unswap(songs[links[r["trackUrl"]]], r)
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
    why = {"check": "check", "not_found": "no match"}
    rest = [{**songs.get(i, {"title": i, "artist": "", "url": "", "status": "not_found"}),
             "id": i, "pos": None, "note": why.get(songs.get(i, {}).get("status", "not_found"), ""),
             "total": total.get(i)} for i in ids if i not in today]
    return ranked + rest

def story(i, song, sp, yt, readings, year):
    """Two histories for one song since 1 January: Spotify sentences and YouTube sentences."""
    since = f"1 January {year}"
    def history(label, charts):
        on = [(d, c.index(i) + 1) for d, c in sorted(charts.items()) if i in c]
        if not on:
            return [f"It has not appeared on the {label} since {since}."]
        best = min(p for _, p in on)
        first = next(d for d, p in on if p == best)
        latest = f"Latest position: number {on[-1][1]}." if on[-1][0] == max(charts) \
            else f"It was last there on {day(on[-1][0])}."
        return [f"It entered the {label} at number {on[0][1]} on {day(on[0][0])}.",
                f"Its highest position there is number {best}, first reached on {day(first)}. Days on it: {len(on)}."
                + (f" Days at number 1: {sum(p == 1 for _, p in on)}." if best == 1 else ""), latest]
    released = song.get("released") or ""
    spotify = [f"Released on Spotify on {day(released) if len(released) == 10 else released}."] if released else []
    spotify += history("Spotify daily chart", sp)
    if readings:
        first, last = readings[0], readings[-1]
        if len(readings) > 1:
            spotify.append(f"Spotify plays gained since {day(first['time'][:10])}: {int(last['plays']) - int(first['plays']):,}.")
        spotify.append(f"Total Spotify plays: {int(last['plays']):,}.")
    uploaded = song.get("uploaded")
    youtube = [f"Uploaded to YouTube on {day(uploaded)}."] if uploaded else []
    youtube += history("YouTube trending list", yt)
    return {"spotify": spotify, "youtube": youtube}

def build(ids, songs, excluded=frozenset()):
    days, total, lists, every = {}, {}, {}, []
    with open("data/plays.csv") as f:
        for r in csv.DictReader(f):
            if r["video_id"] in excluded:
                continue
            total[r["video_id"]] = int(r["plays"])          # latest lifetime count
            every.append(r)
            if r["time"][:10] >= START:
                days.setdefault(r["time"][:10], {})[r["video_id"]] = r   # last reading of the day wins
    with open("data/youtube.csv") as f:
        for r in csv.DictReader(f):
            lists.setdefault(r["time"][:10], {}).setdefault(r["time"], []).append(r["video_id"])
    lists = {d: [i for i in runs[max(runs)] if i not in excluded]      # last run of the day
             for d, runs in lists.items()}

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

    first_seen = {}
    for d in sorted(lists):
        for i in lists[d]:
            first_seen.setdefault(i, d)
    for view in (*spotify.values(), *youtube.values()):
        for r in view["rows"]:
            if r.get("move") is None and first_seen.get(r["id"]) == max(lists):
                r["new"], r["note"] = True, "NEW"

    chart = {"updated": f"{day(now.date())}, {now:%H:%M}", "spotify": spotify, "youtube": youtube,
             "stories": stories}
    with open("data/chart.json", "w") as f:
        json.dump(chart, f, indent=1, ensure_ascii=False)

def load_edits():
    """Changes exported from the page: corrected names and removed artists."""
    if not os.path.exists("data/edits.json"):
        return {}, []
    with open("data/edits.json", encoding="utf-8") as f:
        e = json.load(f)
    return e.get("songs", {}), [x.strip().lower() for x in e.get("hidden", []) if x.strip()]

def main():
    with open("data/tracks.json") as f:
        tracks = json.load(f)
    ids, videos = playlist()
    names = artists()
    fixes, hidden = load_edits()
    songs = tracks["songs"]
    excluded = {i: v["title"] for i, v in videos.items() if led_by(v, hidden)}
    excluded.update({i: s["title"] for i, s in songs.items()
                     if named(fixes.get(i, s).get("artist", ""), hidden)})
    tracks["excluded"] = excluded                        # only artists you removed
    ids = [i for i in ids if i not in excluded][:TOP]
    add_new(ids, videos, songs)
    fix_swaps(ids, videos, songs, names)
    tracks["playlist"] = ids
    with open("data/tracks.json", "w") as f:       # save matches before the next paid call
        json.dump(tracks, f, indent=1, ensure_ascii=False)
    record(ids, tracks["songs"])
    save_youtube(ids)
    for i in ids:
        if i in songs:
            songs[i]["uploaded"] = videos[i]["uploaded"]
    for i, fix in fixes.items():                         # your edits win
        if i in songs:
            songs[i].update(fix)
    with open("data/tracks.json", "w") as f:
        json.dump(tracks, f, indent=1, ensure_ascii=False)
    build(ids, tracks["songs"], set(excluded))

if __name__ == "__main__":
    main()
