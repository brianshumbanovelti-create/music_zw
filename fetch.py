"""Daily run: read the playlist, match new songs, record plays, rank by plays gained."""
import csv, json, os, re, sys, urllib.request
from datetime import datetime, timedelta, timezone

SPOTIFY_ACTOR = "automation-lab~spotify-track-play-count-scraper"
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
    artist, title = (left, right) if sep else (channel, text)
    main = lambda s: re.split(r"(?i)\s(?:ft\.?|feat\.?|x|&)\s|,", s.strip())[0].strip()
    return main(title), main(artist)

def matches(row, video):
    """Accept only if an artist and the title both show up on YouTube."""
    channel = (video.get("channel") or {}).get("name", "")
    seen = norm(video["title"] + " " + channel)
    artist_ok = any(norm(a) and norm(a) in seen for a in row.get("artistNames", []))
    return artist_ok and norm(row.get("trackName", "")) in seen

def playlist(config, tracks):
    """Current video ids. Falls back to the saved list if no actor is set."""
    if not config["playlist_actor"]:
        print("No playlist actor set: using the saved song list")
        return tracks["playlist"], {}
    videos = [v for v in apify(config["playlist_actor"], config["playlist_input"]) if v.get("id") and v.get("title")]
    if not videos:
        sys.exit("Playlist returned nothing; stopping so no bad data is saved")
    return [v["id"] for v in videos], {v["id"]: v for v in videos}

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

def gains(old, new):
    """Plays gained per 24 hours, for songs present in both readings of the same link."""
    out = {}
    for i, b in new.items():
        a = old.get(i)
        if a and a["url"] == b["url"]:
            hours = (datetime.fromisoformat(b["time"]) - datetime.fromisoformat(a["time"])).total_seconds() / 3600
            out[i] = round((int(b["plays"]) - int(a["plays"])) * 24 / hours)
    return out

def build(ids, songs):
    days = {}
    with open("data/plays.csv") as f:
        for r in csv.DictReader(f):
            if r["time"][:10] >= START:
                days.setdefault(r["time"][:10], {})[r["video_id"]] = r   # last reading of the day wins
    dates = sorted(days)
    today, before = {}, []
    if len(dates) > 1:
        today = gains(days[dates[-2]], days[dates[-1]])
    if len(dates) > 2:
        prev = gains(days[dates[-3]], days[dates[-2]])
        before = sorted(prev, key=prev.get, reverse=True)
    ranked = sorted((i for i in ids if i in today), key=today.get, reverse=True)
    entry = lambda i: {**songs.get(i, {"title": i, "artist": "", "url": "", "status": "not_found"}),
                       "youtube": ids.index(i) + 1}
    spotify = [{**entry(i), "rank": n, "gain": today[i],
                "was": before.index(i) + 1 if i in before else None,
                "new": bool(before) and i not in before}
               for n, i in enumerate(ranked, 1)]
    chart = {"updated": datetime.now(HARARE).strftime("%-d %B %Y, %H:%M"), "spotify": spotify,
             "unranked": [entry(i) for i in ids if i not in today],
             "youtube": [entry(i) for i in ids]}
    with open("data/chart.json", "w") as f:
        json.dump(chart, f, indent=1, ensure_ascii=False)

def main():
    with open("config.json") as f:
        config = json.load(f)
    with open("data/tracks.json") as f:
        tracks = json.load(f)
    ids, videos = playlist(config, tracks)
    add_new(ids, videos, tracks["songs"])
    tracks["playlist"] = ids
    with open("data/tracks.json", "w") as f:       # save matches before the next paid call
        json.dump(tracks, f, indent=1, ensure_ascii=False)
    record(ids, tracks["songs"])
    build(ids, tracks["songs"])

if __name__ == "__main__":
    main()
