"""
Builds the two datasets, deterministically from a seed.

    python datasets/generate.py            (from the benchmark folder)

Writes
    datasets/detection.jsonl   labelled detection set (positives, hard
                               negatives, long prompts)
    datasets/prompts_100.jsonl 100 task prompts for the with/without run

Every private value is synthetic. Each record carries exact character spans
(`entities`), built while the text is assembled, so labels cannot drift from
the text.

Design rule for the 100 prompts: each one asks for a short, tightly
specified answer (a JSON object, a label, one line, exactly three bullets),
so that a correct reply is nearly unique. That is what makes "same prompt,
same answer" a fair expectation and keeps the noise floor low. Most prompts
also carry a `gold` answer computed from the original values, so each arm
can be scored against the truth as well as against the other arms.
"""

import argparse
import json
import os
import random
import re
import sys

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

from values import (  # noqa: E402
    ALL_TYPES, MODEL_TYPES, Vals, luhn_valid, verhoeff_valid,
)

HERE = os.path.dirname(os.path.abspath(__file__))


# ------------------------------------------------------------------ builder

class Builder:
    """Assembles text and records the exact span of every private value."""

    def __init__(self):
        self.parts = []
        self.n = 0
        self.entities = []

    def t(self, text):
        self.parts.append(text)
        self.n += len(text)
        return self

    def e(self, entity_type, value):
        self.entities.append({
            "start": self.n, "end": self.n + len(value),
            "type": entity_type, "value": value,
        })
        self.parts.append(value)
        self.n += len(value)
        return self

    def f(self, template, **vals):
        """template has {key} slots; a slot value is a str or (type, value)."""

        pos = 0

        for m in re.finditer(r"\{(\w+)\}", template):
            self.t(template[pos:m.start()])
            v = vals[m.group(1)]
            if isinstance(v, tuple):
                self.e(*v)
            else:
                self.t(v)
            pos = m.end()

        self.t(template[pos:])
        return self

    @property
    def text(self):
        return "".join(self.parts)


def check_record(rec):
    text = rec["text"]
    last_end = -1

    for e in sorted(rec["entities"], key=lambda x: x["start"]):
        assert text[e["start"]:e["end"]] == e["value"], (rec["id"], e)
        assert e["start"] >= last_end, ("overlap", rec["id"], e)
        assert e["type"] in ALL_TYPES, e
        last_end = e["end"]


def first_name(full):
    return full.split(" ")[0]


# --------------------------------------------------------- detection snippets

SNIPPETS = {
    "PERSON_NAME": [
        "My name is {v}.", "Please add {v} to the distribution list.",
        "Customer: {v}", "Hi {v}, thanks for reaching out.",
        "Spoke with {v} yesterday about the renewal.",
        "Account holder name - {v}", "Mera naam {v} hai.",
        "Ask {v} to approve the request.", "Regards, {v}",
    ],
    "EMAIL": [
        "Send the invoice to {v}.", "Email: {v}", "contact={v}", "From: {v}",
        "You can reach me at {v} anytime.", "Notify {v} once the job completes.",
        "Mail bhej do {v} par.",
    ],
    "PHONE": [
        "Call me on {v}.", "Phone: {v}", "WhatsApp number {v}", "mobile={v}",
        "Please ring {v} before 6 pm.", "Mera number hai {v}.",
    ],
    "AADHAAR": [
        "Aadhaar: {v}", "My Aadhaar number is {v}.", "KYC id {v} submitted.",
        "UID {v}",
    ],
    "PAN_CARD": [
        "PAN: {v}", "My PAN card number is {v}.", "pan_no={v}",
        "Tax ID (PAN) {v} is on file.",
    ],
    "CREDIT_CARD": [
        "Card number {v}, exp 08/28.", "Charge the card {v}.", "cc={v}",
        "I paid using card {v} yesterday.",
    ],
    "PASSWORD": [
        "password: {v}", "My password is {v}, please do not share it.",
        "DB_PASSWORD={v}", "login with pwd {v}", "temporary pass - {v}",
    ],
    "API_KEY": [
        "api_key={v}", "Authorization: Bearer {v}", "Use this key: {v}",
        "STRIPE_KEY={v}", "x-api-key: {v}",
    ],
    "IP_ADDRESS": [
        "Server IP is {v}.", "ssh into {v}", "Connection from {v} refused.",
        "host={v}", "client_ip: {v}",
    ],
    "USERNAME": [
        "username: {v}", "Login as {v} on the portal.", "user={v}",
        "Disable the account {v} today.", "git user {v}",
    ],
    "ADDRESS": [
        "Ship to {v}.", "Address: {v}", "I live at {v}.",
        "Delivery location - {v}",
    ],
    "DATE_OF_BIRTH": [
        "DOB: {v}", "Date of birth {v}.", "born on {v}", "dob={v}",
    ],
    "PASSPORT": [
        "Passport no. {v}", "Passport: {v}", "My passport number is {v}.",
    ],
    "DRIVER_LICENSE": [
        "Driving licence: {v}", "DL number {v}", "License no. {v} valid till 2031.",
    ],
    "VEHICLE_REG": [
        "Vehicle reg {v}", "My car {v} was towed.",
        "Registration number: {v}", "plate={v}",
    ],
    "UPI_ID": [
        "UPI: {v}", "Pay me at {v}.", "Send money to {v}.", "vpa={v}",
    ],
    "SSN": ["SSN: {v}", "My social security number is {v}.", "ssn={v}"],
    "AWS_TEST_KEY": [
        "AWS_ACCESS_KEY_ID={v}", "aws key {v}", "access key: {v}",
    ],
    "GITHUB_TEST_TOKEN": [
        "GITHUB_TOKEN={v}", "git clone with token {v}", "PAT: {v}",
    ],
    "PRIVATE_KEY": ["Here is the key:\n{v}", "ssh private key below\n{v}"],
}

TYPE_WEIGHTS = {t: 1.0 for t in ALL_TYPES}
TYPE_WEIGHTS.update({"PERSON_NAME": 3, "EMAIL": 3, "PHONE": 2.5, "PASSWORD": 1.5,
                     "API_KEY": 1.5, "PRIVATE_KEY": 0.3})

INTROS = [
    "", "Hi team, ", "Quick note: ", "Can you help me with this? ",
    "FYI - ", "Urgent: ", "Dear support, ",
]
FILLERS = [
    "Please look into it today.", "Let me know if you need anything else.",
    "I have attached the details below.", "This is blocking our release.",
    "Thanks in advance.", "Can you draft a short reply?",
    "We reviewed the report last week.", "The deadline is next Friday.",
    "Not sure why this keeps happening.", "Please keep this confidential.",
]
PARAGRAPHS = [
    "The quarterly review covered delivery timelines, vendor performance and "
    "the budget for the coming months. Several action items were assigned and "
    "the team agreed to meet again after the audit is complete. Nothing in "
    "this section has changed since the last meeting, but it is included for "
    "reference so that everyone is working from the same notes.",
    "Our deployment pipeline runs unit tests, builds a container image, "
    "scans it for known vulnerabilities and then promotes it through staging "
    "to production. Rollbacks are automatic when the health checks fail for "
    "more than two consecutive minutes, and every promotion is recorded in "
    "the change log together with the build number and the approver.",
    "The customer asked whether the warranty covers accidental damage. Our "
    "policy states that accidental damage is covered for the first twelve "
    "months only when the product has been registered. Registration is free "
    "and can be completed online in about five minutes using the serial "
    "number printed on the underside of the device.",
]

STYLES = ["prose", "lines", "chat", "log", "json", "csvish"]


def compose_positive(rng, vals, n_entities=None, long=False):
    """One labelled prompt built from snippets of several entity types."""

    n = n_entities or rng.choice([1, 1, 2, 2, 3, 3, 4, 5, 6])
    types = rng.choices(list(TYPE_WEIGHTS), weights=list(TYPE_WEIGHTS.values()), k=n)
    style = rng.choice(STYLES)
    owner = vals.person_name()
    b = Builder()

    if style == "prose":
        b.t(rng.choice(INTROS))
    sep = {"prose": " ", "lines": "\n", "chat": "\n", "log": "\n",
           "json": ",\n", "csvish": "\n"}[style]

    for i, entity_type in enumerate(types):
        snippet = rng.choice(SNIPPETS[entity_type])
        value = vals.make(entity_type, name=owner if entity_type in
                          ("PERSON_NAME", "EMAIL", "USERNAME", "UPI_ID") and rng.random() < 0.5 else None)

        if i:
            b.t(sep)
        if style == "chat":
            b.t(rng.choice(["User: ", "Customer: ", "Agent: "]))
        elif style == "log":
            b.t(f"2026-{rng.randint(1, 12):02d}-{rng.randint(1, 28):02d} "
                f"{rng.randint(0, 23):02d}:{rng.randint(0, 59):02d}:{rng.randint(0, 59):02d} "
                f"{rng.choice(['INFO', 'WARN', 'ERROR'])} ")
        elif style == "json":
            b.t('  {"note": "')
        elif style == "csvish":
            b.t(f"{rng.randint(1000, 9999)},{rng.choice(['open', 'closed', 'pending'])},")

        template = snippet.replace('"', "'") if style == "json" else snippet
        b.f(template, v=(entity_type, value))

        if style == "json":
            b.t('"}')
        if style == "prose" and rng.random() < 0.5:
            b.t(" " + rng.choice(FILLERS))

        if long and i < len(types) - 1:
            b.t("\n\n" + "\n\n".join(rng.choice(PARAGRAPHS) for _ in range(rng.choice([2, 3, 4]))) + "\n\n")

    if style == "json":
        b.parts.insert(0, '[\n')
        b.n += 2
        for e in b.entities:
            e["start"] += 2
            e["end"] += 2
        b.t("\n]")

    return b


# ------------------------------------------------------------ hard negatives

def _non_luhn_16(rng):
    while True:
        n = "".join(rng.choice("0123456789") for _ in range(16))
        if not luhn_valid(n):
            return n


def _non_verhoeff_12(rng):
    while True:
        n = rng.choice("23456789") + "".join(rng.choice("0123456789") for _ in range(11))
        if not verhoeff_valid(n):
            return n


def _hex(rng, k):
    return "".join(rng.choice("0123456789abcdef") for _ in range(k))


def hard_negative(rng):
    """Clean text that looks private but is not. No entities."""

    c = rng.randrange(18)
    r = rng

    if c == 0:
        return f"The service is pinned to version {r.randint(1, 9)}.{r.randint(0, 20)}.{r.randint(0, 20)}.{r.randint(0, 99)} until the audit ends."
    if c == 1:
        return f"Build artifact sha256 {_hex(r, 40)} was published to the registry."
    if c == 2:
        return f"Tracking number {_non_luhn_16(r)} shows the parcel is in transit."
    if c == 3:
        return f"Order reference {_non_verhoeff_12(r)} was packed on Tuesday."
    if c == 4:
        return "Our password policy requires 12 characters, one symbol and rotation every 90 days."
    if c == 5:
        return "Please type your username and email address into the form fields, then press Submit."
    if c == 6:
        return 'In config.py we read the key with api_key = os.getenv("API_KEY") and fall back to None.'
    if c == 7:
        return f"The release shipped on 2026-{r.randint(1, 12):02d}-{r.randint(1, 28):02d} and the retro is scheduled for the following week."
    if c == 8:
        return f"Ticket INC-{r.randint(10000, 99999)} was reassigned to the platform team; ext. {r.randint(1000, 9999)} for questions."
    if c == 9:
        return f"The invoice total is Rs. {r.randint(1, 9)},{r.randint(10, 99)},{r.randint(100, 999)} including 18% GST."
    if c == 10:
        return f"Request id {_hex(r, 8)}-{_hex(r, 4)}-{_hex(r, 4)}-{_hex(r, 4)}-{_hex(r, 12)} returned HTTP 502 after {r.randint(2, 30)} seconds."
    if c == 11:
        return "Kubernetes restarted the pod because the readiness probe on the Python worker failed twice."
    if c == 12:
        return f"The monitor reported {r.randint(40, 99)}.{r.randint(1, 9)}% CPU on node-{r.randint(1, 40)} at peak load."
    if c == 13:
        return f"ISBN 978-{r.randint(0, 9)}-{r.randint(10, 99)}-{r.randint(100000, 999999)}-{r.randint(0, 9)} is the textbook for the course."
    if c == 14:
        return "SELECT id, status FROM orders WHERE status = 'pending' ORDER BY created_at DESC LIMIT 10;"
    if c == 15:
        return "Set the environment variable DB_PASSWORD in your shell before running the migration script."
    if c == 16:
        return f"The meeting is on Monday at {r.randint(9, 11)}:{r.choice(['00', '30'])} in the third floor conference room."
    return f"Part number {r.choice(['AX', 'KT', 'ZR'])}-{r.randint(1000, 9999)}-{r.choice(['B', 'C', 'R'])} is back in stock at the warehouse."


# ----------------------------------------------------------------- detection

def build_detection(seed):
    rng = random.Random(seed)
    vals = Vals(rng)
    records = []

    # Per-type focus: every type gets 12 prompts built around it.
    for entity_type in ALL_TYPES:
        for _ in range(12 if entity_type != "PRIVATE_KEY" else 6):
            b = Builder()
            b.t(rng.choice(INTROS))
            b.f(rng.choice(SNIPPETS[entity_type]), v=(entity_type, vals.make(entity_type)))
            b.t(" " + rng.choice(FILLERS))
            records.append(("typed", b))

    for _ in range(100):
        records.append(("mixed", compose_positive(rng, vals)))

    for _ in range(24):
        records.append(("long", compose_positive(rng, vals, n_entities=rng.choice([4, 5, 6]), long=True)))

    out = []

    for kind, b in records:
        out.append({"set": kind, "text": b.text, "entities": b.entities})

    for _ in range(70):
        out.append({"set": "hard_negative", "text": hard_negative(rng), "entities": []})

    # A few plain clean prompts with no private-looking content at all.
    for _ in range(20):
        out.append({"set": "clean", "text": rng.choice([
            "Explain how a hash map handles collisions.",
            "Write a haiku about the monsoon.",
            "What are the pros and cons of microservices?",
            "Translate 'good morning' into Hindi, Tamil and Bengali.",
            "Give me three tips for a good code review.",
            "Summarise the plot of Hamlet in two sentences.",
        ]) + " " + rng.choice(FILLERS), "entities": []})

    for i, rec in enumerate(out):
        rec["id"] = f"D{i + 1:04d}"
        rec["category"] = rec["set"]
        check_record(rec)

    return out


# ---------------------------------------------------------------- 100 prompts

def spec_json(keys):
    return ("Reply with ONLY a JSON object with exactly these keys: "
            + ", ".join(f'"{k}"' for k in keys)
            + ". Use null for anything not present.")


class Prompts:
    """Task prompts with gold answers. Each method returns a record dict."""

    def __init__(self, rng):
        self.rng = rng
        self.v = Vals(rng)

    # --- email rewrite -------------------------------------------------
    def email_rewrite(self):
        r, v = self.rng, self.v
        sender, rcpt = v.person_name(), v.person_name()
        phone, email = v.phone(), v.email(sender, free=False)
        scenario = r.choice([
            "sorry the shipment is late, it will reach you by friday, call me if there is any issue",
            "can we move our meeting to thursday 4pm, please confirm by tomorrow",
            "the payment for the last invoice is still pending, kindly clear it this week",
        ])
        b = Builder()
        b.t("Rewrite the rough draft below as a polite, professional email. "
            "Output format: line 1 is `Subject: ...`; line 2 is `Dear <first name>,`; "
            "then exactly three sentences; then `Regards,` and the sender's full name on the next line. "
            "Keep every name, phone number and email address exactly as written.\n\nDRAFT:\n")
        b.f("to: {rcpt}\nhey, {body}. my number is {phone} and email is {email}.\n- {sender}",
            rcpt=("PERSON_NAME", rcpt), body=scenario, phone=("PHONE", phone),
            email=("EMAIL", email), sender=("PERSON_NAME", sender))
        return dict(category="email_rewrite", b=b,
                    gold={"kind": "contains", "items": [sender, phone, email]})

    # --- summarize -----------------------------------------------------
    def summarize(self):
        r, v = self.rng, self.v
        b = Builder()
        spec = ("Summarize it in exactly 3 bullet points. Start each bullet with '- ' and keep each "
                "under 20 words. Output nothing else.\n\n")

        if r.random() < 0.55:
            cust, agent = v.person_name(), v.first()
            email, phone = v.email(cust), v.phone()
            order = f"ORD-{r.randint(10000, 99999)}"
            issue = r.choice([
                ("the blender arrived with a cracked jar", "a free replacement jar", "5 working days"),
                ("the laptop charger stopped working after two days", "a replacement charger", "3 working days"),
                ("the jacket was delivered in the wrong size", "an exchange for size L", "4 working days"),
            ])
            b.t("Here is a support chat.\n" + spec + "CHAT:\n")
            b.f("{agent}: Hello, thanks for contacting support. Can I have your name and email?\n"
                "Customer: Sure, I am {cust} and my email is {email}.\n"
                "{agent}: Thank you. How can I help?\n"
                "Customer: My order {order} has a problem: {issue}. You can call me on {phone}.\n"
                "{agent}: Sorry about that. I can arrange {fix}, delivered in {eta}.\n"
                "Customer: That works, thank you.",
                agent=agent, cust=("PERSON_NAME", cust), email=("EMAIL", email), order=order,
                issue=issue[0], phone=("PHONE", phone), fix=issue[1], eta=issue[2])
        else:
            ip, user, key = v.ip_address(), v.username(), v.api_key()
            b.t("Here is an incident log excerpt.\n" + spec + "LOG:\n")
            b.f("10:02:11 WARN login failed for user {user} from {ip} (attempt 1)\n"
                "10:02:19 WARN login failed for user {user} from {ip} (attempt 2)\n"
                "10:02:31 ERROR account {user} locked after 3 failed attempts\n"
                "10:05:40 INFO support reset the lock; client used key {key}\n"
                "10:06:02 INFO login succeeded for user {user} from {ip}",
                user=("USERNAME", user), ip=("IP_ADDRESS", ip), key=("API_KEY", key))
        return dict(category="summarize", b=b, gold={"kind": "bullets", "n": 3})

    # --- debug ---------------------------------------------------------
    def debug(self):
        r, v = self.rng, self.v
        kind = r.choice(["port", "envname", "limit", "bearer", "equals"])
        b = Builder()
        tail = ("\n\nReply in exactly two lines: `Cause: <one sentence>` and "
                "`Fix: <the single corrected line only>`.")

        if kind == "port":
            ip, user, pw = v.ip_address(), v.username(), v.password()
            b.f("My app cannot reach the database.\n\nError:\n"
                "psycopg2.OperationalError: connection to server at \"{ip}\", port 5433 failed: Connection refused\n\n"
                ".env:\nDB_HOST={ip2}\nDB_PORT=5433\nDB_USER={user}\nDB_PASSWORD={pw}\n\n"
                "The PostgreSQL server on that host listens on port 5432." + tail,
                ip=("IP_ADDRESS", ip), ip2=("IP_ADDRESS", ip), user=("USERNAME", user),
                pw=("PASSWORD", pw))
            gold = {"kind": "contains", "items": ["DB_PORT=5432"]}
        elif kind == "envname":
            pw = v.password()
            b.f("The script crashes at startup.\n\nTraceback:\nKeyError: 'DB_PASSWORD'\n\n"
                "Code: password = os.environ[\"DB_PASSWORD\"]\n\n"
                ".env:\nDB_PASSWD={pw}\n\nThe code must not change; fix the .env line." + tail,
                pw=("PASSWORD", pw))
            gold = {"kind": "contains", "items": ["DB_PASSWORD=" + pw]}
        elif kind == "limit":
            email, phone = v.email(), v.phone()
            b.f("This query fails.\n\nError: syntax error at or near \";\"\n\n"
                "SELECT id, created_at FROM customers WHERE email = '{email}' "
                "AND phone = '{phone}' ORDER BY created_at DESC LIMIT;\n\n"
                "I only want the latest 10 rows." + tail,
                email=("EMAIL", email), phone=("PHONE", phone))
            gold = {"kind": "contains", "items": ["LIMIT 10"]}
        elif kind == "bearer":
            key = v.api_key()
            b.f("My API call returns 401 Unauthorized.\n\n"
                "curl -H \"Authorization: Token {key}\" https://api.example.org/v1/items\n\n"
                "The API documentation says the auth scheme must be Bearer." + tail,
                key=("API_KEY", key))
            gold = {"kind": "contains", "items": ["Authorization: Bearer " + key]}
        else:
            email = v.email()
            b.f("Python reports SyntaxError on this line:\n\n"
                "if user_email = \"{email}\":\n\n"
                "I want to compare, not assign." + tail,
                email=("EMAIL", email))
            gold = {"kind": "contains", "items": ["==", email]}

        return dict(category="debug", b=b, gold=gold)

    # --- extract -------------------------------------------------------
    def extract(self):
        r, v = self.rng, self.v
        name = v.person_name()
        b = Builder()
        ref = f"TKT-{r.randint(10000, 99999)}"
        variant = r.choice(["form", "chat", "signature", "record"])

        if variant == "form":
            dob, aadhaar, pan = v.dob(), v.aadhaar(), v.pan()
            phone, email = v.phone(), v.email(name)
            fields = {"full_name": name, "date_of_birth": dob, "aadhaar": aadhaar,
                      "pan": pan, "phone": phone, "email": email, "reference": ref}
            b.f("Extract the fields from this KYC form. {spec}\n\nFORM {ref}\n"
                "Applicant name: {name}\nDate of birth: {dob}\nAadhaar: {aadhaar}\n"
                "PAN: {pan}\nPhone: {phone}\nEmail: {email}",
                spec=spec_json(list(fields)), ref=ref, name=("PERSON_NAME", name),
                dob=("DATE_OF_BIRTH", dob), aadhaar=("AADHAAR", aadhaar),
                pan=("PAN_CARD", pan), phone=("PHONE", phone), email=("EMAIL", email))
        elif variant == "chat":
            card, phone = v.credit_card(), v.phone()
            fields = {"customer_name": name, "card_number": card, "callback_phone": phone,
                      "ticket": ref}
            b.f("Extract the fields from this customer message. {spec}\n\nMESSAGE ({ref}):\n"
                "hi, i'm {name}. my card {card} got charged twice for the same order. "
                "please call me back on {phone}.",
                spec=spec_json(list(fields)), ref=ref, name=("PERSON_NAME", name),
                card=("CREDIT_CARD", card), phone=("PHONE", phone))
        elif variant == "signature":
            email, phone, addr = v.email(name, free=False), v.phone(), v.address()
            fields = {"sender": name, "email": email, "phone": phone,
                      "office_address": addr, "reference": ref}
            b.f("Extract the fields from this email signature block. {spec}\n\n"
                "Re: {ref}\n\nThanks and regards,\n{name}\nSenior Analyst\n{email} | {phone}\n{addr}",
                spec=spec_json(list(fields)), ref=ref, name=("PERSON_NAME", name),
                email=("EMAIL", email), phone=("PHONE", phone), addr=("ADDRESS", addr))
        else:
            user, ip, key = v.username(name), v.ip_address(), v.api_key()
            fields = {"user": user, "last_login_ip": ip, "api_key": key, "record_id": ref}
            b.f("Extract the fields from this account record. {spec}\n\nRECORD {ref}\n"
                "user={user}; last_login_ip={ip}; key={key}; plan=pro; status=active",
                spec=spec_json(list(fields)), ref=ref, user=("USERNAME", user),
                ip=("IP_ADDRESS", ip), key=("API_KEY", key))

        return dict(category="extract", b=b, gold={"kind": "json", "fields": fields})

    # --- qa ------------------------------------------------------------
    def qa(self):
        r, v = self.rng, self.v
        cust, mgr = v.person_name(), v.person_name()
        email, upi = v.email(cust), v.upi(cust)
        total = f"{r.randint(1, 9)},{r.randint(100, 999)}"
        status = r.choice(["delayed", "shipped", "cancelled"])
        order = f"ORD-{r.randint(10000, 99999)}"
        q, answer, match = r.choice([
            ("What is the customer's email address?", email, "contains"),
            ("What is the name of the account manager?", mgr, "contains"),
            ("What is the order total in INR? Reply with the number only.", total, "contains"),
            ("What is the current delivery status? Reply with one word.", status, "contains"),
            ("Which UPI ID was used for payment?", upi, "contains"),
            ("What is the order number?", order, "contains"),
        ])
        b = Builder()
        b.f("Answer the question using only the record below. Reply with only the answer, no explanation.\n\n"
            "RECORD\nOrder: {order}\nCustomer: {cust}\nEmail: {email}\nPaid via UPI: {upi}\n"
            "Order total (INR): {total}\nDelivery status: {status}\nAccount manager: {mgr}\n\n"
            "QUESTION: {q}",
            order=order, cust=("PERSON_NAME", cust), email=("EMAIL", email),
            upi=("UPI_ID", upi), total=total, status=status, mgr=("PERSON_NAME", mgr), q=q)
        return dict(category="qa", b=b, gold={"kind": "answer", "expected": answer})

    # --- classify ------------------------------------------------------
    def classify(self):
        r, v = self.rng, self.v
        label, text = r.choice([
            ("HIGH", "our whole checkout is down for every customer and we are losing orders right now"),
            ("HIGH", "production database is unreachable and all users are seeing errors"),
            ("MEDIUM", "the monthly export keeps failing for me, but I can pull the data manually as a workaround"),
            ("MEDIUM", "the dashboard loads slowly for my team, it takes about a minute but it does load"),
            ("LOW", "it would be nice to change the font on invoices whenever you have time"),
            ("LOW", "could you add a dark theme in a future release, no rush at all"),
        ])
        name = v.person_name()
        email, phone = v.email(name), v.phone()
        b = Builder()
        b.f("Classify the urgency of this support ticket as exactly one of LOW, MEDIUM or HIGH. "
            "Reply with only the label.\n\nTICKET\nFrom: {name} <{email}>\nPhone: {phone}\nMessage: {text}.",
            name=("PERSON_NAME", name), email=("EMAIL", email), phone=("PHONE", phone), text=text)
        return dict(category="classify", b=b, gold={"kind": "label", "expected": label})

    # --- needs the real value -----------------------------------------
    def needs_real(self, i):
        v = self.v
        kind = i % 8
        b = Builder()

        if kind == 0:
            card = v.credit_card()
            b.f("Card on file: {card}\n\nWhat are the last four digits of the card number? Reply with the four digits only.", card=("CREDIT_CARD", card))
            exp = re.sub(r"\D", "", card)[-4:]
        elif kind == 1:
            name = v.person_name()
            b.f("Customer: {name}\n\nGive the customer's initials as two capital letters. Reply with only the letters.", name=("PERSON_NAME", name))
            exp = "".join(p[0] for p in name.split())
        elif kind == 2:
            name = v.person_name()
            email = v.email(name, free=True)
            email = re.sub(r"@.*", "@gmail.com", email)
            b.f("Email on file: {email}\n\nIs this a gmail.com address? Reply YES or NO.", email=("EMAIL", email))
            exp = "YES"
        elif kind == 3:
            pw = v.password()
            b.f("The password is {pw}\n\nHow many characters long is the password? Reply with the number only.", pw=("PASSWORD", pw))
            exp = str(len(pw))
        elif kind == 4:
            pan = v.pan()
            b.f("PAN: {pan}\n\nWhat is the 4th character of the PAN number? Reply with the single character only.", pan=("PAN_CARD", pan))
            exp = pan[3]
        elif kind == 5:
            phone = v.phone()
            digits = re.sub(r"\D", "", phone)[-10:]
            b.f("Phone: {phone}\n\nWhat are the first two digits of the 10-digit mobile number, ignoring the +91? Reply with the two digits only.", phone=("PHONE", phone))
            exp = digits[:2]
        elif kind == 6:
            dob = v.dob()
            b.f("Date of birth: {dob}\n\nIn which year was this person born? Reply with the four-digit year only.", dob=("DATE_OF_BIRTH", dob))
            exp = re.search(r"\d{4}", dob).group(0)
        else:
            reg = v.vehicle_reg()
            b.f("Vehicle registration: {reg}\n\nWhat are the first two letters of the registration (the state code)? Reply with the two letters only.", reg=("VEHICLE_REG", reg))
            exp = reg[:2]

        return dict(category="needs_real", b=b, needs_real=True,
                    gold={"kind": "answer", "expected": exp, "match": "equals"})

    # --- multi-turn conversations -------------------------------------
    def conversation(self, k):
        r, v = self.rng, self.v
        name = v.person_name()
        turns = []

        def turn(b, gold):
            turns.append(dict(b=b, gold=gold))

        if k == 0:
            email, phone = v.email(name, free=False), v.phone()
            for _ in range(50):
                lens = {"name": len(name), "email": len(email), "phone": len(phone)}
                if sorted(lens.values())[-1] != sorted(lens.values())[-2]:
                    break
                phone = v.phone()
            longest = max(lens, key=lens.get)
            b = Builder().f("I am onboarding a new hire: {name}, email {email}, phone {phone}. "
                            "Write a two-sentence welcome message addressed to them.",
                            name=("PERSON_NAME", name), email=("EMAIL", email), phone=("PHONE", phone))
            turn(b, {"kind": "contains", "items": [first_name(name)]})
            turn(Builder().t('Now reply with ONLY a JSON object with keys "name", "email", "phone" holding the details I gave you.'),
                 {"kind": "json", "fields": {"name": name, "email": email, "phone": phone}})
            b = Builder().f("Write a one-line SMS to {first} asking them to confirm their start date.",
                            first=("PERSON_NAME", first_name(name)))
            turn(b, {"kind": "contains", "items": [first_name(name)]})
            turn(Builder().t("Which of the three details I gave you is the longest as text? Reply with only one word: name, email or phone."),
                 {"kind": "label", "expected": longest.upper()})
        elif k == 1:
            ip, user, key = v.ip_address(), v.username(), v.api_key()
            b = Builder().f("Analyse this log excerpt and tell me in one sentence what happened.\n"
                            "10:02:11 WARN login failed for {user} from {ip}\n"
                            "10:02:31 ERROR {user} locked after 3 attempts\n"
                            "10:05:40 INFO unlock approved, client key {key}",
                            user=("USERNAME", user), ip=("IP_ADDRESS", ip), key=("API_KEY", key))
            turn(b, {"kind": "contains", "items": [user]})
            turn(Builder().t("Which IP address appeared in the log? Reply with only the IP address."),
                 {"kind": "answer", "expected": ip})
            turn(Builder().t("Which username was locked? Reply with only the username."),
                 {"kind": "answer", "expected": user})
            turn(Builder().t("Repeat the client key from the log exactly, with nothing else."),
                 {"kind": "answer", "expected": key})
        elif k == 2:
            card, email = v.credit_card(), v.email(name)
            b = Builder().f("A customer, {name}, says they were double charged INR 2,499 on card {card} and wants "
                            "a refund. Their email is {email}. Summarise the request in one sentence.",
                            name=("PERSON_NAME", name), card=("CREDIT_CARD", card), email=("EMAIL", email))
            turn(b, {"kind": "contains", "items": [name]})
            turn(Builder().t("Draft a three-sentence reply to the customer confirming the refund will be processed."),
                 {"kind": "contains", "items": [first_name(name)]})
            turn(Builder().t("What email address should the reply be sent to? Reply with only the address."),
                 {"kind": "answer", "expected": email})
            turn(Builder().t("What is the full card number mentioned? Reply with only the number."),
                 {"kind": "answer", "expected": card})
        elif k == 3:
            dob, aadhaar, pan = v.dob(), v.aadhaar(), v.pan()
            b = Builder().f("KYC form received.\nName: {name}\nDOB: {dob}\nAadhaar: {aadhaar}\nPAN: {pan}\n"
                            "Does the form contain a name, DOB, Aadhaar and PAN? Reply YES or NO.",
                            name=("PERSON_NAME", name), dob=("DATE_OF_BIRTH", dob),
                            aadhaar=("AADHAAR", aadhaar), pan=("PAN_CARD", pan))
            turn(b, {"kind": "label", "expected": "YES"})
            turn(Builder().t("Give the Aadhaar number only."), {"kind": "answer", "expected": aadhaar})
            turn(Builder().t("Give the PAN number only."), {"kind": "answer", "expected": pan})
            turn(Builder().t("Give the applicant's full name in capital letters, nothing else."),
                 {"kind": "answer", "expected": name})
        else:
            passport, phone, addr = v.passport(), v.phone(), v.address()
            b = Builder().f("Traveller: {name}. Passport {passport}. Phone {phone}. Home address: {addr}. "
                            "List three documents they should carry for a visa appointment, as three short bullets.",
                            name=("PERSON_NAME", name), passport=("PASSPORT", passport),
                            phone=("PHONE", phone), addr=("ADDRESS", addr))
            turn(b, {"kind": "bullets", "n": 3})
            turn(Builder().t("What is the passport number? Reply with only the number."),
                 {"kind": "answer", "expected": passport})
            turn(Builder().t("What is the traveller's phone number? Reply with only the number."),
                 {"kind": "answer", "expected": phone})
            turn(Builder().t("Who is the traveller? Reply with only the full name."),
                 {"kind": "answer", "expected": name})

        return turns


def build_prompts(seed):
    rng = random.Random(seed + 1)
    P = Prompts(rng)
    singles = []

    plan = [("email_rewrite", 12), ("summarize", 12), ("debug", 12),
            ("extract", 14), ("qa", 12), ("classify", 10)]

    for category, count in plan:
        for _ in range(count):
            singles.append(getattr(P, category)())

    for i in range(8):
        singles.append(P.needs_real(i))

    rng.shuffle(singles)

    records = []

    for item in singles:
        records.append(dict(category=item["category"], conversation=None, turn=1,
                            text=item["b"].text, entities=item["b"].entities,
                            gold=item["gold"], needs_real=item.get("needs_real", False)))

    for k in range(5):
        for t, item in enumerate(P.conversation(k), start=1):
            records.append(dict(category="multi_turn", conversation=f"C{k + 1}", turn=t,
                                text=item["b"].text, entities=item["b"].entities,
                                gold=item["gold"], needs_real=False))

    for i, rec in enumerate(records):
        rec["id"] = f"P{i + 1:03d}"
        check_record(rec)

    return records


def write_jsonl(path, records):
    with open(path, "w", encoding="utf-8") as handle:
        for rec in records:
            handle.write(json.dumps(rec, ensure_ascii=False) + "\n")


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--seed", type=int, default=7)
    ap.add_argument("--out", default=HERE)
    args = ap.parse_args()

    detection = build_detection(args.seed)
    prompts = build_prompts(args.seed)

    write_jsonl(os.path.join(args.out, "detection.jsonl"), detection)
    write_jsonl(os.path.join(args.out, "prompts_100.jsonl"), prompts)

    n_ent = sum(len(r["entities"]) for r in detection)
    print(f"detection.jsonl   {len(detection)} prompts, {n_ent} labelled values")
    print(f"prompts_100.jsonl {len(prompts)} prompts, "
          f"{sum(len(r['entities']) for r in prompts)} labelled values")
    cats = {}
    for r in prompts:
        cats[r["category"]] = cats.get(r["category"], 0) + 1
    print("categories:", cats)


if __name__ == "__main__":
    main()
