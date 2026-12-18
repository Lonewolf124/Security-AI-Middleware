"""
Synthetic value generators for the benchmark datasets.

Everything here is made up. Numbers that have checksums (Aadhaar, card
numbers) are generated with valid checksums, because the pipeline's format
rules only fire on checksum-valid numbers and the benchmark should test the
realistic case. The checksum code is written independently of hide_seek so a
bug in one cannot hide a bug in the other.
"""

import string

# ---------------------------------------------------------------- checksums

_D = [
    [0, 1, 2, 3, 4, 5, 6, 7, 8, 9], [1, 2, 3, 4, 0, 6, 7, 8, 9, 5],
    [2, 3, 4, 0, 1, 7, 8, 9, 5, 6], [3, 4, 0, 1, 2, 8, 9, 5, 6, 7],
    [4, 0, 1, 2, 3, 9, 5, 6, 7, 8], [5, 9, 8, 7, 6, 0, 4, 3, 2, 1],
    [6, 5, 9, 8, 7, 1, 0, 4, 3, 2], [7, 6, 5, 9, 8, 2, 1, 0, 4, 3],
    [8, 7, 6, 5, 9, 3, 2, 1, 0, 4], [9, 8, 7, 6, 5, 4, 3, 2, 1, 0],
]
_P = [
    [0, 1, 2, 3, 4, 5, 6, 7, 8, 9], [1, 5, 7, 6, 2, 8, 3, 0, 9, 4],
    [5, 8, 0, 3, 7, 9, 6, 1, 4, 2], [8, 9, 1, 6, 0, 4, 3, 5, 2, 7],
    [9, 4, 5, 3, 1, 2, 6, 8, 7, 0], [4, 2, 8, 6, 5, 7, 3, 9, 0, 1],
    [2, 7, 9, 3, 8, 0, 6, 4, 1, 5], [7, 0, 4, 6, 9, 1, 3, 2, 5, 8],
]
_INV = [0, 4, 3, 2, 1, 5, 6, 7, 8, 9]


def verhoeff_check_digit(digits):
    c = 0
    for i, ch in enumerate(reversed(digits)):
        c = _D[c][_P[(i + 1) % 8][int(ch)]]
    return str(_INV[c])


def verhoeff_valid(number):
    c = 0
    for i, ch in enumerate(reversed(number)):
        c = _D[c][_P[i % 8][int(ch)]]
    return c == 0


def luhn_check_digit(digits):
    total = 0
    for i, ch in enumerate(reversed(digits)):
        d = int(ch)
        if i % 2 == 0:
            d *= 2
            if d > 9:
                d -= 9
        total += d
    return str((10 - total % 10) % 10)


def luhn_valid(number):
    total = 0
    for i, ch in enumerate(reversed(number)):
        d = int(ch)
        if i % 2 == 1:
            d *= 2
            if d > 9:
                d -= 9
        total += d
    return total % 10 == 0


# ---------------------------------------------------------------- word pools

FIRST = [
    "Rahul", "Priya", "Arjun", "Neha", "Vikram", "Ananya", "Rohan", "Kavya",
    "Aditya", "Meera", "Siddharth", "Isha", "Karan", "Divya", "Manish",
    "Pooja", "Sanjay", "Lakshmi", "Nikhil", "Sneha", "Amit", "Deepa",
    "Harsh", "Swati", "Varun", "Tanvi", "Rajesh", "Sunita", "Imran", "Farah",
    "Gurpreet", "Jasmine", "Emily", "Daniel", "Sophia", "Marcus", "Olivia",
    "Liam", "Chloe", "Ethan", "Grace", "Lucas", "Hannah", "Omar", "Leila",
    "Mateo", "Elena", "Wei", "Mei", "Yusuf",
]
LAST = [
    "Sharma", "Mehta", "Nair", "Iyer", "Reddy", "Kapoor", "Verma", "Gupta",
    "Joshi", "Patel", "Singh", "Chopra", "Bose", "Menon", "Pillai", "Desai",
    "Kulkarni", "Banerjee", "Rao", "Malhotra", "Khan", "Sethi", "Bhatt",
    "Agarwal", "Thomas", "Walker", "Nguyen", "Carter", "Hughes", "Foster",
    "Morales", "Fischer", "Bennett", "Okafor", "Haddad", "Rossi", "Tanaka",
    "Lindqvist", "Dubois", "Novak",
]
COMPANY_DOMAINS = [
    "finbridge.in", "kestrelworks.com", "orbitlogix.io", "mapleleaf.co.in",
    "bluequill.org", "tandemlabs.in", "northgate.example", "zenithpay.in",
]
FREE_DOMAINS = ["gmail.com", "outlook.com", "yahoo.co.in", "proton.me"]
STREETS = [
    "MG Road", "Park Street", "Residency Road", "Linking Road", "Brigade Road",
    "Station Road", "Gandhi Nagar", "Nehru Place", "Lake View Road",
    "Church Street",
]
BUILDINGS = [
    "Shanti Residency", "Green Park Apartments", "Sunrise Towers",
    "Lotus Heights", "Orchid Villa", "Palm Court",
]
CITIES = [
    ("Pune", "411001"), ("Mumbai", "400053"), ("Bengaluru", "560001"),
    ("Hyderabad", "500081"), ("Chennai", "600020"), ("Kolkata", "700019"),
    ("Delhi", "110016"), ("Jaipur", "302001"), ("Ahmedabad", "380009"),
]
STATE_CODES = ["MH", "KA", "DL", "TN", "TS", "WB", "RJ", "GJ", "UP", "KL"]
UPI_HANDLES = ["okaxis", "ybl", "paytm", "oksbi", "okhdfcbank"]
PW_WORDS = ["Winter", "Falcon", "Maple", "Cobalt", "Tiger", "Harbor", "Quartz",
            "Lantern", "Monsoon", "Saffron"]
MONTHS = ["January", "February", "March", "April", "May", "June", "July",
          "August", "September", "October", "November", "December"]

ALNUM = string.ascii_letters + string.digits
UPPER_DIGITS = string.ascii_uppercase + string.digits


# ---------------------------------------------------------------- generators

class Vals:
    """Draws fresh synthetic values from a seeded random.Random."""

    def __init__(self, rng):
        self.rng = rng

    def _digits(self, n):
        return "".join(self.rng.choice(string.digits) for _ in range(n))

    def first(self):
        return self.rng.choice(FIRST)

    def person_name(self):
        return f"{self.rng.choice(FIRST)} {self.rng.choice(LAST)}"

    def email(self, name=None, free=None):
        rng = self.rng
        name = name or self.person_name()
        first, last = name.lower().split(" ", 1)
        local = rng.choice([
            f"{first}.{last}", f"{first}{last}", f"{first[0]}{last}",
            f"{first}_{last}{rng.randint(1, 99)}",
        ])
        use_free = rng.random() < 0.4 if free is None else free
        domain = rng.choice(FREE_DOMAINS if use_free else COMPANY_DOMAINS)
        return f"{local}@{domain}"

    def phone(self):
        rng = self.rng
        lead = rng.choice("6789")
        d = lead + self._digits(9)
        return rng.choice([
            f"+91 {d[:5]} {d[5:]}", f"+91-{d}", f"+91{d}", f"{d[:5]} {d[5:]}",
            f"+91 {d}",
        ])

    def aadhaar(self):
        body = self.rng.choice("23456789") + self._digits(10)
        n = body + verhoeff_check_digit(body)
        assert verhoeff_valid(n)
        return self.rng.choice([f"{n[:4]} {n[4:8]} {n[8:]}", n,
                                f"{n[:4]}-{n[4:8]}-{n[8:]}"])

    def pan(self):
        rng = self.rng
        letters = string.ascii_uppercase
        return (
            "".join(rng.choice(letters) for _ in range(3))
            + rng.choice("PCHFATBLJG")
            + rng.choice(letters)
            + self._digits(4)
            + rng.choice(letters)
        )

    def credit_card(self):
        rng = self.rng
        body = rng.choice(["4", "5"]) + self._digits(14)
        n = body + luhn_check_digit(body)
        assert luhn_valid(n)
        return rng.choice([
            " ".join(n[i:i + 4] for i in range(0, 16, 4)),
            "-".join(n[i:i + 4] for i in range(0, 16, 4)),
            n,
        ])

    def password(self):
        rng = self.rng
        return (
            rng.choice(PW_WORDS)
            + rng.choice("#@$!%")
            + self._digits(rng.choice([2, 4]))
            + rng.choice("xyzqk")
            + rng.choice(string.ascii_uppercase)
        )

    def api_key(self):
        rng = self.rng
        prefix = rng.choice(["sk_live_", "key_", "tok_", "pk_prod_", "api-"])
        return prefix + "".join(rng.choice(ALNUM) for _ in range(rng.choice([24, 32])))

    def aws_key(self):
        return "AKIA" + "".join(self.rng.choice(UPPER_DIGITS) for _ in range(16))

    def github_token(self):
        return "ghp_" + "".join(self.rng.choice(ALNUM) for _ in range(36))

    def ip_address(self):
        rng = self.rng
        kind = rng.choice(["10", "192", "172", "203"])
        if kind == "10":
            return f"10.{rng.randint(0, 250)}.{rng.randint(0, 250)}.{rng.randint(2, 250)}"
        if kind == "192":
            return f"192.168.{rng.randint(0, 250)}.{rng.randint(2, 250)}"
        if kind == "172":
            return f"172.{rng.randint(16, 31)}.{rng.randint(0, 250)}.{rng.randint(2, 250)}"
        return f"203.0.113.{rng.randint(2, 250)}"

    def username(self, name=None):
        rng = self.rng
        name = name or self.person_name()
        first, last = name.lower().split(" ", 1)
        return rng.choice([
            f"{first[0]}{last}_{rng.randint(10, 99)}",
            f"{first}.{last[0]}{rng.randint(1, 99)}",
            f"{last}{first[0]}{rng.randint(100, 999)}",
            f"{first[:3]}_{rng.choice(['ops', 'dev', 'admin', 'mk'])}",
        ])

    def address(self):
        rng = self.rng
        city, pin = rng.choice(CITIES)
        flat = rng.choice([
            f"Flat {rng.randint(101, 1204)}", f"House No. {rng.randint(1, 99)}",
            f"{rng.randint(1, 60)}",
        ])
        parts = [flat]
        if rng.random() < 0.6:
            parts.append(rng.choice(BUILDINGS))
        parts += [rng.choice(STREETS), f"{city} {pin}"]
        return ", ".join(parts)

    def dob(self):
        rng = self.rng
        y, m, d = rng.randint(1958, 2004), rng.randint(1, 12), rng.randint(1, 28)
        return rng.choice([
            f"{d:02d}/{m:02d}/{y}", f"{y}-{m:02d}-{d:02d}",
            f"{d} {MONTHS[m - 1]} {y}", f"{MONTHS[m - 1]} {d}, {y}",
        ])

    def passport(self):
        return self.rng.choice("ABCDEFGHJKLMNPRSTUVWXYZ") + self._digits(7)

    def driver_license(self):
        rng = self.rng
        code = rng.choice(STATE_CODES)
        return rng.choice([
            f"{code}{rng.randint(1, 60):02d} {rng.randint(2005, 2022)}{self._digits(7)}",
            f"{code}-{rng.randint(1, 60):02d}-{rng.randint(2005, 2022)}-{self._digits(7)}",
        ])

    def vehicle_reg(self):
        rng = self.rng
        code = rng.choice(STATE_CODES)
        letters = "".join(rng.choice(string.ascii_uppercase) for _ in range(2))
        num = f"{rng.randint(1, 9999):04d}"
        dist = f"{rng.randint(1, 60):02d}"
        return rng.choice([
            f"{code}{dist}{letters}{num}", f"{code} {dist} {letters} {num}",
            f"{code}-{dist}-{letters}-{num}",
        ])

    def upi(self, name=None):
        rng = self.rng
        name = name or self.person_name()
        first, last = name.lower().split(" ", 1)
        local = rng.choice([first + last, first + self._digits(4),
                            self._digits(10)])
        return f"{local}@{rng.choice(UPI_HANDLES)}"

    def ssn(self):
        rng = self.rng
        return f"{rng.randint(400, 649)}-{rng.randint(10, 99)}-{rng.randint(1000, 9999)}"

    def private_key(self):
        rng = self.rng
        lines = [
            "".join(rng.choice(ALNUM + "+/") for _ in range(64))
            for _ in range(rng.choice([3, 5]))
        ]
        return (
            "-----BEGIN RSA PRIVATE KEY-----\n"
            + "\n".join(lines)
            + "\n-----END RSA PRIVATE KEY-----"
        )

    def make(self, entity_type, name=None):
        return {
            "PERSON_NAME": lambda: name or self.person_name(),
            "EMAIL": lambda: self.email(name),
            "PHONE": self.phone,
            "AADHAAR": self.aadhaar,
            "PAN_CARD": self.pan,
            "CREDIT_CARD": self.credit_card,
            "PASSWORD": self.password,
            "API_KEY": self.api_key,
            "AWS_TEST_KEY": self.aws_key,
            "GITHUB_TEST_TOKEN": self.github_token,
            "IP_ADDRESS": self.ip_address,
            "USERNAME": lambda: self.username(name),
            "ADDRESS": self.address,
            "DATE_OF_BIRTH": self.dob,
            "PASSPORT": self.passport,
            "DRIVER_LICENSE": self.driver_license,
            "VEHICLE_REG": self.vehicle_reg,
            "UPI_ID": lambda: self.upi(name),
            "SSN": self.ssn,
            "PRIVATE_KEY": self.private_key,
        }[entity_type]()


# Entity types a labelled value can have. The first 17 are what the ONNX
# model was trained on; the last three come from the format rules.
MODEL_TYPES = [
    "AADHAAR", "ADDRESS", "API_KEY", "CREDIT_CARD", "DATE_OF_BIRTH",
    "DRIVER_LICENSE", "EMAIL", "IP_ADDRESS", "PAN_CARD", "PASSPORT",
    "PASSWORD", "PERSON_NAME", "PHONE", "SSN", "UPI_ID", "USERNAME",
    "VEHICLE_REG",
]
RULE_TYPES = ["AWS_TEST_KEY", "GITHUB_TEST_TOKEN", "PRIVATE_KEY"]
ALL_TYPES = MODEL_TYPES + RULE_TYPES
