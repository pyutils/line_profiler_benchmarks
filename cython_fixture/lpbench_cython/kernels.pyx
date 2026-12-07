def cy_tight(int n):
    cdef long long total = 0
    cdef int i
    for i in range(n):
        total += i  # bench-hit
    return total


def cy_leaf(int n):
    return n + 1  # bench-hit


def cy_recursive(int n):
    if n:  # bench-hit
        return cy_recursive(n - 1) + 1
    return 0
