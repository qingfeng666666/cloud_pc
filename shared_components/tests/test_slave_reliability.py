import logging
from pathlib import Path
import sys
import tempfile
from types import SimpleNamespace
import unittest
from unittest.mock import patch
sys.path.insert(0,str(Path(__file__).resolve().parents[1]))
from slave import firewall
from slave.main import enable_file_logging

class ReliabilityTests(unittest.TestCase):
    def test_firewall_reads_binary_and_tolerates_non_gbk_output(self):
        responses=[SimpleNamespace(returncode=1,stdout=b'',stderr=b''),
                   SimpleNamespace(returncode=0,stdout='规则已添加'.encode('utf-8'),stderr=b'\x81')]
        with patch.object(firewall.subprocess,'run',side_effect=responses) as run:
            self.assertTrue(firewall._open_port_windows(9527))
            self.assertNotIn('text',run.call_args.kwargs)
            self.assertIn('name=Cloud PC Slave TCP 9527',run.call_args.args[0])

    def test_failure_details_include_stdout_and_exit_code(self):
        responses=[SimpleNamespace(returncode=1,stdout=b'',stderr=b''),
                   SimpleNamespace(returncode=5,stdout=b'access denied error',stderr=b'')]
        with patch.object(firewall.subprocess,'run',side_effect=responses),self.assertLogs('slave.firewall',level='WARNING') as logs:
            self.assertFalse(firewall._open_port_windows(9527))
        self.assertIn('exit_code=5',logs.output[-1]);self.assertIn('access denied',logs.output[-1])

    def test_decoding_never_raises(self):
        self.assertEqual(firewall._decode_output('already text'),'already text')
        self.assertEqual(firewall._decode_output('规则'.encode('utf-16')),'规则')
        self.assertIsInstance(firewall._decode_output(b'\xff\x81\x87\x00'),str)

    def test_log_creates_missing_shared_directory(self):
        with tempfile.TemporaryDirectory() as tmp:
            root=Path(tmp)/'missing'/'shared';before=set(logging.getLogger().handlers)
            try:
                path=enable_file_logging(root)
                self.assertTrue(Path(path).is_file())
            finally:
                for handler in set(logging.getLogger().handlers)-before:
                    logging.getLogger().removeHandler(handler);handler.close()
