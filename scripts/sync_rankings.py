"""Refresh source ranks for the published ProphetIQ board."""
import csv
from datetime import datetime, timedelta, timezone
import io
import json
import math

import requests

from sync_news import DATA, ROOT, write_if_changed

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


def main():
    path = DATA / "rankings.json"
    base_path = ROOT / "snapshot/players.json"
    if not base_path.exists():
        base_path = ROOT / "public/snapshot/players.json"
    if not base_path.exists() and (ROOT / ".deploy/public-refresh-path.txt").exists():
        from pathlib import Path
        base_path = Path((ROOT / ".deploy/public-refresh-path.txt").read_text().strip()) / "public/snapshot/players.json"
    previous = json.loads(path.read_text(encoding="utf-8")) if path.exists() else {}
    board = previous or json.loads(base_path.read_text(encoding="utf-8"))
    players = board["players"]
    by_name = {player["name"].casefold().strip(): player["id"] for player in players}
    registry = rows("db_playerids.csv")
    def crosswalk(column):
        return {row[column]: by_name[row["name"].casefold().strip()] for row in registry
                if row.get(column) and row[column] != "NA" and row["name"].casefold().strip() in by_name}
    sleeper_ids, espn_ids = crosswalk("sleeper_id"), crosswalk("espn_id")
    fp_ids = crosswalk("fantasypros_id") or crosswalk("fp_id")
    for external, id in sleeper_ids.items():
        next_player = next((p for p in players if p["id"] == id), None)
        if next_player is not None:
            next_player["sleeper_id"] = external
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
        (r for r in rows("fp_latest_weekly.csv") if r.get("page") in {"qb","ppr-rb","ppr-wr","ppr-te","k","dst"}),
        "fantasypros_id", "ecr", fp_ids))
    calc_checked = previous.get("fantasyCalcCheckedAt")
    if not calc_checked or now - datetime.fromisoformat(calc_checked) >= timedelta(hours=3):
        if refresh(players, "fantasyCalcRank", lambda: mapped(
            ({"external": row["player"].get("sleeperId"), "value": row.get("overallRank")} for row in get(CALC).json()),
            "external", "value", sleeper_ids)):
            calc_checked = now.isoformat()
    refresh(players, "sleeper", lambda: mapped(
        ({"external": k, "value": v.get("search_rank")} for k,v in get("https://api.sleeper.app/v1/players/nfl").json().items()),
        "external", "value", sleeper_ids, 500))
    def espn():
        url = f"https://lm-api-reads.fantasy.espn.com/apis/v3/games/ffl/seasons/{season}/segments/0/leaguedefaults/3?view=kona_player_info"
        query = {"players": {"limit":350,"sortDraftRanks":{"sortPriority":100,"sortAsc":True,"value":"PPR"}}}
        payload = get(url, headers={"x-fantasy-filter":json.dumps(query)}).json()
        return mapped(({"external": item["player"]["id"], "value": item["player"].get("draftRanksByRankType",{}).get("PPR",{}).get("rank")}
                       for item in payload["players"]), "external", "value", espn_ids)
    refresh(players, "espn", espn)
    for player in players:
        valid = [(value,weight) for field,weight in WEIGHTS.items() if (value:=rank(player.get(field),500 if field=="sleeper" else math.inf)) is not None]
        player["rankSourceCount"] = len(valid)
        if valid:
            player["consensusScore"] = sum(value*weight for value,weight in valid)/sum(weight for _,weight in valid)
            player["rankSpread"] = max(value for value,_ in valid)-min(value for value,_ in valid)
        else:
            player.pop("consensusScore",None)
            player.pop("rankSpread",None)
    players.sort(key=lambda p:(p.get("consensusScore",math.inf),p["rank"]))
    for index, player in enumerate(players, 1):
        player.update(rank=index,tier=(index-1)//14+1)
    write_if_changed(path, {"players":players,"sources":board.get("sources",[]),"fantasyCalcCheckedAt":calc_checked})


if __name__ == "__main__":
    main()
