"""Opponent-adjusted Full PPR allowed by defense and position."""
from collections import defaultdict
from math import isfinite


def ratings(rows, week):
    positions = ("QB", "RB", "WR", "TE")
    aliases = {"LA": "LAR"}
    games = {}
    for row in rows:
        if row.get("season_type") != "REG" or int(row["week"]) >= week:
            continue
        team, opponent = row.get("team"), row.get("opponent_team")
        if not team or not opponent:
            continue
        team, opponent = aliases.get(team, team), aliases.get(opponent, opponent)
        points = games.setdefault((team, opponent, int(row["week"])), dict.fromkeys(positions, 0.0))
        position = row.get("position")
        value = row.get("fantasy_points_ppr")
        if position in points and value:
            value = float(value)
            if isfinite(value):
                points[position] += value
    offenses, defenses = defaultdict(list), defaultdict(list)
    for (team, opponent, _), points in games.items():
        offenses[team].append(points)
        defenses[opponent].append((team, points))
    if len(defenses) != 32:
        return {}
    output = {team: {} for team in defenses}
    for position in positions:
        baseline = {team: sum(game[position] for game in samples) / len(samples)
                    for team, samples in offenses.items()}
        scores = [(team, sum(game[position] for _, game in games) / len(games),
                   sum(game[position] - baseline[offense] for offense, game in games) / len(games))
                  for team, games in defenses.items()]
        scores.sort(key=lambda score: (score[2], score[0]))
        for rank, (team, raw, adjusted) in enumerate(scores, 1):
            output[team][position] = {"dvpRank": rank, "rawPpgAllowed": round(raw, 2),
                                      "adjPtsAllowed": round(adjusted, 2)}
    return output
