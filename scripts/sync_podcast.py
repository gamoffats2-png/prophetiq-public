"""Sync explicit weekly picks from the show's public feed and companion article."""
import json
import re
import xml.etree.ElementTree as ET
from datetime import datetime, timedelta, timezone
from email.utils import parsedate_to_datetime
from pathlib import Path

import requests
from bs4 import BeautifulSoup

FEED = "https://feeds.simplecast.com/sw7PGWfw"
ARTICLE = (
    "https://www.thefantasyfootballers.com/analysis/"
    "the-fantasy-footballers-starts-of-the-week-for-week-{}-fantasy-football/"
)
DATA = Path(__file__).resolve().parents[1] / "public/data"
FIXED_PODCAST_WEIGHT = 15


def normalized(name):
    name = name.lower().replace(".", "")
    return re.sub(r"\s+(?:jr|sr|ii|iii|iv)$", "", name).strip()


def get(url):
    return requests.get(url, timeout=25)


def episode_for_week(feed, week, now):
    for item in ET.fromstring(feed).findall("./channel/item"):
        title = item.findtext("title", "")
        if "starts of the week" not in title.lower() or not re.search(rf"\bweek\s+{week}\b", title, re.I):
            continue
        published = parsedate_to_datetime(item.findtext("pubDate", ""))
        if now - timedelta(days=7) <= published <= now:
            return item.findtext("guid"), title, published
    return None


def article_picks(soup, players):
    candidates = {}
    for player in players:
        for name in (player["name"], player["id"]):
            candidates.setdefault((player["position"], normalized(name)), set()).add(player["id"])
    picks = set()
    for heading in soup.select("p > b, p > strong, h2, h3, h4"):
        heading_text = " ".join(heading.stripped_strings)
        match = re.fullmatch(r"(QB|RB|WR|TE)\s+(.+?)\s+(?:@|vs\.?)\s*[A-Z]{2,3}", heading_text)
        if not match:
            continue
        position, names = match.groups()
        for name in re.split(r"\s+(?:and|&)\s+|\s*/\s*", names):
            matches = candidates.get((position, normalized(name)), set())
            if len(matches) == 1:
                picks.update(matches)
    return sorted(picks)


def main():
    board = json.loads((DATA / "rankings.json").read_text(encoding="utf-8"))
    season, week = board.get("season"), board.get("week")
    if not isinstance(week, int) or not 1 <= week <= 18:
        print("No active regular-season week.")
        return
    feed = get(FEED)
    feed.raise_for_status()
    episode = episode_for_week(feed.content, week, datetime.now(timezone.utc))
    if episode is None:
        print(f"No recent Starts of the Week episode for Week {week}.")
        return
    episode_id, title, published = episode
    article = get(ARTICLE.format(week))
    if article.status_code == 404:
        print("Companion article has not been published yet.")
        return
    article.raise_for_status()
    soup = BeautifulSoup(article.content, "html.parser")
    article_time = soup.select_one('meta[property="article:published_time"]')
    if not article_time or abs(datetime.fromisoformat(article_time["content"]) - published) > timedelta(days=2):
        print("Companion article does not match the latest episode date.")
        return
    picks = article_picks(soup, board["players"])
    if not picks:
        print("No explicit picks matched the rankings. Keeping the previous snapshot.")
        return
    opinion = {
        "episodeId": episode_id, "title": title, "channelName": "The Fantasy Footballers",
        "publishedAt": published.astimezone(timezone.utc).isoformat(), "sentiment": "bullish",
        "signalTag": "Start", "summary": f"Named a Week {week} Start of the Week.",
    }
    snapshot = {
        "title": title, "season": season, "week": week, "signals": {},
        "mentions": {player_id: [opinion] for player_id in picks},
        "adjustments": {player_id: FIXED_PODCAST_WEIGHT * .75 for player_id in picks},
    }
    path = DATA / "podcast.json"
    output = json.dumps(snapshot, ensure_ascii=False, separators=(",", ":")) + "\n"
    if not path.exists() or path.read_text(encoding="utf-8") != output:
        path.write_text(output, encoding="utf-8")
    print(f"Week {week}: matched {len(picks)} published picks.")


if __name__ == "__main__":
    main()
