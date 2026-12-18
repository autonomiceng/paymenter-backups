"""paymenter.version is the only tracked copy of the pinned Paymenter release."""
import importlib.util
from pathlib import Path
import shutil
import subprocess
import tempfile
import unittest

spec = importlib.util.spec_from_file_location('paymenter_pin', Path(__file__).resolve().parents[1]/'tools/paymenter_pin.py')
pin = importlib.util.module_from_spec(spec)
spec.loader.exec_module(pin)


class PaymenterPin(unittest.TestCase):
    def test_no_tracked_file_repeats_the_pin(self):
        copies = pin.copies()
        self.assertEqual([], copies, '\n'.join(copies))

    def test_tracked_paths_and_unlisted_records_are_copies(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            subprocess.run(['git', 'init', '-q', tmp], check=True)
            shutil.copy(pin.PIN, root/'paymenter.version')
            release = pin.read()
            named = [f'fixtures/paymenter{gap}{release["PAYMENTER_VERSION"]}.json' for gap in '-_']
            (root/'fixtures').mkdir()
            for name in named:
                (root/name).write_text('{}\n')
            for record in ('fixtures/audited.json', 'fixtures/unlisted.json'):
                (root/record).write_text(f'{{"commit": "{release["PAYMENTER_COMMIT"]}"}}\n')
            subprocess.run(['git', '-C', tmp, 'add', '.'], check=True)
            copies = pin.copies(root, root/'paymenter.version', {'fixtures/audited.json': 'audited record'})
        self.assertEqual([f'{name}: repeats PAYMENTER_VERSION' for name in named] + ['fixtures/unlisted.json:1: repeats PAYMENTER_COMMIT'],
                         [copy.split(' from ')[0] for copy in copies])


if __name__ == '__main__':
    unittest.main()
