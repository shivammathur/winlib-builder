#include <iconv.h>
#include <errno.h>
#include <stdio.h>
#include <string.h>

static int convert(const char *to, const char *from, const char *input,
                   size_t input_len, const char *expected, size_t expected_len)
{
    iconv_t cd = iconv_open(to, from);
    char output[64];
    char *in = (char *)input;
    char *out = output;
    size_t inleft = input_len;
    size_t outleft = sizeof(output);
    size_t result;
    if (cd == (iconv_t)-1) return 1;
    result = iconv(cd, &in, &inleft, &out, &outleft);
    if (iconv_close(cd) != 0 || result == (size_t)-1 || inleft != 0 ||
        sizeof(output) - outleft != expected_len ||
        memcmp(output, expected, expected_len) != 0) return 1;
    printf("PASS %s -> %s (%u bytes)\n", from, to, (unsigned)expected_len);
    return 0;
}

static int error_case(const char *input, size_t len, size_t capacity, int error)
{
    iconv_t cd = iconv_open("UTF-16LE", "UTF-8");
    char output[16];
    char *in = (char *)input;
    char *out = output;
    size_t result;
    int actual_errno;
    if (cd == (iconv_t)-1) return 1;
    errno = 0;
    result = iconv(cd, &in, &len, &out, &capacity);
    actual_errno = errno;
    if (iconv_close(cd) != 0 || result != (size_t)-1 || actual_errno != error) return 1;
    printf("PASS errno %d\n", error);
    return 0;
}

int main(void)
{
    int failures = 0;
    if (_libiconv_version != _LIBICONV_VERSION) return 1;
    failures += convert("CP936", "UTF-8", "\xe4\xb8\xad\xe6\x96\x87", 6, "\xd6\xd0\xce\xc4", 4);
    failures += convert("UTF-8", "CP936", "\xd6\xd0\xce\xc4", 4, "\xe4\xb8\xad\xe6\x96\x87", 6);
    failures += convert("CP1252", "UTF-8", "\xe2\x82\xac", 3, "\x80", 1);
    failures += convert("UTF-8", "CP1252", "\x80", 1, "\xe2\x82\xac", 3);
    failures += convert("UTF-16LE", "UTF-8", "\xf0\x9f\x98\x80", 4, "\x3d\xd8\x00\xde", 4);
    failures += convert("UTF-8", "UTF-16LE", "\x3d\xd8\x00\xde", 4, "\xf0\x9f\x98\x80", 4);
    failures += error_case("\xff", 1, 16, EILSEQ);
    failures += error_case("\xe4\xb8", 2, 16, EINVAL);
    failures += error_case("A", 1, 1, E2BIG);
    printf("libiconv %x: %d failures\n", _libiconv_version, failures);
    return failures != 0;
}
