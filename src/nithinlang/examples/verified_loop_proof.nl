nithin
lang+ telugu

# NithinLang v3.0.0 — Inductive While-Loop Invariant & Termination Proof Demo

cheyyandi sum_to_n(n):
    avasaram n >= 0 mariyu_kuda n <= 1000
    haami result >= n mariyu_kuda result <= 1000 * n
    i = 0
    total = 0
    varaku i < n:
        sthiram i >= 0 mariyu_kuda i <= n mariyu_kuda total >= i mariyu_kuda total <= 1000 * i
        taggutundi n - i
        i = i + 1
        total = total + i
    tiskonu total

cheyyandi countdown_safe(n):
    avasaram n >= 0
    haami result == 0
    cur = n
    varaku cur > 0:
        sthiram cur >= 0
        taggutundi cur
        cur = cur - 1
    tiskonu cur

raayi("sum_to_n(10) =", sum_to_n(10))
raayi("countdown_safe(5) =", countdown_safe(5))

end nithin
