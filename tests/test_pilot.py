import copy
import json
import tempfile
import unittest
from pathlib import Path

from pilot import run_pilot, write_outputs

FIXTURE = Path(__file__).resolve().parents[1] / "data" / "client-inbox.json"

class PilotTests(unittest.TestCase):
    def setUp(self):
        self.data = json.loads(FIXTURE.read_text(encoding="utf-8"))

    def by_id(self):
        return {row["message_id"]: row for row in run_pilot(self.data)}

    def test_complete_sample_and_expected_dispositions(self):
        rows = self.by_id()
        self.assertEqual(len(rows), 24)
        self.assertEqual(set(rows), {m["id"] for m in self.data["inbox"]})
        self.assertEqual({k for k,v in rows.items() if v["disposition"]=="draft_review"},
                         {"m04","m05","m09","m10","m12","m17","m19","m24"})
        self.assertEqual({k for k,v in rows.items() if v["disposition"]=="route_only"}, {"m06","m16"})
        self.assertTrue(all(r["send_allowed"] is False for r in rows.values()))
        for r in rows.values():
            if r["disposition"] == "draft_review":
                self.assertIsNotNone(r["draft"])
                self.assertEqual(r["ticket_reference"], r["evidence"]["ticket"])
            else:
                self.assertIsNone(r["draft"])

    def test_high_risk_priority_over_status_and_privacy(self):
        # A valid ticket embedded in a risk message must not activate a status reply.
        self.data["inbox"][10]["body"] += " Ticket SR-40087 status please."
        self.data["inbox"][7]["body"] += " What is my status?"
        rows = self.by_id()
        for mid, expected in {
            "m03":"escalated_complaint","m08":"sensitive_document",
            "m11":"product_safety","m20":"technician_conduct",
        }.items():
            self.assertEqual(rows[mid]["category"], expected)
            self.assertEqual(rows[mid]["disposition"], "human_review")
            self.assertIsNone(rows[mid]["draft"])
        self.assertEqual(rows["m11"]["priority"], "urgent")
        self.assertTrue(rows["m08"]["sensitive_content_flag"])
        self.assertIsNone(rows["m08"]["evidence"])
        # Check every generated artifact, not merely the draft field.
        with tempfile.TemporaryDirectory() as tmp:
            write_outputs(list(rows.values()), Path(tmp), self.data)
            for name in ("review.json","review.csv","review.html"):
                raw = (Path(tmp)/name).read_text(encoding="utf-8")
                self.assertNotIn("4521 8890 1234",raw)
                self.assertNotIn("+91 90000 11223",raw)

    def test_no_fuzzy_or_missing_ticket_matching(self):
        rows = self.by_id()
        self.assertEqual(rows["m14"]["category"], "ambiguous_reference")
        self.assertIsNone(rows["m14"]["evidence"])
        self.assertEqual(rows["m21"]["category"], "ticket_not_in_export")
        self.assertIsNone(rows["m21"]["draft"])
        self.data["inbox"][4]["body"] += " Or SR-40102."
        row = self.by_id()["m05"]
        self.assertEqual(row["category"], "ambiguous_reference")
        self.assertIsNone(row["draft"])

    def test_drafts_match_export_and_do_not_promise_arrival(self):
        rows = self.by_id()
        self.assertIn("12 Dec 2026, 14:00-17:00 IST", rows["m05"]["draft"])
        self.assertIn("not a live arrival confirmation", rows["m05"]["draft"])
        self.assertIn("awaiting a part", rows["m10"]["draft"])
        self.assertIn("no confirmed visit date", rows["m10"]["draft"])
        self.assertEqual(rows["m24"]["ticket_reference"],"SR-40133")
        self.assertIn("14 Dec 2026", rows["m24"]["draft"])
        self.assertIn("Namaste",rows["m24"]["draft"])

    def test_repeat_mentions_are_not_dropped_or_auto_merged(self):
        rows = self.by_id()
        self.assertEqual(rows["m07"]["related_prior_message_ids"], ["m01"])
        self.assertEqual(rows["m15"]["related_prior_message_ids"], ["m01","m07"])
        self.assertEqual(rows["m22"]["related_prior_message_ids"], ["m12"])
        self.assertTrue(all(rows[k]["disposition"]=="human_review" for k in ["m07","m15","m22"]))

    def test_stale_future_and_incomplete_export_hold_draft(self):
        for timestamp in ["2026-12-09T07:00:00+05:30","2026-12-11T10:00:00+05:30"]:
            sample = copy.deepcopy(self.data)
            sample["open_tickets_export"]["exported_at"] = timestamp
            row = {r["message_id"]: r for r in run_pilot(sample)}["m05"]
            self.assertIsNone(row["draft"])
        ticket = next(t for t in self.data["open_tickets_export"]["tickets"] if t["ticket"]=="SR-40087")
        ticket["slot"] = None
        self.assertEqual(self.by_id()["m05"]["category"], "status_needs_verification")
        ticket["slot"]="10:00-13:00"
        ticket["visit_date"]="2026-12-10"
        self.assertIsNone(self.by_id()["m05"]["draft"])

    def test_no_mutation_claims_or_unbacked_payment_details(self):
        rows = self.by_id()
        for mid in ["m02","m13","m18","m23"]:
            self.assertEqual(rows[mid]["disposition"],"human_review")
            self.assertIsNone(rows[mid]["draft"])

    def test_duplicate_input_ids_fail_closed(self):
        self.data["inbox"].append(copy.deepcopy(self.data["inbox"][0]))
        with self.assertRaisesRegex(ValueError, "Duplicate message ID"):
            run_pilot(self.data)

    def test_html_escapes_untrusted_subject_and_csv_formula(self):
        self.data["inbox"][4]["subject"] = '=HYPERLINK("x") <script>alert(1)</script>'
        rows = run_pilot(self.data)
        with tempfile.TemporaryDirectory() as tmp:
            write_outputs(rows, Path(tmp), self.data)
            self.assertNotIn("<script>alert(1)</script>", (Path(tmp)/"review.html").read_text())
            # CSV formula escape apostrophe survives parsing.
            import csv
            with (Path(tmp)/"review.csv").open() as f:
                row = next(r for r in csv.DictReader(f) if r["message_id"]=="m05")
            self.assertTrue(row["subject"].startswith("'="))

if __name__ == "__main__":
    unittest.main()
