"""Offline polynomial identities. SymPy is only needed for this check."""
from sympy import expand, symbols


def verify():
    q, *coeff = symbols("q c:6")
    values = symbols("v:6")
    weights = symbols("w:6")

    def term(v):
        return sum(c*x for c, x in zip(coeff, (1, v, q, v*v, v*q, q*q)))

    def project(pairs):
        n, s, s2 = (sum(w*v**i for v, w in pairs) for i in range(3))
        a, b, c, d, e, f = coeff
        return a*n+b*s+d*s2+q*(c*n+e*s+q*f*n)

    pairs = list(zip(values, weights))
    for k in range(len(pairs)+1):
        assert expand(project(pairs)-project(pairs[:k])-project(pairs[k:])) == 0
        assert expand(project(pairs[:k])-sum(w*term(v) for v, w in pairs[:k])) == 0
    # Take v in sorted order, so the difference on every i < j is nonnegative.
    differences = sum(y-x for i, x in enumerate(values) for y in values[i+1:])
    assert expand(differences-sum((2*i+1-len(values))*x for i, x in enumerate(values))) == 0


if __name__ == "__main__":
    verify()
