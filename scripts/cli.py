import json, sys, urllib.request, urllib.parse
base = "http://127.0.0.1:8821"
def run(q):
    out = []
    with urllib.request.urlopen(base + "/api/run?q=" + urllib.parse.quote(q), timeout=90) as r:
        for line in r:
            out.append(json.loads(line))
    return out
if __name__ == "__main__":
    for q in sys.argv[1:]:
        ev = run(q)
        for e in ev:
            if e["type"] == "step" and "-v" in sys.argv[0:1]: pass
        v = ev[-1]
        if v["type"] != "verdict": print(q, v); continue
        f = v["facts"]
        print(f"== {v['token']['symbol']} ({q[:8]}) -> {v['verdict']} score {v['score']}  liq {f['liquidity']:.0f} vol {f['volume24']:.0f} age_h {f['oldest_age_h']} top1 {f['top1']} top10 {f['top10']} sell% {f['sell_share']} trades {f['trades']} ma {f['mint_authority']} fa {f['freeze_authority']} gt {f['gt_score']}")
        for w in v["why"]: print("   !", w["cat"], w["sev"], w["text"])
        for w in v["passed"]: print("   ok", w["cat"], w["text"])
        for w in v["notes"]: print("   i", w["text"])
