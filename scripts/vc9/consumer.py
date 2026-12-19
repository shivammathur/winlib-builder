"""Compile PHP against only the staged VC9 x64 packages and execute extension checks."""
from pathlib import Path
import os
import re
import sys

from build import WORK, run, copy, unpack, machine


def test(version):
    series = '5.' + version[-1]
    for group in ['base', 'graphics', 'text', 'net' + version[-2:]] + (['vpx'] if series == '5.4' else []):
        root = Path.cwd() / 'inputs' / group
        for package in sorted(root.iterdir()):
            if package.name.startswith('zlib-') and group != 'base':
                continue
            print('Staging', package.name)
            copy(package, WORK / 'deps')
    for name in ['sdk', 'builder', version]:
        unpack(name)
    sdk = WORK / 'sdk/bin'
    os.environ['BISON_SIMPLE'] = str(sdk / 'bison.simple')
    os.environ['PATH'] = str(sdk) + os.pathsep + os.environ['PATH']
    run('pwsh', '-NoProfile', '-File', WORK / 'builder/scripts/backports/prepare-legacy.ps1', '-Series', series)
    run('cmd', '/d', '/c', 'buildconf.bat')
    options = ['--disable-all', '--enable-cli', '--disable-cgi', '--disable-zts', '--enable-zlib',
               '--with-bz2', '--with-php-build=' + str(WORK / 'deps'), '--with-curl=shared',
               '--with-openssl=shared', '--with-gd=shared', '--with-iconv', '--with-mcrypt', '--with-gettext=shared']
    print(run('cscript', '//nologo', 'configure.js', *options)[-5300:])
    make = Path('Makefile')
    text = make.read_text()
    # VC9's command line length is exceeded by PHP's full list of core objects.
    text = re.sub(r'(?m)^\t@\$\(CC\) ([^\n]+ /link [^\n]+)$',
                  lambda m: '\t@$(LD) @<<\n' + m[1].replace(' /link ', ' ') + '\n<<', text)
    # Older PHP curl probes omit the transitive libraries of a static cURL.
    text = re.sub(r'(?m)^(LIBS_CURL\s*=.*)$', r'\1 libssh2_a.lib crypt32.lib advapi32.lib user32.lib normaliz.lib ws2_32.lib', text)
    # libXpm on Win64 uses its own simx.h types instead of a Unix X11 ABI.
    text = re.sub(r'(?m)^(CFLAGS_GD\s*=.*)$', r'\1 /DFOR_MSW', text)
    make.write_text(text)
    run('nmake', '/nologo')
    exe = Path('x64/Release/php.exe').resolve()
    machine(exe)
    machine(exe.parent / 'php5.dll')
    print('Checked AMD64 PE headers for the CLI and core')
    modules = [p for p in sorted(exe.parent.glob('php_*.dll')) if p.stem != 'php_test']
    for module in modules:
        machine(module)
    script = Path('check.php')
    script.write_text("""<?php
// PHP 5 uses sizeof(long) for PHP_INT_SIZE. Windows uses LLP64.
echo PHP_VERSION, " integer bytes ", PHP_INT_SIZE, PHP_EOL;
foreach (array('zlib','bz2','gd','openssl','curl','iconv','gettext','mcrypt') as $name) {
    if (!extension_loaded($name)) {echo "Missing $name", PHP_EOL; exit(1);}
}
$v = curl_version();
echo $v['version'], " ", $v['ssl_version'], " ", OPENSSL_VERSION_TEXT, PHP_EOL;
$checks = array(
    'version' => PHP_VERSION === 'PATCH_VERSION' && PHP_INT_SIZE == 4,
    'curl' => $v['version'] === 'CURL_VERSION' && curl_init(),
    'openssl' => strpos(OPENSSL_VERSION_TEXT, 'EXPECTED_SSL') !== false && strlen(openssl_random_pseudo_bytes(8)) === 8,
    'zlib' => gzuncompress(gzcompress('VC9')) === 'VC9',
    'bz2' => bzdecompress(bzcompress('VC9')) === 'VC9',
    'iconv' => iconv('UTF-8', 'UTF-16LE', 'A') === "A\\x00",
    'gettext' => gettext('VC9') === 'VC9',
    'mcrypt' => in_array('rijndael-128', mcrypt_list_algorithms()),
    'png' => imagepng(imagecreatetruecolor(4,4), 'test.png') && imagecreatefrompng('test.png'),
    'jpeg' => imagejpeg(imagecreatetruecolor(4,4), 'test.jpg') && imagecreatefromjpeg('test.jpg')
);
$failed = false;
foreach ($checks as $name => $ok) {
    if (!$ok) {echo "Failed check ", $name, PHP_EOL; $failed = true;}
}
if ($failed) exit(2);
echo 'PASS ', implode(' ',get_loaded_extensions()), PHP_EOL;
""".replace('PATCH_VERSION', {'5.3':'5.3.29','5.4':'5.4.45'}[series])
       .replace('CURL_VERSION', {'5.3':'7.35.0','5.4':'7.42.1'}[series])
       .replace('EXPECTED_SSL', '0.9.8zb' if series == '5.3' else '0.9.8zf'))
    flags = [a for p in modules for a in ['-d', 'extension=' + p.name]]
    result = run(exe, '-n', '-d', 'extension_dir=' + str(exe.parent), *flags, script)
    print(result)
    if 'PASS ' not in result or 'Warning:' in result:
        sys.exit('PHP consumer check failed')


if __name__ == '__main__':
    test(sys.argv[1])
