"""Tests for Adam's 2026 Form 1040 tax tool."""

import json
import os
import stat
import tempfile
import unittest
from decimal import Decimal
from pathlib import Path

from pypdf import PdfReader

import sepian_tax
from plugins.tax_plugin import TaxPlugin
from prompts import build_system_prompt, tax_prompt


SAMPLE_W2 = """Form W-2 Wage and Tax Statement 2026
Copy B—To Be Filed With Employee's FEDERAL Tax Return.
Employee's social security number 123-45-6789
Employer identification number (EIN) 98-7654321
Employee's name, address, and ZIP code
David Example
1 Main St
Shelburne VT 05482
Employer's name, address, and ZIP code
Acme Corp
99 Work Rd
Burlington VT 05401
Control number 12345
1 Wages, tips, other compensation        2 Federal income tax withheld
45000.00                                  5000.00
3 Social security wages                  4 Social security tax withheld
45000.00                                  2790.00
5 Medicare wages and tips                6 Medicare tax withheld
45000.00                                  652.50
7 Social security tips                   8 Allocated tips
0.00                                      0.00
16 State wages, tips, etc. 17 State income tax
45000.00 1500.00
"""

SECOND_W2 = """Form W-2 Wage and Tax Statement 2026
Employee's social security number 123-45-6789
Employer identification number (EIN) 11-2233445
Employee's name, address, and ZIP code
David Example
Employer's name, address, and ZIP code
Beta LLC
Control number 777
1 Wages, tips, other compensation        2 Federal income tax withheld
12000.00                                  900.00
"""


class FakeApp:
    def __init__(self, messages=None):
        self.messages = messages or []
        self._turn_public = False


def attachment_message(name, text, role="user"):
    block = (
        f"[Attached file: {name} — {len(text.encode('utf-8'))} bytes]\n"
        f"<<<begin>>>\n{text}\n<<<end>>>"
    )
    return {"role": role, "content": "Please use this W-2.\n" + block}


def single_args(**extra):
    args = {
        "tax_year": 2026,
        "filing_status": "single",
        "first_name": "David",
        "last_name": "Example",
        "ssn": "123-45-6789",
        "street": "1 Main St",
        "city": "Shelburne",
        "state": "VT",
        "zip": "05482",
        "digital_asset": False,
    }
    args.update(extra)
    return args


class TaxMathTests(unittest.TestCase):
    def test_2026_tax_table_examples(self):
        self.assertEqual(sepian_tax.tax_2026("single", 50000), 5755)
        self.assertEqual(sepian_tax.tax_2026("married_jointly", 50000), 5507)
        self.assertEqual(sepian_tax.tax_2026("head_of_household", 50000), 5649)
        self.assertEqual(sepian_tax.tax_2026("single", 66450), 9337)
        self.assertEqual(sepian_tax.tax_2026("single", 100000), 16712)
        self.assertEqual(sepian_tax.tax_2026("single", 0), 0)

    def test_standard_deduction_2026(self):
        self.assertEqual(sepian_tax.standard_deduction_2026("single"), 16100)
        self.assertEqual(sepian_tax.standard_deduction_2026("married_jointly"), 32200)
        self.assertEqual(
            sepian_tax.standard_deduction_2026("single", you_born_before_1962=True),
            16100 + 2050)
        self.assertEqual(
            sepian_tax.standard_deduction_2026(
                "married_jointly", you_born_before_1962=True, you_blind=True,
                spouse_born_before_1962=True),
            32200 + 1650 * 3)


class W2ParsingTests(unittest.TestCase):
    def test_reads_standard_w2_layout(self):
        records, notes = sepian_tax.parse_w2_text(SAMPLE_W2, "w2.pdf")
        self.assertEqual(len(records), 1)
        self.assertEqual(notes, [])
        record = records[0]
        self.assertEqual(record["tax_year"], 2026)
        self.assertEqual(record["employee_ssn"], "123456789")
        self.assertEqual(record["employee_name"], "David Example")
        self.assertEqual(record["employer_name"], "Acme Corp")
        self.assertEqual(record["employer_ein"], "987654321")
        self.assertEqual(record["box1"], Decimal("45000.00"))
        self.assertEqual(record["box2"], Decimal("5000.00"))
        self.assertEqual(record["box3"], Decimal("45000.00"))
        self.assertEqual(record["box6"], Decimal("652.50"))

    def test_duplicate_copies_are_dropped(self):
        text = SAMPLE_W2 + "\n\x0c\n" + SAMPLE_W2
        records, notes = sepian_tax.parse_w2_text(text, "both.pdf")
        self.assertEqual(len(records), 2)
        unique, duplicates = sepian_tax.dedupe_w2_records(records)
        self.assertEqual(len(unique), 1)
        self.assertEqual(duplicates, 1)

    def test_same_block_duplicate_keeps_header(self):
        header, body = SAMPLE_W2.split("1 Wages,", 1)
        text = header + "1 Wages," + body + "1 Wages," + body
        records, _ = sepian_tax.parse_w2_text(text, "flat.pdf")
        self.assertEqual(len(records), 2)
        self.assertEqual(records[1]["employer_ein"], "987654321")
        self.assertEqual(records[1]["employee_ssn"], "123456789")
        unique, duplicates = sepian_tax.dedupe_w2_records(records)
        self.assertEqual(len(unique), 1)
        self.assertEqual(duplicates, 1)

    def test_masked_ssn_gives_warning(self):
        text = SAMPLE_W2.replace("123-45-6789", "XXX-XX-6789")
        records, _ = sepian_tax.parse_w2_text(text, "masked.pdf")
        self.assertEqual(len(records), 1)
        self.assertIsNone(records[0]["employee_ssn"])
        self.assertEqual(records[0]["employee_ssn_last4"], "6789")
        self.assertTrue(any("masked" in warning for warning in records[0]["warnings"]))

    def test_wrong_year_is_rejected(self):
        text = SAMPLE_W2.replace("2026", "2025")
        args = single_args()
        with self.assertRaises(sepian_tax.TaxError) as ctx:
            sepian_tax.collect_w2s(args, [("old.pdf", text)])
        self.assertIn("2025", str(ctx.exception))


class ReturnTests(unittest.TestCase):
    def test_single_return_with_refund(self):
        records, _ = sepian_tax.parse_w2_text(SAMPLE_W2, "w2.pdf")
        result = sepian_tax.build_return(single_args(), records)
        lines = result["lines"]
        self.assertEqual(lines["1a"], 45000)
        self.assertEqual(lines["12e"], 16100)
        self.assertEqual(lines["15"], 28900)
        self.assertEqual(lines["16"], 3223)
        self.assertEqual(lines["25a"], 5000)
        self.assertEqual(result["refund"], 1777)
        self.assertEqual(result["amount_owed"], 0)
        self.assertFalse(result["submitted"])
        self.assertNotIn("123-45-6789", result["summary"])
        self.assertNotIn("123456789", result["summary"])

    def test_mfj_with_additional_deduction(self):
        records, _ = sepian_tax.parse_w2_text(SAMPLE_W2, "w2.pdf")
        args = single_args(
            filing_status="married_jointly",
            spouse_first_name="Jane",
            spouse_last_name="Example",
            spouse_ssn="321-54-9876",
            you_born_before_1962=True,
            you_blind=True,
            spouse_born_before_1962=True,
        )
        result = sepian_tax.build_return(args, records)
        lines = result["lines"]
        self.assertEqual(lines["12e"], 32200 + 1650 * 3)
        self.assertEqual(lines["15"], 45000 - (32200 + 4950))
        self.assertEqual(lines["16"], sepian_tax.tax_2026(
            "married_jointly", lines["15"]))
        fields = result["form_fields"]
        self.assertEqual(fields[0][sepian_tax.P1 + "f1_17[0]"], "Jane")
        self.assertEqual(fields[0][sepian_tax.P1 + "f1_19[0]"], "321549876")
        self.assertEqual(fields[0][sepian_tax.P1 + "c1_8[1]"], "/2")
        self.assertEqual(fields[1][sepian_tax.P2 + "c2_5[0]"], "/1")
        self.assertEqual(fields[1][sepian_tax.P2 + "c2_6[0]"], "/1")
        self.assertEqual(fields[1][sepian_tax.P2 + "c2_7[0]"], "/1")
        self.assertNotIn(sepian_tax.P2 + "c2_8[0]", fields[1])

    def test_missing_details_are_listed(self):
        records, _ = sepian_tax.parse_w2_text(SAMPLE_W2, "w2.pdf")
        with self.assertRaises(sepian_tax.MissingInfo) as ctx:
            sepian_tax.build_return({}, records)
        fields = ctx.exception.fields
        self.assertIn("filing status (single or married filing jointly)", fields)
        self.assertIn("your first name", fields)
        self.assertIn("your ZIP code", fields)
        self.assertIn(
            "whether you had digital asset transactions in 2026 (yes or no)", fields)

    def test_digital_assets_are_rejected(self):
        records, _ = sepian_tax.parse_w2_text(SAMPLE_W2, "w2.pdf")
        with self.assertRaises(sepian_tax.TaxError):
            sepian_tax.build_return(single_args(digital_asset=True), records)

    def test_direct_deposit_checksum(self):
        records, _ = sepian_tax.parse_w2_text(SAMPLE_W2, "w2.pdf")
        bad = single_args(direct_deposit={
            "routing_number": "021000022",
            "account_number": "1234567890",
            "account_type": "checking",
        })
        with self.assertRaises(sepian_tax.TaxError):
            sepian_tax.build_return(bad, records)

    def test_owed_return(self):
        text = SAMPLE_W2.replace(
            "45000.00                                  5000.00",
            "75000.00                                  100.00")
        records, _ = sepian_tax.parse_w2_text(text, "w2.pdf")
        result = sepian_tax.build_return(single_args(), records)
        expected_tax = sepian_tax.tax_2026("single", 75000 - 16100)
        self.assertEqual(result["amount_owed"], expected_tax - 100)
        self.assertEqual(result["refund"], 0)
        fields = result["form_fields"]
        self.assertEqual(fields[1][sepian_tax.P2 + "f2_40[0]"], str(expected_tax - 100))
        self.assertNotIn(sepian_tax.P2 + "f2_35[0]", fields[1])


class TaxPluginTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.app = FakeApp([attachment_message("w2.txt", SAMPLE_W2)])
        self.plugin = TaxPlugin()
        self.plugin.set_app(self.app)
        self.plugin.config["output_dir"] = self.temp.name

    def test_plugin_registration(self):
        self.assertEqual(self.plugin.name, "TaxPlugin")
        self.assertEqual(self.plugin.get_commands(), ["list_w2s", "prepare_return"])
        self.assertIn("1040", self.plugin.get_description())

    def test_list_w2s_masks_ssn(self):
        result = self.plugin.execute("list_w2s", {})
        self.assertTrue(result["ok"])
        self.assertEqual(result["count"], 1)
        self.assertEqual(result["total_box1"], "45000.00")
        self.assertEqual(result["total_box2"], "5000.00")
        dumped = json.dumps(result)
        self.assertNotIn("123456789", dumped)
        self.assertNotIn("123-45-6789", dumped)

    def test_prepare_return_writes_pdf_and_summary(self):
        result = self.plugin.execute("prepare_return", single_args(
            direct_deposit={
                "routing_number": "021000021",
                "account_number": "1234567890",
                "account_type": "checking",
            }))
        self.assertTrue(result["ok"], result.get("error"))
        self.assertFalse(result["submitted"])
        pdf_path = Path(result["pdf_path"])
        summary_path = Path(result["summary_path"])
        self.assertTrue(pdf_path.is_file())
        self.assertTrue(summary_path.is_file())
        self.assertEqual(pdf_path.name, "Form_1040_2026_Example.pdf")
        self.assertEqual(stat.S_IMODE(pdf_path.stat().st_mode), 0o600)
        self.assertEqual(stat.S_IMODE(summary_path.stat().st_mode), 0o600)
        self.assertIn("/api/files/raw?path=", result["download_url"])
        self.assertIn("download=1", result["download_url"])
        self.assertEqual(result["refund"], 1777)

        summary = summary_path.read_text(encoding="utf-8")
        self.assertIn("NOT FILED WITH THE IRS", summary)
        self.assertIn("XXX-XX-6789", summary)
        self.assertNotIn("123-45-6789", summary)
        self.assertNotIn("123456789", summary)

        fields = PdfReader(str(pdf_path)).get_fields()
        self.assertEqual(fields["topmostSubform[0].Page1[0].f1_14[0]"]["/V"], "David")
        self.assertEqual(fields["topmostSubform[0].Page1[0].f1_16[0]"]["/V"],
                         "123456789")
        self.assertEqual(fields["topmostSubform[0].Page1[0].f1_47[0]"]["/V"], "45000")
        self.assertEqual(fields["topmostSubform[0].Page1[0].f1_75[0]"]["/V"], "45000")
        self.assertEqual(
            fields["topmostSubform[0].Page2[0].Line25_ReadOrder[0].f2_20[0]"]["/V"],
            "5000")
        self.assertEqual(fields["topmostSubform[0].Page2[0].f2_36[0]"]["/V"], "1777")
        self.assertEqual(
            fields["topmostSubform[0].Page2[0].RoutingNo[0].f2_37[0]"]["/V"],
            "021000021")
        self.assertEqual(
            fields["topmostSubform[0].Page2[0].AccountNo[0].f2_38[0]"]["/V"],
            "1234567890")
        self.assertEqual(fields["topmostSubform[0].Page2[0].c2_15[0]"]["/V"], "/1")
        self.assertNotIn("1234567890", json.dumps(
            {k: v for k, v in result.items() if k != "summary"}))

    def test_missing_fields_returns_question_list(self):
        result = self.plugin.execute("prepare_return", {"filing_status": "single"})
        self.assertFalse(result["ok"])
        self.assertIn("your first name", result["missing_fields"])
        self.assertEqual(result["w2_count"], 1)
        self.assertIn("Do not invent", result["message"])

    def test_multiple_w2_messages_and_duplicate_copy(self):
        self.app.messages = [
            attachment_message("copyb.txt", SAMPLE_W2),
            attachment_message("copyc.txt", SAMPLE_W2),
            attachment_message("second.txt", SECOND_W2),
        ]
        result = self.plugin.execute("list_w2s", {})
        self.assertTrue(result["ok"])
        self.assertEqual(result["count"], 2)
        self.assertEqual(result["total_box1"], "57000.00")
        self.assertEqual(result["total_box2"], "5900.00")
        self.assertTrue(any("duplicate" in note for note in result["notes"]))

    def test_structured_w2_list_json(self):
        self.app.messages = []
        w2s = [{
            "box1": "45000.00",
            "box2": "5000.00",
            "ssn": "123-45-6789",
            "employer": "Acme Corp",
            "ein": "98-7654321",
            "tax_year": 2026,
        }]
        result = self.plugin.execute("list_w2s", {"w2s": json.dumps(w2s)})
        self.assertTrue(result["ok"], result.get("error"))
        self.assertEqual(result["count"], 1)
        self.assertEqual(result["total_box1"], "45000.00")

    def test_no_w2_found(self):
        self.app.messages = []
        result = self.plugin.execute("list_w2s", {})
        self.assertFalse(result["ok"])
        self.assertIn("No readable W-2", result["error"])

    def test_owner_gate_and_public_turn(self):
        self.plugin.web_gate = lambda: False
        locked = self.plugin.execute("list_w2s", {})
        self.assertFalse(locked["ok"])
        self.assertTrue(locked["needs_password"])

        self.plugin.web_gate = lambda: True
        self.app._turn_public = True
        public = self.plugin.execute("list_w2s", {})
        self.assertFalse(public["ok"])
        self.assertIn("owner", public["error"])

        self.app._turn_public = False
        self.assertTrue(self.plugin.execute("list_w2s", {})["ok"])

    def test_unknown_command(self):
        result = self.plugin.execute("do_something_else", {})
        self.assertFalse(result["ok"])
        self.assertEqual(result["available"], ["list_w2s", "prepare_return"])

    def test_prompt_includes_tax_guidance(self):
        plugin = TaxPlugin()
        text = tax_prompt([plugin])
        self.assertIsNotNone(text)
        self.assertIn("TaxPlugin.prepare_return", text)
        self.assertIn("Never say the return was filed", text)
        self.assertIsNone(tax_prompt([]))
        system = build_system_prompt({}, [plugin])
        self.assertIn("TAXES (2026 FEDERAL FORM 1040)", system)
        self.assertIn("TaxPlugin.prepare_return", system)


if __name__ == "__main__":
    unittest.main()
