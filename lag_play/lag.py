import httpx, json, os, sys
from collections import defaultdict
from datetime import datetime, timedelta, UTC
from decimal import Decimal
from pathlib import Path
from slip_scanner.config import load_settings
from slip_scanner.matching import player_key
from slip_scanner.payouts import load_payouts
from slip_scanner.pricing.devig import devig, DevigMethod

D = str(Path(__file__).resolve().parent / "data")
k = load_settings().odds_api_key
k = k.get_secret_value() if hasattr(k, "get_secret_value") else k
NEEDS = load_payouts(Path("config/payouts.yaml"))["underdog"].easiest.needs
ORDER = [
    "pinnacle",
    "fanduel",
    "draftkings",
    "betmgm",
    "betrivers",
    "bovada",
    "betonlineag",
    "espnbet",
    "hardrockbet",
]
NAME = dict(
    pinnacle="Pinnacle",
    fanduel="FanDuel",
    draftkings="DraftKings",
    betmgm="BetMGM",
    betrivers="BetRivers",
    bovada="Bovada",
    betonlineag="BetOnline",
    espnbet="ESPN Bet",
    hardrockbet="Hard Rock",
)
BOOKS = "underdog," + ",".join(ORDER)
MARKETS = {
    "americanfootball_nfl": "player_pass_yds,player_pass_completions,player_pass_attempts,player_pass_tds,player_pass_interceptions,player_rush_yds,player_rush_attempts,player_receptions,player_reception_yds,player_field_goals",
    "basketball_nba": "player_points,player_rebounds,player_assists,player_points_rebounds_assists,player_threes,player_steals,player_blocks,player_points_rebounds,player_points_assists,player_rebounds_assists",
}
BEFORE = {"americanfootball_nfl": 90, "basketball_nba": 60}
c = httpx.Client(timeout=60)
spent = 0


def iso(t):
    return t.strftime("%Y-%m-%dT%H:%M:%SZ")


def T(s):
    return datetime.fromisoformat(s.replace("Z", "+00:00"))


def api(path, params):
    global spent
    r = c.get("https://api.the-odds-api.com/v4" + path, params={"apiKey": k, **params})
    if r.status_code != 200:
        print("ERR", r.status_code, r.text.replace(k, "***")[:300])
        sys.exit(1)
    spent += int(r.headers.get("x-requests-last") or 0)
    return r.json(), r.headers.get("x-requests-remaining")


sport, lo, hi, mode = sys.argv[1], T(sys.argv[2]), T(sys.argv[3]), sys.argv[4]
events, rem = api(f"/sports/{sport}/events", {})
events = [e for e in events if lo <= T(e["commence_time"]) <= hi]
now = datetime.now(UTC)
print(f"{sport}: {len(events)} games, read at {iso(now)}, credits left {rem}")
for e in events:
    print("  ", e["away_team"], "at", e["home_team"], e["commence_time"])
if mode == "list":
    sys.exit()


def load(d):
    books = defaultdict(lambda: defaultdict(dict))
    names = {}
    upd = {}
    for b in d["bookmakers"]:
        for m in b["markets"]:
            for o in m["outcomes"]:
                if o.get("point") is None or o["name"] not in ("Over", "Under"):
                    continue
                pk = (player_key(o["description"]), m["key"])
                if b["key"] == "underdog":
                    names[pk] = o["description"]
                books[b["key"]][pk].setdefault(Decimal(str(o["point"])), {})[o["name"].lower()] = o["price"]
                upd[b["key"], pk] = m["last_update"]
    return books, names, upd


def main_(rungs):
    return min(
        rungs,
        key=lambda l: (
            abs(devig(rungs[l]["over"], rungs[l]["under"], DevigMethod.MULTIPLICATIVE)[0] - 0.5),
            l,
        ),
    )


def two(b, pk):
    return {l: p for l, p in b.get(pk, {}).items() if "over" in p and "under" in p}


rows = []
plays = []
stats = defaultdict(int)
for e in events:
    ct = T(e["commence_time"])
    game = f"{e['away_team']} at {e['home_team']}"
    fa = f"{D}/{sport}-{e['id']}-early.json"
    if mode == "early":
        # Save the early look from a live read now (10 credits), so the later scan needs no history pull (100).
        if not os.path.exists(fa):
            d, rem = api(
                f"/sports/{sport}/events/{e['id']}/odds",
                {"markets": MARKETS[sport], "bookmakers": BOOKS, "oddsFormat": "american"},
            )
            json.dump({"timestamp": iso(datetime.now(UTC)), "data": d}, open(fa, "w"))
            print(f"{game}: early look saved, credits left {rem}")
        continue
    if not os.path.exists(fa):
        d, rem = api(
            f"/historical/sports/{sport}/events/{e['id']}/odds",
            {
                "date": iso(ct - timedelta(minutes=BEFORE[sport])),
                "markets": MARKETS[sport],
                "bookmakers": BOOKS,
                "oddsFormat": "american",
            },
        )
        json.dump(d, open(fa, "w"))
    early = json.load(open(fa))
    d, rem = api(
        f"/sports/{sport}/events/{e['id']}/odds",
        {"markets": MARKETS[sport], "bookmakers": BOOKS, "oddsFormat": "american"},
    )
    nowt = iso(datetime.now(UTC))
    json.dump(
        {"read": nowt, "data": d}, open(f"{D}/{sport}-{e['id']}-now-{nowt[11:16].replace(':', '')}.json", "w")
    )
    eb, _, eu = load(early["data"])
    nb, names, nu = load(d)
    print(
        f"{game}: early snapshot {early['timestamp']}, now read {nowt}, Underdog props now {len(names)}, credits left {rem}"
    )
    for pk, name in names.items():
        stats["Underdog props"] += 1
        un, ue = nb["underdog"][pk], eb.get("underdog", {}).get(pk, {})
        if len(un) != 1:
            continue
        (line,) = un
        if not ue:
            stats["not on Underdog at the early look"] += 1
            continue
        if len(ue) != 1 or line not in ue:
            stats["Underdog's number changed"] += 1
            continue
        ut = T(nu["underdog", pk])
        ok = {}
        for bk in ORDER:
            r = two(nb.get(bk, {}), pk)
            if not r or abs((ut - T(nu[bk, pk])).total_seconds()) > 360:
                continue
            ok[bk] = (main_(r), r)
        up = [b for b in ok if ok[b][0] > line]
        dn = [b for b in ok if ok[b][0] < line]
        if not (up or dn):
            stats["no book differs from Underdog"] += 1
            continue
        if up and dn:
            stats["books point opposite ways"] += 1
            continue
        side, same, sg = ("over", up, 1) if up else ("under", dn, -1)
        mv = {}
        for b in same:
            r = two(eb.get(b, {}), pk)
            if r:
                mv[b] = sg * (ok[b][0] - main_(r)), main_(r), r
        if not mv:
            stats["gap, but book had no early number"] += 1
            continue
        if any(v[0] < 0 for v in mv.values()):
            stats["gap, a book moved back"] += 1
            continue
        if not any(v[0] > 0 for v in mv.values()):
            stats["gap, no move"] += 1
            continue
        stats["LAG PLAY"] += 1

        def edge(b):
            r = two(nb.get(b, {}), pk).get(line)
            if not r:
                return "no line"
            m = devig(r["over"], r["under"], DevigMethod.MULTIPLICATIVE)
            w = devig(r["over"], r["under"], DevigMethod.POWER)
            i = 0 if side == "over" else 1
            return f"{(min(m[i], w[i]) / NEEDS - 1) * 100:+.1f}% (stamp {nu[b, pk][11:19]})"

        def pr(l, r):
            return f"{l} (over {r[l]['over']:+d} / under {r[l]['under']:+d})"

        parts = []
        for b in same:
            if b in mv:
                parts.append(
                    f"{NAME[b]} early {pr(mv[b][1], mv[b][2])} stamp {eu[b, pk][11:19]} -> now {pr(ok[b][0], ok[b][1])} stamp {nu[b, pk][11:19]}"
                    + (" MOVED" if mv[b][0] > 0 else " same")
                )
            else:
                parts.append(f"{NAME[b]} early none -> now {pr(ok[b][0], ok[b][1])} stamp {nu[b, pk][11:19]}")
        plays.append(
            (
                ct,
                game,
                name,
                pk[1],
                side,
                line,
                [(NAME[b], mv[b][1], ok[b][0]) for b in same if b in mv and mv[b][0] > 0],
                [(NAME[b], ok[b][0]) for b in same if not (b in mv and mv[b][0] > 0)],
            )
        )
        rows.append(
            f"{game} | start {e['commence_time'][11:16]} | {name} | {pk[1].replace('player_', '')} | {side.upper()} | Underdog {line} (early stamp {eu['underdog', pk][11:19]}, now stamp {nu['underdog', pk][11:19]}) | "
            + "; ".join(parts)
            + f" | Pinnacle edge {edge('pinnacle')} | FanDuel edge {edge('fanduel')}"
        )
from zoneinfo import ZoneInfo
from slip_scanner.comparison.text import STAT_NAMES

ET = ZoneInfo("America/New_York")


def num(x):
    return f"{x.normalize():f}"


def clock(t):
    return t.astimezone(ET).strftime("%-I:%M %p")


if mode == "early":
    print(f"credits used this run: {spent}")
    sys.exit()
print()
print(f"LAG PLAYS: {len(plays)}. Underdog's number stood still since the early look while a book's number")
print("moved further from it and none moved back. Scanned at " + clock(now) + " ET.")
for ct, game, name, market, side, line, moved, others in sorted(plays):
    print(
        f"  {name} {STAT_NAMES.get(market, market.replace('player_', ''))}: {side.upper()} {num(line)} on Underdog."
    )
    print(
        f"      {game}, starts {clock(ct)} ET, scanned {max(0, round((ct - now).total_seconds() / 60))} minutes before."
    )
    print("      Moved away: " + "; ".join(f"{b} {num(was)} to {num(to)}" for b, was, to in moved) + ".")
    if others:
        print("      Also different, did not move: " + "; ".join(f"{b} {num(to)}" for b, to in others) + ".")
if not plays:
    print("  None.")
print("Stake: never more than $5 on one slip and never more than 2% of the app balance.")
print()
print(dict(stats))
print(f"credits used this run: {spent}")
print()
for r in sorted(rows):
    print(r)
