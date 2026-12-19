"""Assemble partial x64 PHP dependency kits, keeping the two legacy SDK layouts distinct."""
import argparse
import json
import shutil
import subprocess
from pathlib import Path

from verify import compare


def selected(group, package, path):
    # Several recipes need their own prerequisites. Use one authoritative copy.
    for prefixes, owner in [(('dirent-', 'zlib-'), 'base'), (('libiconv-', 'gettext-'), 'text'),
                            (('openssl-',), 'net'), (('libffi-',), 'clients'), (('net-snmp-',), 'snmp')]:
        if package.startswith(prefixes) and not group.startswith(owner):
            return False
    # The x86 kits mix static libraries and command line tools with older DLLs.
    if group == 'xsltdll':
        return package == 'libxslt-1.1.23'
    if package == 'libxslt-1.1.27':
        return path not in ('bin/libxslt.dll', 'bin/libexslt.dll')
    if package == 'libpng-1.2.50':
        return path.startswith(('include/', 'lib/libpng_a'))
    return True


def assemble(inputs, kit, series, reference):
    key = series.replace('.', '')
    groups = ['base', 'text', 'graphics', 'clients', 'xml', 'xmldebug', 'xsltdll', 'icu', 'ldap', 'pq',
              'net' + key, 'png' + key]
    groups += ['mpir53'] if key == '53' else ['mpir', 'vpx']
    groups.extend(['spelling', 'firebird', 'snmp', 'apache'])
    files = {}
    deps = kit / 'deps'
    deps.mkdir(parents=True)
    for group in groups:
        source = inputs / ('vc9-x64-' + group)
        before = len(files)
        for file in sorted(source.rglob('*')):
            if not file.is_file():
                continue
            package, rel = file.relative_to(source).as_posix().split('/', 1)
            if package == 'apache-2.3.13' and series == '5.3':
                continue
            name = rel.lower()
            if not selected(group, package, name):
                continue
            if name in files:
                raise ValueError(f'Case-insensitive collision at {rel} between {files[name]} and {package}')
            files[name] = package
            target = deps / rel
            target.parent.mkdir(parents=True, exist_ok=True)
            shutil.copyfile(file, target)
        if len(files) == before:
            raise ValueError('Missing dependency group ' + group)
    # Preserve the historical singular/plural spelling for each series.
    template = deps / ('templates' if series == '5.3' else 'template')
    template.mkdir()
    shutil.copyfile(deps / 'bin/openssl.cnf', template / 'openssl.cnf')
    report = compare(deps, reference, series)
    report['packages'] = sorted(set(files.values()))
    report['status'] = 'Partial VC9 x64 test kit'
    print(series, report['matched'], 'matching paths out of', report['reference_paths'],
          'and', len(report['additional']), 'additional files')
    (kit / 'inventory.json').write_text(json.dumps(report, indent=2) + '\n')


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('series', choices=['53', '54'])
    args = parser.parse_args()
    sources = json.loads(Path(__file__).with_name('sources.json').read_text())
    url = sources['sdk' + args.series]['url']
    archive = Path(url.split('/')[-1])
    if not archive.exists():
        subprocess.run(['curl', '-fsSL', '--retry', '3', '--max-time', '180', '-o', archive, url], check=True)
    assemble(Path('inputs'), Path('kit'), '5.' + args.series[1], archive)
