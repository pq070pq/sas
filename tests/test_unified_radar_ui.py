from pathlib import Path
import unittest


ROOT = Path(__file__).resolve().parents[1]


class UnifiedRadarUiWiringTests(unittest.TestCase):
    def test_scan_button_id_matches_the_javascript_binding(self):
        html = (ROOT / "web" / "index.html").read_text(encoding="utf-8")
        script = (ROOT / "web" / "assets" / "unified-radar-ui.js").read_text(encoding="utf-8")

        self.assertEqual(html.count('id="radarScanBtn"'), 1)
        self.assertIn("root.querySelector('#radarScanBtn')", script)
        self.assertIn("typeof runRadar==='function')runRadar()", script)
        self.assertNotIn("#sasUnifiedRadarScan", script)


if __name__ == "__main__":
    unittest.main()
