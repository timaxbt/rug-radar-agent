"""Record the demo video -> media/rug-radar-agent-demo.mp4 (1920x1080, H.264 yuv420p, 30 fps, no audio).
Chrome DevTools screencast frames with real timestamps; ffmpeg builds the video. Also writes media/src/scenes.json
with the text that was on screen for every token (steps, verdict card) and the UTC time it was captured.
usage: python scripts/record_demo.py [base_url] [target_seconds]
"""
import asyncio, base64, json, re, subprocess, sys, time
from datetime import datetime, timezone
from pathlib import Path
from playwright.async_api import async_playwright

BASE = sys.argv[1] if len(sys.argv) > 1 else "https://rug-radar-agent.vercel.app"
TARGET = float(sys.argv[2]) if len(sys.argv) > 2 else 172.0
LIVE = "rug-radar-agent.vercel.app"
REPO = "github.com/timaxbt/rug-radar-agent"
ROOT = Path(__file__).resolve().parent.parent
RAW = ROOT / "media" / "raw"; SRC = ROOT / "media" / "src"
RAW.mkdir(parents=True, exist_ok=True); SRC.mkdir(parents=True, exist_ok=True)
OUT = ROOT / "media" / "rug-radar-agent-demo.mp4"
ZOOM = "1.18"
JUP = "JUPyiwrYJFskUPiHa7hkeR8VUtAeFoSYbKedZNsDvCN"

CURSOR_JS = """
document.addEventListener('DOMContentLoaded', () => {
  if (document.getElementById('__cur')) return;
  const c = document.createElement('div'); c.id='__cur';
  Object.assign(c.style,{position:'fixed',left:'0',top:'0',width:'22px',height:'22px',margin:'-11px 0 0 -11px',
    borderRadius:'50%',border:'2px solid rgba(232,241,236,.9)',background:'rgba(62,224,143,.25)',
    boxShadow:'0 0 0 6px rgba(62,224,143,.08)',pointerEvents:'none',zIndex:99999,opacity:'0'});
  document.documentElement.appendChild(c);
  addEventListener('mousemove', e => { c.style.opacity='1'; c.style.transform='translate('+e.clientX+'px,'+e.clientY+'px)'; }, true);
});
"""
CARD_JS = """
([html, show]) => {
  let o = document.getElementById('__card');
  if (!o) { o = document.createElement('div'); o.id='__card';
    Object.assign(o.style,{position:'fixed',inset:'0',zIndex:99998,display:'flex',alignItems:'center',justifyContent:'center',
      background:'radial-gradient(900px 500px at 70% 10%,rgba(62,224,143,.13),transparent 60%),#050807f7',transition:'opacity .6s',opacity:'0',
      fontFamily:'Inter,system-ui',color:'#e8f1ec',textAlign:'center'});
    document.documentElement.appendChild(o); }
  if (html !== null) o.innerHTML = html;
  o.style.pointerEvents = show ? 'auto' : 'none';
  requestAnimationFrame(() => o.style.opacity = show ? '1' : '0');
}
"""
CAP_JS = """
(t) => {
  let o = document.getElementById('__cap');
  if (!o) { o = document.createElement('div'); o.id='__cap';
    Object.assign(o.style,{position:'fixed',left:'50%',bottom:'26px',transform:'translateX(-50%)',maxWidth:'1560px',minWidth:'900px',zIndex:99997,
      background:'rgba(5,8,7,.95)',border:'1px solid #27403a',borderLeft:'6px solid #3ee08f',borderRadius:'12px',padding:'16px 26px',
      font:'600 29px/1.38 Inter,system-ui',color:'#e8f1ec',boxShadow:'0 10px 40px rgba(0,0,0,.6)',transition:'opacity .35s',opacity:'0'});
    document.documentElement.appendChild(o); }
  if (t) { o.textContent = t; o.style.opacity = '1'; } else { o.style.opacity = '0'; }
}
"""
SCROLL_JS = """
async ([sel, offset, ms]) => {
  const el = typeof sel === 'number' ? null : document.querySelector(sel);
  const start = scrollY;
  let target = el ? (start + el.getBoundingClientRect().top - offset) : sel;
  target = Math.max(0, Math.min(target, document.documentElement.scrollHeight - innerHeight));
  const t0 = performance.now();
  const ease = t => t < .5 ? 4*t*t*t : 1 - Math.pow(-2*t+2, 3)/2;
  await new Promise(res => { const step = now => { const t = Math.min(1,(now-t0)/ms);
    scrollTo(0, start + (target-start)*ease(t)); t < 1 ? requestAnimationFrame(step) : res(); }; requestAnimationFrame(step); });
}
"""
HIDE = "html{scrollbar-width:none}::-webkit-scrollbar{display:none}"
SCENES = {"base": BASE, "recorded_at_utc": datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"), "tokens": []}

def card(title, sub="", foot=""):
    return ('<div style="max-width:1400px;padding:40px">'
            '<div style="font-family:JetBrains Mono,monospace;letter-spacing:.16em;color:#3ee08f;font-size:22px;margin-bottom:26px">RUG RADAR AGENT</div>'
            f'<div style="font-size:64px;font-weight:800;line-height:1.12;letter-spacing:-.02em">{title}</div>'
            f'<div style="font-size:28px;color:#9db3a8;margin-top:28px;line-height:1.5">{sub}</div>'
            f'<div style="font-family:JetBrains Mono,monospace;font-size:24px;color:#ffb020;margin-top:40px;line-height:1.7">{foot}</div></div>')

HOW = ('<div style="max-width:1500px;padding:30px;text-align:left">'
  '<div style="font-family:JetBrains Mono,monospace;letter-spacing:.16em;color:#3ee08f;font-size:22px;margin-bottom:18px">HOW IT WORKS</div>'
  '<div style="font-size:46px;font-weight:800;margin-bottom:24px">Five tool calls. Then a rule engine.</div>'
  '<table style="font-size:25px;line-height:1.55;border-collapse:collapse">'
  '<tr><td style="color:#3ee08f;padding-right:22px">1</td><td><b>CoinGecko token info</b> <span style="color:#6b8378;font-family:JetBrains Mono,monospace;font-size:21px">/onchain/networks/solana/tokens/{mint}/info</span></td></tr>'
  '<tr><td style="color:#3ee08f">2</td><td><b>Solana RPC</b> <span style="color:#6b8378;font-family:JetBrains Mono,monospace;font-size:21px">getAccountInfo on the mint: real authorities, supply, Token-2022 extensions</span></td></tr>'
  '<tr><td style="color:#3ee08f">3</td><td><b>CoinGecko top holders</b> <span style="color:#6b8378;font-family:JetBrains Mono,monospace;font-size:21px">…/top_holders (Analyst plan)</span></td></tr>'
  '<tr><td style="color:#3ee08f">4</td><td><b>CoinGecko pools</b> <span style="color:#6b8378;font-family:JetBrains Mono,monospace;font-size:21px">…/pools: SOL/USDC/USDT pairs only, reserve over 1000x volume dropped</span></td></tr>'
  '<tr><td style="color:#3ee08f">5</td><td><b>CoinGecko trades</b> <span style="color:#6b8378;font-family:JetBrains Mono,monospace;font-size:21px">…/trades: buy and sell split, biggest seller</span></td></tr></table>'
  '<div style="font-size:25px;line-height:1.55;color:#9db3a8;margin-top:26px">Six categories: Security, Holders, Liquidity, Age, Trading, Chain check. Each scores its worst flag. '
  '<b style="color:#e8f1ec">0-1 points Looks OK · 2-5 Careful · 6+ or any critical flag Avoid.</b><br>No LLM, no guesses. Every reason cites the step it came from.</div></div>')

async def rect(page, sel, nth=0):
    return await page.evaluate("""([s,n]) => { const e=document.querySelectorAll(s)[n]; if(!e) return null;
      const r=e.getBoundingClientRect(); return [r.left,r.top,r.width,r.height]; }""", [sel, nth])

async def hover(page, sel, nth=0, steps=30, fx=.5, fy=.5):
    r = await rect(page, sel, nth)
    if r: await page.mouse.move(r[0] + r[2]*fx, r[1] + r[3]*fy, steps=steps)
    return r

async def click(page, sel, nth=0, steps=28):
    await hover(page, sel, nth, steps); await page.wait_for_timeout(260)
    await page.mouse.down(); await page.wait_for_timeout(70); await page.mouse.up()

async def scroll(page, sel, offset=110, ms=1200):
    await page.evaluate(SCROLL_JS, [sel, offset, ms])

async def cap(page, t): await page.evaluate(CAP_JS, t)

async def snap(page, label, mint):
    d = await page.evaluate("""() => { const T = e => (e && e.innerText || '').replace(/\s+/g,' ').trim();
      return {steps: [...document.querySelectorAll('.step')].map(T), verdict_card: T(document.querySelector('#verdict')),
              verdict: T(document.querySelector('#verdict .pill')), why: [...document.querySelectorAll('#verdict .rs:not(.pass) li')].map(T),
              meta: T(document.querySelector('#v-meta'))}; }""")
    d.update({"label": label, "mint": mint, "captured_at_utc": datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"), "url": BASE})
    SCENES["tokens"].append(d)
    (SRC / "scenes.json").write_text(json.dumps(SCENES, indent=1))
    return d

class Rec:
    def __init__(self, page): self.page = page
    async def start(self):
        self.frames = []
        self.cdp = await self.page.context.new_cdp_session(self.page)
        def on(p):
            self.frames.append((p["metadata"]["timestamp"], p["data"]))
            asyncio.ensure_future(self.cdp.send("Page.screencastFrameAck", {"sessionId": p["sessionId"]}))
        self.cdp.on("Page.screencastFrame", on)
        self.t0 = time.time()
        await self.cdp.send("Page.startScreencast", {"format": "jpeg", "quality": 95, "maxWidth": 1920, "maxHeight": 1080, "everyNthFrame": 1})
    def el(self): return time.time() - self.t0
    async def stop(self):
        t1 = time.time()
        await self.cdp.send("Page.stopScreencast"); await asyncio.sleep(0.2)
        d = RAW / "demo"; d.mkdir(exist_ok=True)
        for f in d.glob("*.jpg"): f.unlink()
        fr = sorted(self.frames); lines = ["ffconcat version 1.0"]
        for i, (ts, data) in enumerate(fr):
            p = d / f"{i:05d}.jpg"; p.write_bytes(base64.b64decode(data))
            nxt = fr[i + 1][0] if i + 1 < len(fr) else t1
            start = max(ts, self.t0) if i == 0 else ts
            lines += [f"file '{p.name}'", f"duration {max(0.001, nxt - start):.4f}"]
        lines.append(f"file '{(len(fr)-1):05d}.jpg'")
        (d / "list.ffconcat").write_text("\n".join(lines) + "\n")
        subprocess.run(["ffmpeg", "-y", "-loglevel", "error", "-f", "concat", "-safe", "0", "-i", str(d / "list.ffconcat"),
                        "-vf", "fps=30,scale=1920:1080:flags=lanczos:in_range=pc:out_range=tv,format=yuv420p", "-c:v", "libx264", "-crf", "16", "-preset", "medium",
                        "-an", "-movflags", "+faststart", "-t", f"{t1 - self.t0:.3f}", str(OUT)], check=True)
        print(f"{len(fr)} frames over {t1 - self.t0:.1f}s -> {OUT}", flush=True)

STEP_CAP = {
 1: "Step 1 · CoinGecko token info: can the creator still mint or freeze? What is the trust score?",
 2: "Step 2 · Solana RPC reads the mint account itself, to cross-check CoinGecko's authority flags.",
 3: "Step 3 · Top holders (Analyst plan): how much of the supply do a few wallets control?",
 4: "Step 4 · Pools: only SOL, USDC or USDT pairs count. Fake-looking reserves are dropped.",
 5: "Step 5 · Recent trades: is anyone dumping right now? One wallet? Mostly sells?",
 6: "Step 6 · The rule engine adds up points per category. No LLM, no guesses.",
}

async def investigate(page, mint, pace, intro, dwell_verdict):
    """Run one token through the UI with a caption per step, then walk the verdict card."""
    await scroll(page, 0, 0, 900); await page.wait_for_timeout(300)
    await cap(page, intro)
    await click(page, "#q"); await page.keyboard.press("Control+a"); await page.keyboard.press("Delete")
    await page.keyboard.type(mint, delay=22); await page.wait_for_timeout(500)
    await click(page, "#go", steps=22)
    await page.wait_for_selector("#step-1", timeout=90000)
    n = 1
    while True:
        await page.wait_for_selector(f"#step-{n}", timeout=90000)
        await cap(page, STEP_CAP.get(n, "Step " + str(n)))
        if n >= 2:
            await scroll(page, f"#step-{n}", 330, 700)
        await hover(page, f"#step-{n} .mean", 0, steps=14, fx=.4)
        nxt = await page.wait_for_selector(f"#step-{n+1}", timeout=int(pace * 2 + 15000), state="attached") if n < 6 else None
        n += 1
        if n > 6: break
    await page.wait_for_selector("#verdict .pill", timeout=60000); await page.wait_for_timeout(500)
    d = await snap(page, intro[:40], mint)
    await scroll(page, "#out", 30, 1000); await page.wait_for_timeout(300)
    why = d["why"]
    first = why[0] if why else "No red flags or cautions fired."
    reason = re.sub(r"\s*step \d+\s*$", "", re.sub(r"^[!✓i]\s*", "", first))
    await cap(page, "Verdict: " + d["verdict"].title() + ". " + reason + ("" if reason.endswith(".") else "."))
    await hover(page, "#verdict .pill", 0, steps=26, fx=.5); await page.wait_for_timeout(dwell_verdict[0])
    await cap(page, "Six categories, each scored by its worst flag. Every reason cites its step.")
    await hover(page, "#verdict .cat", 0, steps=18); await page.wait_for_timeout(500)
    await hover(page, "#verdict .cat", 4, steps=24); await page.wait_for_timeout(dwell_verdict[1])
    if await page.evaluate("() => !!document.querySelector('#verdict .cite')"):
        await hover(page, "#verdict .cite", 0, steps=24); await page.wait_for_timeout(700)
    return d

async def verdict_of(page, q):
    return await page.evaluate("""async q => { const r = await fetch('/api/run?q=' + encodeURIComponent(q)); const t = (await r.text()).trim().split('\\n');
      const v = JSON.parse(t[t.length-1]); return v.type === 'verdict' ? {verdict: v.verdict, score: v.score, symbol: v.token.symbol, liq: v.facts.liquidity, age: v.facts.oldest_age_h} : {verdict: 'ERR'}; }""", q)

async def main():
    async with async_playwright() as p:
        b = await p.chromium.launch(channel="chrome")
        ctx = await b.new_context(viewport={"width": 1920, "height": 1080}, device_scale_factor=1)
        await ctx.add_init_script(CURSOR_JS)
        page = await ctx.new_page(); r = Rec(page)
        await page.goto(BASE + "/"); await page.wait_for_selector("#fresh .chip", timeout=90000)
        ex = await page.evaluate("fetch('/api/examples').then(r=>r.json())")
        SCENES["examples_api"] = ex
        # choose live tokens: an established one, a Careful one and an Avoid one, judged by the agent itself
        careful = avoid = None
        pool = [("trend", i) for i in ex["trending"]["items"]] + [("fresh", i) for i in ex["new"]["items"]]
        for kind, it in pool:
            v = await verdict_of(page, it["mint"]); it["pre"] = v; print(kind, it["symbol"], v, flush=True)
            if v["verdict"] == "Careful" and not careful and kind == "trend": careful = it
            if v["verdict"] == "Avoid" and not avoid and kind == "fresh" and (v["liq"] or 0) >= 1000: avoid = it
            if careful and avoid: break
        if not careful:
            for kind, it in pool:
                if it.get("pre", {}).get("verdict") == "Careful": careful = it; break
        await verdict_of(page, JUP)
        SCENES["chosen"] = {"careful": careful, "avoid": avoid}
        print("chosen", careful and careful["symbol"], avoid and avoid["symbol"], flush=True)
        # per-run pace: the page reveals one step every PACE ms so the captions can be read
        await page.goto(BASE + "/?pace=3300"); await page.wait_for_selector("#fresh .chip", timeout=90000)
        await page.add_style_tag(content=HIDE + "body{zoom:" + ZOOM + "}")
        await page.mouse.move(1700, 900); await page.wait_for_timeout(600)
        await page.evaluate(CARD_JS, [card("A new Solana token is pumping.<br>Is it a rug?",
            "Can the creator mint more? Does one wallet own half the supply? Is the liquidity real? Is someone dumping?<br>Usually you check that across ten tabs.",
            "An agent that investigates for you, shows its work,<br>and ends with Looks OK, Careful or Avoid."), True])
        await page.wait_for_timeout(700)
        await r.start()
        await page.wait_for_timeout(9500)
        await page.evaluate(CARD_JS, [None, False]); await page.wait_for_timeout(900)
        # home
        await cap(page, "Paste any Solana mint, or pick one. The lists below are live from CoinGecko.")
        await hover(page, "#q", 0, steps=26); await page.wait_for_timeout(1500)
        await hover(page, "#presets .chip", 0, steps=24); await page.wait_for_timeout(900)
        await cap(page, "Fresh pools come from CoinGecko new_pools. Trending comes from trending_pools.")
        await hover(page, "#fresh .chip", 1, steps=26); await page.wait_for_timeout(1500)
        await hover(page, "#trend .chip", 2, steps=26); await page.wait_for_timeout(1600)
        await hover(page, "#ex-src", 0, steps=22, fx=.25); await page.wait_for_timeout(1800)
        # 1. established token
        await investigate(page, JUP, 3300, "Token 1: JUP, an established token. Let's investigate it.", (4200, 3200))
        # 2. Careful
        await page.goto(BASE + "/?pace=2300"); await page.wait_for_selector("#fresh .chip", timeout=90000)
        await page.add_style_tag(content=HIDE + "body{zoom:" + ZOOM + "}")
        if careful:
            await investigate(page, careful["mint"], 2300, "Token 2: " + careful["symbol"] + ", from the trending list.", (3800, 2200))
        # 3. Avoid
        await page.goto(BASE + "/?pace=2300"); await page.wait_for_selector("#fresh .chip", timeout=90000)
        await page.add_style_tag(content=HIDE + "body{zoom:" + ZOOM + "}")
        if avoid:
            await investigate(page, avoid["mint"], 2300, "Token 3: " + avoid["symbol"] + ", a brand-new pool from the fresh list.", (4200, 2200))
        await cap(page, None)
        # how it works, padded so the whole video lands on TARGET seconds
        await page.evaluate(CARD_JS, [HOW, True])
        end_len = 8.5
        how_left = TARGET - r.el() - end_len - 6.5
        await page.wait_for_timeout(int(max(9000, min(how_left * 1000 * 0.7, 20000))))
        await page.evaluate(CARD_JS, [None, False]); await page.wait_for_timeout(900)
        await scroll(page, ".how", 200, 1200)
        await cap(page, "The full method and the limits are in the README. A verdict is a screen for obvious red flags, not proof of safety.")
        left = TARGET - r.el() - end_len
        await page.wait_for_timeout(int(max(3000, left * 1000)))
        await cap(page, None)
        await page.evaluate(CARD_JS, [card("Rug Radar Agent",
            "Five tool calls · CoinGecko onchain API + Solana RPC · Looks OK / Careful / Avoid · every reason cites its step",
            "Live: " + LIVE + "<br>Code: " + REPO + "<br><span style='color:#6b8378;font-size:19px'>Data by CoinGecko API · Not financial advice</span>"), True])
        await page.wait_for_timeout(int(end_len * 1000))
        await r.stop()
        await b.close()

asyncio.run(main())
