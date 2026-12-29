"""Static checks for Victoria 3 UI bindings and active finance lists."""
import re
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
LANGUAGES = ("english", "simp_chinese")


def read_all(pattern):
    return "\n".join(p.read_text(encoding="utf-8-sig") for p in ROOT.glob(pattern))


def definitions(source):
    return set(re.findall(r"^(szse_\w+)\s*=", source, re.M))


class FinanceUI(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.gui = read_all("gui/*.gui")
        cls.actions = read_all("common/scripted_guis/*.txt")
        cls.custom = read_all("common/customizable_localization/*.txt")
        cls.labels = {lang: read_all(f"localization/{lang}/*.yml") for lang in LANGUAGES}

    def test_action_and_text_bindings(self):
        calls = set(re.findall(r"GetScriptedGui\('(szse_\w+)'\)", self.gui))
        self.assertTrue(calls)
        self.assertFalse(calls - definitions(self.actions))
        values = definitions(read_all("common/script_values/*.txt"))
        for lang, text in self.labels.items():
            with self.subTest(lang=lang):
                labels = set(re.findall(r"^\s*(SZSE_\w+):", text, re.M))
                keys = set(re.findall(r"\bSZSE_\w+", self.gui + self.custom + text))
                self.assertFalse(keys - labels)
                queries = set(re.findall(r"ScriptValue\('(szse_\w+)'\)", self.gui + text))
                self.assertFalse(queries - values)
                names = set(re.findall(r"GetCustom\('(szse_\w+)'\)", self.gui + text))
                self.assertFalse(names - definitions(self.custom))

    def test_active_lists_do_not_hide_later_positions(self):
        # The issuer may retain 128 lots. A holder can own lots from many issuers.
        # The subject list also retains old holdings beyond the new-listing cap.
        models = [
            "GetPlayer.MakeScope.GetList('szse_bond_lots')",
            "GetPlayer.MakeScope.GetList('szse_bond_holdings')",
            "GetGlobalList('szse_bond_issuers')",
            "GetPlayer.MakeScope.GetList('szse_ext_subject_companies')",
            "GetPlayer.MakeScope.GetList('szse_fex_mkt_lots')",
            "Country.GetCompanies",
        ]
        for model in models:
            with self.subTest(model=model):
                rows = [line for line in self.gui.splitlines() if f"DataModelFirst({model}," in line]
                self.assertTrue(rows)
                for row in rows:
                    self.assertIn(f"GetDataModelSize({model}), '(int32)0'", row)

    def test_bond_quotes_and_subscriptions(self):
        for text in self.labels.values():
            for key in ("SZSE_BOND_LOT", "SZSE_RT_B_OWED_VALUE"):
                line = next(l for l in text.splitlines() if l.strip().startswith(key + ":"))
                self.assertIn("Scope.ScriptValue('szse_ext_bond_lot_interest')", line)
        for suffix in ("", "_100k", "_1m"):
            body = self.actions.split(f"szse_bond_buy_foreign{suffix} =", 1)[1]
            valid, effect = body.split("effect =", 1)
            self.assertIn("OR = { is_ai = yes szse_state_withdraw_capacity >= 1 }", valid)
            check = effect.split("szse_bond_reconcile_effect", 1)[0]
            self.assertIn("NOT = { has_war_with = scope:szse_bond_target }", check)

    def test_directive_requires_room_for_cash(self):
        valid = self.actions.split("szse_ext_co_directive =", 1)[1].split("effect =", 1)[0]
        for check in ("szse_cap_live = yes", "szse_cap_book_valid = yes",
                      "var:szse_reg_listed = 1", "var:szse_reg_issuer_cash <= 999990000"):
            self.assertIn(check, valid)
