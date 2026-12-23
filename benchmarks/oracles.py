"""Small exhaustive reference calculations run on the grading host, never in the solver."""
from itertools import permutations, product
from math import gcd


def separated(word):
    return all(a != b for a, b in zip(word, word[1:]))


def balanced():
    return sum(s.count("A") == 2 and separated(s) for s in product("ABCD", repeat=4))


def parity():
    return sum(n for n in range(1, 121) if sum(map(int, str(n))) % 2
               and sum(n % k == 0 for k in (3, 5, 7)) == 1)


def paths():
    return sum(s[0] != "C" and separated(s) for s in set(permutations("AABBCC")))


def digits():
    return sum(a < b and a * b % 6 == 0 and (a + b) % 5 != 0
               for a, b in (divmod(n, 10) for n in range(10, 100)))


def transitions():
    state = 2
    for event in "ABACAB":
        state = {"A": 3 * state + 1, "B": state - 4, "C": state // 2}[event]
    return state


def composite():
    result = 0
    for s in set(permutations("AAABBCCD")):
        if not separated(s) or s.index("B") > s.index("C"):
            continue
        if sum(c in "AD" for c in s[:4]) != 2:
            continue
        if sum(i * (" ABCD".index(c)) for i, c in enumerate(s, 1)) % 7:
            continue
        inversions = sum(c > d for i, c in enumerate(s) for d in s[i + 1:])
        prefixes = sum(s[:i].count("A") > s[:i].count("B") for i in range(1, len(s) + 1))
        result += (inversions + 1) * (prefixes + 1)
    return result


def sieve():
    result = 0
    for n in range(1, 501):
        if gcd(n, 210) != 1:
            continue
        m = n**2 + 3*n + 7
        digits = []
        while m:
            m, d = divmod(m, 7)
            digits.insert(0, d)
        if sum(digits) % 4 == 1:
            r = int("".join(map(str, digits[1:] + digits[:1])), 7)
            if r % 5 in (1, 4):
                result += r % 97
    return result


INTEGER = {f.__name__: f for f in (balanced, parity, paths, digits, transitions, composite, sieve)}
