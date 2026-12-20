nithin
lang+ english

# NithinLang Truth Layer v1 — Deliberate Bug & Counterexample Demo

def unsafe_div(a, b):
    # Missing `requires b != 0` — Z3 catches division by zero!
    return a / b

def broken_discount(price, discount):
    requires price >= 0
    requires discount >= 0
    # Missing `requires discount <= price` — Z3 finds counterexample!
    ensures result >= 0
    return price - discount

print("unsafe_div(10, 2) =", unsafe_div(10, 2))
print("broken_discount(100, 20) =", broken_discount(100, 20))

end nithin
