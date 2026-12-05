"""Единицы, валюты, периоды, страницы и неоднозначные ячейки финансовых таблиц."""

from dataclasses import replace
from decimal import Decimal as D
import unittest

import _support  # noqa: F401
from investment_journal.financial_extraction import _form_metrics, _positioned_financial_rows, extract_financials
from investment_journal.models import EvidenceDocument
from test_analysis_models import NOW


class FinancialExtractionTests(unittest.TestCase):
    def setUp(self):
        self.doc = EvidenceDocument("report", "v1", "Issuer", "https://example.com/report", "Отчёт", "", NOW,
                                    available_at=NOW, kind="report_content")

    def test_millions_thousands_and_explicit_missing_number(self):
        header = ("Консолидированная финансовая отчетность по МСФО\n"
                  "За год, закончившийся 31 декабря 2025 года\n"
                  "в миллионах российских рублей    2025 года    2024 года\n")
        result = extract_financials(self.doc, [header+"Выручка    1 200,5    1 000\nЧистая прибыль    (10)    —"], "TEST")
        facts = {(fact.metric, fact.period_end): fact for fact in result.facts}
        self.assertEqual(facts["revenue", "2025-12-31"].value, D(1200500000))
        self.assertEqual(facts["net_profit", "2025-12-31"].value, D(-10000000))
        self.assertIsNone(facts["net_profit", "2024-12-31"].value)
        self.assertEqual(facts["revenue", "2025-12-31"].period_start, "2025-01-01")
        self.assertEqual(facts["revenue", "2025-12-31"].currency, "rub")
        self.assertEqual(result.chunks[0].page, 1)
        smaller = extract_financials(self.doc, [header.replace("миллионах", "тысячах")+"Выручка    100    90"], "TEST")
        self.assertEqual(smaller.facts[0].value, D(100000))

    def test_quarter_and_cumulative_periods_are_distinct(self):
        header = ("Консолидированная отчетность МСФО\nЗа {duration} месяцев, закончившихся 30 сентября 2025 года\n"
                  "в миллионах рублей    2025    2024\nВыручка    100    90")
        cumulative = extract_financials(self.doc, [header.format(duration=9)], "TEST")
        quarter = extract_financials(self.doc, [header.format(duration=3)], "TEST")
        self.assertEqual(cumulative.facts[0].period_start, "2025-01-01")
        self.assertEqual(cumulative.facts[1].period_end, "2024-09-30")
        self.assertEqual(quarter.facts[0].period_start, "2025-07-01")
        self.assertNotEqual(cumulative.facts[0].id, quarter.facts[0].id)

    def test_currency_ambiguity_conflict_and_calendar_are_not_facts(self):
        header = "Консолидированная отчетность МСФО\nЗа год, закончившийся 31 декабря 2025 года\nв миллионах долларов США    2025    2024\n"
        result = extract_financials(self.doc, [header+"Выручка    100    90"], "TEST")
        self.assertEqual(result.facts[0].currency, "usd")
        conflict = extract_financials(self.doc, [header+"Выручка    100    90\nВыручка    101    90"], "TEST")
        self.assertFalse(any(f.period_end == "2025-12-31" for f in conflict.facts))
        ambiguous = extract_financials(self.doc, [header.replace("долларов США", "долларов США и рублей")+"Выручка    100    90"], "TEST")
        self.assertFalse(ambiguous.facts)
        self.assertFalse(extract_financials(replace(self.doc, kind="report_calendar"), [header], "TEST").facts)

    def test_positioned_balance_keeps_periods_and_ignores_notes(self):
        layout = "\n".join((
            "Обобщенный консолидированный отчет о финансовом положении",
            f"{'':62}{'31 декабря':>15}{'31 декабря':>19}",
            f"{'в миллиардах российских рублей':50}{'Прим.':>10}{'2025 года':>17}{'2024 года':>19}",
            f"{'ИТОГО АКТИВОВ':60}{'68 814,5':>17}{'60 855,1':>19}",
            f"{'Денежные средства и их эквиваленты':50}{'5':>10}{'3 938,0':>17}{'2 252,2':>19}",
            f"{'Кредиты и авансы клиентам':60}{'':>17}{'43 841,9':>19}",
            "Примечания к отчетности",
            f"{'ИТОГО АКТИВОВ':60}{'1 695,1':>17}{'1 200,8':>19}",
        ))
        self.assertFalse(_form_metrics("Примечания к консолидированной отчетности\n" + layout))
        page = _positioned_financial_rows(layout, _form_metrics(layout))
        result = extract_financials(self.doc, [page], "TEST",
                                    detection_pages=["Консолидированная финансовая отчетность по МСФО"])
        self.assertEqual({(f.metric, f.period_end): f.value for f in result.facts}, {
            ("assets", "2025-12-31"): D("68814500000000"),
            ("assets", "2024-12-31"): D("60855100000000"),
            ("cash", "2025-12-31"): D("3938000000000"),
            ("cash", "2024-12-31"): D("2252200000000"),
        })


if __name__ == "__main__":
    unittest.main()
