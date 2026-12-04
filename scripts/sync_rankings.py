"""Refresh source ranks for the published ProphetIQ board."""
import csv
from datetime import date, datetime, timedelta, timezone
import io
import json
import math
import re
from statistics import pstdev
import unicodedata
from zoneinfo import ZoneInfo

import nflreadpy as nfl
import requests

from sync_news import DATA, ROOT, write_if_changed
from matchup_ratings import ratings
from player_trends import player_trends

REGISTRY = "https://raw.githubusercontent.com/dynastyprocess/data/master/files/"
CALC = "https://api.fantasycalc.com/values/current?isDynasty=false&numQbs=1&numTeams=12&ppr=1&tep=none"
WEIGHTS = {"fantasyProsEcr": .4, "fantasyCalcRank": .3, "espn": .2, "sleeper": .1}


def get(url, **kwargs):
    response = requests.get(url, timeout=25, **kwargs)
    response.raise_for_status()
    return response


def rows(file):
    return list(csv.DictReader(io.StringIO(get(REGISTRY + file).content.decode("utf-8-sig"))))


def rank(value, maximum=math.inf):
    try:
        value = float(value)
    except (TypeError, ValueError):
        return None
    return value if math.isfinite(value) and 0 < value <= maximum else None


def refresh(players, field, loader):
    try:
        values = loader()
        matched = sum(player.get(field) != values.get(player.get("id")) for player in players if player["id"] in values)
        if not any(player["id"] in values for player in players):
            raise ValueError("no ranks matched the player board")
        for player in players:
            if player["id"] in values:
                player[field] = values[player["id"]]
            else:
                player.pop(field, None)
        print(f"{field}: {matched} changed ranks")
        return True
    except (requests.RequestException, ValueError, KeyError, TypeError) as error:
        print(f"{field}: keeping prior ranks ({error})")
        return False


ALIASES_PATH = ROOT / "data/player-aliases.json"
ALIASES = json.loads(ALIASES_PATH.read_text(encoding="utf-8-sig")) if ALIASES_PATH.exists() else {}


def normalize(name):
    text = unicodedata.normalize("NFKD", str(name or "").casefold())
    text = "".join(char for char in text if not unicodedata.combining(char))
    text = re.sub(r"[^a-z0-9]+", " ", re.sub(r"[.'’]", "", text)).strip()
    text = re.sub(r" (jr|sr|ii|iii|iv|v)$", "", text)
    return ALIASES.get(text, text)


def rollover_week(week, schedule, now):
    """Advance past a Monday game whose result is delayed in the schedule."""
    today = now.astimezone(ZoneInfo("America/Los_Angeles")).date()
    regular_games = [game for game in schedule if game["game_type"] == "REG"]
    for game in regular_games:
        if game["week"] != week or game["result"] is not None or not game.get("gameday"):
            continue
        played_on = date.fromisoformat(str(game["gameday"]))
        if played_on.weekday() == 0 and timedelta(0) < today - played_on <= timedelta(days=7):
            return min((game["week"] for game in regular_games if game["week"] > week), default=week)
    return week


def main():
    path = DATA / "rankings.json"
    base_path = ROOT / "snapshot/players.json"
    if not base_path.exists():
        base_path = ROOT / "public/snapshot/players.json"
    if not base_path.exists() and (ROOT / ".deploy/public-refresh-path.txt").exists():
        from pathlib import Path
        base_path = Path((ROOT / ".deploy/public-refresh-path.txt").read_text().strip()) / "public/snapshot/players.json"
    previous = json.loads(path.read_text(encoding="utf-8")) if path.exists() else {}
    base_board = json.loads(base_path.read_text(encoding="utf-8")) if base_path.exists() else previous
    board = previous or base_board
    by_id = {player["id"]: player for player in [*base_board["players"], *board["players"]]}
    sleeper = get("https://api.sleeper.app/v1/players/nfl").json()
    injuries = {"questionable":"Q", "doubtful":"D", "out":"O", "ir":"IR", "pup":"PUP", "suspended":"O",
                "q":"Q", "d":"D", "o":"O"}
    players = []
    sleeper_ids = {}
    for external, profile in sleeper.items():
        name, position = profile.get("full_name"), profile.get("position")
        if not name or not profile.get("active") or position not in {"QB","RB","WR","TE"}:
            continue
        id = normalize(name)
        if not id or id in sleeper_ids.values():
            continue
        sleeper_ids[external] = id
        player = by_id.get(id, {})
        players.append({**player, "id":id, "name":name, "sleeper_id":external,
                        "team":profile.get("team") or "FA", "position":position,
                        "depth":profile.get("depth_chart_order"), "depthPosition":profile.get("depth_chart_position"),
                        "injury":injuries.get(str(profile.get("injury_status") or "").casefold(),"ACTIVE"),
                        "experience":profile.get("years_exp") or 0, "age":profile.get("age") or 0,
                        "rank":player.get("rank",9999), "projected":player.get("projected",0),
                        "trending":player.get("trending",0)})
    ids = nfl.load_ff_playerids().to_dicts()
    fp_ids = {str(row.get("fantasypros_id") or row.get("fp_id")):sleeper_ids[str(row["sleeper_id"])]
              for row in ids if str(row.get("sleeper_id")) in sleeper_ids}
    now = datetime.now(timezone.utc)
    snapshots = ROOT / "snapshot/dashboard.json"
    if not snapshots.exists():
        snapshots = base_path.with_name("dashboard.json")
    configured = json.loads(snapshots.read_text(encoding="utf-8")).get("season") if snapshots.exists() else None
    season = (configured or {}).get("season") or (now.year - int(now.month < 3))
    def mapped(entries, id_field, value_field, crosswalk, maximum=math.inf):
        result = {}
        for entry in entries:
            id = crosswalk.get(str(entry.get(id_field)))
            value = rank(entry.get(value_field), maximum)
            if id and value is not None:
                result.setdefault(id, value)
        return result
    refresh(players, "fantasyProsEcr", lambda: mapped(
        (r for r in rows("db_fpecr_latest.csv") if r.get("fp_page") == "/nfl/rankings/ros-ppr-overall.php"),
        "id", "ecr", fp_ids))
    refresh(players, "fantasyProsWeeklyEcr", lambda: mapped(
        (r for r in nfl.load_ff_rankings(type="week").to_dicts() if r.get("page") in {"qb","ppr-rb","ppr-wr","ppr-te","k","dst"}),
        "fantasypros_id", "ecr", fp_ids))
    calc_checked = previous.get("fantasyCalcCheckedAt")
    if not calc_checked or now - datetime.fromisoformat(calc_checked) >= timedelta(hours=3):
        try:
            calc = get(CALC).json()
            values = {sleeper_ids[str(item["player"].get("sleeperId"))]: item.get("value") for item in calc
                      if str(item["player"].get("sleeperId")) in sleeper_ids}
            if refresh(players, "fantasyCalcRank", lambda: mapped(
                ({"external": row["player"].get("sleeperId"), "value": row.get("overallRank")} for row in calc),
                "external", "value", sleeper_ids)):
                for player in players:
                    if player["id"] in values:
                        player["fantasyCalcValue"] = values[player["id"]]
                calc_checked = now.isoformat()
        except (requests.RequestException, ValueError, TypeError, KeyError) as error:
            print(f"FantasyCalc: keeping prior ranks ({error})")
    refresh(players, "sleeper", lambda: mapped(
        ({"external": k, "value": v.get("search_rank")} for k,v in sleeper.items()),
        "external", "value", sleeper_ids, 500))
    def espn():
        base = f"https://lm-api-reads.fantasy.espn.com/apis/v3/games/ffl/seasons/{season}"
        query = {"limit":350, "filterActive":{"value":True}, "sortDraftRanks":{"sortPriority":100,"sortAsc":True,"value":"PPR"}}
        headers = {"User-Agent":"Mozilla/5.0","x-fantasy-filter":json.dumps(query)}
        def extract(payload):
            items = payload if isinstance(payload,list) else payload.get("players",[])
            result = {}
            for item in items:
                player = item.get("player",item)
                value = rank(player.get("draftRanksByRankType",{}).get("PPR",{}).get("rank"))
                if value is not None and (id:=normalize(player.get("fullName"))):
                    result[id] = value
            return result
        direct = extract(get(base+"/players?view=players_wl",headers=headers).json())
        if direct:
            return direct
        headers["x-fantasy-filter"] = json.dumps({"players":query})
        return extract(get(base+"/segments/0/leaguedefaults/3?view=kona_player_info",headers=headers).json())
    refresh(players, "espn", espn)
    for player in players:
        valid = [(value,weight) for field,weight in WEIGHTS.items() if (value:=rank(player.get(field),500 if field=="sleeper" else math.inf)) is not None]
        player["rankSourceCount"] = len(valid)
        if valid:
            player["consensusScore"] = sum(value*weight for value,weight in valid)/sum(weight for _,weight in valid)
            player["rankSpread"] = pstdev(value for value,_ in valid)
        else:
            player.pop("consensusScore",None)
            player.pop("rankSpread",None)
    players = sorted((p for p in players if "consensusScore" in p),key=lambda p:(p["consensusScore"],p["rank"],p["id"]))[:300]
    for index, player in enumerate(players, 1):
        player.update(rank=index,tier=(index-1)//14+1)
    matchups = previous.get("matchups")
    try:
        state = get("https://api.sleeper.app/v1/state/nfl").json()
        season, week = int(state["season"]), int(nfl.get_current_week())
        if state.get("season_type") == "regular" and 1 <= week <= 18:
            schedule_games = nfl.load_schedules([season]).to_dicts()
            next_week = rollover_week(week, schedule_games, now)
            if next_week != week:
                print(f"Pacific rollover: Week {week} -> {next_week} (Monday result pending)")
            week = next_week
            stats = nfl.load_player_stats([season]).to_dicts()
            current = ratings(stats, week)
            opponents = {}
            playoffs = {}
            for game in schedule_games:
                game_week=game.get("week")
                if game.get("game_type")=="REG" and game_week in {week,15,16,17}:
                    home,away=(("LAR" if game[key]=="LA" else game[key]) for key in ("home_team","away_team"))
                    for team, opponent, is_home in ((home,away,True),(away,home,False)):
                        entry={"opponent":opponent,"isHome":is_home}
                        if game_week==week:
                            opponents[team]=entry
                        if game_week in {15,16,17}:
                            playoffs.setdefault(team,[]).append({"week":game_week,**entry})
            if current:
                matchups = {"season":season, "week":week, "defenseVsPosition":current,"opponents":opponents,"playoffs":playoffs}
                for player in players:
                    schedule=[]
                    for game in playoffs.get(player["team"],[]):
                        rating=current.get(game["opponent"],{}).get(player["position"])
                        if rating:
                            schedule.append({**game,**rating})
                    player["playoffSchedule"]=sorted(schedule,key=lambda game:game["week"])
                    if len(schedule)==3:
                        avg=sum(game["dvpRank"] for game in schedule)/3
                        player["playoffSosAvgRank"]=round(avg,2)
                        player["playoffSosTier"]="Easy" if avg>=20 else "Neutral" if avg>=13 else "Tough"
                def optional(loader):
                    try:
                        return loader().to_dicts()
                    except Exception as error:
                        print(f"Optional trend feed: {error}")
                        return []
                opportunities=optional(lambda:nfl.load_ff_opportunity(seasons=[season],stat_type="weekly"))
                snaps=optional(lambda:nfl.load_snap_counts(seasons=[season]))
                trends=player_trends(stats,opportunities,snaps,week,ids,sleeper_ids)
                for player in players:
                    if player["id"] in trends:
                        player.update(trends[player["id"]])
                print(f"Matchup ratings: {len(current)} defenses for {season} Week {week}")
    except (requests.RequestException, ValueError, KeyError, TypeError, OSError) as error:
        print(f"Matchup refresh: keeping prior ratings ({error})")
    if matchups and matchups.get("opponents"):
        for player in players:
            opponent = matchups["opponents"].get(player["team"])
            metric = matchups["defenseVsPosition"].get(opponent["opponent"], {}).get(player["position"]) if opponent else None
            player["matchup"] = {**opponent, **metric} if metric else None
    write_if_changed(path, {"season":season,"week":(matchups or {}).get("week", (configured or {}).get("week")),"players":players,"sources":board.get("sources",[]),"fantasyCalcCheckedAt":calc_checked,
                            "matchups":matchups})


if __name__ == "__main__":
    main()
