import json, os, sys, re, unicodedata, itertools
from collections import Counter, defaultdict
from datetime import datetime

S_ = os.path.join(os.path.dirname(os.path.abspath(__file__)), "backtest", "")
BOOKS = [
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
SP = {"americanfootball_nfl": "NFL", "basketball_nba": "NBA"}
NEEDS = (1 / 3.5) ** 0.5


def T(s):
    return datetime.fromisoformat(s.replace("Z", "+00:00"))


def hm(s):
    return s[11:19]


def norm(n):
    n = unicodedata.normalize("NFKD", n).encode("ascii", "ignore").decode().lower()
    n = re.sub(r"[^a-z ]", "", n)
    n = re.sub(r"\b(jr|sr|ii|iii|iv|v)\b", "", n)
    return " ".join(n.split())


def rec(c):
    d = c["won"] + c["lost"]
    return f"{c['won']}-{c['lost']} ({c['won'] / d:.0%})" if d else "0-0"


def pb(p):
    return (
        "no price"
        if p is None
        else "under 53.5%"
        if p < 0.535
        else "53.5-56%"
        if p < 0.56
        else "56-58%"
        if p < 0.58
        else "58-60%"
        if p < 0.60
        else "60%+"
    )


def am(x):
    return f"{x:+d}" if isinstance(x, int) else f"{x:+g}"


picks = []  # one dict per gap pick
for day, dd in (("Dec 6", "hist06"), ("Dec 13", "hist")):
    D = S_ + dd
    legs = json.load(open(f"{D}/legs.json"))
    plan = json.load(open(f"{D}/plan.json"))
    mlu = {}
    G = {}
    RG = defaultdict(lambda: defaultdict(dict))
    for sport, ev, eid, ct, st in plan:
        game = f"{ev['away_team']} at {ev['home_team']}"
        G[game] = (eid, st)
        for ph in "AB":
            d = json.load(open(f"{D}/{sport}-{ev['id']}-{ph}.json"))
            for b in d["data"]["bookmakers"]:
                for m in b["markets"]:
                    for o in m["outcomes"]:
                        k = (ph, game, b["key"], m["key"], norm(o["description"]))
                        mlu[k] = m["last_update"]
                        RG[k][float(o["point"])][o["name"].lower()] = o["price"]
    A = {
        (r["game"], norm(r["player"]), r["stat"]): r
        for r in legs
        if r["phase"] == "A" and r["status"] == "ok"
    }
    for ph in "AB":
        for r in legs:
            if r["phase"] != ph or r["status"] != "ok":
                continue
            nm = norm(r["player"])
            line = float(r["line"])
            eid, st = G[r["game"]]
            first = T(st)
            us = mlu[ph, r["game"], "underdog", r["stat"], nm]
            ut = T(us)
            ok = {}
            for bk, i in r["books"].items():
                bs = mlu[ph, r["game"], bk, r["stat"], nm]
                bt = T(bs)
                if abs((ut - bt).total_seconds()) > 360 or (ph == "B" and (ut >= first or bt >= first)):
                    continue
                ok[bk] = (i, bs)
            up = {bk: float(i["main"]) - line for bk, (i, _) in ok.items() if float(i["main"]) > line}
            dn = {bk: line - float(i["main"]) for bk, (i, _) in ok.items() if float(i["main"]) < line}
            if (up and dn) or not (up or dn):
                continue
            side, same = ("over", up) if up else ("under", dn)
            won = (r["actual"] > line) == (side == "over")
            ch = {bk: (1 + i["edge_" + side]) * NEEDS for bk, (i, _) in ok.items() if "edge_" + side in i}
            mv = None
            if ph == "B":
                a = A.get((r["game"], nm, r["stat"]))
                if a is None:
                    mv = "not in Phase A"
                elif float(a["line"]) != line:
                    mv = "Underdog's number changed"
                else:
                    sg = 1 if side == "over" else -1
                    d = [
                        sg * (float(ok[b][0]["main"]) - float(a["books"][b]["main"]))
                        for b in same
                        if b in a["books"]
                    ]
                    mv = (
                        "book not in Phase A"
                        if not d
                        else "mixed"
                        if any(x > 0 for x in d) and any(x < 0 for x in d)
                        else "moved toward the gap"
                        if any(x > 0 for x in d)
                        else "moved away"
                        if any(x < 0 for x in d)
                        else "no move"
                    )
            books = []
            for b in sorted(ok, key=BOOKS.index):
                i, bs = ok[b]
                rg = RG[ph, r["game"], b, r["stat"], nm]
                m = rg.get(float(i["main"]), {})
                u = rg.get(line, {})
                t = f"{NAME[b]} {i['main']} (over {am(m['over']) if 'over' in m else '-'} / under {am(m['under']) if 'under' in m else '-'}) stamp {hm(bs)}"
                if b in same and u and float(i["main"]) != line:
                    t += f", also prices {r['line']} (over {am(u['over']) if 'over' in u else '-'} / under {am(u['under']) if 'under' in u else '-'})"
                if b in ch:
                    t += f", chance {ch[b]:.1%}"
                books.append(t)
            st_ = r["stat"].replace("player_", "")
            picks.append(
                dict(
                    day=day,
                    ph=ph,
                    sp=SP[r["sport"]],
                    won=won,
                    side=side,
                    stat=st_,
                    n=len(same),
                    same=set(same),
                    ch=ch,
                    mv=mv,
                    f1="4 or more books"
                    if len(same) >= 4
                    else f"{len(same)} book" + ("s" if len(same) > 1 else ""),
                    f2="Pinnacle or FanDuel shows the gap"
                    if same.keys() & {"pinnacle", "fanduel"}
                    else "neither shows the gap",
                    f3=pb(sum(ch.values()) / len(ch) if ch else None),
                    f3p=pb(ch.get("pinnacle")),
                    f3f=pb(ch.get("fanduel")),
                    row=f"{day} | {SP[r['sport']]} | ESPN {eid} | {r['game']} | first play {hm(st)} | {r['player']} | {st_} | {side.upper()} | Underdog {r['line']} stamp {hm(us)} | final {r['actual']} | {'WON' if won else 'LOST'} | books on the gap side: {len(same)} | movement: {mv} | "
                    + "; ".join(books),
                    key=(day, SP[r["sport"]], r["game"], r["player"], st_),
                )
            )
out = open(sys.argv[1], "w")
P = lambda *a: print(*a, file=out)
P(
    "LINE-GAP FILTERS. Dec 6 and Dec 13, from the snapshots already saved: no new pulls, no credits, nothing live changed."
)
P(
    "Same aligned rules as backtest-aligned.txt: Underdog and book updates within 6 minutes; Phase B both before the first play; each pick once; props where books point opposite ways dropped."
)
P(
    "A 'gap pick' = at least one aligned book's main number differs from Underdog's; the side is the book's side, graded on Underdog's number. Break-even is about 53.5%."
)
P("How each filter was built (my choices, not yet approved by the founder):")
P("  1. Book agreement = how many aligned books have their main number on the gap side of Underdog's number.")
P("  2. Sharp book = Pinnacle or FanDuel is one of those books.")
P(
    "  3. True chance = only where a book also posts a price on Underdog's exact number (an alternate line). Fair chance = the lower of the two no-vig methods the scanner uses. No per-point shifting or estimating: a book with no price on Underdog's number gives no chance. 'All books' = plain average of the aligned books that price it."
)
P(
    "  4. Movement (Phase B picks only) = the gap books' main numbers at Phase B against the same books' at Phase A, Underdog's number unchanged. Toward = at least one moved further to the gap side and none moved back."
)
P("  5. Splits by side and by stat.\n")
DAYS = ("Dec 6", "Dec 13")
PN = {"A": "PHASE A (before the game)", "B": "PHASE B (last numbers before the first play)"}
HDR = f"{'':40}" + "".join(
    f"{c:16}"
    for c in (
        "Dec 6 NFL",
        "Dec 6 NBA",
        "Dec 6 both",
        "Dec 13 NFL",
        "Dec 13 NBA",
        "Dec 13 both",
        "BOTH NFL",
        "BOTH NBA",
        "BOTH SUNDAYS",
    )
)


def table(title, ph, fn, order=None):
    C = defaultdict(Counter)
    for p in picks:
        if p["ph"] != ph:
            continue
        for lab in fn(p):
            for d in (p["day"], "BOTH"):
                for s in (p["sp"], "ALL"):
                    C[lab, d, s]["won" if p["won"] else "lost"] += 1
    labs = order or sorted({k[0] for k in C}, key=lambda l: -sum(C[l, "BOTH", "ALL"].values()))
    P(title)
    P(HDR)
    for lab in labs:
        if not sum(C[lab, "BOTH", "ALL"].values()):
            continue
        P(
            f"{lab:40}"
            + "".join(
                f"{rec(C[lab, d, s]):16}" for d in ("Dec 6", "Dec 13", "BOTH") for s in ("NFL", "NBA", "ALL")
            )
        )
    P("")


PB = ["under 53.5%", "53.5-56%", "56-58%", "58-60%", "60%+", "no price"]
for ph in "AB":
    P("=" * 150)
    P(PN[ph])
    P("=" * 150)
    table("ALL GAP PICKS", ph, lambda p: ["all gap picks"])
    table(
        "FILTER 1: BOOK AGREEMENT",
        ph,
        lambda p: [p["f1"]] + (["3 or more books (total)"] if p["n"] >= 3 else []),
        ["1 book", "2 books", "3 books", "4 or more books", "3 or more books (total)"],
    )
    table(
        "FILTER 2: SHARP BOOK ON BOARD",
        ph,
        lambda p: (
            [p["f2"]]
            + [f"{NAME[b]} shows the gap" for b in ("pinnacle", "fanduel") if b in p["same"]]
            + (
                ["Pinnacle only (not FanDuel)"]
                if "pinnacle" in p["same"] and "fanduel" not in p["same"]
                else []
            )
            + (
                ["FanDuel only (not Pinnacle)"]
                if "fanduel" in p["same"] and "pinnacle" not in p["same"]
                else []
            )
            + (["both Pinnacle and FanDuel"] if {"pinnacle", "fanduel"} <= p["same"] else [])
        ),
        [
            "Pinnacle or FanDuel shows the gap",
            "neither shows the gap",
            "Pinnacle shows the gap",
            "FanDuel shows the gap",
            "Pinnacle only (not FanDuel)",
            "FanDuel only (not Pinnacle)",
            "both Pinnacle and FanDuel",
        ],
    )
    table(
        "FILTER 3: TRUE CHANCE AT UNDERDOG'S NUMBER, average of all aligned books that price it",
        ph,
        lambda p: [p["f3"]] + (["58% or more (total)"] if p["f3"] in ("58-60%", "60%+") else []),
        PB + ["58% or more (total)"],
    )
    table("FILTER 3: TRUE CHANCE AT UNDERDOG'S NUMBER, Pinnacle alone", ph, lambda p: [p["f3p"]], PB)
    table("FILTER 3: TRUE CHANCE AT UNDERDOG'S NUMBER, FanDuel alone", ph, lambda p: [p["f3f"]], PB)
    if ph == "B":
        table(
            "FILTER 4: LINE MOVEMENT FROM PHASE A TO PHASE B",
            ph,
            lambda p: [p["mv"]],
            [
                "moved toward the gap",
                "no move",
                "moved away",
                "mixed",
                "Underdog's number changed",
                "book not in Phase A",
                "not in Phase A",
            ],
        )
    else:
        P(
            "FILTER 4: LINE MOVEMENT: not possible in Phase A (there is no earlier snapshot to compare with).\n"
        )
    table("FILTER 5: OVER OR UNDER", ph, lambda p: [p["side"]], ["over", "under"])
    table("FILTER 5: STAT TYPE", ph, lambda p: [p["stat"]])
    table("FILTER 5: STAT TYPE AND SIDE", ph, lambda p: [p["stat"] + " " + p["side"]])
P("=" * 150)
P(
    "BEST COMBOS OF 2 FILTERS, both Sundays together. Sorted by Phase B win rate; combos with fewer than 15 Phase B legs left out."
)
P("Anything under about 40 legs is marked LIKELY OVERFIT: with this few legs a high win rate can be luck.")
P("=" * 150)


def tags(p):
    t = (
        [("1", p["f1"])]
        + ([("1", "3 or more books")] if p["n"] >= 3 else [])
        + ([("1", "2 or more books")] if p["n"] >= 2 else [])
        + [("2", p["f2"])]
    )
    if p["f3"] != "no price":
        t += (
            [("3", "chance " + p["f3"])]
            + ([("3", "chance 58% or more")] if p["f3"] in ("58-60%", "60%+") else [])
            + ([("3", "chance 53.5% or more")] if p["f3"] != "under 53.5%" else [])
        )
    if p["mv"]:
        t.append(("4", p["mv"]))
    return t + [("5", p["side"]), ("5s", p["stat"])]


CC = defaultdict(Counter)
for p in picks:
    for (fa, a), (fb, b) in itertools.combinations(tags(p), 2):
        if fa != fb:
            CC[p["ph"], a, b]["won" if p["won"] else "lost"] += 1
rows = sorted(
    (
        (c["won"] / (c["won"] + c["lost"]), c["won"] + c["lost"], a, b)
        for (ph, a, b), c in CC.items()
        if ph == "B" and c["won"] + c["lost"] >= 15
    ),
    reverse=True,
)
P(f"{'combo':70}{'Phase B':16}{'Phase A (same combo)':24}note")
for w, n, a, b in rows[:25]:
    P(
        f"{a + ' + ' + b:70}{rec(CC['B', a, b]):16}{rec(CC['A', a, b]) if '4' not in [k for k, v in []] else '':24}{'LIKELY OVERFIT (under 40 legs)' if n < 40 else ''}"
    )
P("(Phase A shows 0-0 for combos that use movement, because movement exists only in Phase B.)\n")
sel = [
    p
    for p in picks
    if p["ph"] == "B" and (p["n"] >= 3 or p["f3"] in ("58-60%", "60%+") or p["mv"] == "moved toward the gap")
]
c = Counter("won" if p["won"] else "lost" for p in sel)
P("=" * 150)
P(
    f"EVERY PHASE B LEG that passes filter 1 at 3+ books, or filter 3 at 58%+, or filter 4 moved toward: {len(sel)} legs, {rec(c)}"
)
P(
    "Each book: main number (its over / under odds) and update time; 'also prices' = its odds on Underdog's exact number; 'chance' = fair chance of the pick's side there."
)
P("=" * 150)
for p in sorted(sel, key=lambda p: (DAYS.index(p["day"]),) + p["key"][1:]):
    why = [
        x
        for x, t in (
            ("3+ books", p["n"] >= 3),
            ("chance 58%+", p["f3"] in ("58-60%", "60%+")),
            ("moved toward", p["mv"] == "moved toward the gap"),
        )
        if t
    ]
    P(p["row"] + " | passes: " + ", ".join(why))
P("")
P("=" * 150)
P("EVERY GAP PICK, both phases (for checking)")
P("=" * 150)
for ph in "AB":
    P(PN[ph])
    for p in sorted(
        (p for p in picks if p["ph"] == ph), key=lambda p: (DAYS.index(p["day"]),) + p["key"][1:]
    ):
        P(p["row"])
    P("")
out.close()
json.dump(
    [p["row"] for p in sorted(sel, key=lambda p: (DAYS.index(p["day"]),) + p["key"][1:])],
    open(S_ + "filter_rows.json", "w"),
)
print(len(picks), Counter((p["ph"], p["day"], p["won"]) for p in picks), len(sel))
