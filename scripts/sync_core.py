#!/usr/bin/env python3
"""Fetch latest official core; stop if the reviewed wire/options contract changed."""
import argparse, hashlib, io, json, os, pathlib, re, sys, time, urllib.error, urllib.request, zipfile
from http.client import IncompleteRead

ROOT = pathlib.Path(__file__).resolve().parents[1]
API = 'https://api.github.com/repos/Genymobile/scrcpy/releases/'
SOURCES = {
    'Streamer.java': 'device/Streamer.java',
    'DesktopConnection.java': 'device/DesktopConnection.java',
    'ControlMessageReader.java': 'control/ControlMessageReader.java',
    'Options.java': 'Options.java',
}

def fetch(url, limit=4*1024*1024):
    headers = {'User-Agent': 'uficpy-core-builder', 'Accept': 'application/vnd.github+json'}
    if url.startswith('https://api.github.com/') and os.getenv('GH_TOKEN'):
        headers['Authorization'] = 'Bearer ' + os.environ['GH_TOKEN']
    request = urllib.request.Request(url, headers=headers)
    # Only retry idempotent reads on transient failures. Never retry a failed
    # security check, a missing asset or an invalid TLS certificate.
    for attempt in range(3):
        try:
            with urllib.request.urlopen(request, timeout=60) as response:
                data = response.read(limit + 1)
            break
        except urllib.error.HTTPError as exc:
            exc.close()
            if exc.code not in (408, 429, 500, 502, 503, 504) or attempt == 2:
                raise
            reason = f'HTTP {exc.code}'
        except urllib.error.URLError as exc:
            if not isinstance(exc.reason, (TimeoutError, ConnectionError)) or attempt == 2:
                raise
            reason = type(exc.reason).__name__
        except (TimeoutError, ConnectionError, IncompleteRead) as exc:
            if attempt == 2:
                raise
            reason = type(exc).__name__
        delay = 2 ** attempt
        print(f'{reason} fetching {url}; retrying in {delay}s', file=sys.stderr)
        time.sleep(delay)
    if len(data) > limit:
        raise RuntimeError('Download exceeds expected size: ' + url)
    return data

def main():
    parser = argparse.ArgumentParser()
    parser.add_argument('--version', default='latest', help='latest, locked, or exact official version')
    args = parser.parse_args()
    version = args.version
    pinned = json.loads((ROOT/'core-lock.json').read_text())
    if version == 'locked':
        version = pinned['version']
    if version != 'latest' and not re.fullmatch(r'\d+\.\d+(?:\.\d+)?', version):
        raise ValueError('Invalid scrcpy version')
    release = json.loads(fetch(API + ('latest' if version == 'latest' else 'tags/v'+version)))
    tag = release['tag_name']
    if release.get('draft') or release.get('prerelease') or not re.fullmatch(r'v\d+\.\d+(?:\.\d+)?', tag):
        raise RuntimeError('Expected an official stable release')
    if version != 'latest' and tag != 'v'+version:
        raise RuntimeError(f'Expected scrcpy v{version}, got {tag}')
    asset = next((a for a in release['assets'] if a['name'] == 'scrcpy-server-'+tag), None)
    if asset is None:
        raise RuntimeError(f'Missing official scrcpy-server-{tag} asset')
    digest = asset.get('digest') or ''
    if not re.fullmatch(r'sha256:[0-9a-f]{64}', digest):
        raise RuntimeError('Official asset SHA-256 digest is missing; refusing unverified core')
    if tag[1:] == pinned['version'] and digest[7:] != pinned['sha256']:
        raise RuntimeError(f'Official scrcpy {tag} digest differs from core-lock.json; review the changed asset')
    contract = json.loads((ROOT/'scripts/core-contract.json').read_text())
    # An older explicitly requested tag must match its own complete review.
    expected = contract.get('previous_versions', {}).get(version, contract['source_sha256'])
    changed = []
    for name, relative in SOURCES.items():
        source = fetch(f'https://raw.githubusercontent.com/Genymobile/scrcpy/{tag}/server/src/main/java/com/genymobile/scrcpy/{relative}')
        if hashlib.sha256(source).hexdigest() != expected[name]:
            changed.append(name)
    if changed:
        raise RuntimeError(f'scrcpy {tag} requires protocol/options review: '+', '.join(changed)+
                           '. Adapt code/tests and update scripts/core-contract.json; no release was published.')
    expected_url = f'https://github.com/Genymobile/scrcpy/releases/download/{tag}/scrcpy-server-{tag}'
    if asset['browser_download_url'] != expected_url:
        raise RuntimeError('Unexpected official download URL')
    jar = fetch(expected_url)
    if 'sha256:'+hashlib.sha256(jar).hexdigest() != digest:
        raise RuntimeError('Official core checksum mismatch')
    with zipfile.ZipFile(io.BytesIO(jar)) as archive:
        if 'classes.dex' not in archive.namelist() or archive.testzip():
            raise RuntimeError('Invalid Android server JAR')
    lock = {'version': tag[1:], 'sha256': digest[7:], 'source': release['html_url']}
    (ROOT/'scrcpy-server.jar').write_bytes(jar)
    (ROOT/'version.txt').write_text(tag[1:]+'\n')
    (ROOT/'core-lock.json').write_text(json.dumps(lock, indent=2)+'\n')
    print(f'Official scrcpy {tag}: checksum and reviewed source contract verified')

if __name__ == '__main__':
    main()
