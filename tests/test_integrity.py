"""Repository-wide checks for mod-owned definitions, references and text."""
import re
import unittest
from collections import Counter
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]


def sources(pattern):
    for path in ROOT.glob(pattern):
        # Braces in comments and quoted text are not script delimiters.
        raw = path.read_text(encoding="utf-8-sig")
        yield path, re.sub(r'"(?:\\.|[^"\\])*"|#[^\n]*', '', raw)


class ModIntegrity(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.files = dict(sources("common/**/*.txt"))
        cls.files.update(sources("events/*.txt"))
        cls.all_scripts = "\n".join(cls.files.values())

    def test_balanced_blocks(self):
        for path, text in [*self.files.items(), *sources("gui/*.gui")]:
            with self.subTest(file=path.name):
                level = 0
                for char in re.findall(r"[{}]", text):
                    level += 1 if char == "{" else -1
                    if level < 0:
                        self.fail("Closing brace without opening brace")
                self.assertEqual(level, 0)

    def test_scripted_effects_events_and_modifiers(self):
        for folder, token in (("scripted_effects", r"szse_\w+_effect"), ("events", r"szse_\w+\.\d+")):
            defs = Counter()
            for path, text in self.files.items():
                if path.parent.name == folder:
                    depth = 0
                    for line in text.splitlines():
                        if depth == 0:
                            defs.update(re.findall(rf"^\s*({token})\s*=", line))
                        depth += line.count("{") - line.count("}")
            self.assertTrue(defs)
            self.assertFalse([key for key, count in defs.items() if count > 1])
            self.assertFalse(set(re.findall(rf"\b{token}\b", self.all_scripts)) - defs.keys())
        modifiers = set()
        for _, text in sources("common/static_modifiers/*.txt"):
            modifiers.update(re.findall(r"^(szse_\w+)\s*=", text, re.M))
        uses = re.findall(r"(?:add_modifier\s*=\s*\{\s*name|has_modifier|remove_modifier)\s*=\s*(szse_\w+)",
                          self.all_scripts)
        self.assertFalse(set(uses) - modifiers)

    def test_localized_content(self):
        needed = set(re.findall(r"\b(?:text|custom_tooltip|desc|title|name|flavor|localization_key)"
                                r"\s*=\s*((?:SZSE|je_szse)_\w+)", self.all_scripts))
        for path, text in self.files.items():
            if path.parent.name in {"buildings", "building_groups", "character_traits", "decrees",
                                    "diplomatic_actions", "goods", "journal_entries", "production_methods",
                                    "production_method_groups", "static_modifiers"}:
                needed.update(re.findall(r"^(\w+)\s*=\s*\{", text, re.M))
        labels = {}
        for lang in ("english", "simp_chinese"):
            entries = Counter()
            for path in ROOT.glob(f"localization/{lang}/*.yml"):
                data = path.read_text(encoding="utf-8-sig")
                entries.update(re.findall(r"^\s*([\w.]+)\s*:", data, re.M))
            entries.pop(f"l_{lang}", None)
            self.assertFalse([k for k, count in entries.items() if count > 1])
            self.assertFalse(needed - entries.keys())
            labels[lang] = set(entries)
        self.assertEqual(labels["english"], labels["simp_chinese"])
