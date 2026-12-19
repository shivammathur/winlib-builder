"""Build the frozen PHP 5 SDK dependencies with MSVC 9 on an x64 Windows runner."""
import hashlib
import json
import os
from pathlib import Path
import re
import shutil
import struct
import subprocess as sp
import sys
import traceback
import xml.etree.ElementTree as ET

HERE = Path(__file__).resolve().parent
WORK = Path('D:/vc9')
OUT = Path.cwd() / 'out'
INC = WORK / 'deps/include'
LIB = WORK / 'deps/lib'
BIN = WORK / 'deps/bin'
SOURCES = json.loads((HERE / 'sources.json').read_text())
for d in (INC, LIB, BIN):
    d.mkdir(parents=True, exist_ok=True)
os.environ['PATH'] = str(BIN) + os.pathsep + os.environ['PATH']
os.environ['INCLUDE'] = str(INC) + os.pathsep + os.environ['INCLUDE']
os.environ['LIB'] = str(LIB) + os.pathsep + os.environ['LIB']
os.environ['CPU'] = 'AMD64'


def run(*cmd, cwd=None):
    r = sp.run([str(c) for c in cmd], cwd=cwd, stdout=sp.PIPE, stderr=sp.STDOUT)
    log = r.stdout.decode(errors='replace')
    if r.returncode:
        print('Failed:', *cmd[:9], 'exit', r.returncode)
        print('\n'.join([s for s in log.splitlines() if re.search('error |fatal|unresolved|cannot|not found', s, re.I)][:12]))
        print(log[-1800:])
        raise RuntimeError(str(cmd[0]))
    return log


def sha(path):
    return hashlib.sha256(path.read_bytes()).hexdigest()


def unpack(name):
    spec = SOURCES[name]
    source = WORK / name
    source.mkdir(exist_ok=True)
    package = WORK / (name + '.archive')
    run('curl.exe', '-fsSL', '--retry', '3', '--max-time', '360', spec['url'], '-o', package)
    if sha(package) != spec['sha256']:
        raise ValueError('Unexpected source digest for ' + name)
    run('tar.exe', '-xf', package, '--strip-components', '1', '-C', source)
    os.chdir(source)


def copy(src, dest):
    dest = Path(dest)
    dest.parent.mkdir(parents=True, exist_ok=True)
    if Path(src).is_dir():
        shutil.copytree(src, dest, dirs_exist_ok=True)
    else:
        shutil.copyfile(src, dest)


def headers(files, dest=INC):
    for f in files.split():
        copy(f, dest / Path(f).name)


def objects(tag, sources, flags=(), debug=False):
    folder = Path.cwd() / ('obj-' + tag)
    folder.mkdir(exist_ok=True)
    if isinstance(sources, str):
        sources = sources.split()
    if not sources:
        raise ValueError('No input sources')
    for i in range(0, len(sources), 32):
        run('cl', '/c', '/MP4', '/DWIN32', '/D_CRT_SECURE_NO_WARNINGS',
            *(['/MDd', '/Od', '/D_DEBUG'] if debug else ['/MD', '/O2', '/DNDEBUG']),
            '/Z7', '/Fo' + str(folder) + '\\', *flags, *sources[i:i+32])
    result = list(folder.glob('*.obj'))
    if len(result) != len(sources):
        raise ValueError(f'{tag}: {len(result)} objects from {len(sources)} sources')
    return result


def static(name, obj):
    run('lib', '/nologo', '/machine:x64', '/out:' + str(LIB / (name + '.lib')), *obj)


def manifest(path):
    p = Path(str(path) + '.manifest')
    if p.exists():
        run('mt', '-nologo', '-manifest', p, '-outputresource:' + str(path) + (';1' if path.suffix == '.exe' else ';2'))


def shared(name, obj, *args):
    dst = BIN / (name + '.dll')
    run('link', '/nologo', '/DLL', '/machine:x64', '/manifest', '/DEBUG', '/OPT:REF', '/out:' + str(dst),
        '/implib:' + str(LIB / (name + '.lib')), *obj, *args)
    manifest(dst)


def machine(p):
    if p.suffix.lower() in ['.exe', '.dll', '.t']:
        b = p.read_bytes()
        offset = struct.unpack_from('<I', b, 60)[0]
        if b[offset:offset+6] != b'PE\0\0\x64\x86':
            raise ValueError('Not an AMD64 image: ' + str(p))
    elif p.suffix.lower() == '.lib':
        headers = run('dumpbin', '/headers', p).lower()
        if '8664' not in headers or 'machine (x86)' in headers or 'machine : 14c' in headers:
            raise ValueError('Not an AMD64 library: ' + str(p))


def smoke(src, libs, flags=()):
    # Compile from a consumer directory with only the installed headers on the include path.
    d = WORK / 'consumer'
    d.mkdir(exist_ok=True)
    (d / 'test.c').write_text('#if _MSC_VER != 1500 || !defined(_M_X64)\n#error Expected VC9 x64\n#endif\n' + src + '\n')
    run('cl', '/MD', '/DWIN32', *flags, 'test.c', '/link', '/manifest', *libs.split(), cwd=d)
    exe = d / 'test.exe'
    manifest(exe)
    machine(exe)
    print(run(exe, cwd=d).strip())


def zlib():
    headers('zlib.h zconf.h zutil.h')
    files = 'adler32.c compress.c crc32.c deflate.c gzclose.c gzlib.c gzread.c gzwrite.c infback.c inffast.c inflate.c inftrees.c trees.c uncompr.c zutil.c'
    obj = objects('zlib', files)
    static('zlib_a', obj)
    for name, debug in [('zlib', False), ('zlib_debug', True)]:
        shared(name, objects(name + '-dll', files, ['/DZLIB_DLL'], debug), '/def:win32/zlib.def')
    copy(BIN / 'zlib.dll', BIN / 'zlib.dll.t')
    smoke("""#include <string.h>
#include <zlib.h>
int main(void) {
    Byte a[256], b[64]; uLongf n=256, m=64;
    return strcmp(zlibVersion(),"1.2.7") || compress(a,&n,(Byte*)"VC9",4) ||
           uncompress(b,&m,a,n) || m!=4 || memcmp(b,"VC9",4);
}""", 'zlib_a.lib')


def bzip():
    headers('bzlib.h')
    for name, debug in [('libbz2_a', False), ('libbz2_a_debug', True)]:
        static(name, objects(name, 'blocksort.c huffman.c crctable.c randtable.c compress.c decompress.c bzlib.c', debug=debug))
    smoke("""#include <stdio.h>
#include <string.h>
#include <bzlib.h>
int main(void) {
    char a[256], b[64]; unsigned int n=256,m=64;
    return strncmp(BZ2_bzlibVersion(),"1.0.6",5) || BZ2_bzBuffToBuffCompress(a,&n,"VC9",4,1,0,30) ||
           BZ2_bzBuffToBuffDecompress(b,&m,a,n,0,0) || m!=4 || memcmp(b,"VC9",4);
}""", 'libbz2_a.lib')


def dirent():
    headers('src/dirent.h')
    static('dirent_a', objects('dirent', 'src/dirent.c'))
    smoke("""#include <dirent.h>
int main(void) { DIR *d=opendir("."); if (!d || !readdir(d)) return 1; return closedir(d); }""", 'dirent_a.lib')


def jpeg():
    copy('jconfig.vc', 'jconfig.h')
    run('nmake', '/nologo', '/f', 'makefile.vc', 'nodebug=1', 'CPU=AMD64', 'all')
    headers('jconfig.h jerror.h jmorecfg.h jpeglib.h')
    copy('libjpeg_a.lib', LIB / 'libjpeg_a.lib')
    for exe in Path('.').glob('*.exe'):
        manifest(exe)
        copy(exe, BIN / exe.name)
    smoke("""#include <stdio.h>
#include <jpeglib.h>
int main(void) { struct jpeg_error_mgr e; struct jpeg_compress_struct c;
    c.err=jpeg_std_error(&e); jpeg_create_compress(&c); jpeg_destroy_compress(&c); return JPEG_LIB_VERSION!=80; }""", 'libjpeg_a.lib')


GROUPS = {'base': [('zlib-1.2.7', zlib), ('libbz2-1.0.6', bzip), ('dirent-20080629', dirent), ('libjpeg-8d', jpeg)]}


def inventory():
    return {f.relative_to(WORK / 'deps').as_posix(): sha(f) for f in (WORK / 'deps').rglob('*') if f.is_file()}


def main(group):
    smoke('#include <stdio.h>\nint main(void) {printf("MSVC %d x64",_MSC_FULL_VER); return sizeof(void*)!=8;}', '')
    failures = []
    for name, recipe in GROUPS[group]:
        print('::group::' + name, flush=True)
        before = inventory()
        try:
            unpack(name)
            recipe()
            changed = [n for n, h in inventory().items() if h != before.get(n)]
            if not changed:
                raise ValueError('empty package')
            for n in changed:
                machine(WORK / 'deps' / n)
            for n in changed:
                copy(WORK / 'deps' / n, OUT / name / n)
            print('VERIFIED', name, len(changed), flush=True)
        except Exception:
            traceback.print_exc()
            failures.append(name)
        finally:
            print('::endgroup::', flush=True)
    if failures:
        sys.exit('Failed: ' + ', '.join(failures))


if __name__ == '__main__':
    main(sys.argv[1])
