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
