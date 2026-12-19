"""Build the frozen PHP 5 SDK dependencies with MSVC 9 on an x64 Windows runner."""
import hashlib
import json
import os
import re
import shutil
import struct
import subprocess as sp
import sys
import tarfile
import traceback
import xml.etree.ElementTree as ET
from pathlib import Path

from apache import build_apache
from verify import machine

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


def run(*cmd, cwd=None, timeout=600):
    r = sp.run([str(c) for c in cmd], cwd=cwd, stdin=sp.DEVNULL, stdout=sp.PIPE, stderr=sp.STDOUT, timeout=timeout, check=False)
    log = r.stdout.decode(errors='replace')
    if r.returncode:
        print('Failed:', *cmd[:9], 'exit', r.returncode)
        print('\n'.join([s for s in log.splitlines() if re.search('error |fatal|unresolved|cannot|not found', s, re.IGNORECASE)][:12]))
        print(log[-1800:])
        raise RuntimeError(str(cmd[0]))
    return log.replace('\r\n', '\n')


def sha(path):
    return hashlib.sha256(path.read_bytes()).hexdigest()


def unpack(name):
    spec = SOURCES[name]
    source = WORK / name
    source.mkdir(exist_ok=True)
    package = WORK / (name + '.archive')
    if name.startswith('apache-'):
        package = WORK / 'apache-sdk.7z'
    if not package.exists() or sha(package) != spec['sha256']:
        run('curl.exe', '-fsSL', '--retry', '3', '--max-time', '360', spec['url'], '-o', package)
    if sha(package) != spec['sha256']:
        raise ValueError('Unexpected source digest for ' + name)
    print('Extracting', name, flush=True)
    if name.startswith('apache-'):
        sub = 'apache2_' + name.split('.')[1]
        run('7z', 'x', '-y', '-o' + str(source), package, 'deps/include/' + sub + '/*', 'deps/lib/' + sub + '/*.lib')
    elif spec['url'].endswith(('.tar.bz2', '.tar.xz')):
        # bsdtar on the Windows runners can stall on these legacy archives.
        with tarfile.open(package) as archive:
            for member in archive:
                if not member.isfile():
                    continue
                relative = member.name.partition('/')[2]
                path = (source / relative).resolve()
                if not relative or not path.is_relative_to(source.resolve()):
                    raise ValueError('Unsafe archive member ' + member.name)
                path.parent.mkdir(parents=True, exist_ok=True)
                with archive.extractfile(member) as src, path.open('wb') as dst:
                    shutil.copyfileobj(src, dst)
    else:
        run('tar.exe', '-xf', package, '--strip-components', '1', '-C', source)
    print('Preparing', name, flush=True)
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


def objects(tag, sources, flags=(), debug=False, timeout=600):
    folder = Path.cwd() / ('obj-' + tag)
    folder.mkdir(exist_ok=True)
    if isinstance(sources, str):
        sources = sources.split()
    if not sources:
        raise ValueError('No input sources')
    for i in range(0, len(sources), 32):
        print('Compiling', tag, i+1, 'through', min(i+32, len(sources)), flush=True)
        run('cl', '/c', '/MP4', '/DWIN32', '/D_CRT_SECURE_NO_WARNINGS',
            *(['/MDd', '/Od', '/D_DEBUG'] if debug else ['/MD', '/O2', '/DNDEBUG']),
            '/Z7', '/Fo' + str(folder) + '\\', *flags, *sources[i:i+32], timeout=timeout)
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
        shared(name, objects(name + '-dll', sources, ['/DPNG_BUILD_DLL', '/DPNG_NO_MODULEDEF'], bool(suffix)), 'zlib_a.lib')
    smoke("""#define PNG_STATIC
#include <libpng12/png.h>
int main(void) {png_structp p=png_create_read_struct(PNG_LIBPNG_VER_STRING,0,0,0);
if(!p) return 1; png_destroy_read_struct(&p,0,0);return png_access_version_number()!=10250;}""",
          'libpng_a.lib zlib_a.lib')
    smoke("""#define PNG_DLL
#include <libpng12/png.h>
int main(void) {return png_access_version_number()!=10250;}""", 'libpng.lib')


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
    for f in sdk_headers('X11').glob('*.h'):
        if f.name.lower() != 'xpm.h':
            copy(f, INC / 'X11' / f.name)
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
int main(void) { return mcrypt_check_version("2.5.8")==0; }""", 'libmcrypt_a.lib dirent_a.lib advapi32.lib ws2_32.lib')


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
        dll_objects = objects('ssh_dll' + suffix, files, args + ['/D_WINDLL'], bool(suffix))
        shared('libssh2' + suffix, dll_objects, 'libeay32.lib', 'ssleay32.lib', 'zlib_a.lib', 'ws2_32.lib',
               'advapi32.lib', 'user32.lib', 'crypt32.lib')
    smoke("""#include <string.h>
#include <libssh2/libssh2.h>
int main(void) { return strcmp(libssh2_version(0),"VERSION_STRING"); }""".replace('VERSION_STRING', version), 'libssh2.lib')


def curl():
    version = Path.cwd().name.split('-')[1]
    run('nmake', '/nologo', '/f', 'Makefile.vc', 'mode=static', 'VC=9', 'MACHINE=x64', 'WITH_SSL=dll', 'ENABLE_WINSSL=no',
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


def xml():
    os.chdir('win32')
    make = Path('Makefile.msvc')
    make.write_text(make.read_text().replace(' iconv.lib', ' libiconv.lib').replace(' zdll.lib', ' zlib_a.lib'))
    run('cscript', '//nologo', 'configure.js', 'compiler=msvc', 'prefix=' + str(WORK / 'deps'),
        'threads=native', 'iconv=yes', 'zlib=yes', 'vcmanifest=yes')
    run('nmake', '/nologo', 'SOPREFIX=' + str(BIN), 'install')
    for f in Path('bin.msvc').glob('libxml2*.exp'):
        copy(f, LIB / f.name)
    smoke("""#include <libxml/parser.h>
int main(void) {xmlDocPtr doc=xmlReadMemory("<x/>",4,0,0,0);
if (!doc) return 1;xmlFreeDoc(doc);xmlCleanupParser();return LIBXML_VERSION!=20708;}""", 'libxml2.lib')
    smoke("""#define LIBXML_STATIC
#include <libxml/parser.h>
int main(void) {xmlDocPtr doc=xmlReadMemory("<x/>",4,0,0,0);
if (!doc) return 1;xmlFreeDoc(doc);return 0;}""", 'libxml2_a_dll.lib libiconv_a.lib zlib_a.lib ws2_32.lib wsock32.lib')


def xml_debug():
    os.chdir('win32')
    make = Path('Makefile.msvc')
    make.write_text(make.read_text().replace(' iconv.lib', ' libiconv_debug.lib').replace(' zdll.lib', ' zlib_a.lib'))
    run('cscript', '//nologo', 'configure.js', 'compiler=msvc', 'prefix=' + str(WORK / 'debug'),
        'threads=native', 'iconv=yes', 'zlib=yes', 'vcmanifest=yes', 'debug=yes', 'cruntime=/MDd')
    run('nmake', '/nologo', 'XML_SO=libxml2_debug.dll', 'XML_IMP=libxml2_debug.lib',
        'XML_A=libxml2_a_debug.lib', 'XML_A_DLL=libxml2_a_dll_debug.lib',
        r'bin.msvc\libxml2_debug.dll', r'bin.msvc\libxml2_a_debug.lib', r'bin.msvc\libxml2_a_dll_debug.lib')
    for f in Path('bin.msvc').glob('libxml2*debug.*'):
        if f.suffix in ['.dll', '.pdb']:
            copy(f, BIN / f.name)
        elif f.suffix == '.lib':
            copy(f, LIB / f.name)
    for f in ['libxml2_debug.lib', 'libxml2_a_debug.lib', 'libxml2_a_dll_debug.lib']:
        machine(LIB / f)
    machine(BIN / 'libxml2_debug.dll')


def xslt():
    os.chdir('win32')
    make = Path('Makefile.msvc')
    make.write_text(make.read_text().replace(' iconv.lib', ' libiconv.lib').replace(' zlib.lib', ' zlib_a.lib'))
    run('cscript', '//nologo', 'configure.js', 'compiler=msvc', 'prefix=' + str(WORK / 'deps'),
        'include=' + str(INC), 'lib=' + str(LIB), 'crypto=no', 'vcmanifest=yes')
    run('nmake', '/nologo', 'SOPREFIX=' + str(BIN), 'install')
    for name in ['libxslt', 'libexslt']:
        copy(BIN / (name + '.dll'), LIB / (name + '.dll'))
        for ext in ('.exp', '.dll.manifest'):
            f = Path('bin.msvc') / (name + ext)
            if f.exists():
                copy(f, LIB / f.name)
    smoke("""#define LIBXSLT_STATIC
#define LIBEXSLT_STATIC
#include <libxslt/xsltconfig.h>
#include <libxslt/xslt.h>
#include <libexslt/exslt.h>
int main(void) {xsltInit();exsltRegisterAll();xsltCleanupGlobals();return LIBXSLT_VERSION!=10127;}""",
          'libxslt_a.lib libexslt_a.lib libxml2.lib libiconv.lib zlib_a.lib ws2_32.lib wsock32.lib')
    # The bin/ DLLs in PHP's frozen bundles do not export xsltMaxVars.
    # Link the 1.1.27 tool to its matching XSLT libraries, leaving XML dynamic.
    run('cl', '/MD', '/O2', '/DNDEBUG', '/DWIN32', '/D_WINDOWS', '/D_REENTRANT',
        '/DLIBXSLT_STATIC', '/DLIBEXSLT_STATIC', '/I..', '/I../libxslt', '../xsltproc/xsltproc.c',
        '/link', '/manifest', 'libxslt_a.lib', 'libexslt_a.lib', 'libxml2.lib', 'libiconv.lib',
        'zlib_a.lib', 'wsock32.lib', 'ws2_32.lib', 'advapi32.lib')
    manifest(Path('xsltproc.exe'))
    copy('xsltproc.exe', BIN / 'xsltproc.exe')
    if Path('xsltproc.exe.manifest').exists():
        copy('xsltproc.exe.manifest', LIB / 'xsltproc.exe.manifest')
    if re.search(r'lib(exslt|xslt)\.dll', run('dumpbin', '/dependents', BIN / 'xsltproc.exe'), re.IGNORECASE):
        raise ValueError('xsltproc must not import the older XSLT DLLs')
    Path('test.xml').write_text('<x>42</x>')
    Path('test.xsl').write_text(
        '<xsl:stylesheet version="1.0" xmlns:xsl="http://www.w3.org/1999/XSL/Transform">'
        '<xsl:output method="text"/><xsl:template match="/"><xsl:value-of select="x"/>'
        '</xsl:template></xsl:stylesheet>')
    if run(BIN / 'xsltproc.exe', 'test.xsl', 'test.xml').strip() != '42':
        raise ValueError('xsltproc transformation failed')


def pq():
    src = Path.cwd() / 'src'
    os.chdir(src / 'interfaces/libpq')
    os.environ['COPYCMD'] = '/Y'
    make = Path('win32.mak')
    make.write_text(make.read_text().replace('/machine:$(CPU)', '/machine:x64'))
    text = Path('libpqddll.def').read_text().replace('LIBRARY LIBPQD', 'LIBRARY LIBPQ_DEBUG')
    Path('libpq_debugdll.def').write_text(text)
    for name, suffix, conf in [('libpq', '', 'Release'), ('libpq_debug', '_debug', 'Debug')]:
        run('nmake', '/nologo', '/f', 'win32.mak', 'CPU=AMD64', 'ADD_SECLIB=', 'USE_SSL=1',
            'ADD_DEFINES=/DWIN64 /GS', 'OUTFILENAME=libpq' + suffix,
            'SSL_INC=' + str(INC), 'SSL_LIB_PATH=' + str(LIB), *(['DEBUG=1'] if suffix else []))
        for ext, tail in [('.lib', '_a'), ('dll.lib', ''), ('dll.exp', '')]:
            f = Path(conf) / (name + ext)
            if f.exists():
                copy(f, LIB / ('libpq' + tail + suffix + f.suffix))
        copy(Path(conf) / (name + '.dll'), BIN / ('libpq' + suffix + '.dll'))
    for p in [*src.glob('include/*.h'), *Path('.').glob('*.h'), *src.glob('include/libpq/*.h')]:
        copy(p, INC / 'libpq' / p.name)
    smoke("""#include <libpq-fe.h>
int main(void) {PQconninfoOption *c=PQconndefaults();if(!c)return 1;PQconninfoFree(c);return 0;}""",
          'libpq.lib', ['/I' + str(INC / 'libpq')])


def imap():
    run('nmake', '/nologo', '/f', 'makefile.nt', 'c-client')
    os.chdir('c-client')
    make = Path('makefile.nt')
    make.write_text(make.read_text().replace('/MT ', '/MD '))
    run('nmake', '/nologo', '/f', 'makefile.nt')
    copy('cclient.lib', LIB / 'cclient_a.lib')
    for p in Path('.').glob('*.h'):
        copy(p, INC / 'c-client' / p.name)
    # The upstream sample supplies the callbacks required by c-client.
    copy('linkage.c', INC / 'c-client/linkage.c')
    consumer = Path('../src/mailutil/mailutil.c').read_text(encoding='latin-1')
    smoke('#define main mailutil_main\n' + consumer + '''
#undef main
int main(void) {unsigned long len=0; unsigned char *r=rfc822_base64((unsigned char*)"VkM5",4,&len);
return !r || len!=3 || memcmp(r,"VC9",3); }''', 'cclient_a.lib ws2_32.lib winmm.lib advapi32.lib secur32.lib',
          ['/I' + str(INC / 'c-client'), '/D_WIN32_WINNT=0x0400'])


def snmp():
    os.chdir('net-snmp')
    config = Path('win32/net-snmp/net-snmp-config.h')
    text = config.read_text().replace('#define vsnprintf _vsnprintf', '''#include <stdio.h>
#define HAVE_UINTPTR_T 1
#define HAVE_INTPTR_T 1''')
    text = text.replace('/* #undef NETSNMP_USE_OPENSSL */', '#define NETSNMP_USE_OPENSSL 1')
    config.write_text(text)
    # PHP supplies DIR, the Win32 syslog API and a pointer-sized ssize_t.
    root = Path('include/net-snmp')
    types = root / 'types.h'
    types.write_text(types.read_text().replace('#ifndef HAVE_SSIZE_T',
                     '#if defined(_WIN64) && !defined(ssize_t) && !defined(HAVE_SSIZE_T)\ntypedef __int64 ssize_t;\n#elif !defined(HAVE_SSIZE_T) && !defined(ssize_t)'))
    directory = root / 'library/system.h'
    directory.write_text(directory.read_text().replace('#ifndef HAVE_DIRENT_H',
                         '#if !defined(HAVE_DIRENT_H) && !defined(PHP_WIN32)'))
    logging = root / 'library/snmp_logging.h'
    logging.write_text(logging.read_text().replace('#include <syslog.h>',
                       '#ifdef PHP_WIN32\n#include <win32/syslog.h>\n#else\n#include <syslog.h>\n#endif'))
    copy('include/net-snmp', INC / 'net-snmp')
    copy('win32/net-snmp', INC / 'net-snmp')
    os.chdir('win32/libsnmp')
    paths = [Path(l.split('=', 1)[1]).resolve() for l in Path('libsnmp.dsp').read_text().splitlines()
             if l.startswith('SOURCE=') and l.endswith('.c')]
    static('netsnmp', objects('snmp', paths, ['/I.', '/I..', '/I../../snmplib', '/I../..', '/I../../include',
                                              '/D_CONSOLE', '/D_MBCS']))
    smoke("""#include <string.h>
#include <net-snmp/version.h>
int main(void) {return strcmp(netsnmp_get_version(),"5.4.2.1");}""", 'netsnmp.lib')


def ffi():
    text = Path('include/ffi.h.in').read_text()
    for k, v in [('VERSION','3.0.11'), ('TARGET','X86_WIN64'), ('HAVE_LONG_DOUBLE','0'),
                 ('FFI_EXEC_TRAMPOLINE_TABLE','0')]:
        text = text.replace('@' + k + '@', v)
    Path('include/ffi.h').write_text(text)
    Path('include/fficonfig.h').write_text("""#define STDC_HEADERS 1
#define HAVE_STDLIB_H 1
#define HAVE_STRING_H 1
#define HAVE_MEMCPY 1
#define SIZEOF_DOUBLE 8
#define SIZEOF_LONG_DOUBLE 8
#define FFI_HIDDEN
#define VERSION "3.0.11"
""")
    copy('src/x86/ffitarget.h', Path('include/ffitarget.h'))
    headers('include/ffi.h include/fficonfig.h include/ffitarget.h')
    asm = sp.check_output(['cl', '/nologo', '/EP', '/TC', '/Iinclude', 'src/x86/win64.S'])
    Path('win64.asm').write_bytes(asm)
    run('ml64', '/nologo', '/c', 'win64.asm')
    obj = objects('ffi', 'src/prep_cif.c src/types.c src/raw_api.c src/java_raw_api.c src/closures.c src/x86/ffi.c',
                  ['/Iinclude', '/DFFI_BUILDING', '/DFFI_STATIC_BUILD'])
    static('libffi', obj + ['win64.obj'])
    smoke("""#include <ffi.h>
int increment(int x){return x+1;}
int main(void) {ffi_cif cif; ffi_type *a[]={&ffi_type_sint};int x=41;ffi_arg result=0;void *v[]={&x};
if(ffi_prep_cif(&cif,FFI_DEFAULT_ABI,1,&ffi_type_sint,a)!=FFI_OK)return 1;
ffi_call(&cif,FFI_FN(increment),&result,v);return result!=42;}""", 'libffi.lib', ['/DFFI_BUILDING'])


def mpir():
    from collections import defaultdict
    legacy = Path.cwd().name == 'mpir-1.3.1'
    if legacy:
        # This revision expects the public MSVC header and the precomputed
        # 64-bit tables. The SDK header has separate _WIN32 and _WIN64 cases.
        header = sdk_headers('mpir', 'sdk53') / 'mpir.h'
        for dst in ['mpir.h', 'gmp.h']:
            copy(header, dst)
        copy('build.vc9/config.gc', 'config.h')
        copy('mpn/generic/gmp-mparam.h', 'gmp-mparam.h')
        for tool, args in [('fib', ['header', 'table']), ('bases', ['header', 'table']),
                           ('psqr', ['']), ('fac_ui', [''])]:
            gen = 'gen-' + tool
            run('cl', '/MD', '/D_CRT_SECURE_NO_WARNINGS', gen + '.c')
            manifest(Path(gen + '.exe'))
            for mode in args:
                base = {'fib':'fib_table', 'bases':'mp_bases', 'psqr':'perfsqr', 'fac_ui':'fac_ui'}[tool]
                target = Path(base + ('.c' if mode == 'table' else '.h'))
                target.write_text(run(Path.cwd() / (gen + '.exe'), *mode.split(), '64', '0'))
    else:
        run('cmd', '/c', 'prebuild.bat', 'gc', 'x64', cwd='build.vc9')
        cfg = Path('config.h')
        cfg.write_text(cfg.read_text().replace('#  define HAVE_STDINT_H 1', '/* No stdint.h in VC9 */'))
    headers('mpir.h gmp.h config.h gmp-mparam.h', INC / 'mpir')
    dirs = defaultdict(list)
    for source in project('build.vc9/lib_mpir_gc/lib_mpir_gc.vcproj'):
        if legacy and source.parent.name.lower() == 'win32':
            continue
        if legacy and source.parent.name.lower() == 'x64':
            source = Path.cwd() / source.name
        dirs[source.parent].append(source)
    objs = []
    for i, files in enumerate(dirs.values()):
        objs.extend(objects('mpir-' + str(i), files, ['/I.', '/D_LIB', '/DHAVE_CONFIG_H']))
    Path('objects.lst').write_text('\n'.join(str(p) for p in objs))
    run('lib', '/nologo', '/machine:x64', '/out:' + str(LIB / 'mpir_a.lib'), '@objects.lst')
    check = """#include <mpir/mpir.h>
#if __MPIR_VERSION != MAJOR_EXPECTED || __MPIR_VERSION_MINOR != MINOR_EXPECTED || __MPIR_VERSION_PATCHLEVEL != 1
#error Wrong MPIR version
#endif
int main(void) {mpz_t a; int bad; mpz_init_set_ui(a,6); mpz_mul_ui(a,a,7);
bad=mpz_cmp_ui(a,42);mpz_clear(a);return bad || GMP_LIMB_BITS!=64 || sizeof(mp_limb_t)!=8;}"""
    smoke(check.replace('MAJOR_EXPECTED', '1' if legacy else '2').replace('MINOR_EXPECTED', '3' if legacy else '5'),
          'mpir_a.lib')


def icu():
    os.chdir('source')
    # ICU bundles its little-endian data archive. Link that full data set into
    # a data-only DLL, using the aligned COFF representation used by genccode.
    data = Path('data/in/icudt49l.dat').read_bytes()
    if data[2:4] != b'\xda\x27' or data[8] or len(data) < 10000000:
        raise ValueError('Expected full little-endian ICU 49 data')
    symbol = b'icudt49_dat\0'
    header = struct.pack('<HHIIIHH', 0x8664, 1, 0, 60 + len(data), 1, 0, 0)
    section = struct.pack('<8sIIIIIIHHI', b'.rdata', 0, 0, len(data), 60, 0, 0, 0, 0, 0x40500040)
    entry = struct.pack('<IIIhHBBI', 0, 4, 0, 1, 0, 2, 0, 4 + len(symbol))
    Path('icudt49.obj').write_bytes(header + section + data + entry + symbol)
    run('link', '/dll', '/machine:x64', '/noentry', '/export:icudt49_dat,DATA',
        '/out:' + str(BIN / 'icudt49.dll'), '/implib:' + str(LIB / 'icudt.lib'), 'icudt49.obj')
    components = [('common','uc','COMMON'), ('i18n','in','I18N'), ('io','io','IO'),
                  ('layout','le','LAYOUT'), ('layoutex','lx','LAYOUTEX'), ('tools/toolutil','tu','TOOLUTIL')]
    for name in ['LEFontInstance', 'LEGlyphFilter', 'LEGlyphStorage', 'LEInsertionList', 'LELanguages', 'LEScripts', 'LESwaps', 'LETypes', 'LayoutEngine', 'loengine']:
        copy('layout/' + name + '.h', INC / 'layout' / (name + '.h'))
    copy('layoutex/layout', INC / 'layout')
    includes = ['/I' + str(Path(d).resolve()) for d, _, _ in components]
    includes.append('/I' + str(Path.cwd()))
    libs = ['icudt.lib', 'advapi32.lib', 'user32.lib', 'kernel32.lib']
    for sub, short, macro in components:
        folder = Path(sub)
        proj = next(folder.glob('*.vcxproj'))
        files = [folder / node.get('Include') for node in ET.parse(proj).findall('.//{*}ClCompile[@Include]')]
        for h in (folder / 'unicode').glob('*.h'):
            copy(h, INC / 'unicode' / h.name)
        name = 'icu' + short
        flags = includes + ['/EHsc', '/DWIN64', '/DU_ATTRIBUTE_DEPRECATED=', '/DU_' + macro + '_IMPLEMENTATION']
        obj = objects(name, files, flags)
        Path('objects.lst').write_text('\n'.join(str(p) for p in obj))
        dll = BIN / (name + '49.dll')
        run('link', '/nologo', '/dll', '/manifest', '/machine:x64', '/out:' + str(dll),
            '/implib:' + str(LIB / (name + '.lib')), '@objects.lst', *libs)
        manifest(dll)
        libs.append(name + '.lib')
        print('Built', name, flush=True)
    smoke("""#include <unicode/ucol.h>
#include <unicode/uversion.h>
int main(void) {UVersionInfo v; UErrorCode error=U_ZERO_ERROR;
UCollator *c=ucol_open("en_US",&error);u_getVersion(v);
if (!c || U_FAILURE(error)) return 1; ucol_close(c);
return v[0]!=49||v[1]!=1||v[2]!=2;}""", 'icuuc.lib icuin.lib icudt.lib')


def glib():
    for name in ['config.h', 'glib/glibconfig.h', 'gmodule/gmoduleconf.h']:
        copy(name + '.win32', name)
    gen = run('perl', 'gio/data-to-c.pl', 'glib/gconstructor.h', 'gconstructor_code')
    Path('gio/gconstructor_as_data.h').write_text(gen)
    projdir = Path('build/win32/vs9')
    macros = {x.get('Name'): x.get('Value') for x in ET.parse(projdir / 'glib.vsprops').iter('UserMacro')}
    inc = INC / 'glib-2.0'
    flags = ['/I.', '/Iglib', '/Igmodule', '/Igio', '/DHAVE_CONFIG_H', '/D_WIN32_WINNT=0x0600',
             '/DGLIB_VERSION_MIN_REQUIRED=GLIB_VERSION_2_34',
             '/DLIBDIR="/irrelevant/lib"']
    libs = ['libintl.lib', 'libiconv.lib', 'advapi32.lib', 'user32.lib', 'shell32.lib',
            'ole32.lib', 'ws2_32.lib', 'winmm.lib', 'shlwapi.lib', 'uuid.lib']
    for part in ['glib', 'gmodule', 'gthread', 'gobject', 'gio']:
        p = projdir / (part + '.vcproj')
        cfg = next(c for c in ET.parse(p).iter('Configuration') if c.get('Name') == 'Release|x64')
        defs = cfg.find('Tool[@Name="VCCLCompilerTool"]').get('PreprocessorDefinitions')
        opts = ['/D' + item.replace('\\"', '"') for item in defs.split(';') if item]
        if part == 'gthread':
            deffile = Path('gthread/gthread.def')
        else:
            macro = 'GlibGenerate' + part.capitalize() + 'Def' + ('W64' if part in ('glib', 'gmodule') else '')
            args = macros[macro].split('&& cl ')[1].split('>>')[0].split()
            deffile = (projdir / (part + '.def')).resolve()
            args = [a for a in args if not a.startswith('-DG_GNUC_')]
            symbols = sp.check_output(['cl', '/nologo', '/TC', *args], cwd=projdir, stdin=sp.DEVNULL, timeout=45)
            deffile.write_bytes(b'EXPORTS\r\n' + symbols)
        print('Prepared exports', part, deffile.stat().st_size, flush=True)
        obj = objects(part, project(p), flags + opts + ['/Od'], timeout=95)
        if part == 'gobject':
            libs.append('libffi.lib')
        if part == 'gio':
            libs.extend(['zlib_a.lib', 'dnsapi.lib', 'iphlpapi.lib'])
        dll = BIN / (part + '-2.dll')
        implib = part + '-2.0.lib'
        run('link', '/nologo', '/machine:x64', '/manifest', '/dll', '/out:' + str(dll),
            '/implib:' + str(LIB / implib), '/def:' + str(deffile), *obj, *libs)
        manifest(dll)
        libs.append(implib)
        for h in Path(part).glob('*.h'):
            copy(h, inc / part / h.name)
        print('Built', part, flush=True)
    for h in Path('glib/deprecated').glob('*.h'):
        copy(h, inc / 'glib/deprecated' / h.name)
    headers('glib/glib.h glib/glibconfig.h glib/glib-unix.h glib/glib-object.h gmodule/gmodule.h', inc)
    copy('gobject/gobjectnotifyqueue.c', inc / 'gobject/gobjectnotifyqueue.c')
    copy('gio/gschema.dtd', WORK / 'deps/share/glib-2.0/schemas/gschema.dtd')
    copy('glib/glibconfig.h', LIB / 'glib-2.0/include/glibconfig.h')
    smoke("""#include <glib.h>
int main(void) {gchar *s=g_strdup("php");g_free(s);
return sizeof(gsize)!=8 || glib_major_version!=2 || glib_minor_version!=34 || glib_micro_version!=3;}""",
          'glib-2.0.lib', ['/I' + str(inc)])


def enchant():
    # Use the Win64 type in the supplied config.h. config.h.win32 hardcodes a 32-bit ssize_t.
    header = Path('src/enchant.h').read_text()
    prefix = """#if defined(_MSC_VER) && defined(_WIN64) && !defined(ssize_t) && !defined(SSIZE_T_DEFINED)
typedef __int64 ssize_t;
#define SSIZE_T_DEFINED
#endif
"""
    (INC / 'enchant.h').write_text(prefix + header)
    flags = ['/I' + str(INC / 'glib-2.0'), '/Isrc', '/Isrc/ispell', '/Isrc/myspell', '/D_ENCHANT_BUILD=1',
             '/D_WINDOWS', '/D_USRDLL', '/DHUNSPELL_STATIC', '/EHsc', '/FI' + str(Path('src/config.h').resolve())]
    libs = ['glib-2.0.lib', 'gmodule-2.0.lib', 'user32.lib', 'advapi32.lib', 'shell32.lib', 'ole32.lib', 'shlwapi.lib']
    for name in ['libenchant', 'libenchant_ispell', 'libenchant_myspell']:
        p = Path('msvc') / (name + '.vcproj')
        files = [(p.parent / x.get('RelativePath')).resolve() for x in ET.parse(p).iter('File')
                 if x.get('RelativePath', '').lower().endswith(('.c','.cpp'))]
        if name.endswith('myspell'):
            files.extend(Path('src/myspell').glob('*.cxx'))
        shared(name, objects(name, files, flags), *libs)
        if name == 'libenchant':
            libs.append(name + '.lib')
    for name, src in [('enchant', 'enchant-ispell'), ('enchant-lsmod', 'enchant-lsmod')]:
        exe = BIN / (name + '.exe')
        run('cl', '/MD', '/Isrc', '/I' + str(INC / 'glib-2.0'), '/FI' + str(Path('src/config.h').resolve()), '/DVERSION="1.6.0"',
            'tests/' + src + '.c', '/Fe' + str(exe), '/link', '/manifest', *libs)
        manifest(exe)
    smoke("""#include <string.h>
#include <enchant.h>
int main(void) {EnchantBroker *b=enchant_broker_init();if(!b)return 1;enchant_broker_free(b);return strcmp(enchant_get_version(), "1.6.0");}""",
          'libenchant.lib', ['/I' + str(INC / 'glib-2.0')])


def vpx():
    # Portable encoder/decoder source set from the 0.9.2 generic-gnu configure target.
    # Use the Windows thread implementation and VC9's built-in integer types.
    for f in ['vpx_config.h', 'vpx_version.h']:
        copy(HERE / 'vpx' / f, f)
    Path('vpx_config.c').write_text('const char *vpx_codec_build_config(void) {return "VC9 Win64 portable C";}\n')
    for p in Path('vpx').glob('*.h'):
        copy(p, INC / 'vpx' / p.name)
    sources = (HERE / 'vpx/sources.txt').read_text().split()
    static('vpxmt', objects('vpx', sources, ['/I.', '/Ivp8/common', '/Ivp8/decoder', '/Ivp8/encoder',
                                       '/Dinline=__inline', '/D_CRT_NONSTDC_NO_WARNINGS']))
    smoke("""#include <vpx/vpx_encoder.h>
#include <vpx/vp8cx.h>
#include <vpx/vp8dx.h>
int main(void) {
    vpx_codec_enc_cfg_t cfg;
    return vpx_codec_version()!=0x902 || vpx_codec_enc_config_default(&vpx_codec_vp8_cx_algo,&cfg,0) ||
           !vpx_codec_iface_name(&vpx_codec_vp8_dx_algo);
}""", 'vpxmt.lib')


def sasl():
    copy('win32/include/md5global.h', 'include/md5global.h')
    for f in [*Path('include').glob('*.h'), Path('include/makemd5.c')]:
        if f.exists():
            copy(f, INC / 'sasl' / f.name)
    os.chdir('lib')
    files = ('auxprop.c canonusr.c checkpw.c client.c common.c config.c external.c md5.c saslutil.c '
             'server.c seterror.c windlopen.c getsubopt.c ../plugins/plugin_common.c')
    flags = ['/I../win32/include', '/I.', '/I../include', '/I../plugins', '/DNEED_GETOPT', '/DTARGET_WIN_SYSTEM=51',
             '/D_WINDOWS', '/D_MBCS', '/D_USRDLL', '/DLIBSASL_EXPORTS']
    shared('libsasl', objects('sasl', files, flags), 'ws2_32.lib', 'advapi32.lib', 'user32.lib', 'kernel32.lib')
    smoke("""#include <sasl/sasl.h>
int main(void) {int a,b,c; const char *id=0,*v=0;int patch;
sasl_version_info(&id,&v,&a,&b,&c,&patch);return a!=2||b!=1||c!=23;}""", 'libsasl.lib')


def sdk_headers(directory, reference='sdk54'):
    # Recover only the PHP SDK's Windows configuration headers. Never use its x86 objects or libraries.
    ref = SOURCES[reference]
    run('curl.exe', '-fsSL', '--retry', '2', '--max-time', '180', ref['url'], '-o', 'sdk.7z')
    if sha(Path('sdk.7z')) != ref['sha256']:
        raise ValueError('Unexpected SDK digest')
    run('7z', 'x', '-osdk', 'sdk.7z', 'deps/include/' + directory + '/*')
    return Path('sdk/deps/include') / directory


def apache():
    sub = 'apache2_' + Path.cwd().name.split('.')[1]
    headers = Path('deps/include') / sub
    apr = headers / 'apr.h'
    apr.write_text(apr.read_text().replace('#ifdef WIN64', '#if defined(WIN64) || defined(_WIN64)'))
    copy(headers, INC / sub)
    build_apache(Path('deps/lib') / sub, LIB / sub, run, machine)


def firebird():
    # Only MSVC import libraries are needed. Firebird supplies its runtime separately.
    copy(sdk_headers('interbase'), INC / 'interbase')
    for name in ['fbclient', 'ib_util']:
        exports = Path('builds/win32/defs') / (name + '.def')
        # Use name imports from the vendor .def, omitting the three Win32 cdecl aliases.
        public = [line.split()[0] for line in exports.read_text().split('EXPORTS', 1)[1].splitlines()
                  if line.strip() and not line.lstrip().startswith(';') and '=' not in line]
        named = Path(name + '.def')
        named.write_text('LIBRARY ' + name + '.dll\nEXPORTS\n' + '\n'.join(public) + '\n')
        run('lib', '/nologo', '/machine:x64', '/def:' + str(named),
            '/out:' + str(LIB / (name + '_ms.lib')))
    Path('fb.c').write_text("""#include <windows.h>
#include <interbase/ibase.h>
#include <interbase/ib_util.h>
typedef char check_status[sizeof(ISC_STATUS) == 8 && FB_API_VER == 25 ? 1 : -1];
int main(void){char v[1024];isc_get_client_version(v);return !ib_util_malloc(16);}
""")
    run('cl', '/MD', '/DWIN32', 'fb.c', 'fbclient_ms.lib', 'ib_util_ms.lib')
    machine(Path('fb.exe'))
    imports = run('dumpbin', '/imports', 'fb.exe').lower()
    if not all(item in imports for item in ['fbclient.dll', 'ib_util.dll', 'isc_get_client_version', 'ib_util_malloc']):
        raise ValueError('Firebird client import mismatch: ' + imports[:1500])


def ldap():
    include = sdk_headers('openldap')
    # The OpenSSL DLL does not guarantee this optional private notification API.
    # Leave the existing verification failure and return NULL unchanged.
    tls = Path('libraries/libldap/tls.c')
    notify = 'ssl3_send_alert(s,SSL3_AL_WARNING,SSL3_AD_BAD_CERTIFICATE);'
    code = tls.read_text(encoding='latin1')
    if code.count(notify) != 1:
        raise ValueError('Unexpected OpenLDAP TLS source')
    tls.write_text(code.replace(notify, """typedef int (__cdecl *alert_fn)(SSL *, int, int);
            HMODULE dll = GetModuleHandleA("ssleay32.dll");
            alert_fn alert = dll ? (alert_fn)GetProcAddress(dll, "ssl3_send_alert") : NULL;
            if (alert) alert(s,SSL3_AL_WARNING,SSL3_AD_BAD_CERTIFICATE);"""), encoding='latin1')
    for name in ['portable.h', 'lber_types.h', 'ldap_features.h', 'ldap_config.h']:
        s = (include / name).read_text(encoding='latin1')
        s = s.replace('LBER_SOCKET_T int', 'LBER_SOCKET_T __int64').replace('20319', '20342')
        s = s.replace('#define vsnprintf _vsnprintf', '/* VC9 provides vsnprintf */')
        s = s.replace('LDAP_VENDOR_VERSION_PATCH 19', 'LDAP_VENDOR_VERSION_PATCH 42')
        for key in ['HAVE_STDINT_H', 'HAVE_INTTYPES_H']:
            s = s.replace('#define ' + key + ' 1', '#undef ' + key)
        Path('include', name).write_text(s, encoding='latin1')
    for f in include.rglob('*'):
        if f.is_file():
            rel = f.relative_to(include)
            src = Path('include') / rel
            if src.is_file():
                copy(src, INC / 'openldap' / rel)
    flags = ['/Iinclude', '/I' + str(INC / 'sasl'), '/D_CONSOLE', '/DHAVE_CYRUS_SASL',
             '/DHAVE_SASL_SASL_H', '/DHAVE_SASL_VERSION', '/D_WIN32_WINNT=0x0600']
    sources = {'lber': 'bprint debug decode encode io memory nt_err options sockbuf',
               'ldap': 'abandon add addentry bind cancel charray compare controls cyrus delete dnssrv error '
                       'extended filter free getattr getdn getentry getvalues init kbind messages modify modrdn '
                       'open options os-ip passwd print references request result sasl sbind schema search sort '
                       'sortctrl string tls unbind url utf-8 utf-8-conv util-int vlvctrl whoami'}
    for part, stems in sources.items():
        files = [Path('libraries/lib' + part) / (name + '.c') for name in stems.split()]
        for suffix in ['', '_debug']:
            name = 'o' + part + '32_a' + suffix
            static(name, objects(name, files, flags, bool(suffix)))
    smoke("""#include <windows.h>
#include <ldap.h>
int main(void) {LDAPURLDesc *url=0;
if(ldap_url_parse("ldap://localhost/dc=test",&url)) return 1;
ldap_free_urldesc(url);return sizeof(ber_socket_t)!=8;}""",
          'oldap32_a.lib olber32_a.lib libsasl.lib libeay32.lib ssleay32.lib ws2_32.lib advapi32.lib user32.lib',
          ['/I' + str(INC / 'openldap')])


def png_dll():
    # The standalone DLLs in the frozen SDKs predate their 1.2.50 static headers.
    version = Path.cwd().name.split('-')[-1]
    sources = [x for x in Path('.').glob('png*.c') if x.stem not in ('pnggccrd', 'pngvcrd', 'pngtest')]
    for suffix in ('', '_debug'):
        name = 'libpng' + suffix
        flags = ['/DPNG_BUILD_DLL', '/DPNG_NO_MODULEDEF']
        # The older 1.2.29 Windows .def file also exposes the two memory helpers.
        extra = ['/export:png_destroy_struct', '/export:png_destroy_struct_2'] if version == '1.2.29' else []
        shared(name, objects(name, sources, flags, bool(suffix)), 'zlib_a.lib', *extra)
    smoke("""#define PNG_USE_DLL
#include <png.h>
#include <string.h>
int main(void) {return strcmp(png_get_libpng_ver(NULL), "VERSION_STRING");}""".replace('VERSION_STRING', version),
          'libpng.lib', ['/I' + str(Path.cwd())])


def xslt_dll():
    # In both reference SDKs the bin/ pair is older than the 1.1.27 link libraries.
    os.chdir('win32')
    run('cscript', '//nologo', 'configure.js', 'compiler=msvc', 'prefix=' + str(WORK / 'legacy-xslt'),
        'include=' + str(INC), 'lib=' + str(LIB), 'crypto=yes', 'vcmanifest=yes')
    run('nmake', '/nologo', 'libexslt')
    for name in ['libxslt', 'libexslt']:
        f = Path('bin.msvc') / (name + '.dll')
        manifest(f)
        copy(f, BIN / f.name)
    smoke("""#include <windows.h>
int main(void) {
    HMODULE xslt = LoadLibraryA("libxslt.dll"), exslt = LoadLibraryA("libexslt.dll");
    const int *v = xslt ? (const int *)GetProcAddress(xslt, "xsltLibxsltVersion") : NULL;
    return !v || *v!=10123 || !exslt || !GetProcAddress(exslt, "exsltCryptoRegister");
}""", 'kernel32.lib')


GROUPS = {'base': [('zlib-1.2.7', zlib), ('libbz2-1.0.6', bzip), ('dirent-20080629', dirent), ('libjpeg-8d', jpeg)]}
GROUPS['graphics'] = [('zlib-1.2.7', zlib), ('libpng-1.2.50', png), ('freetype-2.4.10', freetype),
                      ('libxpm-3.5.11', xpm), ('libtidy-20090406', tidy)]
GROUPS['text'] = [('dirent-20080629', dirent), ('libmcrypt-2.5.8', mcrypt),
                  ('libiconv-1.14', lambda: gnu('iconv')), ('gettext-0.17', lambda: gnu('intl'))]
for v, openssl, libssh, libcurl in [('53', '0.9.8zb', '1.4.2', '7.35.0'), ('54', '0.9.8zf', '1.5.0', '7.42.1')]:
    GROUPS['net' + v] = [('zlib-1.2.7', zlib), ('openssl-' + openssl, ssl),
                         ('libssh2-' + libssh, ssh), ('libcurl-' + libcurl, curl)]
GROUPS['xmldebug'] = [('zlib-1.2.7', zlib), ('libiconv-1.14', lambda: gnu('iconv')),
                      ('libxml2-2.7.8', xml_debug)]
GROUPS['xml'] = [('zlib-1.2.7', zlib), ('libiconv-1.14', lambda: gnu('iconv')),
                 ('libxml2-2.7.8', xml), ('libxslt-1.1.27', xslt)]
GROUPS['clients'] = [('imap-2007e', imap), ('libffi-3.0.11', ffi)]
GROUPS['snmp'] = [('openssl-0.9.8zf', ssl), ('net-snmp-5.4.2.1', snmp)]
GROUPS['apache'] = [('apache-' + v, apache) for v in ['2.2.11', '2.3.13', '2.4.3']]
GROUPS['firebird'] = [('firebird-2.5.0', firebird)]
GROUPS['pq'] = [('openssl-0.9.8zf', ssl), ('libpq-8.3.6', pq)]
GROUPS['icu'] = [('icu4c-49.1.2', icu)]
GROUPS['mpir53'] = [('mpir-1.3.1', mpir)]
GROUPS['mpir'] = [('mpir-2.5.1', mpir)]
GROUPS['spelling'] = [('zlib-1.2.7', zlib), ('libiconv-1.14', lambda: gnu('iconv')),
                      ('gettext-0.17', lambda: gnu('intl')), ('libffi-3.0.11', ffi),
                      ('glib-2.34.3', glib), ('enchant-1.6.0', enchant)]
GROUPS['vpx'] = [('libvpx-0.9.2', vpx)]
GROUPS['ldap'] = [('cyrus-sasl-2.1.23', sasl), ('openssl-0.9.8zf', ssl), ('openldap-2.3.42', ldap)]
GROUPS['png53'] = [('zlib-1.2.7', zlib), ('libpng-1.4.12', png_dll)]
GROUPS['png54'] = [('zlib-1.2.7', zlib), ('libpng-1.2.29', png_dll)]
GROUPS['xsltdll'] = [('zlib-1.2.7', zlib), ('libiconv-1.14', lambda: gnu('iconv')),
                    ('libxml2-2.7.8', xml), ('libxslt-1.1.23', xslt_dll)]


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
        except (OSError, ValueError, KeyError, RuntimeError, StopIteration, ET.ParseError, sp.SubprocessError, tarfile.TarError):
            traceback.print_exc()
            failures.append(name)
        finally:
            print('::endgroup::', flush=True)
    if failures:
        sys.exit('Failed: ' + ', '.join(failures))


if __name__ == '__main__':
    main(sys.argv[1])
