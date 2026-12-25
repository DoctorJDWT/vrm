"""Exercise recovery against a simulated GDI desktop without changing Windows settings."""
import json
from pathlib import Path
from tempfile import TemporaryDirectory
from types import SimpleNamespace as NS
import unittest
from unittest.mock import patch

import recovery as r


def mode(x=0, width=1920):
    values = dict.fromkeys(r.MODE_FIELDS, 0)
    values.update(Position_x=x, PelsWidth=width, PelsHeight=1080, DisplayFrequency=60, BitsPerPel=32)
    return values


class PhysicalIdentity(unittest.TestCase):
    def setUp(self):
        root = self.enterContext(TemporaryDirectory())
        self.enterContext(patch.object(r, 'PATH', Path(root) / 'desktop.json'))
        self.enterContext(patch.object(r, 'login_recovery'))
        self.enterContext(patch.object(r.win32api, 'EnumDisplayDevices', self.children))
        self.enterContext(patch.object(r.win32api, 'EnumDisplaySettings', self.settings))
        self.saved = [dict(monitor='side', source_key='k2', primary=False, mode=mode(-1080, 1080)),
                      dict(monitor='main', source_key='k1', primary=True, mode=mode())]
        self.keys = {'A': 'k1', 'B': 'k2'}
        self.ids = {'A': 'MAIN', 'B': 'SIDE'}
        self.live = {'A': mode(), 'B': mode(1920)}
        self.primary = 'A'
        self.staged = []
        self.commits = []
        self.activation = 'SIDE'
        self.virtual = []
        self.after = lambda: None
        self.path = r.physical_path()

    def adapters(self):
        return [NS(DeviceName=n, DeviceKey=k, StateFlags=int(n in self.live)) for n, k in self.keys.items()]

    def virtual_groups(self, devices):
        return {'virtual': self.virtual}

    def displays(self):
        return {name: {'Flags': int(name == self.primary)} for name in self.live}

    def children(self, name, index, flags):
        if self.ids.get(name) and index == 0:
            return NS(DeviceID='old', StateFlags=0)
        if self.ids.get(name) and index == 1:
            return NS(DeviceID=self.ids[name], StateFlags=1)
        raise r.pywintypes.error(259, 'EnumDisplayDevices', 'end')

    def settings(self, name, index):
        return NS(**(self.live[name] if index == -1 else mode(width=800)))

    def stage(self, name, value, primary):
        self.staged.append((name, value, primary))

    def commit(self):
        self.commits.append(self.staged)
        for name, value, primary in self.staged:
            if name not in self.live:
                self.ids[name] = self.activation
            self.live[name] = vars(value).copy()
            if primary:
                self.primary = name
        self.staged = []
        self.after()

    def restore(self, retry=False):
        self.path.write_text(json.dumps(dict(displays=self.saved, output='main')), encoding='utf-8')
        (r.restore_physical_displays if retry else r._restore_physical_displays)(self)
        self.assertFalse(self.path.exists())

    def rejected(self):
        with self.assertRaises(r.DisplayTransitionError):
            self.restore()
        self.assertTrue(self.path.exists())
        self.assertEqual(self.staged, [])
        self.assertEqual(self.commits, [])

    def detach_side(self):
        del self.live['B'], self.ids['B']

    def test_ordinary(self):
        self.restore()
        self.assertEqual([(n, p) for n, _, p in self.commits[0]], [('A', True), ('B', False)])
        self.assertEqual(self.live['B']['Position_x'], -1080)

    def test_renamed_and_keys_reused(self):
        self.keys = {'X': 'k2', 'Y': 'k1'}
        self.live = {'X': mode(), 'Y': mode(1920)}
        self.primary = 'X'
        self.ids = {'X': 'MAIN', 'Y': 'SIDE'}
        self.restore()
        self.assertEqual(self.live['Y']['Position_x'], -1080)
        self.assertEqual(self.primary, 'X')

    def test_detached(self):
        self.detach_side()
        self.restore()
        probe, full = self.commits
        self.assertEqual([(n, m.Position_x, m.PelsWidth, p) for n, m, p in probe], [('B', 1920, 800, False)])
        self.assertEqual([n for n, _, _ in full], ['A', 'B'])
        self.assertEqual(self.live['B']['Position_x'], -1080)

    def test_replaced_after_activation(self):
        self.detach_side()
        self.activation = 'replacement'
        with self.assertRaises(r.DisplayTransitionError):
            self.restore()
        self.assertTrue(self.path.exists())
        self.assertEqual(self.primary, 'A')
        self.assertEqual(self.live['A'], mode())
        self.assertEqual(self.staged, [])
        self.assertEqual([[(n, m.PelsWidth, p) for n, m, p in batch] for batch in self.commits],
                         [[('B', 800, False)]])

    def test_replaced_on_same_key(self):
        self.ids['B'] = 'replacement'
        self.rejected()

    def test_active_unidentified(self):
        del self.ids['B']
        self.rejected()

    def test_missing(self):
        self.detach_side()
        del self.keys['B']
        self.rejected()

    def test_virtual_hint(self):
        self.detach_side()
        self.virtual = ['B']
        self.rejected()

    def test_duplicate_identity(self):
        self.ids['B'] = 'main'
        self.rejected()

    def test_duplicate_saved(self):
        self.saved[0]['monitor'] = 'MAIN'
        self.rejected()

    def test_duplicate_detached_target(self):
        self.detach_side()
        self.saved.append(dict(self.saved[0], monitor='third'))
        self.rejected()

    def test_duplicate_hint(self):
        self.detach_side()
        self.keys['C'] = 'K2'
        self.rejected()

    def test_transient_enumeration(self):
        del self.ids['B']

        def reconnect(delay):
            self.assertEqual(self.commits, [])
            self.assertEqual(self.staged, [])
            self.ids['B'] = 'SIDE'

        with patch.object(r.time, 'sleep', side_effect=reconnect) as sleep:
            self.restore(retry=True)
        sleep.assert_called_once()
        self.assertEqual(len(self.commits), 1)

    def test_postcheck_identity(self):
        self.after = lambda: self.ids.update(B='replacement')
        with self.assertRaises(r.DisplayTransitionError):
            self.restore()
        self.assertTrue(self.path.exists())

    def test_postcheck_mode(self):
        self.after = lambda: self.live['B'].update(DisplayFrequency=30)
        with self.assertRaises(r.DisplayTransitionError):
            self.restore()
        self.assertTrue(self.path.exists())
