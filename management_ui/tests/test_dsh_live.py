import threading
import time
import unittest
from cloud_pc.host_program.dsh_live import DshLiveCache, Conversation


def event(seq, kind, data=None):
    return {'seq': seq, 'type': kind, 'data': data or {}}


class Backend:
    def __init__(self):
        self.calls = []; self.release = threading.Event(); self.fail = False
    def rpc(self, method, body):
        self.calls.append(method)
        self.release.wait(2)
        if self.fail: raise TimeoutError('test timeout')
        if method == 'session.list': return {'items': [{'sessionId': 's', 'running': False}]}
        return {'events': [{'event': event(1, 'assistant/message', {
            'message': {'content': [{'type': 'text', 'text': 'cached reply'}]}})}]}


class CacheTests(unittest.TestCase):
    def setUp(self):
        self.backend = Backend(); self.cache = DshLiveCache(self.backend)
        # Deterministic event injection, without an external DSH service.
        self.cache._start = lambda: None
        self.cache.connected = True
    def tearDown(self):
        self.backend.release.set(); self.cache.close()
    def loaded(self):
        self.backend.release.set()
        deadline = time.monotonic() + 2
        while time.monotonic() < deadline:
            result = self.cache.current('s')
            if result.get('available') and not result.get('loading'): return result
            time.sleep(.005)
        self.fail('cache did not load')
    def test_nonblocking_single_history_and_incremental_events(self):
        started = time.monotonic()
        for _ in range(50): self.assertFalse(self.cache.current('s')['available'])
        self.assertLess(time.monotonic() - started, .2)
        self.assertIn('cached reply', self.loaded()['text'])
        for _ in range(100): self.cache.current('s')
        self.assertEqual(self.backend.calls, ['session.list', 'session.history'])
        self.cache.event({'type': 'session/event', 'sessionId': 's', 'event': event(2, 'turn/start')})
        self.assertTrue(self.cache.current('s')['busy'])
        self.cache.event({'type': 'session/event', 'sessionId': 's', 'event': event(3, 'turn/end')})
        self.assertFalse(self.cache.current('s')['busy'])
    def test_events_during_history_load_are_preserved(self):
        self.cache.current('s')
        self.cache.event({'type': 'session/event', 'sessionId': 's', 'event': event(2, 'turn/start')})
        self.assertTrue(self.loaded()['busy'])
    def test_failure_keeps_old_text(self):
        self.loaded(); self.backend.fail = True
        with self.cache.lock: self.cache.entries['s']['dirty'] = True
        self.cache.current('s')
        deadline = time.monotonic() + 2
        while self.cache.entries['s']['loading'] and time.monotonic() < deadline: time.sleep(.005)
        result = self.cache.current('s')
        self.assertIn('cached reply', result['text']); self.assertTrue(result['stale'])
        self.assertIn('timeout', result['cache_error'])
    def test_duplicate_events_and_partial_replacement(self):
        state = Conversation()
        state.apply(event(1, 'turn/start'))
        state.apply(event(2, 'assistant/chunk', {'chunk': {'type': 'text-delta', 'text': 'hello'}}))
        final = event(3, 'assistant/message', {'message': {'content': [{'type': 'text', 'text': 'hello'}]}})
        state.apply(final); state.apply(final)
        self.assertEqual(state.snapshot()['text'].count('hello'), 1)

    def test_terminal_turn_removes_unfinalized_previews_not_history(self):
        for reason in ('interrupted', 'aborted', 'error', 'complete'):
            with self.subTest(reason=reason):
                state = Conversation()
                state.apply(event(1, 'assistant/message', {'turn': 752, 'step': 1,
                    'message': {'content': [{'type': 'text', 'text': 'saved history'}]}}))
                state.apply(event(2, 'turn/start', {'turn': 753}))
                state.apply(event(3, 'assistant/chunk', {'turn': 753, 'step': 1,
                    'chunk': {'type': 'text-delta', 'text': 'stale wireguard preview'}}))
                state.apply(event(4, 'assistant/chunk', {'turn': 753, 'step': 1,
                    'chunk': {'type': 'block-start', 'index': 1, 'blockType': 'tool-call'}}))
                self.assertIn('stale wireguard preview', state.snapshot()['text'])
                state.apply(event(5, 'step/end', {'turn': 753, 'step': 1}))
                state.apply(event(6, 'turn/end', {'turn': 753, 'reason': {'kind': reason}}))
                result = state.snapshot()
                self.assertFalse(state.partial)
                self.assertFalse(result['busy'])
                self.assertNotIn('stale wireguard preview', result['text'])
                self.assertNotIn('工具 · 执行中', result['text'])
                self.assertIn('saved history', result['text'])

    def test_new_turn_clears_preview_if_previous_end_was_missing(self):
        state = Conversation()
        state.apply(event(1, 'assistant/chunk', {'turn': 1, 'step': 1,
            'chunk': {'type': 'text-delta', 'text': 'old preview'}}))
        state.apply(event(2, 'turn/start', {'turn': 2}))
        state.apply(event(3, 'assistant/chunk', {'turn': 2, 'step': 1,
            'chunk': {'type': 'text-delta', 'text': 'new preview'}}))
        self.assertNotIn('old preview', state.snapshot()['text'])
        self.assertIn('new preview', state.snapshot()['text'])


if __name__ == '__main__': unittest.main()
