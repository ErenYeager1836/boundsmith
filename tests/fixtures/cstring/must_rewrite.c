/* Every pattern in this file MUST be rewritten by the cstring pass.
 * The destination of each call is a fixed-extent byte array whose size is
 * recoverable from the AST, and every call's return value is discarded. */
#include <stdio.h>
#include <string.h>

struct config {
    char name[32];
    char host[64];
};

/* local array, known extent */
void local_copy(const char *src)
{
    char buf[16];
    strcpy(buf, src);
    printf("%s\n", buf);
}

/* member access through a pointer, known extent */
void member_copy(struct config *cfg, const char *src)
{
    strcpy(cfg->name, src);
}

/* member access through a value, known extent */
void value_member_copy(const char *src)
{
    struct config cfg;
    strcpy(cfg.host, src);
    printf("%s\n", cfg.host);
}

/* concatenation onto a known-extent array */
void concat(const char *src)
{
    char buf[24] = "prefix:";
    strcat(buf, src);
    printf("%s\n", buf);
}

/* formatted print into a known-extent array */
void format(const char *src, int id)
{
    char buf[48];
    sprintf(buf, "%s-%d", src, id);
    printf("%s\n", buf);
}

/* a file-scope array also has a known extent */
static char g_label[20];

void global_copy(const char *src)
{
    strcpy(g_label, src);
}

/* A cast to a byte pointer does not change which object is designated, nor
 * its size in bytes, so it can be looked through. The cast is preserved in
 * the rewrite and sizeof is spelled on the operand -- sizeof((char *)raw)
 * would be the pointer size. */
void cast_dest(const char *src)
{
    unsigned char raw[40];
    strcpy((char *)raw, src);
    printf("%s\n", (char *)raw);
}

void cast_dest_sprintf(const char *src, int id)
{
    unsigned char raw[40];
    sprintf((char *)raw, "%s-%d", src, id);
    printf("%s\n", (char *)raw);
}

/* A switch case, a default label and a goto label are all statement
 * positions: the call's result is discarded there just as it is in a braced
 * block. MUST rewrite. */
void in_switch(int which, const char *src)
{
    char buf[36];
    switch (which) {
        case 1:
            strcpy(buf, src);
            break;
        default:
            strcpy(buf, "fallback");
            break;
    }
    printf("%s\n", buf);
}

void after_label(const char *src)
{
    char buf[36];
    goto target;
target:
    strcpy(buf, src);
    printf("%s\n", buf);
}
