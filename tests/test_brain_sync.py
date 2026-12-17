import unittest
import sys
import os

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from app.brain_sync import _safe_brain_title

class TestBrainSync(unittest.TestCase):
    def test_safe_brain_title_empty(self):
        self.assertEqual(_safe_brain_title(""), "Reunión sin título")
        self.assertEqual(_safe_brain_title(None), "Reunión sin título")

    def test_safe_brain_title_remove_type_prefix(self):
        self.assertEqual(_safe_brain_title("[Type] Meeting Title"), "Meeting Title")
        self.assertEqual(_safe_brain_title("[Internal] Dev Sync"), "Dev Sync")
        self.assertEqual(_safe_brain_title("[External] Client Call"), "Client Call")
        self.assertEqual(_safe_brain_title("[Type]   Spacing"), "Spacing")
        self.assertEqual(_safe_brain_title("[Type]"), "") # Should result in empty after stripping but is handled

    def test_safe_brain_title_no_prefix(self):
        self.assertEqual(_safe_brain_title("Regular Meeting Title"), "Regular Meeting Title")

    def test_safe_brain_title_brackets_in_middle(self):
        self.assertEqual(_safe_brain_title("Meeting [Type] Title"), "Meeting [Type] Title")

    def test_safe_brain_title_neutralize_colon(self):
        self.assertEqual(_safe_brain_title("Meeting: Title"), "Meeting - Title")
        self.assertEqual(_safe_brain_title("Meeting : Title"), "Meeting  - Title")
        self.assertEqual(_safe_brain_title("Eleccion de asistente: Claude"), "Eleccion de asistente - Claude")
        self.assertEqual(_safe_brain_title("[Type] Eleccion de asistente: Claude"), "Eleccion de asistente - Claude")

if __name__ == '__main__':
    unittest.main()
