import httpx, json, os, sys, glob, re
from datetime import datetime, timezone
from slip_scanner.config import load_settings

k = load_settings().odds_api_key
k = k.get_secret_value() if hasattr(k, "get_secret_value") else k
S = os.path.join(os.path.dirname(os.path.abspath(__file__)), "")
c = httpx.Client(timeout=60)
spent = 0


def api(path, params):
    global spent
    r = c.get("https://api.the-odds-api.com/v4" + path, params={"apiKey": k, **params})
    if r.status_code != 200:
        print("ERR", r.status_code, r.text.replace(k, "***")[:300])
        return None, None
    spent += int(r.headers.get("x-requests-last") or 0)
    return r.json(), r.headers.get("x-requests-remaining")


ids = sorted(
    {
        re.search(r"nfl-([0-9a-f]{32})-now-1804", f).group(1)
        for f in glob.glob(S + "data/americanfootball_nfl-*-now-1804.json")
    }
)
now = datetime.now(timezone.utc).strftime("%H:%M:%S")
rows = {}
left = None
for i in ids:
    d, left = api(
        f"/sports/americanfootball_nfl/events/{i}/odds",
        dict(
            regions="us,us2,us_dfs,eu",
            markets="player_reception_yds,player_receptions",
            oddsFormat="american",
        ),
    )
    if not d:
        continue
    json.dump(d, open(S + f"data/live-{i}-{now.replace(':', '')}.json", "w"))
    g = d["away_team"].split()[-1] + "@" + d["home_team"].split()[-1]
    for b in d.get("bookmakers", []):
        for mk in b["markets"]:
            for o in mk["outcomes"]:
                if o["name"] != "Over":
                    continue
                rows.setdefault((g, o["description"], mk["key"].replace("player_", "")), {}).setdefault(
                    b["key"], []
                ).append((o["point"], o["price"], mk["last_update"][11:19]))
print("pulled", now, "UTC; credits used", spent, "left", left)
out = []
for (g, p, s), bk in sorted(rows.items()):

    def main(v):
        return min(v, key=lambda x: (abs(abs(x[1]) - 100) if x[1] else 999, x[0]))

    mm = {b: main(v) for b, v in bk.items()}
    ud = mm.pop("underdog", None)
    line = (
        f"{g} | {p} | {s} | UD "
        + (f"{ud[0]} @{ud[2]}" if ud else "none")
        + " | "
        + "; ".join(f"{b} {v[0]} ({v[1]:+d}) @{v[2]}" for b, v in sorted(mm.items()))
    )
    gap = None
    if ud and mm:
        ds = [v[0] - ud[0] for v in mm.values()]
        if all(x > 0 for x in ds):
            gap = min(ds)
            line += f" | OVER min gap {min(ds)} max {max(ds)}"
        elif all(x < 0 for x in ds):
            gap = max(ds)
            line += f" | UNDER min gap {-max(ds)} max {-min(ds)}"
        elif any(ds):
            line += " | mixed"
    out.append((abs(gap) if gap else 0, line))
books = sorted({b for bk in rows.values() for b in bk})
print("books with live rec props:", books)
for gname in ("Drake London", "Matthew Golden", "Malik Nabers", "Denzel Boston", "Emeka Egbuka"):
    for g_, l in out:
        if gname in l:
            print("NAMED", l)
print("--- all with Underdog and a gap, biggest first")
for g_, l in sorted(out, key=lambda x: -x[0]):
    if g_:
        print(l)
print("--- mixed")
[print(l) for g_, l in out if l.endswith("mixed")]
print("props total", len(out), "with underdog", sum("UD none" not in l for _, l in out))
