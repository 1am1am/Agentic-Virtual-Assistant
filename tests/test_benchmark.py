import importlib.util
from pathlib import Path
import unittest


class BenchmarkTests(unittest.TestCase):
    def test_repeatable_cases_have_exact_expected_outcomes(self):
        path = Path(__file__).resolve().parents[1] / 'scripts' / 'evaluate.py'
        self.assertTrue(path.exists(), 'Repeatable benchmark runner is missing')
        spec = importlib.util.spec_from_file_location('evaluation', path)
        module = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(module)
        report = module.run()
        self.assertGreaterEqual(report['total'], 10)
        self.assertEqual(report['passed'], report['total'])
        self.assertEqual(report['failed'], [])
        self.assertEqual(report['dataset_kind'], 'synthetic_regression_not_real_world_accuracy')


if __name__ == '__main__':
    unittest.main()
