from pathlib import Path
import unittest


ROOT = Path(__file__).resolve().parents[1]


class UnifiedRadarUiWiringTests(unittest.TestCase):
    def test_single_radar_root_is_inside_the_command_center(self):
        html = (ROOT / "web" / "index.html").read_text(encoding="utf-8")
        self.assertEqual(html.count('id="sasUnifiedRadarRoot"'), 1)
        self.assertEqual(html.count('id="sasRadarCommandCenter"'), 1)
        command_center = html.split('id="sasRadarCommandCenter"', 1)[1].split("</section>", 1)[0]
        self.assertIn('id="sasUnifiedRadarRoot"', command_center)
        self.assertIn('id="sasUnifiedRadarList"', command_center)

    def test_scan_button_id_matches_the_javascript_binding(self):
        html = (ROOT / "web" / "index.html").read_text(encoding="utf-8")
        script = (ROOT / "web" / "assets" / "unified-radar-ui.js").read_text(encoding="utf-8")
        self.assertEqual(html.count('id="radarScanBtn"'), 1)
        self.assertIn("document.getElementById('radarScanBtn')", script)
        self.assertIn("typeof runRadar==='function')runRadar(false)", script)
        self.assertNotIn("#sasUnifiedRadarScan", script)

    def test_strategy_filters_control_the_integrated_radar(self):
        html = (ROOT / "web" / "index.html").read_text(encoding="utf-8")
        script = (ROOT / "web" / "assets" / "unified-radar-ui.js").read_text(encoding="utf-8")
        self.assertIn('data-sas-radar-filter="all"', html)
        self.assertIn("document.querySelectorAll('[data-sas-radar-filter]')", script)
        self.assertIn("root.dataset.filter=filter.dataset.sasRadarFilter", script)

    def test_mobile_radar_actions_do_not_clip_and_duplicate_card_is_hidden(self):
        html = (ROOT / "web" / "index.html").read_text(encoding="utf-8")
        css = (ROOT / "web" / "assets" / "unified-radar-ui.css").read_text(encoding="utf-8")
        script = (ROOT / "web" / "assets" / "unified-radar-ui.js").read_text(encoding="utf-8")
        self.assertIn("ابدأ فحص الأسهم", html)
        self.assertIn('id="sasRadarShowResultsBtn"', html)
        self.assertIn("#tab-dashboard .spec-radar-card{display:none!important}", css)
        self.assertIn("@media(max-width:820px)", css)
        self.assertIn("overflow-wrap:anywhere", css)
        self.assertIn("sasRadarShowResultsBtn", script)
        self.assertIn("scrollIntoView", script)

    def test_scan_button_dynamic_label_stacks_title_and_subtitle(self):
        css = (ROOT / "web" / "assets" / "unified-radar-ui.css").read_text(encoding="utf-8")
        script = (ROOT / "web" / "assets" / "app-ticker-fix-20261015.js").read_text(encoding="utf-8")
        self.assertIn("#sasRadarCommandCenter #radarScanBtn .radar-scan-copy", css)
        self.assertIn("flex-direction:column", css)
        self.assertIn(".radar-scan-copy b", css)
        self.assertIn(".radar-scan-copy small", css)
        self.assertIn("<b>مسح الأسهم</b><small>فحص الفرص الآن</small>", script)
        self.assertNotIn("<b>مسح الأسهم</b><small>ابدأ فحص الفرص الآن</small>", script)

    def test_legacy_dashboard_results_are_hidden_not_deleted(self):
        html = (ROOT / "web" / "index.html").read_text(encoding="utf-8")
        self.assertIn('id="dashboardRadar" class="sas-ur-legacy"', html)
        self.assertIn('id="radarGrid" class="stock-grid"', html)


if __name__ == "__main__":
    unittest.main()
