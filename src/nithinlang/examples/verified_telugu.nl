nithin
lang+ telugu

# NithinLang Truth Layer v1 — Verified Telugu Contracts Demo

cheyyandi safe_div(a, b):
    avasaram b != 0
    haami result * b == a
    tiskonu a / b

cheyyandi non_negative_abs(x):
    avasaram x > -2147483648
    haami result >= 0
    ayithe x < 0:
        tiskonu -x
    tiskonu x

cheyyandi withdraw(balance, amount):
    avasaram balance >= 0 mariyu_kuda amount >= 0 mariyu_kuda amount <= balance
    sthiram balance >= 0
    haami result >= 0 mariyu_kuda result <= balance
    tiskonu balance - amount

raayi("safe_div(20, 4) =", safe_div(20, 4))
raayi("non_negative_abs(-42) =", non_negative_abs(-42))
raayi("withdraw(1000, 350) =", withdraw(1000, 350))

end nithin
