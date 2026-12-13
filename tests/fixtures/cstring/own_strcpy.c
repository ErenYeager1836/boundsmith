/* A project that ships its own strcpy must not have its calls rewritten to
 * the libc bounds contract. MUST NOT rewrite. */
#include <stddef.h>

char *strcpy(char *dst, const char *src);

char *strcpy(char *dst, const char *src)
{
    char *out = dst;
    while ((*dst++ = *src++) != '\0') {
    }
    return out;
}

void use(const char *src)
{
    char buf[16];
    strcpy(buf, src);
}
