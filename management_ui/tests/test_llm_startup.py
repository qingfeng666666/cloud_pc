import unittest
import threading
import time
from unittest.mock import patch, MagicMock

from cloud_pc.host_program.llm_backends import OpenCodeBackend
from cloud_pc.host_program.llm_service import LLMService


class StartupTests(unittest.TestCase):
    def test_provider_menu_does_not_start_services(self):
        dsh, opencode = MagicMock(), MagicMock()
        service = LLMService(backends={'dsh': dsh, 'opencode': opencode}, state_path=':memory:')
        try:
            service.dispatch('providers', {})
            dsh.ensure_ready.assert_not_called()
            dsh.sessions.assert_not_called()
            opencode.ensure_ready.assert_not_called()
            opencode.sessions.assert_not_called()
            self.assertEqual(service.list_threads, {})
        finally: service.close()

    def test_click_checks_selected_service_even_with_fresh_cached_list(self):
        for selected in ('dsh', 'opencode'):
            with self.subTest(selected=selected):
                dsh, opencode = MagicMock(), MagicMock()
                ready = threading.Event()
                chosen = {'dsh': dsh, 'opencode': opencode}[selected]
                other = opencode if selected == 'dsh' else dsh
                chosen.ensure_ready.side_effect = ready.set
                service = LLMService(backends={'dsh': dsh, 'opencode': opencode}, state_path=':memory:')
                service.list_cache[selected] = {'updated': time.time(), 'pages': {
                    '': {'sessions': [{'id': 'saved', 'title': 'saved'}], 'next_cursor': None}}}
                try:
                    result = service.dispatch('sessions', {'provider': selected})
                    self.assertEqual(result['sessions'][0]['id'], 'saved')
                    self.assertTrue(ready.wait(1))
                    chosen.ensure_ready.assert_called_once()
                    chosen.sessions.assert_not_called()
                    other.ensure_ready.assert_not_called()
                    other.sessions.assert_not_called()
                finally: service.close()

    def backend(self):
        return OpenCodeBackend({'url': 'http://127.0.0.1:4096',
                                'start_command': ['opencode', 'serve', '--port', '4096']})

    def test_existing_service_not_started(self):
        with patch('socket.create_connection'), patch('subprocess.Popen') as launch:
            self.backend().ensure_ready()
            launch.assert_not_called()

    def test_missing_service_started_once(self):
        with patch('socket.create_connection', side_effect=[ConnectionRefusedError(), MagicMock(), MagicMock()]), \
                patch('subprocess.Popen') as launch:
            backend = self.backend()
            backend.ensure_ready()
            backend.ensure_ready()
            self.assertEqual(launch.call_count, 1)

    def test_other_network_failure_does_not_launch(self):
        with patch('socket.create_connection', side_effect=TimeoutError()), patch('subprocess.Popen') as launch:
            with self.assertRaises(TimeoutError): self.backend().ensure_ready()
            launch.assert_not_called()
