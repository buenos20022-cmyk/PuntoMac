"""Punto Avix — автоматическое переключение раскладки RU ⇄ EN для macOS.

То же ядро, что AVIX Punto в AVIX OS (punto_core.py + model.json.gz).
  * Слушает нажатия (CGEventTap, только чтение) и помнит слово как физические клавиши.
  * Если по ходу набора видно, что раскладка не та («ghbd» → «прив»), или слово закончено
    пробелом и в другой раскладке это явно настоящее слово — стирает набранное,
    переключает раскладку (источник ввода macOS) и нажимает те же клавиши.
  * Короткое слово перед исправленным тоже исправляется: «d vfufpby» → «в магазин».
  * Control+Option+Пробел: отменить последнее исправление (слово запомнится как
    исключение) или, если исправления не было, перевести последнее слово вручную.
  * Всё сбрасывается при щелчке мышью, стрелках, сочетаниях с ⌘/⌃/⌥, смене приложения —
    чтобы никогда не стереть чужой текст. В полях пароля macOS сам не отдаёт нажатия.
"""
import ctypes
import ctypes.util
import json
import os
import subprocess
import sys
import time

import Quartz
import rumps
from AppKit import NSWorkspace

import punto_core as pc

APP_NAME = "Punto Avix"
SUPPORT = os.path.expanduser("~/Library/Application Support/PuntoAvix")
CONF = os.path.join(SUPPORT, "settings.json")
LOG = os.path.expanduser("~/Library/Logs/PuntoAvix.log")
DEFAULTS = {
    "enabled": True,
    "early": True,
    "never": [],
    "excluded_apps": ["com.apple.Terminal", "com.googlecode.iterm2", "dev.warp.Warp-Stable",
                      "com.apple.keychainaccess", "com.1password.1password", "com.agilebits.onepassword7",
                      "com.bitwarden.desktop", "org.keepassxc.keepassxc", "com.carriez.rustdesk"],
}
MAGIC = 0x50554E54  # «PUNT»: метка наших собственных нажатий

# Виртуальные коды клавиш Mac (ANSI) в порядке строки pc.EN_KEYS[:34]
VK = [50, 12, 13, 14, 15, 17, 16, 32, 34, 31, 35, 33, 30, 0, 1, 2, 3, 5, 4, 38, 40, 37, 41, 39,
      6, 7, 8, 9, 11, 45, 46, 43, 47, 44]
VK_INDEX = {vk: i for i, vk in enumerate(VK)}
VK_SPACE, VK_BACKSPACE = 49, 51
F_SHIFT = Quartz.kCGEventFlagMaskShift
F_CAPS = Quartz.kCGEventFlagMaskAlphaShift
F_CTRL = Quartz.kCGEventFlagMaskControl
F_ALT = Quartz.kCGEventFlagMaskAlternate
F_CMD = Quartz.kCGEventFlagMaskCommand


def resource(name):
    base = getattr(sys, "_MEIPASS", os.path.dirname(os.path.abspath(__file__)))
    return os.path.join(base, name)


def load_conf():
    conf = json.loads(json.dumps(DEFAULTS))
    try:
        with open(CONF, encoding="utf-8") as f:
            data = json.load(f)
        if isinstance(data, dict):
            conf.update({k: data[k] for k in DEFAULTS if k in data})
    except (OSError, ValueError):
        pass
    return conf


def save_conf(conf):
    try:
        os.makedirs(SUPPORT, exist_ok=True)
        tmp = CONF + ".tmp"
        with open(tmp, "w", encoding="utf-8") as f:
            json.dump(conf, f, ensure_ascii=False, indent=1)
        os.replace(tmp, CONF)
    except OSError:
        pass


def log(text):
    try:
        os.makedirs(os.path.dirname(LOG), exist_ok=True)
        if os.path.exists(LOG) and os.path.getsize(LOG) > 512 * 1024:
            os.replace(LOG, LOG + ".1")
        with open(LOG, "a", encoding="utf-8") as f:
            f.write(time.strftime("%Y-%m-%d %H:%M:%S ") + text + "\n")
    except OSError:
        pass


# --- источники ввода macOS (Carbon TIS через ctypes) --------------------------------
class InputSources:
    UTF8 = 0x08000100

    def __init__(self):
        self.carbon = ctypes.cdll.LoadLibrary("/System/Library/Frameworks/Carbon.framework/Carbon")
        self.cf = ctypes.cdll.LoadLibrary(
            "/System/Library/Frameworks/CoreFoundation.framework/CoreFoundation")
        c, cf, vp = self.carbon, self.cf, ctypes.c_void_p
        c.TISCopyCurrentKeyboardInputSource.restype = vp
        c.TISCreateInputSourceList.restype = vp
        c.TISCreateInputSourceList.argtypes = [vp, ctypes.c_bool]
        c.TISGetInputSourceProperty.restype = vp
        c.TISGetInputSourceProperty.argtypes = [vp, vp]
        c.TISSelectInputSource.argtypes = [vp]
        cf.CFArrayGetCount.restype = ctypes.c_long
        cf.CFArrayGetCount.argtypes = [vp]
        cf.CFArrayGetValueAtIndex.restype = vp
        cf.CFArrayGetValueAtIndex.argtypes = [vp, ctypes.c_long]
        cf.CFStringGetCString.argtypes = [vp, ctypes.c_char_p, ctypes.c_long, ctypes.c_uint32]
        cf.CFRelease.argtypes = [vp]
        self.prop_id = vp.in_dll(c, "kTISPropertyInputSourceID").value
        self.sources = {}
        self.refresh()

    def sid(self, src):
        ref = self.carbon.TISGetInputSourceProperty(src, self.prop_id)
        if not ref:
            return ""
        buf = ctypes.create_string_buffer(256)
        self.cf.CFStringGetCString(ref, buf, 256, self.UTF8)
        return buf.value.decode("utf-8", "replace")

    @staticmethod
    def lang_of(sid):
        s = sid.lower()
        if "russian" in s:
            return "ru"
        if s.startswith("com.apple.keylayout.") and any(
                s.endswith(x) for x in (".us", ".abc", ".british", ".usextended",
                                        ".usinternational-pc", ".abc-qwerty", ".british-pc")):
            return "en"
        return None

    def refresh(self):
        """Включённые раскладки: {'en': источник, 'ru': источник}."""
        self.sources = {}
        lst = self.carbon.TISCreateInputSourceList(None, False)
        if not lst:
            return
        for i in range(self.cf.CFArrayGetCount(lst)):
            src = self.cf.CFArrayGetValueAtIndex(lst, i)
            lang = self.lang_of(self.sid(src))
            if lang and lang not in self.sources:
                self.sources[lang] = src  # список не освобождаем: источники живут всё время
        self.keep = lst

    def current(self):
        src = self.carbon.TISCopyCurrentKeyboardInputSource()
        if not src:
            return None
        lang = self.lang_of(self.sid(src))
        self.cf.CFRelease(src)
        return lang

    def select(self, lang):
        src = self.sources.get(lang)
        if src:
            self.carbon.TISSelectInputSource(src)


class Key:
    __slots__ = ("vk", "shift", "en", "ru")

    def __init__(self, vk, shift, en, ru):
        self.vk, self.shift, self.en, self.ru = vk, shift, en, ru

    def char(self, lang):
        return self.en if lang == "en" else self.ru


class Punto:
    def __init__(self, app):
        self.app = app
        self.model = pc.Model(resource("model.json.gz"))
        self.conf = load_conf()
        self.never = set(w.lower() for w in self.conf["never"])
        self.tis = InputSources()
        self.word, self.word_lang = [], None
        self.prev = None
        self.last_fix = None
        self.last_word = None
        self.front = None
        self.source = Quartz.CGEventSourceCreate(Quartz.kCGEventSourceStatePrivate)

    # --- состояние ---------------------------------------------------------
    def reset(self, keep_fix=False):
        self.word, self.word_lang, self.prev = [], None, None
        if not keep_fix:
            self.last_fix = None
            self.last_word = None

    def front_app(self):
        app = NSWorkspace.sharedWorkspace().frontmostApplication()
        if app is None:
            return None, ""
        return app.processIdentifier(), str(app.bundleIdentifier() or "")

    # --- вывод -------------------------------------------------------------
    def tap(self, vk, shift=False):
        caps = bool(Quartz.CGEventSourceFlagsState(Quartz.kCGEventSourceStateHIDSystemState) & F_CAPS)
        flags = (F_SHIFT if shift else 0) | (F_CAPS if caps else 0)
        for down in (True, False):
            e = Quartz.CGEventCreateKeyboardEvent(self.source, vk, down)
            Quartz.CGEventSetFlags(e, flags)
            Quartz.CGEventSetIntegerValueField(e, Quartz.kCGEventSourceUserData, MAGIC)
            Quartz.CGEventPost(Quartz.kCGHIDEventTap, e)
        time.sleep(0.003)

    def retype(self, erase, plan):
        for _ in range(erase):
            self.tap(VK_BACKSPACE)
        cur = None
        for keys, lang in plan:
            if lang != cur:
                time.sleep(0.02)
                self.tis.select(lang)
                time.sleep(0.04)  # дать macOS переключить раскладку до следующих нажатий
                cur = lang
            for k in keys:
                if k is None:
                    self.tap(VK_SPACE)
                else:
                    self.tap(k.vk, k.shift)

    @staticmethod
    def text(keys, lang):
        return "".join(" " if k is None else k.char(lang) for k in keys)

    def key_of(self, vk, flags):
        j = VK_INDEX.get(vk)
        if j is None:
            return None
        shift = bool(flags & F_SHIFT)
        upper = shift != bool(flags & F_CAPS)
        en = pc.EN_KEYS[j + 34] if shift else pc.EN_KEYS[j]
        ru = pc.RU_KEYS[j]
        if en.isalpha():
            en = en.upper() if upper else en.lower()
        if ru.isalpha():
            ru = ru.upper() if upper else ru.lower()
        elif shift:
            ru = pc.RU_KEYS[j + 34]
        return Key(vk, shift, en, ru)

    # --- решения (как в AVIX OS) -------------------------------------------
    def fix(self, keys, lang, with_space, reason):
        other = pc.OTHER[lang]
        typed = self.text(keys, lang)
        if typed.lower() in self.never:
            return False
        plan = [(keys, other)]
        erase = len(keys) + (1 if with_space else 0)
        before = ""
        if self.prev is not None:
            pkeys, plang = self.prev
            if plang == lang:
                ptyped = self.text(pkeys, lang)
                if ptyped.lower() not in self.never and self.model.decide_short_before(ptyped, lang):
                    plan = [(pkeys + [None] + keys, other)]
                    erase += len(pkeys) + 1
                    before = ptyped + " "
        if with_space:
            plan[-1] = (plan[-1][0] + [None], other)
        self.retype(erase, plan)
        log(f"{reason}: {before}{typed} → {self.text(plan[-1][0], other).strip()}")
        self.last_fix = {"keys": plan[-1][0], "from": lang, "to": other}
        self.prev = None
        return True

    def on_word_end(self):
        keys, lang = self.word, self.word_lang
        self.word, self.word_lang = [], None
        if not keys or lang is None:
            self.prev = None
            return
        typed = self.text(keys, lang)
        self.last_word = (keys, lang)
        live = self.last_fix if self.last_fix and self.last_fix.get("live") else None
        if live:
            self.last_fix = {"keys": keys + [None], "from": live["from"], "to": lang}
            self.last_word = None
            self.prev = (keys, lang)
            return
        if self.conf["enabled"] and typed.lower() not in self.never:
            if self.model.decide_word(typed, lang):
                self.last_word = None
                self.fix(keys, lang, True, "слово")
                return
        self.last_fix = None
        self.prev = (keys, lang)

    def on_letter(self):
        if not (self.conf["enabled"] and self.conf["early"]) or self.word_lang is None:
            return
        lang = self.word_lang
        typed = self.text(self.word, lang)
        low = typed.lower()
        if any(w.startswith(low) for w in self.never):
            return
        if self.model.decide_prefix(typed, lang):
            keys = self.word
            if self.fix(keys, lang, False, "по ходу"):
                self.word_lang = pc.OTHER[lang]
                self.last_fix = {"keys": list(keys), "from": lang, "to": self.word_lang, "live": True}

    def learn(self, word):
        for part in word.split():
            self.never.add(part.lower())
        self.conf["never"] = sorted(self.never)
        save_conf(self.conf)
        log(f"отмена: {word} (больше не исправлять)")

    def hotkey(self):
        fx = self.last_fix
        if fx and not self.word:
            keys = fx["keys"]
            self.retype(len(keys), [(keys, fx["from"])])
            self.learn(self.text([k for k in keys if k is not None], fx["from"]).strip())
            self.reset()
            return
        if self.word and self.word_lang:
            if fx and fx.get("live"):
                word = self.text(self.word, fx["from"])
                self.retype(len(self.word), [(self.word, fx["from"])])
                self.learn(word)
                self.last_fix = None
                self.word_lang = fx["from"]
                return
            lang = self.word_lang
            self.fix(self.word, lang, False, "вручную")
            self.word_lang = pc.OTHER[lang]
            return
        if self.last_word:
            keys, lang = self.last_word
            self.retype(len(keys) + 1, [(keys + [None], pc.OTHER[lang])])
            log(f"вручную: {self.text(keys, lang)} → {self.text(keys, pc.OTHER[lang])}")
            self.reset()

    # --- события -----------------------------------------------------------
    def on_key(self, vk, flags):
        mods = flags & (F_CTRL | F_ALT | F_CMD)
        if vk == VK_SPACE and mods == (F_CTRL | F_ALT):
            self.hotkey()
            return
        pid, bundle = self.front_app()
        if pid != self.front:
            self.front = pid
            self.reset()
        if bundle in self.conf["excluded_apps"]:
            self.reset()
            return
        if mods & (F_CTRL | F_CMD) or (mods & F_ALT and vk != VK_SPACE):
            self.reset()  # ⌥ с буквой на Mac даёт особые символы — не наше слово
            return
        if vk == VK_BACKSPACE:
            if self.word:
                self.word.pop()
            else:
                self.reset()
            self.last_fix = None
            return
        if vk == VK_SPACE:
            self.on_word_end()
            return
        key = self.key_of(vk, flags)
        if key is None:
            self.reset()
            return
        lang = self.tis.current()
        if lang is None:
            self.reset()
            return
        if self.word and lang != self.word_lang:
            self.reset()
        if not self.word:
            self.word_lang = lang
            if self.last_fix and not self.last_fix.get("live"):
                self.last_fix = None
        self.word.append(key)
        if len(self.word) > 40:
            self.reset()
            return
        self.on_letter()

    def handle(self, _proxy, etype, event, _refcon):
        if etype in (Quartz.kCGEventTapDisabledByTimeout, Quartz.kCGEventTapDisabledByUserInput):
            Quartz.CGEventTapEnable(self.tap_port, True)
            return event
        try:
            if Quartz.CGEventGetIntegerValueField(event, Quartz.kCGEventSourceUserData) == MAGIC:
                return event
            if etype == Quartz.kCGEventKeyDown:
                vk = Quartz.CGEventGetIntegerValueField(event, Quartz.kCGKeyboardEventKeycode)
                self.on_key(vk, Quartz.CGEventGetFlags(event))
            else:
                self.reset()  # щелчок мышью: курсор мог переместиться
        except Exception as e:  # noqa: BLE001 — одна ошибка не должна ронять приложение
            log(f"ошибка: {e!r}")
            self.reset()
        return event

    def start(self):
        mask = (Quartz.CGEventMaskBit(Quartz.kCGEventKeyDown)
                | Quartz.CGEventMaskBit(Quartz.kCGEventLeftMouseDown)
                | Quartz.CGEventMaskBit(Quartz.kCGEventRightMouseDown)
                | Quartz.CGEventMaskBit(Quartz.kCGEventOtherMouseDown))
        self.tap_port = Quartz.CGEventTapCreate(
            Quartz.kCGSessionEventTap, Quartz.kCGHeadInsertEventTap,
            Quartz.kCGEventTapOptionListenOnly, mask, self.handle, None)
        if not self.tap_port:
            return False
        src = Quartz.CFMachPortCreateRunLoopSource(None, self.tap_port, 0)
        Quartz.CFRunLoopAddSource(Quartz.CFRunLoopGetMain(), src, Quartz.kCFRunLoopCommonModes)
        Quartz.CGEventTapEnable(self.tap_port, True)
        log(f"запуск, раскладки: {sorted(self.tis.sources)}")
        return True


class App(rumps.App):
    def __init__(self):
        super().__init__(APP_NAME, title="Р↔A", quit_button=None)
        self.p = Punto(self)
        self.on_item = rumps.MenuItem("Автопереключение раскладки", callback=self.toggle_on)
        self.early_item = rumps.MenuItem("Исправлять по ходу набора", callback=self.toggle_early)
        self.menu = [
            self.on_item, self.early_item, None,
            rumps.MenuItem("Отменить / перевести слово  ⌃⌥Пробел", callback=lambda _: self.p.hotkey()),
            rumps.MenuItem("Журнал исправлений", callback=lambda _: subprocess.Popen(["open", LOG])),
            rumps.MenuItem("О программе", callback=self.about), None,
            rumps.MenuItem("Выход", callback=lambda _: rumps.quit_application()),
        ]
        self.refresh()
        rumps.Timer(self.check, 1).start()
        self.started = False

    def check(self, timer):
        """Ждём разрешений «Универсальный доступ» и «Мониторинг ввода» и раскладок RU/EN."""
        if self.started:
            timer.stop()
            return
        self.p.tis.refresh()
        if len(self.p.tis.sources) < 2:
            self.title = "Р↔A?"
            return
        if self.p.start():
            self.started = True
            self.refresh()
            timer.stop()
        else:
            self.title = "Р↔A!"

    def refresh(self):
        on = self.p.conf["enabled"]
        self.on_item.state = on
        self.early_item.state = self.p.conf["early"]
        self.title = "Р↔A" if on else "Р↔A·"

    def toggle_on(self, _):
        self.p.conf["enabled"] = not self.p.conf["enabled"]
        save_conf(self.p.conf)
        self.p.reset()
        self.refresh()

    def toggle_early(self, _):
        self.p.conf["early"] = not self.p.conf["early"]
        save_conf(self.p.conf)
        self.refresh()

    def about(self, _):
        rumps.alert(
            title=APP_NAME,
            message=("Автоматическое переключение раскладки RU ⇄ EN.\n"
                     "Работает только на этом Mac, ничего никуда не отправляет.\n\n"
                     "⌃⌥Пробел — отменить исправление или перевести слово вручную.\n"
                     "«Р↔A?» — включите русскую и английскую раскладки.\n"
                     "«Р↔A!» — дайте разрешения в Настройках → Конфиденциальность:\n"
                     "Универсальный доступ и Мониторинг ввода."))


if __name__ == "__main__":
    App().run()
