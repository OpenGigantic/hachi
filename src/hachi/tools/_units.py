"""The units that people write beside a number, such as kg, min, and €.

Only units in this list count. Many texts have a number and a word, such as ``12 Main St``, and
those stay texts.
"""

from __future__ import annotations

import re
import unicodedata
from functools import lru_cache
from typing import TYPE_CHECKING, NamedTuple

if TYPE_CHECKING:
    from collections.abc import Collection


class Unit(NamedTuple):
    """A unit, under one name for all its spellings.

    Attributes:
        name: Its shortest usual name.
        kind: What it measures. Units of one kind can be converted.
        size: How many of the smallest unit of its kind it has.
        is_money: Whether it is a currency.
    """

    name: str
    kind: str
    size: float = 1
    is_money: bool = False


# The first spelling is the name. The sizes are those of the smallest unit of the kind.
_MEASURES: dict[str, dict[str, float]] = {
    "mass": {"mg": 1, "g gram grams gr grs gms Gramm": 1e3, "kg kgs kilo kilos": 1e6}
    | {"t Tonne Tonnen tonne tonnes ton tons": 1e9, "oz": 28_349.523125, "lb lbs": 453_592.37},
    "length": {"mm": 1, "cm": 10, "m mtr mts": 1e3, "km kms": 1e6}
    | {"in inch inches": 25.4, "ft": 304.8, "yd": 914.4, "mi mile miles": 1_609_344},
    "area": {"cm²": 1, "ft² sqft sft": 929.0304, "m² sqm qm mq kvm": 1e4, "ha": 1e8, "km²": 1e10},
    "volume": {"ml": 1, "cl": 10, "dl": 100, "l L ltr ltrs lt lts Liter": 1e3}
    | {"liter liters litre litres litro litros litri": 1e3, "m³ cbm": 1e6},
    "time": {"ms": 1}
    | {"s sec secs second seconds sek Sekunden seg segundos secondi secondes sn": 1e3}
    | {"min mins minute minutes Minuten minut minuter minuti minuto minutos minuty": 6e4}
    | {"dk dakika menit perc": 6e4, "h hr hrs hour hours Std Stunde Stunden hs hora horas": 3.6e6}
    | {"heure heures ora ore uur uren tim timme timmar timer tunti tuntia hod hodin": 3.6e6}
    | {"godz godziny godzin óra saat sa jam": 3.6e6, "days day Tage Tag jour jours": 8.64e7}
    | {"día días dia dias gg giorno giorni dag dagen dagar dage dager": 8.64e7}
    | {"dni dní gün hari zile": 8.64e7, "weeks week wk wks Wochen Woche weken": 6.048e8}
    | {"semana semanas semaine semaines settimana settimane vecka veckor uke uker": 6.048e8}
    | {"tydz tygodnie hafta minggu": 6.048e8},
    "calendar": {"months month mo mos mth mths Monate Monat mois mes meses mese mesi": 1.0}
    | {"maand maanden mnd månad månader måned måneder mies ay bulan": 1}
    | {"years year yrs yr Jahre Jahr ans an año años ano anos anno anni jaar": 12}
    | {"år lat rok y\u0131l tahun": 12},
    "speed": {"km/h kmh kph": 1, "mph": 1.609344, "m/s": 3.6},
    "energy": {"Wh": 1, "kWh": 1e3, "MWh": 1e6},
    "food": {"kJ": 1, "kcal": 4.184},
    "power": {"W": 1, "kW": 1e3, "MW": 1e6},
    "data": {"B": 1, "bytes byte Byte Bytes": 1, "KB": 1e3, "MB": 1e6, "GB": 1e9, "TB": 1e12},
}
# None of these can be converted into another one.
_OTHERS = (
    *("°C", "°F", "%", "x", "people person persons", "points point pts"),
    *("pages page", "items item", "units unit", "pcs pc pce pces piece pieces", "Stück Stk Stck"),
    *("st stuks stks styck", "szt sztuk sztuki", "ks kus kusy", "kom", "db darab", "buc bucăți"),
    *("adet tane", "uds ud unidades unidad unids", "pzas pza pzs pieza piezas", "pz pezzi pezzo"),
    *("un unités unité", "pièces pièce", "kpl", "buah pcs", "boxes box bx", "ctn ctns cartons"),
    *("Kartons Karton Ktn", "Kisten Kiste", "cajas caja", "caixas caixa", "scatole scatola"),
    *("koli", "kutu", "bottles bottle btl btls", "Flaschen Flasche Fl", "bouteilles bouteille"),
    *("botellas botella", "garrafas garrafa", "bottiglie bottiglia", "flessen fles"),
    *("flaskor flaska flasker flaske", "butelki butelka butelek", "packs pack pkt pkts pk"),
    *("Packungen Packung Pck", "paquets paquet", "paquetes paquete", "rolls roll"),
    *("Rollen Rolle", "bags bag", "Säcke Sack", "sacs sac", "pairs pair prs", "Paar", "sets set"),
    *("cans can", "Dosen Dose", "pallets pallet", "Paletten Palette Pal", "dozen doz"),
    *("Personen Person Pers", "personnes personne", "personas persona", "pessoas pessoa"),
    *("persone", "pers personen personer", "os osób osoby", "kişi", "pax", "seats seat"),
    *("Plätze Platz", "places place", "plazas plaza", "lugares lugar", "posti posto"),
    *("platser plats pladser", "plaatsen", "nights night", "Nächte Nacht", "nuits nuit"),
    *("noches noche", "noites noite", "notti notte", "nachten nacht", "nätter natt", "nætter"),
    *("tickets ticket", "sessions session", "copies copy", "guests guest"),
)
_OTHER_SCRIPTS: dict[str, dict[str, float]] = {
    "time": {"分 분 мин": 6e4, "時間 小时 시간 час": 3.6e6, "日 天 일 дн дней": 8.64e7}
    | {"週間 周 주 нед": 6.048e8},
    "calendar": {"ヶ月 か月 个月 個月 개월 мес": 1, "年 년 год лет": 12},
    "mass": {"克": 1e3, "кг 公斤 千克": 1e6, "т 吨 トン": 1e9},
    "volume": {"мл 毫升": 1, "л 升": 1e3},
    "length": {"см 厘米": 10, "м 米": 1e3, "км 公里": 1e6},
}
_COUNTS = ("шт", *"個个本枚件台箱瓶袋人名泊席개명박병")
_CURRENCIES = (
    *("€ EUR EURO EUROS", "$ USD US$", "₹ INR RS", "£ GBP", "CHF FR SFR", "¥", "JPY 円 YEN", "KR"),
    *("CNY 元 RMB", "CZK KČ", "PLN ZŁ", "BRL R$", "AUD A$ AU$", "CAD C$ CA$", "NZD NZ$", "HKD HK$"),
    *("SGD S$", "MXN MX$", "MYR RM", "IDR RP", "RON LEI", "TRY TL ₺", "R ZAR", "KRW ₩ 원"),
    *("RUB ₽ РУБ", "UAH ₴ ГРН", "BGN ЛВ", "VND ₫", "XOF FCFA CFA", "PESOS", "REAIS"),
)
# Some of these are words too, so they only count in capitals.
_CODES = frozenset(
    {"SEK", "NOK", "DKK", "ISK", "HUF", "BGN", "TRY", "RUB", "UAH", "ILS", "AED"}
    | {"SAR", "QAR", "KWD", "EGP", "ZAR", "NGN", "KES", "GHS", "MAD", "ARS", "CLP"}
    | {"COP", "PEN", "KRW", "TWD", "THB", "PHP", "VND", "PKR", "BDT", "LKR", "NPR"}
    | {"AUD", "CAD", "NZD", "HKD", "SGD", "MXN", "MYR", "IDR", "RON", "BRL", "PLN"}
    | {"CZK", "TL", "R", "XOF"}
)
# An M is a million, and an m a thousandth. The others are words or names, too.
_NEEDS_ITS_CASE = frozenset(
    {"mg", "ms", "mw", "an", "ay", "bag", "box", "can", "dia", "in", "lat", "mes", "ora", "ore"}
    | {"os", "set", "tim", "un"}
)
_LONGEST_IN_ANY_CASE = 3


_AREA = re.compile(r"(?<=[0-9])(?P<first>\s?[ck]?m)(?P<power>[23])$")
_ENDS_OF_AN_AREA = ("m2", "m3", "t", "T", "m", "M", ".")
_SQUARE = re.compile(r"(?<=[0-9])(\s?)sq\.?\s?(ft|m)\.?$", re.IGNORECASE)


def write_area(amount: str) -> str:
    """Return ``85 m²`` for ``85 m2``, ``950 ft²`` for ``950 sq ft``, and others as they are."""
    if not amount.endswith(_ENDS_OF_AN_AREA):  # That is much faster than to search.
        return amount
    if found := _AREA.search(amount):
        return amount[: found.end("first")] + {"2": "²", "3": "³"}[found["power"]]
    return _SQUARE.sub(r"\1\2²", amount)


def _list_units() -> dict[str, Unit]:
    units = {}
    for kind, names in (*_MEASURES.items(), *_OTHER_SCRIPTS.items()):
        for spellings, size in names.items():
            unit = Unit(spellings.split()[0], kind, size)
            units.update(dict.fromkeys(spellings.split(), unit))
    for spellings in (*_OTHERS, *_COUNTS):
        name = spellings.split()[0]
        units.update(dict.fromkeys(spellings.split(), Unit(name, name)))
    return units


_UNITS = _list_units()
_IN_ANY_CASE = {
    name.lower(): unit for name, unit in _UNITS.items() if name.lower() not in _NEEDS_ITS_CASE
}
_MONEY = {
    spelling: Unit(name, name, is_money=True)
    for name, *others in map(str.split, _CURRENCIES)
    for spelling in (name, *others)
}


@lru_cache(maxsize=1_000)
def find_currency(text: str) -> Unit | None:
    """Return the currency that a text names, such as ``€``, ``EUR``, and ``Rs``."""
    if text.upper() in _CODES and not text.isupper():
        return None
    if text.upper() in _MONEY:
        return _MONEY[text.upper()]
    if text in _CODES:
        return Unit(text, text, is_money=True)
    is_sign = len(text) == 1 and unicodedata.category(text) == "Sc"
    return Unit(text, text, is_money=True) if is_sign else None


def are_of_one_kind(units: Collection[Unit]) -> bool:
    """Return whether amounts in these units can be converted and compared."""
    names = {unit.name for unit in units}
    is_american = "lb" in names or "oz" in names  # There, a ton has 2,000 lb.
    return len({unit.kind for unit in units}) < 2 and not (is_american and "t" in names)


@lru_cache(maxsize=1_000)
def find_unit(text: str) -> Unit | None:
    """Return the unit or the currency that a text names, or None if it isn't a known one."""
    text = text.removesuffix(".")
    if text in _UNITS:
        return _UNITS[text]
    # KG and Kg are kg, but "48 Hours" is a title.
    is_plain = len(text) > 1 and (len(text) <= _LONGEST_IN_ANY_CASE or text.isupper())
    folded = _IN_ANY_CASE.get(text.lower()) if is_plain and text not in _CODES else None
    return folded or find_currency(text)
