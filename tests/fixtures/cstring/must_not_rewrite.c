/* Every pattern in this file MUST NOT be rewritten. Each is a near-identical
 * twin of a case in must_rewrite.c, differing only in the one property that
 * makes the destination's size unknowable or the rewrite unsound.
 *
 * These are false negatives by design. They are pinned by tests because the
 * failure mode they guard against -- emitting a bounded call with the wrong
 * bound -- is worse than not rewriting at all. */
#include <stdio.h>
#include <stdlib.h>
#include <string.h>

struct config {
    char name[32];
    char *dyn;      /* pointer, not an array */
};

/* 1. The destination is a function parameter written as an array. C adjusts
 *    array parameters to pointers, so sizeof(dst) here is the POINTER size,
 *    not 16. libclang still reports a 16-element ConstantArrayType, which is
 *    exactly why this case needs pinning. */
void param_array(char dst[16], const char *src)
{
    strcpy(dst, src);
}

/* 2. A plain pointer parameter: the allocation size is caller-owned. */
void param_pointer(char *dst, const char *src)
{
    strcpy(dst, src);
}

/* 3. A heap pointer. malloc's argument is not tracked by this pass. */
void heap(const char *src)
{
    char *dst = malloc(64);
    if (dst) {
        strcpy(dst, src);
        free(dst);
    }
}

/* 4. A pointer-typed struct member. */
void pointer_member(struct config *cfg, const char *src)
{
    strcpy(cfg->dyn, src);
}

/* 5. A variable-length array: the extent is a runtime value. */
void vla(const char *src, int n)
{
    char buf[n];
    strcpy(buf, src);
    printf("%s\n", buf);
}

/* 6. The return value is used, and the bounded replacement returns int
 *    rather than char *, so the rewrite cannot be textual. */
char *returns_dest(const char *src)
{
    static char buf[16];
    return strcpy(buf, src);
}

/* 7. The result feeds a condition, so the value is live. */
int in_condition(const char *src)
{
    char buf[16];
    if (strcpy(buf, src)[0] == 'x') {
        return 1;
    }
    return 0;
}

/* 8. An array of a non-byte element type: sizeof is not the element count. */
void wide(const char *src)
{
    int buf[16];
    strcpy((char *)buf, src);
}

/* 9. A subscripted destination: boundsmith will not reason about what
 *     element the index selects. */
void subscripted(const char *src)
{
    char table[4][16];
    strcpy(table[1], src);
    printf("%s\n", table[1]);
}

/* 10. An extern array of unspecified length: the extent is fixed in another
 *     translation unit. */
extern char g_incomplete[];

void incomplete(const char *src)
{
    strcpy(g_incomplete, src);
}

/* 11. A cast whose operand is a non-byte array. sizeof(words) is 64, not the
 *     usable character count the programmer intends, so the bound would be
 *     wrong in units even though it is a known number. */
void wide_cast(const char *src)
{
    int words[16];
    strcpy((char *)words, src);
}

/* 12. A byte-pointer cast over a plain pointer is still a plain pointer. */
void cast_over_pointer(char *dst, const char *src)
{
    strcpy((char *)dst, src);
}

/* 13. An unbraced if-body. The call's value is discarded here, but libclang
 *     reports the same IF_STMT parent for a call used as the *condition*, so
 *     boundsmith refuses both rather than risk the second. A conservative
 *     false negative, pinned so it stays conservative on purpose. */
void unbraced_if(const char *src, int flag)
{
    char buf[16];
    if (flag)
        strcpy(buf, src);
    printf("%s\n", buf);
}
