import unittest
from pathlib import Path
import importlib.util


class KnowledgeTests(unittest.TestCase):
    def test_search_returns_page_grounded_abstraction_reference(self):
        path = Path(__file__).resolve().parents[1] / 'knowledge.py'
        self.assertTrue(path.exists(), 'Knowledge retrieval capability is missing')
        spec = importlib.util.spec_from_file_location('knowledge', path)
        module = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(module)
        result = module.search('abstraction attributes types')
        self.assertTrue(result['results'])
        first = result['results'][0]
        self.assertIn('Abstraction', first['source'])
        self.assertIsInstance(first['page'], int)
        self.assertTrue(first['excerpt'])
        self.assertTrue(first['source_sha256'])


if __name__ == '__main__':
    unittest.main()
