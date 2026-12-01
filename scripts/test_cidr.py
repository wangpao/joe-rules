import json
import tempfile
import unittest
from unittest.mock import patch
from urllib.error import HTTPError
from pathlib import Path
from cidr import build, check, main


REV_A = 'a' * 40
REV_B = 'b' * 40


class _FakeResponse:
    def __init__(self, payload: bytes):
        self._payload = payload

    def read(self):
        return self._payload

    def __enter__(self):
        return self

    def __exit__(self, *args):
        return False


class CIDRTests(unittest.TestCase):
    def test_upstream_revision_download_skip_and_failure_preserves_published_data(self):
        v4_a = b'1.0.0.0/24\n'
        v6_a = b'2001:db8::/126\n'
        v4_b = b'1.0.0.0/24\n1.0.1.0/29\n'
        v6_b = b'2001:db8::/126\n'

        with tempfile.TemporaryDirectory() as tmp:
            output = Path(tmp) / 'cn-cidr.list'
            baseline = build(v4_a, v6_a, REV_A, '2026-11-28')
            output.write_text(baseline)
            argv = ['cidr.py', 'update', '--output', str(output)]

            commit_url = 'https://api.github.com/repos/gaoyifan/china-operator-ip/commits/ip-lists'
            v4_url_b = f'https://raw.githubusercontent.com/gaoyifan/china-operator-ip/{REV_B}/china.txt'
            v6_url_b = f'https://raw.githubusercontent.com/gaoyifan/china-operator-ip/{REV_B}/china6.txt'
            downloaded_urls = []

            def respond(request, timeout):
                downloaded_urls.append(request.full_url)
                self.assertEqual(request.get_header('User-agent'),
                                 'joe-rules/1.0 (+https://github.com/wangpao/joe-rules)')
                if request.full_url == commit_url:
                    self.assertEqual(timeout, 60)
                    body = json.dumps({
                        'sha': REV_B,
                        'commit': {'committer': {'date': '2026-11-29T11:06:21Z'}},
                    }).encode('utf-8')
                    return _FakeResponse(body)
                self.assertEqual(timeout, 120)
                if request.full_url == v4_url_b:
                    return _FakeResponse(v4_b)
                if request.full_url == v6_url_b:
                    return _FakeResponse(v6_b)
                raise AssertionError(f'Unexpected URL: {request.full_url}')

            with patch('sys.argv', argv), patch('cidr.urllib.request.urlopen', side_effect=respond):
                main()
                self.assertEqual(downloaded_urls, [commit_url, v4_url_b, v6_url_b])
                self.assertEqual(output.read_text(), build(v4_b, v6_b, REV_B, '2026-11-29'))

                # Same upstream revision: only checks commit SHA and skips downloading list files.
                downloaded_urls.clear()
                main()
                self.assertEqual(downloaded_urls, [commit_url])

            output.write_text(baseline)
            error = HTTPError(commit_url, 403, 'Forbidden', {}, None)
            with patch('sys.argv', argv), patch('cidr.urllib.request.urlopen', side_effect=error):
                with self.assertRaises(HTTPError):
                    main()
            self.assertEqual(output.read_text(), baseline)

    def test_build_merges_adjacent_and_rejects_bad_inputs(self):
        v4 = b'# comment\n1.0.0.0/25\n1.0.0.128/25\n1.0.0.64/26\n'
        v6 = b'2001:db8:0:0::/65\n2001:db8:0:0:8000::/65\n'
        text = build(v4, v6, REV_A, '2026-11-29')
        self.assertEqual(check(text), {4: 256, 6: 2 ** 64})
        self.assertIn('IP-CIDR,1.0.0.0/24', text)
        self.assertIn('IP-CIDR6,2001:db8::/64', text)

        for bad_v4, bad_v6 in [
            (b'0.0.0.0/0\n', v6),
            (b'2001:db8::/64\n', v6),
            (b'1.0.0.1/24\n', v6),
            (b'', v6),
            (v4, b'1.0.0.0/24\n'),
        ]:
            with self.assertRaises(ValueError):
                build(bad_v4, bad_v6, REV_A, '2026-11-29')

    def test_large_coverage_change_guard(self):
        with tempfile.TemporaryDirectory() as tmp:
            v4_a = Path(tmp) / 'v4_a.txt'
            v6_a = Path(tmp) / 'v6_a.txt'
            v4_b = Path(tmp) / 'v4_b.txt'
            v6_b = Path(tmp) / 'v6_b.txt'
            output = Path(tmp) / 'cn-cidr.list'

            v4_a.write_text('1.0.0.0/24\n')
            v6_a.write_text('2001:db8::/64\n')
            v4_b.write_text('1.0.0.0/23\n')
            v6_b.write_text('2001:db8::/64\n')

            output.write_text(build(v4_a.read_bytes(), v6_a.read_bytes(), REV_A, '2026-11-28'))
            base_argv = [
                'cidr.py', 'update',
                '--ipv4', str(v4_b), '--ipv6', str(v6_b),
                '--revision', REV_B, '--date', '2026-11-29',
                '--output', str(output),
            ]
            with patch('sys.argv', base_argv):
                with self.assertRaises(ValueError):
                    main()
            with patch('sys.argv', base_argv + ['--allow-large-change']):
                main()
            self.assertEqual(check(output.read_text())[4], 512)

    def test_reject_bad_output(self):
        for text in ['IP-CIDR,0.0.0.0/0', 'IP-CIDR6,1.0.0.0/24',
                     'IP-CIDR,1.0.0.1/24',
                     'IP-CIDR,1.0.0.0/24\nIP-CIDR,1.0.0.0/25\nIP-CIDR6,2001:db8::/64']:
            with self.assertRaises(ValueError):
                check(text)


if __name__ == '__main__':
    unittest.main()
