#!/usr/bin/env python3
"""Build exact CN CIDRs from gaoyifan/china-operator-ip (stdlib only)."""
import argparse
import hashlib
import ipaddress as ip
import json
import os
from pathlib import Path
import re
import urllib.request

UPSTREAM_REPO = 'gaoyifan/china-operator-ip'
UPSTREAM_BRANCH = 'ip-lists'
USER_AGENT = 'joe-rules/1.0 (+https://github.com/wangpao/joe-rules)'
SHA_RE = re.compile(r'^[0-9a-f]{40}$')
DATE_RE = re.compile(r'^\d{4}-\d{2}-\d{2}$')


def merged(ranges):
    result = []
    for start, end in sorted(ranges):
        if result and start <= result[-1][1] + 1:
            result[-1] = (result[-1][0], max(result[-1][1], end))
        else:
            result.append((start, end))
    return result


def http_get(url, accept=None, timeout=120):
    headers = {'User-Agent': USER_AGENT}
    if accept:
        headers['Accept'] = accept
    token = os.environ.get('GITHUB_TOKEN')
    if token and url.startswith('https://api.github.com/'):
        headers['Authorization'] = f'Bearer {token}'
    request = urllib.request.Request(url, headers=headers)
    with urllib.request.urlopen(request, timeout=timeout) as response:
        return response.read()


def fetch_latest_commit():
    url = f'https://api.github.com/repos/{UPSTREAM_REPO}/commits/{UPSTREAM_BRANCH}'
    payload = json.loads(http_get(url, accept='application/vnd.github+json', timeout=60).decode('utf-8'))
    sha = payload['sha']
    if not SHA_RE.fullmatch(sha):
        raise ValueError(f'Invalid upstream commit SHA: {sha}')
    commit_info = payload['commit']
    raw_date = (commit_info.get('committer') or commit_info.get('author') or {}).get('date', '')
    release_date = raw_date[:10]
    if not DATE_RE.fullmatch(release_date):
        raise ValueError(f'Invalid upstream commit date: {raw_date}')
    return sha, release_date


def parse_cidr_lines(raw_bytes, version):
    ranges = []
    for lineno, line in enumerate(raw_bytes.decode('utf-8').splitlines(), 1):
        text = line.split('#', 1)[0].strip()
        if not text:
            continue
        net = ip.ip_network(text, strict=True)
        if net.version != version:
            raise ValueError(f'Expected IPv{version} network at line {lineno}: {text}')
        if net.prefixlen == 0:
            raise ValueError(f'Default route is forbidden at line {lineno}: {text}')
        ranges.append((int(net.network_address), int(net.broadcast_address)))
    if not ranges:
        raise ValueError(f'No CN IPv{version} records')
    return ranges


def build(ipv4_bytes, ipv6_bytes, revision, release_date):
    if not SHA_RE.fullmatch(revision):
        raise ValueError(f'Invalid upstream revision: {revision}')
    if not DATE_RE.fullmatch(release_date):
        raise ValueError(f'Invalid release date: {release_date}')

    raw_by_version = {4: ipv4_bytes, 6: ipv6_bytes}
    networks = {}
    for version, address in [(4, ip.IPv4Address), (6, ip.IPv6Address)]:
        intervals = merged(parse_cidr_lines(raw_by_version[version], version))
        nets = [net for start, end in intervals
                for net in ip.summarize_address_range(address(start), address(end))]
        # Exact interval equality proves neither extra addresses nor missing addresses.
        reconstructed = merged([(int(n.network_address), int(n.broadcast_address)) for n in nets])
        if reconstructed != intervals:
            raise ValueError('CIDR coverage differs from source')
        if nets != list(ip.collapse_addresses(nets)):
            raise ValueError('CIDRs are not minimally aggregated')
        networks[version] = [str(n) for n in nets]

    v4_sha = hashlib.sha256(ipv4_bytes).hexdigest()
    v6_sha = hashlib.sha256(ipv6_bytes).hexdigest()
    lines = [
        '# Joe CN CIDR — DIRECT fallback',
        f'# Upstream: {UPSTREAM_REPO} @ {revision} ({release_date})',
        '# License: MIT; see LICENSE.',
        f'# Source IPv4: https://raw.githubusercontent.com/{UPSTREAM_REPO}/{revision}/china.txt',
        f'# Source IPv4 SHA256: {v4_sha}',
        f'# Source IPv6: https://raw.githubusercontent.com/{UPSTREAM_REPO}/{revision}/china6.txt',
        f'# Source IPv6 SHA256: {v6_sha}',
        '# Changes: normalized and minimally aggregated into Surge IP-CIDR / IP-CIDR6 rules.',
    ]
    for version in (4, 6):
        lines += ['', f'# ===== IPv{version} ({len(networks[version])}) =====']
        kind = 'IP-CIDR' if version == 4 else 'IP-CIDR6'
        lines += [f'{kind},{net}' for net in networks[version]]
    return '\n'.join(lines) + '\n'


def check(text):
    groups = {4: [], 6: []}
    for line in text.splitlines():
        if not line or line.startswith('#'):
            continue
        kind, value = line.split(',')
        net = ip.ip_network(value, strict=True)
        if kind != {4: 'IP-CIDR', 6: 'IP-CIDR6'}[net.version]:
            raise ValueError('Address family mismatch')
        if net.prefixlen == 0:
            raise ValueError('Default route is forbidden')
        groups[net.version].append(net)
    for nets in groups.values():
        if not nets or nets != list(ip.collapse_addresses(nets)):
            raise ValueError('Empty, overlapping, unsorted or nonminimal CIDRs')
    return {v: sum(n.num_addresses for n in nets) for v, nets in groups.items()}


def main():
    p = argparse.ArgumentParser()
    p.add_argument('command', choices=['check', 'update'])
    p.add_argument('--ipv4', type=Path)
    p.add_argument('--ipv6', type=Path)
    p.add_argument('--revision')
    p.add_argument('--date')
    p.add_argument('--output', type=Path, default=Path(__file__).resolve().parents[1] / 'cn-cidr.list')
    p.add_argument('--allow-large-change', action='store_true')
    args = p.parse_args()

    before = args.output.read_text() if args.output.exists() else None
    if args.command == 'check':
        print(check(before))
        return

    if args.ipv4 or args.ipv6:
        if not (args.ipv4 and args.ipv6 and args.revision and args.date):
            p.error('--ipv4 and --ipv6 require --revision and --date')
        result = build(args.ipv4.read_bytes(), args.ipv6.read_bytes(), args.revision, args.date)
    else:
        revision, release_date = fetch_latest_commit()
        if before and f'# Upstream: {UPSTREAM_REPO} @ {revision} (' in before:
            check(before)
            print('Current upstream revision already present.')
            return
        v4_url = f'https://raw.githubusercontent.com/{UPSTREAM_REPO}/{revision}/china.txt'
        v6_url = f'https://raw.githubusercontent.com/{UPSTREAM_REPO}/{revision}/china6.txt'
        result = build(http_get(v4_url), http_get(v6_url), revision, release_date)

    coverage = check(result)
    if before and not args.allow_large_change:
        old = check(before)
        if any(abs(coverage[v] - old[v]) > old[v] * 0.1 for v in old):
            raise ValueError('Address coverage changed by more than 10%; manual review required')
    args.output.write_text(result)
    print('Validated exact CN coverage:', coverage)


if __name__ == '__main__':
    main()
