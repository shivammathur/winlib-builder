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
    copy('zconf.h.in', 'zconf.h')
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


def project(path):
    p = Path(path)
    tree = ET.parse(p)
    return [(p.parent / x.get('RelativePath')).resolve() for x in tree.iter('File')
            if x.get('RelativePath', '').lower().endswith('.c')]


def png():
    headers('png.h pngconf.h', INC / 'libpng12')
    sources = [x for x in Path('.').glob('png*.c') if x.stem not in ('pnggccrd', 'pngvcrd', 'pngtest')]
    for suffix in ('', '_debug'):
        name = 'libpng' + suffix
        static('libpng_a' + suffix, objects(name, sources, ['/DPNG_STATIC'], bool(suffix)))
        shared(name, objects(name + '-dll', sources, ['/DPNG_BUILD_DLL'], bool(suffix)), 'zlib_a.lib')
    smoke("""#define PNG_STATIC
#include <libpng12/png.h>
int main(void) {png_structp p=png_create_read_struct(PNG_LIBPNG_VER_STRING,0,0,0);
if(!p) return 1; png_destroy_read_struct(&p,0,0);return png_access_version_number()!=10250;}""",
          'libpng_a.lib zlib_a.lib')


def freetype():
    copy('include/freetype', INC / 'freetype')
    headers('include/ft2build.h')
    for n in ['freetype_a', 'freetype_debug_a']:
        static(n, objects(n, project('builds/win32/vc2008/freetype.vcproj'),
                          ['/Iinclude', '/DFT2_BUILD_LIBRARY', '/D_LIB'], 'debug' in n))
    smoke("""#include <ft2build.h>
#include FT_FREETYPE_H
int main(void) { FT_Library ft; int a,b,c;
if (FT_Init_FreeType(&ft)) return 1;
FT_Library_Version(ft,&a,&b,&c); FT_Done_FreeType(ft); return a!=2||b!=4||c!=10; }""", 'freetype_a.lib')


def xpm():
    headers('include/X11/xpm.h src/simx.h', INC / 'X11')
    static('libXpm_a', objects('xpm', project('windows/vc9/libxpm.vcproj'),
                               ['/Iinclude', '/Iinclude/X11', '/Isrc', '/DFOR_MSW', '/D_WINDOWS']))
    smoke("""#define FOR_MSW
#include <X11/xpm.h>
int main(void) {return XpmLibraryVersion()!=XpmIncludeVersion;}""", 'libXpm_a.lib user32.lib gdi32.lib')


def tidy():
    headers('include/tidy.h include/tidyenum.h include/platform.h include/buffio.h')
    flags = ['/Iinclude', '/DSUPPORT_UTF16_ENCODINGS=1', '/DSUPPORT_ASIAN_ENCODINGS=1',
             '/DSUPPORT_ACCESSIBILITY_CHECKS=1']
    for suffix in ['', '_debug']:
        sources = project('build/msvc9/tidylib.vcproj')
        static('libtidy_a' + suffix, objects('tidy' + suffix, sources, flags, bool(suffix)))
        shared('libtidy' + suffix, objects('tidydll' + suffix, project('build/msvc9/tidydll.vcproj'),
                                           flags + ['/D_USRDLL', '/DTIDYDLL_EXPORTS'], bool(suffix)))
    smoke("""#include <tidy.h>
int main(void) { TidyDoc d=tidyCreate(); if(!d)return 1;tidyRelease(d);return 0; }""", 'libtidy_a.lib')


def mcrypt():
    copy('include/mutils', INC / 'mutils')
    headers('include/mcrypt.h')
    obj = objects('mcrypt', project('win32/vc9/libmcrypt.vcproj'), ['/I.', '/Iinclude', '/Ilib', '/D_USRDLL'])
    static('libmcrypt_a', obj)
    shared('libmcrypt', obj, 'dirent_a.lib', 'ws2_32.lib', 'advapi32.lib')
    smoke("""#include <stdlib.h>
#include <mcrypt.h>
int main(void) { return mcrypt_check_version("2.5.8")==0; }""", 'libmcrypt.lib')


def gnu(lib):
    intl = lib == 'intl'
    root = 'source/gettext-runtime' if intl else 'source'
    if intl:
        h = next(Path(root).rglob('libgnuintl.h'))
        copy(h, INC / 'libintl.h')
    else:
        headers('source/include/iconv.h')
    for suffix in ('', '_debug'):
        for kind in ('static', 'dll'):
            name = 'lib' + lib + ('_a' if kind == 'static' else '') + suffix
            path = 'MSVC9/lib' + lib + '_' + kind
            p = next(Path(path).glob('*.vcproj'))
            conf = next(c for c in ET.parse(p).iter('Configuration') if c.get('Name').lower().startswith('release|'))
            defs = conf.find('Tool[@Name="VCCLCompilerTool"]').get('PreprocessorDefinitions')
            flags = ['/I' + root, '/I' + root + '/lib', '/I' + root + '/include', '/I' + root + '/intl']
            for d in defs.split(';'):
                if not d:
                    continue
                if 'program files' in d.lower():
                    d = d.split('=')[0] + '="."'
                flags.append('/D' + d)
            obj = objects(name, project(p), flags, bool(suffix))
            if kind == 'static':
                static(name, obj)
            else:
                shared(name, obj, *(['libiconv.lib', 'advapi32.lib'] if intl else []))
    if intl:
        smoke("""#include <string.h>
#include <libintl.h>
int main(void) {return strcmp(gettext("hello"),"hello");}""", 'libintl.lib libiconv.lib')
    else:
        smoke("""#include <iconv.h>
int main(void) {iconv_t c=iconv_open("UTF-8","UTF-8");return c==(iconv_t)-1||iconv_close(c);}""", 'libiconv.lib')


def ssl():
    name = Path.cwd().name.split('-')[1]
    run('perl', 'Configure', 'VC-WIN64A', 'no-asm', '--prefix=' + str(WORK / 'deps'))
    run('cmd', '/c', r'ms\do_win64a.bat')
    run('nmake', '/nologo', '/f', r'ms\ntdll.mak')
    copy('inc32/openssl', INC / 'openssl')
    for f in ['libeay32', 'ssleay32']:
        copy('out32dll/' + f + '.lib', LIB / (f + '.lib'))
        dll = BIN / (f + '.dll')
        manifest(Path('out32dll') / dll.name)
        copy('out32dll/' + f + '.dll', dll)
    manifest(Path('out32dll/openssl.exe'))
    copy('out32dll/openssl.exe', BIN / 'openssl.exe')
    copy('apps/openssl.cnf', BIN / 'openssl.cnf')
    smoke("""#include <string.h>
#include <openssl/ssl.h>
int main(void) {return SSL_library_init()!=1 || !strstr(SSLeay_version(0),"VERSION_STRING");}""".replace('VERSION_STRING', name),
          'libeay32.lib ssleay32.lib')
    print(run(BIN / 'openssl.exe', 'version'))


def ssh():
    version = Path.cwd().name.split('-')[1]
    headers('include/libssh2.h include/libssh2_publickey.h include/libssh2_sftp.h', INC / 'libssh2')
    files = [p for p in Path('src').glob('*.c') if p.stem not in ('libgcrypt', 'wincng')]
    for suffix in ('', '_debug'):
        args = ['/Iwin32', '/Iinclude', '/Isrc', '/DLIBSSH2_WIN32', '/DLIBSSH2_OPENSSL', '/DLIBSSH2_HAVE_ZLIB',
                '/DLIBSSH2_LIBRARY']
        obj = objects('ssh' + suffix, files, args, bool(suffix))
        static('libssh2_a' + suffix, obj)
        shared('libssh2' + suffix, obj, 'libeay32.lib', 'ssleay32.lib', 'zlib_a.lib', 'ws2_32.lib',
               'advapi32.lib', 'user32.lib', 'crypt32.lib')
    smoke("""#include <string.h>
#include <libssh2/libssh2.h>
int main(void) { return strcmp(libssh2_version(0),"VERSION_STRING"); }""".replace('VERSION_STRING', version), 'libssh2.lib')


def curl():
    version = Path.cwd().name.split('-')[1]
    run('nmake', '/nologo', '/f', 'Makefile.vc', 'mode=static', 'VC=9', 'MACHINE=x64', 'WITH_SSL=dll',
        'WITH_ZLIB=static', 'WITH_SSH2=static', 'WITH_DEVEL=' + str(WORK / 'deps'), cwd='winbuild')
    for p in Path('include/curl').glob('*.h'):
        copy(p, INC / 'curl' / p.name)
    for p in Path('builds').rglob('*.h'):
        if p.parent.name == 'curl':
            copy(p, INC / 'curl' / p.name)
    copy(next(Path('builds').rglob('libcurl_a.lib')), LIB / 'libcurl_a.lib')
    for p in Path('builds').rglob('curl.exe'):
        manifest(p)
        copy(p, BIN / p.name)
    smoke("""#define CURL_STATICLIB
#include <curl/curl.h>
#include <string.h>
int main(void) {return !strstr(curl_version(),"VERSION_STRING") || !strstr(curl_version(),"libssh2");}""".replace('VERSION_STRING', version),
          'libcurl_a.lib libssh2_a.lib libeay32.lib ssleay32.lib zlib_a.lib ws2_32.lib wldap32.lib crypt32.lib advapi32.lib user32.lib normaliz.lib')


GROUPS = {'base': [('zlib-1.2.7', zlib), ('libbz2-1.0.6', bzip), ('dirent-20080629', dirent), ('libjpeg-8d', jpeg)]}


GROUPS['graphics'] = [('zlib-1.2.7', zlib), ('libpng-1.2.50', png), ('freetype-2.4.10', freetype),
                      ('libxpm-3.5.11', xpm), ('libtidy-20090406', tidy)]
GROUPS['text'] = [('dirent-20080629', dirent), ('libmcrypt-2.5.8', mcrypt),
                  ('libiconv-1.14', lambda: gnu('iconv')), ('gettext-0.17', lambda: gnu('intl'))]
for v, openssl, libssh, libcurl in [('53', '0.9.8zb', '1.4.2', '7.35.0'), ('54', '0.9.8zf', '1.5.0', '7.42.1')]:
    GROUPS['net' + v] = [('zlib-1.2.7', zlib), ('openssl-' + openssl, ssl),
                         ('libssh2-' + libssh, ssh), ('libcurl-' + libcurl, curl)]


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
