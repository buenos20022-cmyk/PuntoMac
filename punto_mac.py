import json
import re
import threading
import time
from pathlib import Path

import rumps
from pynput import keyboard
from pynput.keyboard import Key
from wordfreq import zipf_frequency

APP_NAME = "Punto Mac"
CONFIG_DIR = Path.home() / "Library" / "Application Support" / "PuntoMac"
CONFIG_FILE = CONFIG_DIR / "settings.json"

# Physical-key mapping for the standard Russian ЙЦУКЕН layout.
EN = "`qwertyuiop[]asdfghjkl;'zxcvbnm,./"
RU = "ёйцукенгшщзхъфывапролджэячсмитьбю."
assert len(EN) == len(RU), "Keyboard layout maps must have equal lengths"
TRANSLATION = str.maketrans(
    EN + EN.upper() + RU + RU.upper(),
    RU + RU.upper() + EN + EN.upper()
)

DEFAULTS = {
    "enabled": True,
    "min_length": 3,
    "min_frequency": 2.0,
    "min_difference": 0.8,
    "excluded_apps": ["Terminal", "iTerm2", "1Password", "Keychain Access"],
}

state_lock = threading.RLock()
buffer = ""
ignore_until = 0.0
pressed = set()
listener = None
hotkey_listener = None
modifiers = set()


def load_settings():
    CONFIG_DIR.mkdir(parents=True, exist_ok=True)
    try:
        data = json.loads(CONFIG_FILE.read_text(encoding="utf-8"))
        return {**DEFAULTS, **data}
    except Exception:
        save_settings(DEFAULTS)
        return DEFAULTS.copy()


def save_settings(data):
    CONFIG_DIR.mkdir(parents=True, exist_ok=True)
    CONFIG_FILE.write_text(
        json.dumps(data, ensure_ascii=False, indent=2), encoding="utf-8"
    )


settings = load_settings()


def current_app_name():
    # macOS only; returns the frontmost application's process name.
    try:
        from AppKit import NSWorkspace
        app = NSWorkspace.sharedWorkspace().frontmostApplication()
        return str(app.localizedName()) if app else ""
    except Exception:
        return ""


def preserve_case(original, converted):
    if original.isupper():
        return converted.upper()
    if original.istitle():
        return converted.capitalize()
    return converted


def candidate_for(word):
    if len(word) < int(settings["min_length"]) or len(word) > 32:
        return None
    if not re.fullmatch(r"[a-zA-Zа-яА-ЯёЁ]+", word):
        return None

    has_latin = bool(re.search(r"[a-zA-Z]", word))
    has_cyrillic = bool(re.search(r"[а-яА-ЯёЁ]", word))
    if has_latin == has_cyrillic:
        return None

    source_lang, target_lang = ("en", "ru") if has_latin else ("ru", "en")
    converted = word.translate(TRANSLATION)

    source_score = zipf_frequency(word.lower(), source_lang)
    target_score = zipf_frequency(converted.lower(), target_lang)

    if (
        target_score >= float(settings["min_frequency"])
        and target_score - source_score >= float(settings["min_difference"])
    ):
        return preserve_case(word, converted)
    return None


def replace_word(word, corrected):
    global ignore_until, buffer
    if not corrected or corrected == word:
        return False

    with state_lock:
        ignore_until = time.monotonic() + 0.8
        for _ in word:
            keyboard_controller.press(Key.backspace)
            keyboard_controller.release(Key.backspace)
        keyboard_controller.type(corrected)
        buffer = corrected
    print(f"[Punto Mac] {word} -> {corrected}")
    return True


keyboard_controller = keyboard.Controller()


def process_buffer():
    global buffer
    with state_lock:
        current = buffer
        buffer = ""

    if not settings.get("enabled", True) or not current:
        return

    excluded = settings.get("excluded_apps", [])
    if current_app_name() in excluded:
        return

    match = re.search(r"([a-zA-Zа-яА-ЯёЁ]+)$", current)
    if not match:
        return

    word = match.group(1)
    corrected = candidate_for(word)
    if corrected:
        replace_word(word, corrected)


def correct_last_word():
    global buffer
    with state_lock:
        current = buffer
    if not settings.get("enabled", True) or not current:
        return
    excluded = settings.get("excluded_apps", [])
    if current_app_name() in excluded:
        return
    match = re.search(r"([a-zA-Zа-яА-ЯёЁ]+)$", current)
    if match:
        word = match.group(1)
        corrected = candidate_for(word)
        if corrected:
            replace_word(word, corrected)


def on_press(key):
    global buffer
    if time.monotonic() < ignore_until:
        return

    # Manual correction shortcut: Control + Option + Space.
    if key in (Key.ctrl, Key.ctrl_l, Key.ctrl_r):
        modifiers.add("ctrl")
        return
    if key in (Key.alt, Key.alt_l, Key.alt_r):
        modifiers.add("alt")
        return
    if key == Key.space and {"ctrl", "alt"}.issubset(modifiers):
        correct_last_word()
        return

    with state_lock:
        if key == Key.space or key == Key.enter or key == Key.tab:
            process_now = True
        else:
            process_now = False

        if key == Key.backspace:
            buffer = buffer[:-1]
            return
        if key == Key.esc:
            buffer = ""
            return

        if not process_now:
            try:
                char = key.char
                if char and char.isprintable():
                    buffer += char
                    if len(buffer) > 128:
                        buffer = buffer[-64:]
                elif key in (Key.left, Key.right, Key.up, Key.down):
                    buffer = ""
            except AttributeError:
                if key in (Key.left, Key.right, Key.up, Key.down):
                    buffer = ""

    if process_now:
        process_buffer()


class PuntoMacApp(rumps.App):
    def __init__(self):
        super().__init__(APP_NAME, title="Р↔A", quit_button=None)
        self.enabled_item = rumps.MenuItem("Автоисправление: включено", callback=self.toggle)
        self.correct_item = rumps.MenuItem("Исправить последнее слово  ⌃⌥Space", callback=self.correct)
        self.menu = [
            self.enabled_item,
            self.correct_item,
            None,
            rumps.MenuItem("Открыть настройки", callback=self.show_settings),
            rumps.MenuItem("О программе", callback=self.about),
            None,
            rumps.MenuItem("Выход", callback=self.quit_app),
        ]
        self.refresh_menu()

    def refresh_menu(self):
        self.enabled_item.title = (
            "Автоисправление: включено" if settings["enabled"]
            else "Автоисправление: выключено"
        )
        self.title = "Р↔A" if settings["enabled"] else "Р↔A·"

    def toggle(self, _):
        settings["enabled"] = not settings["enabled"]
        save_settings(settings)
        self.refresh_menu()

    def correct(self, _):
        correct_last_word()

    def show_settings(self, _):
        excluded = ", ".join(settings.get("excluded_apps", []))
        rumps.alert(
            title="Настройки Punto Mac",
            message=(
                f"Минимальная длина слова: {settings['min_length']}\n"
                f"Исключённые приложения: {excluded}\n\n"
                "Изменить параметры можно в файле:\n"
                f"{CONFIG_FILE}"
            ),
        )

    def about(self, _):
        rumps.alert(
            title="Punto Mac",
            message="Автоматический переключатель RU ↔ EN.\n"
                    "Работает локально на Mac.",
        )

    def quit_app(self, _):
        if listener:
            listener.stop()
        if hotkey_listener:
            hotkey_listener.stop()
        rumps.quit_application()


def on_release(key):
    if key in (Key.ctrl, Key.ctrl_l, Key.ctrl_r):
        modifiers.discard("ctrl")
    elif key in (Key.alt, Key.alt_l, Key.alt_r):
        modifiers.discard("alt")


def start_keyboard_listeners():
    global listener
    listener = keyboard.Listener(on_press=on_press, on_release=on_release)
    listener.start()


if __name__ == "__main__":
    start_keyboard_listeners()
    PuntoMacApp().run()
