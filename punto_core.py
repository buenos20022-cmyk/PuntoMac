"""Ядро AVIX Punto: решает, набрано ли слово не в той раскладке (RU ⇄ EN).

Работает с физическими клавишами: каждая клавиша даёт букву в английской и русской
раскладке. Набранное слово сравнивается с тем же набором клавиш в другой раскладке
по двум признакам:
  1. частотный словарь (wordfreq, по 100 тыс. слов на язык);
  2. модель сочетаний букв (триграммы с границами слова) — для слов, которых нет в
     словаре, и для решения по ходу набора, до пробела («ghbd» → «прив»).
Модуль не зависит от X11: его можно проверять на любых строках (см. make-punto-model.py).
"""
import bisect
import gzip
import json
import math

# Клавиши стандартных раскладок US QWERTY и русской ЙЦУКЕН (без Shift и с Shift).
EN_KEYS = "`qwertyuiop[]asdfghjkl;'zxcvbnm,./" + '~QWERTYUIOP{}ASDFGHJKL:"ZXCVBNM<>?'
RU_KEYS = "ёйцукенгшщзхъфывапролджэячсмитьбю." + "ЁЙЦУКЕНГШЩЗХЪФЫВАПРОЛДЖЭЯЧСМИТЬБЮ,"
EN2RU = str.maketrans(EN_KEYS, RU_KEYS)
RU2EN = str.maketrans(RU_KEYS, EN_KEYS)

LETTERS = {
    "en": set("abcdefghijklmnopqrstuvwxyz"),
    "ru": set("абвгдеёжзийклмнопрстуфхцчшщъыьэюя"),
}
OTHER = {"en": "ru", "ru": "en"}
# знаки, которые могут стоять в конце слова (после них решение всё равно принимается)
TRAIL = {"en": ",.;:!?\"')", "ru": ",.;:!?\"')"}

# Пороги. Подобраны на проверке make-punto-model.py --eval; менять вместе с ней.
KNOWN = 2.0          # zipf, с которого слово считается «настоящим» словом языка
MIN_TARGET = 2.3     # zipf слова, в которое исправляем (если оно есть в словаре)
MIN_GAIN = 1.2       # насколько слово в другой раскладке должно быть частотнее
SHORT_TARGET = 4.0   # для слов из 1-2 букв: исправлять только очень частые («не», «я»)
SHORT_GAIN = 2.5
TRI_GAIN = 1.6       # средняя разница log-вероятности на букву для незнакомых слов
TRI_MIN_LEN = 5
EARLY_MIN = 3        # после скольких букв можно исправить по ходу набора
IMPOSSIBLE = -9.0    # log-вероятность сочетания, ниже которой оно «невозможно»
PUNCT_MIN_SCORE = -3.0  # средняя log-вероятность на букву для слов со знаками внутри
CONTEXT_TARGET = 3.5    # короткое слово перед исправленным: исправить, если оно настолько частое


def convert(text, lang):
    """Те же клавиши в другой раскладке: lang — раскладка, в которой набран text."""
    return text.translate(EN2RU if lang == "en" else RU2EN)


def preserve_case(original, converted):
    if original.isupper() and len(original) > 1:
        return converted.upper()
    if original[:1].isupper():
        return converted[:1].upper() + converted[1:]
    return converted


class Model:
    def __init__(self, path):
        with gzip.open(path, "rt", encoding="utf-8") as f:
            data = json.load(f)
        self.words = {}
        self.sorted = {}
        self.tri = {}
        self.bi = {}
        self.vocab = {}
        for lang in ("en", "ru"):
            d = data[lang]
            self.words[lang] = {w: z / 10.0 for w, z in d["words"].items()}
            self.sorted[lang] = sorted(self.words[lang])
            self.tri[lang] = d["tri"]
            self.bi[lang] = d["bi"]
            self.vocab[lang] = len(LETTERS[lang]) + 1

    # --- словарь -------------------------------------------------------------
    def zipf(self, lang, word):
        return self.words[lang].get(word.lower(), 0.0)

    def is_prefix(self, lang, prefix):
        p = prefix.lower()
        lst = self.sorted[lang]
        i = bisect.bisect_left(lst, p)
        return i < len(lst) and lst[i].startswith(p)

    # --- сочетания букв ------------------------------------------------------
    def logp(self, lang, a, b, c):
        tri = self.tri[lang].get(a + b + c, 0.0)
        bi = self.bi[lang].get(a + b, 0.0)
        return math.log((tri + 0.01) / (bi + 0.01 * self.vocab[lang]))

    def char_score(self, lang, word, end=True):
        """Средняя log-вероятность на букву и самое маловероятное сочетание."""
        s = "^^" + word.lower() + ("$" if end else "")
        total, worst, n = 0.0, 0.0, 0
        for i in range(2, len(s)):
            lp = self.logp(lang, s[i - 2], s[i - 1], s[i])
            total += lp
            worst = min(worst, lp)
            n += 1
        return (total / n if n else 0.0), worst

    # --- решения -------------------------------------------------------------
    @staticmethod
    def core(word, lang):
        """Отделить буквы слова от знаков в конце: ('hello', ',') или None."""
        letters = LETTERS[lang]
        i = len(word)
        while i > 0 and word[i - 1] in TRAIL[lang]:
            i -= 1
        body, tail = word[:i], word[i:]
        if not body or any(ch.lower() not in letters for ch in body):
            return None
        return body, tail

    def decide_word(self, typed, lang):
        """Слово закончено (пробел, Enter, Tab). Вернуть исправленное слово или None.

        typed — набранное в раскладке lang (как оно сейчас на экране)."""
        other = OTHER[lang]
        alt = convert(typed, lang)
        alt_core = self.core(alt, other)
        if alt_core is None:
            return None
        body, _tail = alt_core
        src_core = self.core(typed, lang)
        src_body = src_core[0] if src_core else typed
        z_src = self.zipf(lang, src_body) if src_core else 0.0
        z_alt = self.zipf(other, body)
        n = len(body)
        if n <= 2:
            if z_alt >= SHORT_TARGET and z_alt - z_src >= SHORT_GAIN:
                return preserve_case(typed, alt)
            return None
        if z_src >= KNOWN and z_alt - z_src < MIN_GAIN + 1.0:
            return None  # настоящее слово своего языка: трогаем только при явном перевесе
        if z_alt >= MIN_TARGET and z_alt - z_src >= MIN_GAIN:
            return preserve_case(typed, alt)
        if src_core is None and z_alt == 0.0 and n >= 4:
            # внутри набранного есть знаки ([ ; ' , .), а в другой раскладке это сплошные
            # буквы («ltnfkmys[» → «детальных»): решаем по сочетаниям букв другого языка
            s_alt, worst_alt = self.char_score(other, body)
            if worst_alt > IMPOSSIBLE and s_alt >= PUNCT_MIN_SCORE:
                return preserve_case(typed, alt)
            return None
        if z_alt == 0.0 and z_src == 0.0 and n >= TRI_MIN_LEN and src_core:
            s_src, worst_src = self.char_score(lang, src_body)
            s_alt, worst_alt = self.char_score(other, body)
            if (s_alt - s_src >= TRI_GAIN and worst_src <= IMPOSSIBLE
                    and worst_alt > IMPOSSIBLE):
                return preserve_case(typed, alt)
        return None

    def decide_short_before(self, typed, lang):
        """Короткое слово (1-2 буквы) прямо перед словом, которое мы только что исправили
        на другой язык: «d vfufpby» → «в магазин». По одному слову «d» не понять, а рядом
        с русским словом — понятно. Вернуть исправленное слово или None."""
        other = OTHER[lang]
        alt = convert(typed, lang)
        alt_core = self.core(alt, other)
        if alt_core is None or len(alt_core[0]) > 2:
            return None
        src_core = self.core(typed, lang)  # «,s» (= «бы») в своей раскладке не слово
        z_src = self.zipf(lang, src_core[0]) if src_core else 0.0
        z_alt = self.zipf(other, alt_core[0])
        if z_alt >= CONTEXT_TARGET and z_alt >= z_src:
            return preserve_case(typed, alt)
        return None

    def decide_prefix(self, typed, lang):
        """Слово ещё набирается. True — раскладка явно не та, исправить сейчас.

        Решаем рано только в очевидных случаях: в своём языке такое начало слова
        невозможно, а в другом это начало настоящего слова."""
        if len(typed) < EARLY_MIN:
            return False
        other = OTHER[lang]
        if any(ch.lower() not in LETTERS[lang] for ch in typed):
            return False
        alt = convert(typed, lang)
        if any(ch.lower() not in LETTERS[other] for ch in alt):
            return False
        if self.is_prefix(lang, typed) or not self.is_prefix(other, alt):
            return False
        s_src, worst_src = self.char_score(lang, typed, end=False)
        s_alt, worst_alt = self.char_score(other, alt, end=False)
        return (worst_src <= IMPOSSIBLE and worst_alt > IMPOSSIBLE - 1.0
                and s_alt - s_src >= TRI_GAIN)
