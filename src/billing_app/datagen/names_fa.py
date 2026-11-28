"""Persian names, business names and addresses for the synthetic customers.

Person names come from Faker's ``fa_IR`` provider when Faker is installed (merged with the built-in lists
below); otherwise only the built-in lists are used, so generation works with no extra package and the unit
tests never depend on the Faker version. Addresses are built from the customer's real province / city /
electricity area plus street names from the lists below, so they are always consistent with the region.
"""
from __future__ import annotations

import re
from dataclasses import dataclass

import numpy as np

FIRST_NAMES = (
    "علی", "محمد", "حسین", "رضا", "مهدی", "حسن", "امیر", "احمد", "مصطفی", "سعید", "مجید", "محسن", "ابراهیم",
    "یوسف", "اکبر", "جواد", "کامران", "بهرام", "پوریا", "آرش", "کیوان", "فرهاد", "بابک", "سیامک", "ناصر",
    "حمید", "وحید", "داود", "هادی", "امین", "بهزاد", "کاوه", "پیمان", "شهرام", "سامان", "علیرضا", "محمدرضا",
    "ایمان", "ارسلان", "مسعود", "فاطمه", "زهرا", "مریم", "سارا", "نرگس", "ریحانه", "الهام", "سمیرا", "مینا",
    "لیلا", "شیرین", "پروین", "فریبا", "ندا", "مهسا", "آزاده", "نسرین", "سوسن", "پریسا", "شهلا", "طاهره",
    "معصومه", "سکینه", "رقیه", "مهناز", "شیما", "ستاره", "نازنین", "یاسمن", "الناز", "افسانه", "بهار",
    "پرستو", "ژیلا", "فرزانه", "گلنار", "هانیه", "کیمیا", "مهشید", "سپیده",
)

LAST_NAMES = (
    "محمدی", "حسینی", "احمدی", "رضایی", "موسوی", "کریمی", "جعفری", "رحیمی", "صادقی", "قاسمی", "نوری", "هاشمی",
    "اکبری", "علوی", "یزدانی", "مرادی", "کاظمی", "فتحی", "شریفی", "عباسی", "حیدری", "زارعی", "کاشانی",
    "اصفهانی", "تبریزی", "شیرازی", "مشهدی", "خراسانی", "طاهری", "بهرامی", "نجفی", "سلطانی", "ابراهیمی",
    "امینی", "رستمی", "فرهادی", "میرزایی", "پناهی", "قنبری", "دهقان", "غلامی", "سعیدی", "منصوری", "باقری",
    "رضوی", "انصاری", "صفری", "توکلی", "گودرزی", "ملکی", "حیدرزاده", "قربانی", "نظری", "خسروی", "رحمانی",
    "اسدی", "کیانی", "شجاعی", "عسگری",
)

STREET_KINDS = ("خیابان", "بلوار")
STREETS = (
    "ولیعصر", "انقلاب", "آزادی", "شریعتی", "امام خمینی", "طالقانی", "مطهری", "فردوسی", "سعدی", "حافظ", "بهشتی",
    "کریمخان", "جمهوری", "ستارخان", "پاسداران", "مدرس", "شهید رجایی", "امیرکبیر", "بوعلی", "ملاصدرا", "گاندی",
    "سهروردی", "دماوند", "ایران", "کارگر", "فلسطین", "خیام", "نواب",
)
ALLEY_NAMES = (
    "شقایق", "لاله", "یاس", "نرگس", "بهار", "ارکیده", "نسترن", "سوسن", "میخک", "گلستان", "مهر", "نور", "آرام",
    "شهید احمدی", "گل‌ها",
)

BUSINESS_TEMPLATES = {
    "COMMERCIAL": ("فروشگاه {n}", "شرکت بازرگانی {n}", "داروخانه دکتر {n}", "مغازه {n}", "رستوران {n}", "هتل {n}",
                   "آرایشگاه {n}", "کلینیک {n}", "نانوایی {n}", "پاساژ {n}"),
    "INDUSTRIAL": ("کارخانه {n}", "شرکت صنعتی {n}", "کارگاه تولیدی {n}", "صنایع {n}", "کارخانه تولیدی {n}"),
    "AGRICULTURAL": ("چاه کشاورزی {n}", "مزرعه {n}", "باغ {n}", "گلخانه {n}", "دامداری {n}"),
    "PUBLIC": ("مدرسه شهید {n}", "مسجد {n}", "اداره آموزش و پرورش", "ساختمان اداری {n}", "بیمارستان {n}",
               "دانشگاه {n}", "درمانگاه {n}", "کتابخانه {n}", "پارک {n}"),
}

_ARABIC_SCRIPT = re.compile("[\u0600-\u06ff]")
_PERSIAN_DIGITS = str.maketrans("0123456789", "".join(chr(0x06F0 + i) for i in range(10)))


def fa_digits(value: int) -> str:
    return str(value).translate(_PERSIAN_DIGITS)


@dataclass(frozen=True, slots=True)
class NamePools:
    first: tuple[str, ...]
    last: tuple[str, ...]
    source: str  # "faker+builtin" or "builtin"


def _clean(name: str) -> str | None:
    name = " ".join(str(name).split())
    return name if name and _ARABIC_SCRIPT.search(name) and len(name) <= 30 and " " not in name else None


def build_name_pools(seed: int, use_faker: bool) -> NamePools:
    """Built-in names, plus Faker fa_IR names when Faker is installed and ``use_faker`` is set."""
    first, last, source = set(FIRST_NAMES), set(LAST_NAMES), "builtin"
    if use_faker:
        try:
            from faker import Faker

            fake = Faker("fa_IR")
            fake.seed_instance(seed)
            drawn_first = {_clean(fake.first_name()) for _ in range(2000)} - {None}
            drawn_last = {_clean(fake.last_name()) for _ in range(2000)} - {None}
            if len(drawn_first) >= 10 and len(drawn_last) >= 10:
                first |= drawn_first
                last |= drawn_last
                source = "faker+builtin"
        except Exception:  # Faker missing or its fa_IR provider unusable: the built-in lists are enough
            pass
    return NamePools(tuple(sorted(first)), tuple(sorted(last)), source)


def person_names(rng: np.random.Generator, n: int, pools: NamePools) -> list[str]:
    first = rng.integers(0, len(pools.first), n).tolist()
    last = rng.integers(0, len(pools.last), n).tolist()
    return [f"{pools.first[a]} {pools.last[b]}" for a, b in zip(first, last)]


def customer_names(rng: np.random.Generator, categories: np.ndarray, pools: NamePools) -> list[str]:
    """A person for residential customers, a business / institution name for the others."""
    names = [""] * len(categories)
    for code in np.unique(categories):
        index = np.flatnonzero(categories == code).tolist()
        if code == "RESIDENTIAL":
            for i, name in zip(index, person_names(rng, len(index), pools)):
                names[i] = name
            continue
        templates = BUSINESS_TEMPLATES[str(code)]
        chosen = rng.integers(0, len(templates), len(index)).tolist()
        surnames = rng.integers(0, len(pools.last), len(index)).tolist()
        for i, t, s in zip(index, chosen, surnames):
            names[i] = templates[t].format(n=pools.last[s])
    return names


def addresses(rng: np.random.Generator, province: np.ndarray, city: np.ndarray, area: np.ndarray) -> list[str]:
    n = len(province)
    kind = rng.integers(0, len(STREET_KINDS), n).tolist()
    street = rng.integers(0, len(STREETS), n).tolist()
    alley = rng.integers(0, len(ALLEY_NAMES), n).tolist()
    plaque = rng.integers(1, 400, n).tolist()
    unit = rng.integers(1, 21, n).tolist()
    has_unit = (rng.random(n) < 0.6).tolist()
    out = []
    for i, (p, c, a) in enumerate(zip(province.tolist(), city.tolist(), area.tolist())):
        place = c if p == c else f"{p}، {c}"
        text = f"{place}، {a}، {STREET_KINDS[kind[i]]} {STREETS[street[i]]}، کوچه {ALLEY_NAMES[alley[i]]}، پلاک {fa_digits(plaque[i])}"
        if has_unit[i]:
            text += f"، واحد {fa_digits(unit[i])}"
        out.append(text)
    return out
