import json
import os
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from pingmapper import gui_main
from pingmapper.funcs_common import saveDefaultParams


DEFAULTS_FILE = Path(gui_main.SCRIPT_DIR) / 'default_params.json'


class Element:
    def __init__(self, kind, *args, **kwargs):
        self.kind = kind
        self.key = kwargs.get('key')
        self.value = kwargs.get('default_text', kwargs.get('default_value', kwargs.get('default')))
        self.children = args[0] if args and isinstance(args[0], list) else []

    def update(self, **kwargs):
        pass


class FakeGUI:
    def __init__(self, edits=None, save=False):
        self.edits = edits or {}
        self.events = iter(['Save Defaults', 'Quit'] if save else ['Quit'])
        self.elements = {}

    def __getattr__(self, name):
        if name == 'Window':
            return self.window
        return lambda *args, **kwargs: Element(name, *args, **kwargs)

    def window(self, title, layout, **kwargs):
        def collect(items):
            for item in items:
                if isinstance(item, list):
                    collect(item)
                elif isinstance(item, Element):
                    if item.kind in {'In', 'Input', 'InputText', 'Checkbox', 'Combo', 'Slider'}:
                        self.elements[item.key] = item
                    collect(item.children)
        collect(layout)
        return self

    def __getitem__(self, key):
        return self.elements[key]

    def read(self):
        event = next(self.events)
        values = {key: element.value for key, element in self.elements.items()}
        values.update(self.edits)
        values[123] = 'unnamed GUI element'
        return event, values

    def close(self):
        pass


class GuiDefaultsTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.directory = Path(self.temp.name)
        self.primary = json.loads(DEFAULTS_FILE.read_text(encoding='utf8'))
        (self.directory / 'default_params.json').write_text(json.dumps(self.primary), encoding='utf8')
        self.user_file = self.directory / 'user_params.json'

    def open_gui(self, batch, edits=None, save=False):
        fake = FakeGUI(edits, save)
        with mock.patch.object(gui_main, 'SCRIPT_DIR', str(self.directory)), \
             mock.patch.object(gui_main, 'sg', fake), \
             mock.patch.object(gui_main, 'saveDefaultParams',
                               side_effect=lambda values: saveDefaultParams(values, self.user_file)):
            gui_main.gui(batch)
        return {key: element.value for key, element in fake.elements.items()}

    def test_batch_and_single_save_and_restore_defaults(self):
        edits = {
            'inDir': 'input folder',
            'proj': 'output folder',
            'prefix': 'before',
            'suffix': 'after',
            'preserve_subdirs': True,
            'aoi': 'custom area.shp',
            'global_egn': True,
            'egn_sampling': 'high',
            'waterfall_window_stride': '17',
        }
        for batch in (False, True):
            initial = self.open_gui(batch)
            for key, value in initial.items():
                self.assertIn(key, self.primary)
                self.assertEqual(value, self.primary[key], key)
        self.open_gui(True, edits, save=True)
        restored = self.open_gui(True)
        for key, value in edits.items():
            self.assertEqual(restored[key], value, key)

        self.open_gui(False, {'inFile': 'recording.DAT'}, save=True)
        batch = self.open_gui(True)
        for key, value in edits.items():
            self.assertEqual(batch[key], value, key)
        single = self.open_gui(False)
        self.assertEqual(single['inFile'], 'recording.DAT')
        self.assertEqual(single['aoi'], 'custom area.shp')
        self.assertEqual(single['proj'], 'output folder')
        self.assertNotIn('123', json.loads(self.user_file.read_text(encoding='utf8')))

    def test_legacy_user_defaults_and_missing_keys(self):
        legacy = {'projDir': os.path.join('old output', 'old project'), 'tempC': '22'}
        self.user_file.write_text(json.dumps(legacy), encoding='utf8')
        values = self.open_gui(True)
        self.assertEqual(values['proj'], 'old output')
        self.assertEqual(values['tempC'], '22')
        self.assertEqual(values['egn_sampling'], self.primary['egn_sampling'])
        self.assertEqual(values['prefix'], self.primary['prefix'])

    def test_invalid_user_json_is_not_overwritten(self):
        self.user_file.write_text('{invalid', encoding='utf8')
        with self.assertRaises(json.JSONDecodeError):
            saveDefaultParams({'tempC': 22}, self.user_file)
        self.assertEqual(self.user_file.read_text(encoding='utf8'), '{invalid')


if __name__ == '__main__':
    unittest.main()
