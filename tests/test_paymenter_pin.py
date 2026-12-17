"""paymenter.version is the only tracked copy of the pinned Paymenter release."""
import importlib.util
from pathlib import Path
import unittest

spec = importlib.util.spec_from_file_location('paymenter_pin', Path(__file__).parents[1] / 'tools/paymenter_pin.py')
pin = importlib.util.module_from_spec(spec)
spec.loader.exec_module(pin)


class PaymenterPin(unittest.TestCase):
    def test_no_tracked_file_repeats_the_pin(self):
        copies = pin.copies()
        self.assertEqual([], copies, '\n'.join(copies))


if __name__ == '__main__':
    unittest.main()
