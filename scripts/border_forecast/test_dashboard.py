import unittest
from datetime import date, timedelta
from pathlib import Path
from tempfile import TemporaryDirectory

import numpy as np

from official_context import notice_dates, weather_risk
from verification import compare_releases, normal_arrivals, save_ledger, LEDGER_PATH


class DashboardTest(unittest.TestCase):
    def test_direction_and_ordinary_reference(self):
        targets = [date(2026, 12, 14)]
        dates = [targets[0] - timedelta(weeks=n) for n in range(5, 0, -1)]
        data = np.array([[10, 999, 20, 999], [20, 999, 30, 999], [30, 999, 40, 999],
                         [1000, 999, 1000, 999], [40, 999, 50, 999]])
        self.assertEqual(normal_arrivals(dates, data, targets, lambda d: d != dates[3]), [60])

    def test_released_forecast_by_lead_and_cutoff(self):
        start = date(2026, 12, 11)
        dates = [start + timedelta(days=n) for n in range(4)]
        actual = np.array([[100, 900, 50, 750]] * len(dates))
        issue = {"issued": start.isoformat(), "cutoff": "2026-12-09", "arrivals": [120] * 30}
        rows = compare_releases([issue], dates[-1], dates, actual)
        self.assertEqual([(x["lead"], x["n"], x["wape"]) for x in rows],
                         [(1, 1, 20.0), (3, 1, 20.0), (7, 0, None)])
        self.assertEqual(rows[0]["rows"][0]["error"], -30)
        with TemporaryDirectory() as folder:
            p = Path(folder)
            (p / LEDGER_PATH.parent).mkdir(parents=True)
            save_ledger(p, [issue], dict(issue, arrivals=[180] * 30), True)
            self.assertIn('"arrivals":[120,120', (p / LEDGER_PATH).read_text())

    def test_weather_forecast_not_an_official_warning(self):
        self.assertEqual(weather_risk("hk", {"description": "有骤雨，能见度较低"}), "visibility")
        self.assertEqual(weather_risk("sz", {"code": 95}), "thunder")
        self.assertIsNone(weather_risk("sz", {"rain_probability": 90, "precipitation_mm": 2}))

    def test_verified_date_window(self):
        body = "from December 12, 2026 to January 4, 2027, around the venue."
        self.assertEqual(notice_dates(body, date(2026, 12, 9)),
                         (date(2026, 12, 12), date(2027, 1, 4)))
        self.assertIsNone(notice_dates("Release on December 9, 2026 only.", date(2026, 12, 9)))


if __name__ == "__main__":
    unittest.main()
