#!/usr/bin/env python3
"""Модель AVIX Punto (RU ⇄ EN) и её проверка.

  make_model.py            — собрать model.json.gz
  make_model.py --eval     — проверить решения ядра на тысячах слов

Данные: частотные словари wordfreq (Apache-2.0, данные CC-BY-SA 4.0), по 100 тыс. слов
на язык. Нужен пакет wordfreq (pip install wordfreq); в системе он не нужен — в образ
идёт только готовый model.json.gz.
"""
import gzip
import json
import os
import random
import sys
from collections import defaultdict

from wordfreq import top_n_list, zipf_frequency

HERE = os.path.dirname(os.path.abspath(__file__))
OUT_DIR = HERE
sys.path.insert(0, OUT_DIR)
import punto_core as pc  # noqa: E402

N_WORDS = 100_000


def words_of(lang, start=0, stop=N_WORDS):
    letters = pc.LETTERS[lang]
    out = []
    for w in top_n_list(lang, stop)[start:]:
        w = w.lower()
        if w and all(ch in letters for ch in w):
            out.append(w)
    return out


def build():
    data = {}
    for lang in ("en", "ru"):
        words = {}
        tri = defaultdict(float)
        bi = defaultdict(float)
        for w in words_of(lang):
            z = zipf_frequency(w, lang)
            if z <= 0:
                continue
            words[w] = int(round(z * 10))
            weight = 10 ** (z / 2.0)  # корень из частоты: частые слова важнее, но не подавляют
            s = "^^" + w + "$"
            for i in range(2, len(s)):
                tri[s[i - 2:i + 1]] += weight
                bi[s[i - 2:i]] += weight
        r = lambda d: {k: round(v, 2) for k, v in d.items()}  # noqa: E731
        data[lang] = {"words": words, "tri": r(tri), "bi": r(bi)}
        print(f"{lang}: {len(words)} слов, {len(tri)} сочетаний")
    os.makedirs(OUT_DIR, exist_ok=True)
    path = os.path.join(OUT_DIR, "model.json.gz")
    with gzip.open(path, "wt", encoding="utf-8", compresslevel=9) as f:
        json.dump(data, f, ensure_ascii=False, separators=(",", ":"))
    print(f"{path}: {os.path.getsize(path) // 1024} КБ")


# слова, которые нельзя трогать, хотя их нет или почти нет в словаре
KEEP_EN = ("github nginx kubectl docker sudo apt ssh http https json yaml rustdesk xfce avix "
           "plank ubuntu linux macos iphone wifi usb ok lol omg btw imho api cpu gpu ram ssd "
           "localhost admin root bash zsh grep curl wget python npm node git commit push pull "
           "deploy tauri flutter vscode chrome firefox telegram whatsapp youtube google "
           "codex mint imex oracle xorg xrandr systemd").split()
KEEP_RU = ("щас норм спс кек ок лол имхо чел прога комп инет гугл ютуб телега сорян "
           "пжлст спасибо привет пока здравствуйте").split()


def evaluate():
    model = pc.Model(os.path.join(OUT_DIR, "model.json.gz"))
    random.seed(1)
    report = []

    def check(title, items, expect_switch):
        bad = []
        for word, lang in items:
            got = model.decide_word(word, lang)
            ok = (got is not None) == expect_switch
            if not ok:
                bad.append(f"{word}->{got}")
        rate = 100.0 * (len(items) - len(bad)) / max(1, len(items))
        report.append(f"{title}: {rate:.2f}% верно из {len(items)}; примеры ошибок: {bad[:12]}")

    for lang in ("en", "ru"):
        other = pc.OTHER[lang]
        top_own = words_of(lang, 0, 30000)
        top_other = words_of(other, 0, 30000)
        rare_own = random.sample(words_of(lang, 100000, 160000), 3000)
        rare_other = random.sample(words_of(other, 100000, 160000), 3000)
        check(f"[{lang}] свои частые слова — не трогать", [(w, lang) for w in top_own], False)
        check(f"[{lang}] свои редкие (нет в словаре) — не трогать", [(w, lang) for w in rare_own], False)
        check(f"[{lang}] частые слова {other}, набранные в {lang} — исправить",
              [(pc.convert(w, other), lang) for w in top_other if len(w) >= 3], True)
        check(f"[{lang}] короткие слова {other} (1-2 буквы) — исправить",
              [(pc.convert(w, other), lang) for w in top_other[:3000] if len(w) <= 2], True)
        check(f"[{lang}] редкие слова {other} в {lang} — исправить (по сочетаниям)",
              [(pc.convert(w, other), lang) for w in rare_other if len(w) >= pc.TRI_MIN_LEN], True)
        # раннее исправление: на всех началах своих слов не должно срабатывать
        false_early = 0
        total = 0
        for w in top_own[:20000]:
            for k in range(pc.EARLY_MIN, len(w)):
                total += 1
                if model.decide_prefix(w[:k], lang):
                    false_early += 1
        hit = sum(1 for w in top_other[:5000] if len(w) >= 5 and any(
            model.decide_prefix(pc.convert(w[:k], other), lang) for k in range(pc.EARLY_MIN, len(w))))
        cnt = sum(1 for w in top_other[:5000] if len(w) >= 5)
        report.append(f"[{lang}] ранние исправления по ошибке: {false_early} из {total} начал слов; "
                      f"чужие слова исправлены до пробела: {100.0 * hit / max(1, cnt):.1f}%")
    check("особые слова EN (термины) — не трогать", [(w, "en") for w in KEEP_EN], False)
    check("особые слова RU — не трогать", [(w, "ru") for w in KEEP_RU], False)
    check("с заглавной: Ghbdtn, Vjcrdf, Rfr ltkf", [("Ghbdtn", "en"), ("Vjcrdf", "en"), ("Rfr", "en"),
                                                   ("ltkf", "en"), ("Ntcn", "en")], True)
    check("знаки в конце: ghbdtn, / руддщб", [("ghbdtn,", "en"), ("руддщб", "ru"), ("cgfcb,j", "en")], True)
    check("английские слова со знаками — не трогать",
          [(w, "en") for w in ("don't it's e.g. i.e. a.m. p.m. o'clock rock'n'roll [note] x;y "
                               "foo.bar we'll you're can't isn't let's").split()], False)
    for lang in ("en", "ru"):
        other = pc.OTHER[lang]
        shorts = [w for w in words_of(other, 0, 3000) if len(w) <= 2]
        hit = [w for w in shorts if model.decide_short_before(pc.convert(w, other), lang)]
        own = [w for w in words_of(lang, 0, 3000) if len(w) <= 2]
        wrong = [w for w in own if model.decide_short_before(w, lang)]
        report.append(f"[{lang}] короткое слово перед исправленным: исправлено {len(hit)} из {len(shorts)} "
                      f"({sorted(set(shorts) - set(hit))[:15]} нет); свои короткие исправлены бы "
                      f"{len(wrong)} из {len(own)}: {wrong[:20]}")
    print("\n".join(report))


if __name__ == "__main__":
    if "--eval" in sys.argv:
        evaluate()
    else:
        build()
