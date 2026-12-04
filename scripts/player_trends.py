"""Join player game results with expected fantasy points and snap counts."""
from collections import defaultdict
from math import isfinite
from statistics import mean


def player_trends(stats, opportunity, snaps, before_week, ids, sleeper_ids):
    player_keys = {str(row.get("gsis_id")):sleeper_ids[str(row["sleeper_id"])] for row in ids
                   if row.get("gsis_id") and str(row.get("sleeper_id")) in sleeper_ids}
    pfr_keys = {str(row.get("pfr_id")):sleeper_ids[str(row["sleeper_id"])] for row in ids
                if row.get("pfr_id") and str(row.get("sleeper_id")) in sleeper_ids}
    expected = {(player_keys.get(str(row["player_id"])),row["week"]):row.get("total_fantasy_points_exp")
                for row in opportunity if row.get("player_id")}
    pct = {(pfr_keys.get(str(row["pfr_player_id"])),row["week"]):row.get("offense_pct")
           for row in snaps if row.get("pfr_player_id") and row.get("game_type")=="REG"}
    games = defaultdict(dict)
    for row in stats:
        week=row.get("week")
        id=player_keys.get(str(row.get("player_id")))
        if not id or not week or week>=before_week or row.get("season_type")!="REG":
            continue
        actual=row.get("fantasy_points_ppr")
        if actual is None or not isfinite(actual):
            continue
        xfp=expected.get((id,week))
        snap=pct.get((id,week))
        games[id][week]={"week":week,"actualPts":round(actual,2),
                         "expectedPts":round(xfp,2) if xfp is not None and isfinite(xfp) else None,
                         "snapPct":snap if snap is not None and isfinite(snap) else None,
                         "targets":row.get("targets"),"carries":row.get("carries")}
    result={}
    for id, played in games.items():
        trend=[played[week] for week in sorted(played)[-5:]]
        deltas=[g["actualPts"]-g["expectedPts"] for g in trend if g["expectedPts"] is not None]
        result[id]={"weeklyTrend":trend,"last3Ppg":round(mean(g["actualPts"] for g in trend[-3:]),2),
                    "xfpDelta":round(mean(deltas),2) if deltas else None}
    return result
