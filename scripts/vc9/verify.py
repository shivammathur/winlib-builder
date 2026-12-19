"""Audit an extracted VC9 x64 deps/ directory against a frozen PHP 5 x86 SDK."""
import argparse
import hashlib
import json
import re
import struct
import subprocess
from pathlib import Path


def machine(path):
    """Check PE images and every standard or short-import COFF archive member."""
    suffix = path.suffix.lower()
    if suffix in ('.exe', '.dll', '.t'):
        data = path.read_bytes()
        offset = struct.unpack_from('<I', data, 60)[0]
        if data[:2] != b'MZ' or data[offset:offset+6] != b'PE\0\0\x64\x86':
            raise ValueError(f'Expected AMD64 image in {path}')
        return 1
    if suffix != '.lib':
        return 0
    data = path.read_bytes()
    if not data.startswith(b'!<arch>\n'):
        raise ValueError(f'Invalid library signature in {path}')
    i, count = 8, 0
    while i < len(data):
        name = data[i:i+16].strip()
        size = int(data[i+48:i+58])
        start = i + 60
        if size < 0 or data[i+58:start] != b'`\n' or start + size > len(data):
            raise ValueError(f'Invalid archive member at {i} in {path}')
        if name not in (b'/', b'//'):
            pos = 6 if data[start:start+4] == b'\0\0\xff\xff' else 0
            if size < pos + 2 or struct.unpack_from('<H', data, start+pos)[0] != 0x8664:
                raise ValueError(f'Expected AMD64 object at {i} in {path}')
            count += 1
        i = start + size + size % 2
    if not count:
        raise ValueError(f'No COFF members in {path}')
    return count


def digest(path):
    return hashlib.sha256(path.read_bytes()).hexdigest()


def compare(deps, archive, series):
    sources = json.loads(Path(__file__).with_name('sources.json').read_text())
    spec = sources['sdk' + series.replace('.', '')]
    if digest(archive) != spec['sha256']:
        raise ValueError('Unexpected reference archive, expected ' + spec['url'])
    listing = subprocess.check_output(['7z', 'l', '-ba', '-slt', '-sccUTF-8', archive], encoding='utf-8')
    expected = {}
    for block in re.split(r'\n\s*\n', listing):
        entry = dict(line.split(' = ', 1) for line in block.splitlines() if ' = ' in line)
        name = entry.get('Path', '').replace('\\', '/')
        if name.startswith('deps/') and not entry.get('Attributes', '').startswith('D'):
            expected[name[5:].lower()] = name[5:]
    if not expected:
        raise ValueError('No x86 reference files')
    actual, hashes = {}, {}
    members, images, libraries = 0, 0, 0
    for path in sorted(deps.rglob('*')):
        if not path.is_file():
            continue
        name = path.relative_to(deps).as_posix()
        if name.lower() in actual:
            raise ValueError('Case-insensitive file collision at ' + name)
        actual[name.lower()] = name
        hashes[name] = digest(path)
        count = machine(path)
        if count:
            if path.suffix.lower() == '.lib':
                members += count
                libraries += 1
            else:
                images += 1
    if not libraries or not images:
        raise ValueError('Expected libraries and images in ' + str(deps))
    return {
        'series': series, 'reference': spec, 'reference_paths': len(expected),
        'matched': len(expected.keys() & actual.keys()),
        'missing': sorted(expected[k] for k in expected.keys() - actual.keys()),
        'additional': sorted(actual[k] for k in actual.keys() - expected.keys()),
        'amd64_images': images, 'amd64_libraries': libraries, 'amd64_members': members, 'sha256': hashes
    }


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('series', choices=['5.3', '5.4'])
    parser.add_argument('deps', type=Path)
    parser.add_argument('reference', type=Path)
    parser.add_argument('report', type=Path)
    args = parser.parse_args()
    result = compare(args.deps, args.reference, args.series)
    args.report.write_text(json.dumps(result, indent=2) + '\n')
    print(f"{result['matched']} of {result['reference_paths']} paths, {len(result['additional'])} extra, "
          f"{result['amd64_images']} AMD64 images, {result['amd64_libraries']} libraries, "
          f"{result['amd64_members']} AMD64 members")
