"""README screenshots -> docs/screenshots/. usage: python scripts/screenshots.py [base_url]
Runs the three tokens the demo used (media/src/scenes.json) so the pictures match the video."""
import asyncio, json, sys
from pathlib import Path
from playwright.async_api import async_playwright
BASE = sys.argv[1] if len(sys.argv) > 1 else "https://rug-radar-agent.vercel.app"
ROOT = Path(__file__).resolve().parent.parent
OUT = ROOT / "docs" / "screenshots"; OUT.mkdir(parents=True, exist_ok=True)
sc = json.loads((ROOT / "media" / "src" / "scenes.json").read_text())
JOBS = [("01-established-looks-ok", "JUPyiwrYJFskUPiHa7hkeR8VUtAeFoSYbKedZNsDvCN"),
        ("02-trending-careful", sc["chosen"]["careful"]["mint"]),
        ("03-fresh-pool-avoid", sc["chosen"]["avoid"]["mint"])]
async def main():
    async with async_playwright() as p:
        b = await p.chromium.launch(channel="chrome")
        pg = await b.new_page(viewport={"width": 1920, "height": 1080}, device_scale_factor=1)
        await pg.goto(BASE + "/?pace=250"); await pg.wait_for_selector("#fresh .chip", timeout=90000)
        await pg.add_style_tag(content="html{scrollbar-width:none}::-webkit-scrollbar{display:none}")
        for name, mint in JOBS:
            await pg.fill("#q", mint); await pg.click("#go")
            await pg.wait_for_selector("#verdict .pill", timeout=90000); await pg.wait_for_timeout(700)
            await pg.evaluate("document.querySelector('#out').scrollIntoView()"); await pg.evaluate("scrollBy(0,-20)"); await pg.wait_for_timeout(400)
            await pg.screenshot(path=str(OUT / (name + ".png")))
            print(name, (await pg.inner_text("#verdict .pill")).strip(), flush=True)
        await b.close()
asyncio.run(main())
