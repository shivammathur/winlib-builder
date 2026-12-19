"""Recover the Apache import interfaces from the historical SDK. Never copy object code."""
import re
import struct
from pathlib import Path


def interfaces(library):
    data = library.read_bytes()
    if not data.startswith(b'!<arch>\n'):
        raise ValueError('Invalid import archive')
    records = {}
    dlls = set()
    offset = 8
    while offset < len(data):
        size = int(data[offset+48:offset+58])
        start = offset + 60
        entry = data[start:start+size]
        offset = start + size + size % 2
        if not entry.startswith(b'\0\0\xff\xff'):
            continue
        machine = struct.unpack_from('<H', entry, 6)[0]
        name, dll = entry[20:].decode('ascii').split('\0')[:2]
        if machine != 0x14c or entry[18] >> 2 not in (1, 2) or not re.fullmatch(r'_\w+(@\d+)?', name):
            raise ValueError('Unexpected import type in ' + str(library))
        dlls.add(dll)
        key = name[1:].split('@')[0]
        if key in records or entry[18] & 3 not in (0, 1):
            raise ValueError('Unexpected import ' + name)
        records[key] = ' DATA' if entry[18] & 3 else ''
    if len(dlls) != 1 or not records:
        raise ValueError('Not an import library ' + str(library))
    return dlls.pop(), records


def build_apache(source, destination, run, machine):
    # The imported functions and data come from the web server, not the PHP SDK.
    # MSVC x64 does not use x86's leading underscore or stdcall byte-count suffix.
    destination.mkdir(parents=True, exist_ok=True)
    for file in ['libapr-1', 'libaprutil-1', 'libapriconv-1', 'libhttpd', 'mod_dav']:
        dll, names = interfaces(source / (file + '.lib'))
        definition = Path(file + '.def')
        definition.write_text('LIBRARY ' + dll + '\nEXPORTS\n' +
                              ''.join(symbol + flag + '\n' for symbol, flag in sorted(names.items())))
        run('lib', '/nologo', '/machine:x64', '/def:' + str(definition), '/out:' + str(destination / (file + '.lib')))
    Path('http.c').write_text("""#include <httpd.h>
#include <http_protocol.h>
#include <apr_version.h>
#include <apu_version.h>
typedef char check_sizes[APR_SIZEOF_VOIDP == 8 && sizeof(apr_ssize_t) == 8 ? 1 : -1];
int main(void){return !(ap_get_status_line(200) && apr_version_string() && apu_version_string());}
""")
    run('cl', '/MD', '/DWIN32', '/DWIN64', '/I' + str(source.parent.parent / 'include' / source.name),
        'http.c', '/link', '/libpath:' + str(destination), 'libhttpd.lib', 'libapr-1.lib', 'libaprutil-1.lib')
    machine(Path('http.exe'))
    imports = run('dumpbin', '/imports', 'http.exe').lower()
    if not all(dll in imports for dll in ['libapr-1.dll', 'libaprutil-1.dll', 'libhttpd.dll']):
        raise ValueError('Incorrect Apache imports ' + imports[:1200])
