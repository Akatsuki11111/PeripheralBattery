import os
os.environ.setdefault('QT_QPA_PLATFORM', 'offscreen')
from functools import reduce
import operator
from types import SimpleNamespace
import unittest
from unittest.mock import patch

from PySide6.QtCore import QObject, Signal
from PySide6.QtWidgets import QApplication
from dpi_ui import DpiPanel
from models import Device
from razer_dpi import access, exchange, read_state, request, select_stage, supported


STAGES = [[600, 600], [700, 700], [800, 800], [900, 900], [1000, 1000]]
CURRENT = [700, 700]


class Mouse:
    def __init__(self):
        self.current = CURRENT.copy()
        self.stages = [xy.copy() for xy in STAGES]
        self.commands = []
        self.lost_ack = False
        self.ignore_write = False
        self.foreign = False

    def send_feature_report(self, packet):
        self.packet = packet[1:]
        cmd = self.packet[7]
        self.commands.append(cmd)
        if cmd == 5:
            assert self.packet[8] == 0  # volatile current DPI, never a profile write
            if not self.ignore_write:
                self.current = [int.from_bytes(self.packet[9:11], 'big'),
                                int.from_bytes(self.packet[11:13], 'big')]
            if self.lost_ack:
                raise OSError('Acknowledgement lost after write')
        return len(packet)

    def get_feature_report(self, report_id, size):
        data = bytearray(self.packet)
        data[0] = 2
        if data[7] == 0x85:
            data[8:15] = b'\0' + b''.join(n.to_bytes(2, 'big') for n in self.current) + bytes(2)
        if data[7] == 0x86:
            data[8:11] = bytes([1, 2, len(self.stages)])
            for index, xy in enumerate(self.stages):
                start = 11 + index * 7
                data[start:start + 7] = bytes([index + 1]) + b''.join(n.to_bytes(2, 'big') for n in xy) + bytes(2)
        if self.foreign:
            self.foreign = False
            data[6:8] = bytes([7, 0x80])
        data[88] = reduce(operator.xor, data[2:88], 0)
        return b'\0' + data


class DpiTests(unittest.TestCase):
    def setUp(self):
        self.sleep = patch('razer_dpi.time.sleep')
        self.sleep.start()
        self.mouse = Mouse()

    def tearDown(self):
        self.sleep.stop()

    def test_captured_stage_layout_and_current(self):
        self.assertEqual(read_state(self.mouse), {'current': CURRENT, 'stages': STAGES})
        self.assertEqual(request(0x85, 7)[1:9], bytes([0, 0x1f, 0, 0, 0, 7, 4, 0x85]))

    def test_switches_only_current_dpi_and_confirms_readback(self):
        state = select_stage(self.mouse, 0, STAGES)
        self.assertEqual(state, {'current': [600, 600], 'stages': STAGES})
        self.assertEqual(self.mouse.commands.count(5), 1)
        self.assertNotIn(6, self.mouse.commands)

    def test_changed_profile_or_invalid_stage_never_writes(self):
        for index, stages in ((-1, STAGES), (5, STAGES), (True, STAGES), (0, [[500, 500]])):
            with self.subTest(index=index), self.assertRaises(ValueError):
                select_stage(self.mouse, index, stages)
        self.assertNotIn(5, self.mouse.commands)

    def test_already_selected_stage_is_not_written(self):
        select_stage(self.mouse, 1, STAGES)
        self.assertNotIn(5, self.mouse.commands)

    def test_lost_write_ack_uses_readback_without_repeating_write(self):
        self.mouse.lost_ack = True
        self.assertEqual(select_stage(self.mouse, 4, STAGES)['current'], [1000, 1000])
        self.assertEqual(self.mouse.commands.count(5), 1)

    def test_unsuccessful_write_does_not_report_success(self):
        self.mouse.ignore_write = True
        with self.assertRaisesRegex(ValueError, '回读'):
            select_stage(self.mouse, 0, STAGES)

    def test_foreign_reply_is_skipped_and_crc_is_required(self):
        self.mouse.foreign = True
        self.assertEqual(read_state(self.mouse)['current'], CURRENT)
        invalid = bytearray(self.mouse.get_feature_report(0, 91))
        invalid[8] = 0x85
        invalid[89] ^= 1
        with patch.object(self.mouse, 'get_feature_report', return_value=invalid), \
                patch('razer_dpi.time.monotonic', side_effect=[0, 0, 2]):
            with self.assertRaises(TimeoutError):
                exchange(self.mouse, 0x85, 7)

    def test_independent_axes_and_invalid_device_values(self):
        self.mouse.stages[0] = [600, 900]
        stages = [xy.copy() for xy in self.mouse.stages]
        self.assertEqual(select_stage(self.mouse, 0, stages)['current'], [600, 900])
        self.mouse.stages[0][0] = 65535
        with self.assertRaises(ValueError):
            read_state(self.mouse)

    def test_nonwhitelisted_or_ambiguous_identity_cannot_open_hardware(self):
        device = Device('test', 'Razer', 'Viper V3 Pro', vid=0x1532, pid=0xc1, identity='a' * 24)
        self.assertTrue(supported(device))
        self.assertFalse(supported(Device('other', 'Razer', 'Other', vid=0x1532, pid=0xb3)))
        for groups in ([], [{'device': device.to_dict()}, {'device': device.to_dict()}]):
            with patch('inventory.enumerate_groups', return_value=groups), patch('razer_dpi.hid.device') as handle:
                with self.assertRaises(ValueError):
                    access(device.identity)
                handle.assert_not_called()


class Job(QObject):
    finished = Signal(object)

    def __init__(self, request, timeout, parent):
        super().__init__(parent)
        self.request = request

    def start(self):
        pass

    def cancel(self):
        self.finished.emit({'ok': False})


class DpiUiTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.app = QApplication.instance() or QApplication([])

    def setUp(self):
        self.scanner = SimpleNamespace(busy=False, research_active=False)
        device = Device('test', 'Razer', 'Viper V3 Pro', vid=0x1532, pid=0xc1, identity='a' * 24)
        self.panel = DpiPanel(device, self.scanner)
        self.panel.initial_read.stop()
        self.jobs = patch('dpi_ui.WorkerJob', Job)
        self.jobs.start()

    def tearDown(self):
        self.panel.shutdown()
        self.panel.deleteLater()
        self.app.processEvents()
        self.jobs.stop()

    def load(self):
        self.panel.read()
        self.panel.job.finished.emit({'ok': True, 'dpi': {'current': CURRENT, 'stages': STAGES}})

    def test_selected_button_changes_only_after_confirmed_readback(self):
        self.load()
        self.panel.apply(0)
        self.assertTrue(self.scanner.research_active)
        self.assertTrue(self.panel.buttons[1].isChecked())
        self.assertTrue(all(not b.isEnabled() for b in self.panel.buttons))
        self.assertEqual(self.panel.job.request['expected_stages'], STAGES)
        self.panel.job.finished.emit({'ok': True, 'dpi': {'current': [600, 600], 'stages': STAGES}})
        self.assertTrue(self.panel.buttons[0].isChecked())
        self.assertFalse(self.scanner.research_active)

    def test_failure_clears_unverified_dpi_and_release_scanner_on_shutdown(self):
        self.load()
        self.panel.apply(0)
        self.panel.job.finished.emit({'ok': False, 'user_message': '鼠标没有应答'})
        self.assertIsNone(self.panel.state)
        self.assertEqual(self.panel.note.text(), '鼠标没有应答')
        self.panel.read()
        self.panel.shutdown()
        self.assertFalse(self.scanner.research_active)

    def test_scanner_and_dpi_writes_never_overlap(self):
        self.scanner.busy = True
        self.panel.read()
        self.assertIsNone(self.panel.job)


if __name__ == '__main__':
    unittest.main()
