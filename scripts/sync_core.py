#!/usr/bin/env python3
"""Fetch latest official core; stop if the reviewed wire/options contract changed."""
import argparse, base64, hashlib, io, json, os, pathlib, re, sys, time, urllib.error, urllib.request, zipfile
from http.client import IncompleteRead

ROOT = pathlib.Path(__file__).resolve().parents[1]
API = 'https://api.github.com/repos/Genymobile/scrcpy/releases/'
TRANSIENT_HTTP = (408, 429, 500, 502, 503, 504)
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
            if exc.code not in TRANSIENT_HTTP or attempt == 2:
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

def fetch_source(tag, relative):
    path = 'server/src/main/java/com/genymobile/scrcpy/' + relative
    try:
        return fetch(f'https://raw.githubusercontent.com/Genymobile/scrcpy/{tag}/{path}')
    except urllib.error.HTTPError as exc:
        if exc.code not in TRANSIENT_HTTP:
            raise
        print(f'HTTP {exc.code} reading {relative}; trying GitHub Contents API', file=sys.stderr)
    # Same official repository and tag. The caller checks the decoded bytes
    # against the same reviewed digest regardless of the transport.
    item = json.loads(fetch(f'https://api.github.com/repos/Genymobile/scrcpy/contents/{path}?ref={tag}'))
    if item['type'] != 'file' or item['path'] != path or item['encoding'] != 'base64':
        raise RuntimeError('Unexpected GitHub source response: ' + relative)
    return base64.b64decode(item['content'].replace('\n', ''), validate=True)

def version_key(version):
    major, minor, *patch = version.split('.')
    return int(major), int(minor), int(patch[0]) if patch else 0

def report_review(tag, changed):
    message = f"scrcpy {tag} 待审阅：{', '.join(changed)} 已变化。本次未发布，现有版本不变。"
    print('::warning::' + message)
    if os.getenv('GITHUB_STEP_SUMMARY'):
        with open(os.environ['GITHUB_STEP_SUMMARY'], 'a') as summary:
            print(f'### {message}\n\n请按 `docs/GITHUB_SETUP.md` 核对协议及启动参数后更新审阅记录。', file=summary)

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
        source = fetch_source(tag, relative)
        if hashlib.sha256(source).hexdigest() != expected[name]:
            changed.append(name)
    # Only a newer upstream version can enter review on the daily check.
    # PRs, pushes, manual builds and changes to a known tag still fail.
    pending = (changed and os.getenv('GITHUB_EVENT_NAME') == 'schedule' and version == 'latest'
               and version_key(tag[1:]) > max(version_key(pinned['version']), version_key(contract['reviewed_version'])))
    if changed and not pending:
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
    if pending:
        report_review(tag, changed)
        return
    lock = {'version': tag[1:], 'sha256': digest[7:], 'source': release['html_url']}
    (ROOT/'scrcpy-server.jar').write_bytes(jar)
    (ROOT/'version.txt').write_text(tag[1:]+'\n')
    (ROOT/'core-lock.json').write_text(json.dumps(lock, indent=2)+'\n')
    if os.getenv('GITHUB_OUTPUT'):
        with open(os.environ['GITHUB_OUTPUT'], 'a') as output:
            print('verified=true', file=output)
    print(f'Official scrcpy {tag}: checksum and reviewed source contract verified')

if __name__ == '__main__':
    main()
