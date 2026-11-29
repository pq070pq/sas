from pathlib import Path
import unittest

ROOT = Path(__file__).resolve().parents[1]


class SasHybridRadarDesignTests(unittest.TestCase):
    def test_hybrid_assets_are_wired_only_into_the_main_page(self):
        html = (ROOT / "web" / " " ).read_text(encoding="utf-8") if False else (ROOT / "web" / "index.html").read_text(encoding="utf-8")
        self.assertIn("sas-hybrid-radar-20261129.css", html)
        self.assertIn("sas-hybrid-radar-20261129.js", html)

    def test_hybrid_flow_uses_existing_radar_state_not_mock_opportunities(self):
        script = (ROOT / "web" / "assets" / "sas-hybrid-radar-20261129.js").read_text(encoding="utf-8")
        self.assertIn("s.radar", script)
        self.assertIn("s.preliminaryRadar", script)
        self.assertNotIn("Math.random", script)
        self.assertNotIn("mock", script.lower())

    def test_animation_respects_reduced_motion_and_mobile_layout(self):
        css = (ROOT / "web" / "assets" / "sas-hybrid-radar-20261129.css").read_text(encoding="utf-8")
        self.assertIn("@media(prefers-reduced-motion:reduce)", css)
        self.assertIn("@media(max-width:820px)", css)
        self.assertIn("sasHybridSweep", css)
        self.assertIn("sasHybridTravel", css)


if __name__ == "__main__":
    unittest.main()
