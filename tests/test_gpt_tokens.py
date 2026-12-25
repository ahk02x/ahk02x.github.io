import json
import os
import shutil
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / 'tools'))
import gpt_tokens as gt  # noqa: E402


def usage(total, cached=0, out=0):
    return {'input_tokens': total - out, 'cached_input_tokens': cached, 'output_tokens': out,
            'reasoning_output_tokens': 0, 'total_tokens': total}


def event(ts, total, last):
    """One token_count line as Codex writes it: the running total, and the call that just ended."""
    return json.dumps({'timestamp': ts, 'type': 'event_msg', 'payload': {'type': 'token_count', 'info': {
        'total_token_usage': usage(total), 'last_token_usage': None if last is None else usage(last)}}})


def compress(path):
    """Compress a rollout the way Codex does; returns False where this machine has no zstd at all."""
    try:
        from compression import zstd
        Path(str(path) + '.zst').write_bytes(zstd.compress(path.read_bytes()))
    except ImportError:
        if not shutil.which('zstd'): return False
        subprocess.run(['zstd', '-q', str(path), '-o', str(path) + '.zst'], check=True)
    path.unlink()
    return True


class GptTokens(unittest.TestCase):
    def setUp(self):
        self.dir = Path(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, self.dir, True)
        self.live = self.dir / 'live'; self.arch = self.dir / 'archive'
        self.live.mkdir(); self.arch.mkdir()
        self.out = self.dir / 'gpt_tokens.json'

    def rollout(self, root, sid, lines, day='2026-12-01'):
        p = root / f'rollout-{day}T10-00-00-{sid}.jsonl'
        p.write_text('\n'.join(lines) + '\n')
        return p

    def count(self):
        return gt.count([str(self.live), str(self.arch)])

    def test_plain_session_counts_its_running_total(self):
        self.rollout(self.live, 'aaaa', [event('2026-12-01T15:00:00Z', 100, 100), event('2026-12-01T15:05:00Z', 250, 150)])
        out, bad = self.count()
        self.assertEqual((out['total_tokens'], out['sessions'], bad), (250, 1, 0))
        self.assertEqual(out['by_day'], {'2026-12-01': 250})

    def test_compressed_session_is_counted(self):
        p = self.rollout(self.live, 'bbbb', [event('2026-12-01T15:00:00Z', 400, 400)])
        if not compress(p): self.skipTest('no zstd on this machine')
        self.rollout(self.live, 'cccc', [event('2026-12-01T16:00:00Z', 50, 50)])
        out, bad = self.count()
        self.assertEqual((out['total_tokens'], out['sessions'], bad), (450, 2, 0))

    def test_forked_thread_counts_only_its_own_calls(self):
        # the parent used 1,000; the fork starts from that total and makes two calls of its own
        self.rollout(self.live, 'parent', [event('2026-12-01T15:00:00Z', 1000, 1000)])
        self.rollout(self.live, 'fork', [event('2026-12-01T15:10:00Z', 1070, 70), event('2026-12-01T15:20:00Z', 1100, 30)])
        out, _ = self.count()
        self.assertEqual(out['total_tokens'], 1100)

    def test_first_count_without_a_last_call_is_not_treated_as_inherited(self):
        self.rollout(self.live, 'old', [event('2026-12-01T15:00:00Z', 300, None)])
        self.assertEqual(self.count()[0]['total_tokens'], 300)

    def test_same_session_in_two_roots_counts_once_and_the_longer_copy_wins(self):
        self.rollout(self.arch, 'dddd', [event('2026-12-01T15:00:00Z', 100, 100)])
        self.rollout(self.live, 'dddd', [event('2026-12-01T15:00:00Z', 100, 100), event('2026-12-01T15:30:00Z', 180, 80)])
        out, _ = self.count()
        self.assertEqual((out['total_tokens'], out['sessions']), (180, 1))

    def test_each_call_lands_on_its_own_toronto_day(self):
        # 03:30Z is still the evening before in Toronto
        self.rollout(self.live, 'eeee', [event('2026-12-02T03:30:00Z', 100, 100), event('2026-12-02T15:00:00Z', 160, 60)])
        out, _ = self.count()
        self.assertEqual(out['by_day'], {'2026-12-01': 100, '2026-12-02': 60})
        self.assertEqual((out['first'], out['last']), ('2026-12-01', '2026-12-02'))

    def test_a_total_that_fell_is_not_written(self):
        self.out.write_text(json.dumps({'total_tokens': 999}))
        self.rollout(self.live, 'ffff', [event('2026-12-01T15:00:00Z', 100, 100)])
        self.assertEqual(gt.main([str(self.live)], str(self.out)), 1)
        self.assertEqual(json.loads(self.out.read_text()), {'total_tokens': 999})

    def test_a_real_drop_can_be_forced(self):
        self.out.write_text(json.dumps({'total_tokens': 999}))
        self.rollout(self.live, 'gggg', [event('2026-12-01T15:00:00Z', 100, 100)])
        os.environ['GPT_TOKENS_ALLOW_DROP'] = '1'
        self.addCleanup(os.environ.pop, 'GPT_TOKENS_ALLOW_DROP', None)
        self.assertEqual(gt.main([str(self.live)], str(self.out)), 0)
        self.assertEqual(json.loads(self.out.read_text())['total_tokens'], 100)

    def test_a_missing_root_is_not_an_error(self):
        out, bad = gt.count([str(self.dir / 'nowhere')])
        self.assertEqual((out['total_tokens'], out['sessions'], out['first'], bad), (0, 0, None, 0))

    def test_a_truncated_compressed_file_keeps_what_was_read_and_is_reported(self):
        p = self.rollout(self.live, 'hhhh', [event('2026-12-01T15:00:00Z', 100, 100)] * 400)
        if not compress(p): self.skipTest('no zstd on this machine')
        z = Path(str(p) + '.zst'); z.write_bytes(z.read_bytes()[:-20])
        self.rollout(self.live, 'iiii', [event('2026-12-01T16:00:00Z', 50, 50)])
        out, bad = self.count()
        self.assertEqual(bad, 1)
        self.assertGreaterEqual(out['total_tokens'], 50)


if __name__ == '__main__':
    unittest.main()
