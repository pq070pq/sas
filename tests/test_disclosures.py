import unittest
from datetime import date
from unittest.mock import AsyncMock, patch

from app import disclosures, sec_filings

TODAY = date(2027, 1, 2)
BASE = "https://www.sec.gov/Archives/edgar/data/1/"
# Wording taken from real prospectus supplements.
PROSPECTUS = """<html><head><title>x</title></head><body>
<p>We are offering 435,000 Class A Ordinary Shares directly to certain investors pursuant to this prospectus supplement.</p>
<p>As previously disclosed on Form 6-K, on October 27, 2025, the Company received a deficiency letter (the &#8220;Notice&#8221;) from the Nasdaq Listing
Qualifications Department. The Notice informed the Company that it is not in compliance with the requirement to maintain a minimum bid price of $1.00 per share.</p>
<p>On April 22, 2026, the Company received written notice from Nasdaq stating that the closing bid price had been at $1.00 per share or greater, and as accordingly, the Company had regained compliance with the Minimum Bid Price Requirement and the matter was closed.</p>
<p>As the Company effected a one-for-sixteen (1-for-16) share consolidation on April 6, 2026 and a one-for-two hundred (1-for-200) share consolidation on July 6, 2026, the Company will not be provided any compliance period.</p>
<p>On November 5, 2026, the board approved a one-for-sixteen (1-for-16) share consolidation (the &#8220;November 2026 Share Consolidation&#8221;). The November 2026 Share Consolidation took effect on November 27, 2026.</p>
<p>If we fail to meet the standards, Nasdaq may determine to delist our Class A Ordinary Shares. Although we regained compliance with the Minimum Bid Price Requirement, there can be no assurance that we will maintain it.</p>
<p>The ATM Sales Agreement has been terminated, effective as of September 19, 2026.</p></body></html>"""


def row(form, filed, name, items=()):
    return {"form": form, "filed": filed, "items": list(items), "url": f"{BASE}{name}/{name}.htm"}


def answers(text, filings=None, filed="2026-12-14", today=TODAY):
    filings = filings or [row("424B5", filed, "a")]
    events = [{"url": filings[0]["url"], **event, "form": filings[0]["form"], "filed": filings[0]["filed"], "source": filings[0]["url"]}
              for event in disclosures.extract_events(text)]
    return {item["key"]: item for item in disclosures.build_answers(filings, events, today, 1, True)}


class DisclosureAnswerTests(unittest.TestCase):
    def test_compliance_restored_is_reported_as_restored(self):
        result = answers(PROSPECTUS)
        self.assertEqual(result["compliance"]["tone"], "good")
        self.assertIn("22 أبريل 2026", result["compliance"]["answer"])
        self.assertIn("regained compliance", result["compliance"]["evidence"]["quote"])
        self.assertEqual(result["delisting"]["answer"], "لم يظهر")

    def test_every_split_is_dated_and_the_latest_leads(self):
        split = answers(PROSPECTUS)["split"]
        self.assertIn("27 نوفمبر 2026 (1 مقابل 16", split["answer"])
        self.assertIn("6 يوليو 2026 (1 مقابل 200", split["detail"])
        self.assertIn("6 أبريل 2026 (1 مقابل 16", split["detail"])
        self.assertIn("3 تقسيمات", split["detail"])

    def test_offering_uses_the_prospectus_and_notes_the_ended_programme(self):
        offering = answers(PROSPECTUS)["offering"]
        self.assertEqual(offering["tone"], "bad")
        self.assertIn("19 سبتمبر 2026", offering["detail"])
        self.assertIn("We are offering 435,000", offering["evidence"]["quote"])

    def test_wording_from_recent_filings(self):
        split = lambda text: answers("<p>" + text + "</p>")["split"]
        # Cemtrex, 60 Degrees, Vivakor, Onconetix: December 2026 reports.
        self.assertIn("كان مقررًا في 11 ديسمبر 2026", split("The Reverse Split will become effective on Friday, December 11, 2026, at 12:01 a.m. Eastern Time.")["answer"])
        self.assertIn("تأكيد التنفيذ", split("The reverse stock split is expected to become effective on December 2, 2026.")["detail"])
        several = split("A certificate was filed which implements a 1-for-15 reverse stock split (the “Reverse Stock Split”), effective as of 9:00 p.m. Pacific Time on November 30, 2026.</p>"
                        "<p>The Board approved previous reverse stock splits at the ratio of 1-for-20, effective on July 17, 2026, and at the ratio of 1-for-15, effective on October 5, 2026, and this one at the ratio of 1-for-15.</p>"
                        "<p>The Reverse Stock Split became effective with Nasdaq at the open of the market December 1, 2026.")
        self.assertIn("30 نوفمبر 2026 (1 مقابل 15", several["answer"])
        self.assertIn("3 تقسيمات", several["detail"])
        self.assertIn("6 نوفمبر 2026 (1 مقابل 10", split("As previously disclosed, effective November 6, 2026, the Company implemented a reverse stock split of its outstanding shares at a ratio of 1-for-10.")["answer"])
        # Heron, and a notice dated in May.
        self.assertEqual(answers("<p>On December 23, 2026, the Nasdaq Staff notified the Company that the Staff had determined to delist the Company's securities unless the Company timely requests a hearing.</p>")["delisting"]["tone"], "bad")
        self.assertEqual(answers("<p>On May 5, 2026, the Company received a letter from Nasdaq stating that it failed to meet the minimum bid price requirement.</p>")["compliance"]["tone"], "bad")

    def test_overall_reading_follows_the_facts_and_never_says_buy_or_sell(self):
        read = lambda text, complete=True, **kw: disclosures.overall_reading(list(answers(text, **kw).values()), complete)
        high = read(PROSPECTUS)
        self.assertEqual(high["level"], "high")
        self.assertIn("طرح أسهم حديث", high["reasons"])
        self.assertIn("تقسيم عكسي متكرر: 3 مرات خلال سنة", high["reasons"])
        quiet = [row("10-K", "2026-11-01", "a")]
        self.assertEqual(read("<p>Nothing of note happened during this period.</p>", filings=quiet)["level"], "clear")
        self.assertEqual(read("<p>Nothing of note happened during this period.</p>", False, filings=quiet)["level"], "unknown")
        notice = "<p>On December 1, 2026, the Company received a letter from Nasdaq stating that it failed to meet the minimum bid price requirement.</p>"
        self.assertEqual(read(notice, filings=[row("8-K", "2026-12-03", "a", ["3.01"])])["level"], "caution")
        for reading in (high, read(notice)):
            text = " ".join([reading["summary"], *reading["advice"]])
            self.assertNotRegex(text, r"اشتر|بع السهم|ادخل|ننصح بال")

    def test_debt_offering_is_not_called_a_share_sale(self):
        text = "<p>We are offering $500,000,000 of our 4.5% senior notes due 2036. The notes will bear interest. The notes are unsecured.</p>"
        offering = answers(text)["offering"]
        self.assertIn("سندات", offering["answer"])
        self.assertEqual(offering["risk"], 0)

    def test_lookalike_wording_is_not_reported_as_an_event(self):
        # A merger removes shares from the exchange; no exchange decided to delist them.
        merger = answers("<p>As a result of the merger completed on December 1, 2026, the Company's common stock will be delisted from Nasdaq and trading will be suspended.</p>")
        self.assertEqual(merger["delisting"]["risk"], 0)
        # A routine statement does not mean there was an earlier breach.
        routine = answers("<p>As of December 1, 2026, the Company is in compliance with all Nasdaq corporate governance listing rules.</p>")["compliance"]
        self.assertEqual(routine["answer"], "لم تظهر مخالفة")
        # A forward split and a warrant adjustment are not reverse splits.
        self.assertEqual(answers("<p>The 10-for-1 forward stock split became effective on June 7, 2026.</p>")["split"]["answer"], "لم يظهر")
        self.assertEqual(answers("<p>The exercise price is subject to adjustment in the event of a reverse stock split effective on or after June 7, 2026.</p>")["split"]["answer"], "لم يظهر")
        # A notice from years ago says nothing about today.
        old = answers("<p>On March 3, 2022, the Company received a deficiency letter from Nasdaq regarding the minimum bid price requirement.</p>")["compliance"]
        self.assertIn("قديم", old["answer"])
        self.assertLess(old["risk"], 2)

    def test_future_split_is_upcoming(self):
        text = "<p>The 1-for-20 reverse stock split will become effective on January 11, 2027 at 12:01 a.m.</p>"
        self.assertIn("قادم في 11 يناير 2027 (1 مقابل 20", answers(text)["split"]["answer"])

    def test_proposals_ranges_and_conditions_are_not_events(self):
        for text in (
            "<p>Stockholders approved a reverse stock split at a ratio ranging from 1-for-5 to 1-for-50, effective at a date the board may choose before June 1, 2027.</p>",
            "<p>If the Company effects a 1-for-10 reverse stock split that becomes effective on March 1, 2027, the exercise price will be adjusted.</p>",
            "<p>The Company may receive a deficiency letter from Nasdaq and could be delisted. Nasdaq may determine to delist our shares.</p>",
            "<p>The Company has until June 1, 2027 to regain compliance with the Nasdaq minimum bid price requirement.</p>",
        ):
            self.assertEqual([e for e in disclosures.extract_events(text) if e["topic"] != "security"], [], text)

    def test_new_deficiency_after_an_old_recovery_is_open(self):
        text = PROSPECTUS + "<p>On December 30, 2026, the Company received a deficiency notification letter from Nasdaq due to non-compliance with the minimum bid price requirement.</p>"
        result = answers(text, filed="2026-12-31")["compliance"]
        self.assertEqual(result["tone"], "bad")
        self.assertIn("30 ديسمبر 2026", result["answer"])

    def test_recovering_one_rule_does_not_close_another(self):
        text = PROSPECTUS + "<p>On March 2, 2026, the Company received a letter from Nasdaq stating it is not in compliance with Rule 5550(b)(1), which requires stockholders' equity of $2.5 million.</p>"
        result = answers(text)["compliance"]
        self.assertEqual(result["tone"], "bad")
        self.assertIn("حقوق الملكية", result["answer"])

    def test_delist_decision_is_reported(self):
        text = "<p>On December 23, 2026, the Nasdaq Staff issued a delist determination based upon the Company's continued non-compliance.</p>"
        self.assertEqual(answers(text)["delisting"]["tone"], "bad")

    def test_structured_forms_are_labelled(self):
        filings = [row("8-K", "2026-12-20", "b", ["5.02"]), row("NT 10-Q", "2026-11-15", "c"), row("EFFECT", "2026-06-02", "d"),
                   row("F-3", "2026-05-20", "e"), row("10-K", "2026-04-01", "f"), row("SCHEDULE 13D", "2026-03-01", "g"), row("4", "2026-02-01", "h")]
        result = answers("<p>nothing here</p>", filings)
        self.assertEqual(result["alarm"]["tone"], "bad")
        self.assertIn("2 يونيو 2026", result["registration"]["detail"])
        self.assertIn("تغيير في الإدارة", result["management"]["answer"])
        self.assertEqual([disclosures.filing_row(x)["group"] for x in filings], ["events", "financial", "offering", "offering", "financial", "ownership", "ownership"])


class DisclosureReadingTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        for store in (disclosures._results, disclosures._documents, disclosures._running):
            store.clear()

    async def test_company_reads_exhibits_and_keeps_partial_results_uncached(self):
        today = sec_filings._today().isoformat()
        filings = [row("6-K", today, "k"), row("424B5", today, "p")]
        notice = f"<p>On October 27, 2025, the Company received a deficiency letter from Nasdaq regarding the minimum bid price.</p>"
        pages = {"k.htm": "<p>Cover page of the report only, see exhibit.</p>", "k_ex99-1.htm": notice, "p.htm": None}
        text = AsyncMock(side_effect=lambda url: pages[url.rsplit("/", 1)[-1]])
        listing = AsyncMock(return_value={"directory": {"item": [{"name": "k.htm"}, {"name": "k_ex99-1.htm"}]}})
        with patch.multiple(sec_filings, _filings=AsyncMock(return_value=filings), _get_text=text, _get_json=listing,
                            find_company=AsyncMock(return_value=("ABCD", []))):
            result = await disclosures.company_disclosures("abcd")
            self.assertFalse(result["complete"])
            self.assertEqual(result["documents_read"], 1)
            compliance = next(x for x in result["answers"] if x["key"] == "compliance")
            self.assertTrue(compliance["evidence"]["url"].endswith("k_ex99-1.htm"))
            pages["p.htm"] = "<p>We are offering shares under this prospectus supplement.</p>"
            self.assertTrue((await disclosures.company_disclosures("abcd"))["complete"])
            calls = text.await_count
            await disclosures.company_disclosures("abcd")
            self.assertEqual(text.await_count, calls)

    async def test_company_is_found_by_symbol_or_name(self):
        state = {**sec_filings._state, "tickers": {"ABCD": 1, "ABCW": 1, "XYZ": 2}, "names": {"ABCD": "Alpha Beta Inc", "ABCW": "Alpha Beta Inc", "XYZ": "Beta Corp"}}
        with patch.object(sec_filings, "_state", state), patch.object(sec_filings, "_load_tickers", AsyncMock()):
            self.assertEqual((await sec_filings.find_company("abcd"))[0], "ABCD")
            self.assertEqual((await sec_filings.find_company("alpha"))[0], "ABCD")
            symbol, choices = await sec_filings.find_company("beta")
            self.assertIsNone(symbol)
            self.assertEqual(choices[0]["symbol"], "XYZ")
            self.assertEqual(await sec_filings.find_company("zzz"), (None, []))


if __name__ == "__main__":
    unittest.main()
