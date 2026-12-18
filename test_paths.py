import tempfile
import unittest
from pathlib import Path
from hydradrive import copy_paths, safe_folder_name, is_auth_error

class Tests(unittest.TestCase):
    def test_parent_selected(self):
        src,dst=copy_paths([], ('Parent', True,0),Path('/Volumes/Hydra/ZnK'))
        self.assertEqual(src,['Parent'])
        self.assertEqual(dst,Path('/Volumes/Hydra/ZnK/Parent'))
    def test_nested_selected(self):
        src,dst=copy_paths(['Parent'], ('Child',True,0),Path('/out'))
        self.assertEqual(src,['Parent','Child'])
        self.assertEqual(dst,Path('/out/Child'))
    def test_current_folder(self):
        src,dst=copy_paths(['Parent'], ('..',True,0),Path('/out'))
        self.assertEqual(src,['Parent'])
        self.assertEqual(dst,Path('/out/Parent'))
    def test_empty_remote(self):
        with self.assertRaises(ValueError):
            copy_paths([],None,Path('/out'))
    def test_file_rejected(self):
        with self.assertRaises(ValueError):
            copy_paths([],('file.txt',False,100),Path('/out'))
    def test_auth_detection(self):
        self.assertTrue(is_auth_error("couldn't fetch token: invalid_grant"))
        self.assertTrue(is_auth_error("OAuth access_denied"))
        self.assertFalse(is_auth_error("directory not found"))
    def test_folder_validation(self):
        for s in ('','..','abc/def','hello:world','name\n', ' trailing'):
            with self.assertRaises(ValueError): safe_folder_name(s)
        self.assertEqual(safe_folder_name('Zażółć gęślą'),'Zażółć gęślą')

class SizeTests(unittest.TestCase):
    def test_local_recursive_size(self):
        from hydradrive import calculate_folder_size
        with tempfile.TemporaryDirectory() as t:
            base = Path(t)
            (base / 'sub').mkdir()
            (base / 'a.bin').write_bytes(b'12345')
            (base / 'sub' / 'b.bin').write_bytes(b'123')
            self.assertEqual(calculate_folder_size(('local', str(base))), (8, 2))

    def test_selected_remote_child(self):
        from hydradrive import Pane, selected_size_key
        pane = Pane(['Parent'], True)
        pane.items = [('..', True, 0), ('Child', True, 0)]
        self.assertEqual(selected_size_key(pane), ('remote', ('Parent',)))
        pane.selected = 1
        self.assertEqual(selected_size_key(pane), ('remote', ('Parent', 'Child')))

    def test_selected_local_child(self):
        from hydradrive import Pane, selected_size_key
        pane = Pane(Path('/Volumes/Hydra'))
        pane.items = [('ZnK', True, 0)]
        self.assertEqual(selected_size_key(pane), ('local', '/Volumes/Hydra/ZnK'))


class TableLayoutTests(unittest.TestCase):
    def test_long_name_keeps_size_visible(self):
        from hydradrive import folder_table_row
        row = folder_table_row('Bardzo_dluga_nazwa_folderu_z_materialami_zdjęciowymi_2026', True, '128.4 GB', 32)
        self.assertEqual(len(row), 32)
        self.assertTrue(row.endswith('  128.4 GB'))
        self.assertIn(' │ ', row)
        self.assertIn('…', row)

    def test_pending_and_empty_size(self):
        from hydradrive import folder_table_row
        self.assertEqual(len(folder_table_row('Folder', True, '…', 32)), 32)
        self.assertTrue(folder_table_row('Folder', True, '…', 32).endswith('         …'))
        self.assertEqual(len(folder_table_row('Folder', True, '', 32)), 32)


class ReleaseTests(unittest.TestCase):
    def test_release_metadata(self):
        from hydradrive import VERSION, BUY_ME_A_COFFEE_URL
        self.assertRegex(VERSION, r'^\d+\.\d+\.\d+$')
        readme = Path(__file__).with_name('README.md').read_text(encoding='utf-8')
        self.assertIn(f'New in {VERSION}', readme)
        self.assertEqual(BUY_ME_A_COFFEE_URL, 'https://buymeacoffee.com/jakubrolkab')

    def test_support_shortcut_opens_system_browser(self):
        from unittest.mock import patch
        from hydradrive import UI, BUY_ME_A_COFFEE_URL
        app = object.__new__(UI)
        app.message = ''
        with patch('hydradrive.subprocess.Popen') as popen:
            app.open_support_link()
            self.assertEqual(popen.call_args.args[0], ['open', BUY_ME_A_COFFEE_URL])
            self.assertIn('browser', app.message)


if __name__ == '__main__':
    unittest.main()
