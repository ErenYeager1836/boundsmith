// Near-identical twins of must_rewrite.cpp. Each differs in exactly one
// property that makes the span rewrite unsound. MUST NOT rewrite.
#include <cstddef>
#include <cstdio>
#include <cstring>

// 1. External linkage: callers may live in a translation unit boundsmith
//    cannot see, and changing the signature would break them silently.
int exported_sum(const int *values, size_t count)
{
    int total = 0;
    for (size_t i = 0; i < count; ++i) {
        total += values[i];
    }
    return total;
}

// 2. The pointer escapes into another variable, which can then outlive or
//    step outside the bounds the span would carry.
static int escaping(int *values, size_t count)
{
    int *cursor = values;
    int total = 0;
    for (size_t i = 0; i < count; ++i) {
        total += cursor[i];
    }
    return total;
}

// 3. The pointer is passed on to a function that takes a raw pointer.
static void passes_pointer_on(const int *values, size_t count)
{
    if (count > 0) {
        std::printf("%p\n", static_cast<const void *>(values));
    }
}

// 4. The length is used as a value, not only as a bound, so .size() is not a
//    faithful substitute for it.
static int length_as_value(const int *values, size_t count)
{
    std::printf("%zu\n", count);
    return values[0];
}

// 5. Pointer arithmetic on the parameter.
static int arithmetic(const int *values, size_t count)
{
    const int *end = values + count;
    return static_cast<int>(end - values);
}

// 6. Variadic function: boundsmith does not rewrite the signature.
static int variadic(const int *values, size_t count, ...)
{
    return count > 0 ? values[0] : 0;
}

int main()
{
    int data[3] = {1, 2, 3};
    std::printf("%d %d %d %d %d\n", exported_sum(data, 3), escaping(data, 3),
                length_as_value(data, 3), arithmetic(data, 3), variadic(data, 3));
    passes_pointer_on(data, 3);
    return 0;
}
