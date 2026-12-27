"""Exercise the test-only temp path selection without touching Alpine storage."""
import os
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

from fixture_paths import safe_temporary_directory


class FixturePathTests(unittest.TestCase):
    def test_unsafe_default_falls_back(self):
        with patch('fixture_paths.tempfile.gettempdir', return_value='/scratch/user@domain/.tmp'):
            with safe_temporary_directory() as folder:
                self.assertNotIn('@', folder)
                self.assertTrue(Path(folder).is_dir())
            self.assertFalse(Path(folder).exists())

    def test_safe_alias_preserved(self):
        with tempfile.TemporaryDirectory(dir='/tmp') as parent:
            target = Path(parent) / 'user@domain'
            target.mkdir()
            alias = Path(parent) / 'alias'
            alias.symlink_to(target, target_is_directory=True)
            with patch('fixture_paths.tempfile.gettempdir', return_value=str(alias)):
                with safe_temporary_directory() as folder:
                    self.assertEqual(Path(folder).parent, alias)
                    self.assertNotIn('@', folder)
                    self.assertIn('@', os.path.realpath(folder))
                self.assertEqual(list(target.iterdir()), [])

    def test_no_safe_writable_parent(self):
        with patch('fixture_paths.tempfile.gettempdir', return_value='/unsafe@host'), \
             patch('fixture_paths.tempfile.TemporaryDirectory', side_effect=PermissionError('denied')):
            with self.assertRaisesRegex(RuntimeError, 'Set TMPDIR'):
                safe_temporary_directory()


if __name__ == '__main__':
    unittest.main()
