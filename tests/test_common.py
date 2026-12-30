import unittest
from utils.common import parse_plans, valid_utr, duration_label

class CommonTests(unittest.TestCase):
    def test_parse_plans(self):
        self.assertEqual(parse_plans("1440:99,43200:199"), {"1440": 99.0, "43200": 199.0})
    def test_duplicate_plan_rejected(self):
        with self.assertRaises(ValueError): parse_plans("60:10,60:20")
    def test_utr_normalized(self):
        self.assertEqual(valid_utr("ab12cd34"), "AB12CD34")
    def test_bad_utr(self):
        with self.assertRaises(ValueError): valid_utr("123")
    def test_duration(self):
        self.assertEqual(duration_label(1440), "1 day")

if __name__ == "__main__": unittest.main()
