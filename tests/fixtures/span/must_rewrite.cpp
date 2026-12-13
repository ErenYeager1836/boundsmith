// Every function here MUST be rewritten by the span pass: internal linkage,
// an adjacent (pointer, length) pair, the pointer only ever subscripted and
// the length only ever compared.
#include <cstddef>
#include <cstdio>

static int sum(const int *values, size_t count)
{
    int total = 0;
    for (size_t i = 0; i < count; ++i) {
        total += values[i];
    }
    return total;
}

static void zero_fill(int *out, size_t count)
{
    for (size_t i = 0; i < count; ++i) {
        out[i] = 0;
    }
}

namespace {
int first_or_zero(const int *values, size_t count)
{
    return count > 0 ? values[0] : 0;
}
}  // namespace

int main()
{
    int data[4] = {1, 2, 3, 4};
    zero_fill(data, 4);
    data[0] = 7;
    std::printf("%d %d\n", sum(data, 4), first_or_zero(data, 4));
    return 0;
}
