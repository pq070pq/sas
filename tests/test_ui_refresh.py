from pathlib import Path
import re
import shutil
import subprocess
import unittest

from app.market_calendar import us_market_holidays

ROOT = Path(__file__).resolve().parents[1]
ASSETS = ROOT / "web" / "assets"
BUNDLE = ASSETS / "app-ticker-fix-20261015.js"


class UiRefreshTests(unittest.TestCase):
    def test_home_order_is_banner_news_indices_market_state_then_search(self):
        html = (ROOT / "web" / "index.html").read_text(encoding="utf-8")
        marks = ['class="terminal-hero-banner"', 'id="tab-dashboard"', 'id="sasMarketPulse"',
                 'id="sasMarketIndicesTrack"', 'id="sasOpenCountdown"', 'class="sas-command-center"',
                 'id="sasRadarCommandCenter"', 'id="tab-search"']
        positions = [html.index(mark) for mark in marks]
        self.assertEqual(positions, sorted(positions))
        self.assertIn("/assets/saspro-refresh-20270101.css", html)

    def test_look_keeps_banner_admin_return_and_single_navigation(self):
        html = (ROOT / "web" / "index.html").read_text(encoding="utf-8")
        self.assertEqual(html.count('id="adminBackBtn"'), 1)
        self.assertEqual(html.count('class="terminal-hero-banner"'), 1)
        self.assertEqual(html.count("sas-six-icon-navigation"), 1)
        self.assertLess(html.index('id="adminBackBtn"'), html.index('id="tab-dashboard"'))
        self.assertIn("/assets/saspro-look-20270102.css", html)

    def test_indices_keep_their_styles_outside_the_news_section(self):
        html = (ROOT / "web" / "index.html").read_text(encoding="utf-8")
        self.assertEqual(html.count('id="sasHomeIndices"'), 1)
        css = (ASSETS / "app-ticker-fix-20261015.css").read_text(encoding="utf-8")
        self.assertIn(":is(#sasMarketPulse,#sasHomeIndices) .sas-index-viewport", css)

    def test_home_banner_asset_exists_and_later_uploads_still_win(self):
        html = (ROOT / "web" / "index.html").read_text(encoding="utf-8")
        self.assertIn("/assets/saspro-home-banner-20270101.webp", html)
        self.assertTrue((ASSETS / "saspro-home-banner-20270101.webp").is_file())
        self.assertIn("uploadedAt>Number(hero.dataset.mediaSince", BUNDLE.read_text(encoding="utf-8"))

    def test_radar_has_one_scheduler_and_one_status_writer(self):
        bundle = BUNDLE.read_text(encoding="utf-8")
        cycle = (ASSETS / "radar-cycle-20261020.js").read_text(encoding="utf-8")
        self.assertIn("window.sasIsMarketHoliday=isHoliday", bundle)
        self.assertLess(cycle.index("sasIsMarketHoliday"), cycle.index("key:'open'"))
        self.assertNotIn("runRadar", cycle)
        self.assertNotIn("sasRadarAutoTitle", bundle)
        self.assertNotIn("sasRadarAutoDetail", bundle)
        self.assertGreaterEqual(bundle.count("sasRadarMarketClosed()"), 3)

    def test_ask_ai_panel_is_gone(self):
        script = (ASSETS / "stock-levels-20270103.js").read_text(encoding="utf-8")
        for token in ("sasAskAi", "chatgpt.com", "gemini.google.com", "clipboard"):
            self.assertNotIn(token, script)

    def test_empty_news_reply_is_not_reported_as_updated(self):
        script = BUNDLE.read_text(encoding="utf-8")
        guard = script.index("if(!valid.length&&track.querySelector('.sas-news-lane'))")
        self.assertLess(guard, script.index("const key=valid.map("))

    def test_analysis_has_no_embedded_chart(self):
        script = BUNDLE.read_text(encoding="utf-8")
        for token in ("sasTerminalChart", "embed-widget-advanced-chart", "الشارت التفاعلي"):
            self.assertNotIn(token, script)
        self.assertEqual(script.count('id="perpEquitiesAnalysis"'), 1)

    def test_exchange_offset_regex_is_not_double_escaped(self):
        script = BUNDLE.read_text(encoding="utf-8")
        self.assertIn(r"/GMT([+-])(\d{2}):(\d{2})/", script)

    @unittest.skipUnless(shutil.which("node"), "node is not installed")
    def test_integrity_guard_parses(self):
        result = subprocess.run(
            ["node", "--check", str(ASSETS / "analysis-integrity-guard-20261117.js")],
            capture_output=True, text=True)
        self.assertEqual(result.returncode, 0, result.stderr)

    @unittest.skipUnless(shutil.which("node"), "node is not installed")
    def test_browser_holidays_match_the_server_calendar(self):
        script = BUNDLE.read_text(encoding="utf-8")
        source = re.search(r" const holidayCache=\{\};.*?(?= const isHoliday=)", script, re.S).group(0)
        source += "for(let y=2024;y<=2040;y++)console.log([...marketHolidays(y)].sort().join());"
        result = subprocess.run(["node", "-e", source], capture_output=True, text=True, check=True)
        expected = [",".join(sorted(d.isoformat() for d in us_market_holidays(y))) for y in range(2024, 2041)]
        self.assertEqual(result.stdout.split(), expected)


if __name__ == "__main__":
    unittest.main()
