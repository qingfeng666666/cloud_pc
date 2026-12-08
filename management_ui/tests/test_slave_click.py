import unittest
from cloud_pc.management_ui.slave_click import SlaveClick


class SlaveClickTests(unittest.TestCase):
    def test_single_then_double_no_duplicate_connect(self):
        clock = [10.0]
        clicks = SlaveClick(clock=lambda: clock[0])
        self.assertEqual(clicks.click('a'), 'connect')
        clock[0] += .2
        self.assertEqual(clicks.click('a'), 'open')
        clock[0] += .1
        self.assertEqual(clicks.click('a'), 'connect')

    def test_different_rows_expiry_reset(self):
        clock = [10.0]
        clicks = SlaveClick(clock=lambda: clock[0])
        self.assertEqual(clicks.click('a'), 'connect')
        clock[0] += .1
        self.assertEqual(clicks.click('b'), 'connect')
        clock[0] += 1
        self.assertEqual(clicks.click('b'), 'connect')
        clicks.reset()
        self.assertEqual(clicks.click('b'), 'connect')
