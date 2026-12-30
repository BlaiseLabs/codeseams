"""Check the till report."""

import unittest

from shop.report import report


class ReportTest(unittest.TestCase):
    def test_tea(self):
        self.assertEqual(report(["tea"]), "tea: £3.00")


if __name__ == "__main__":
    unittest.main()
