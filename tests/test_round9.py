"""Offline checks for the exchange scripts. Run python -m unittest discover -s tests."""
import re
import unittest
from decimal import Decimal
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
SCALE = 100_000
POOLS = ("state", "company", "household")


def read(path):
    return (ROOT / path).read_text(encoding="utf-8-sig")


def effect(name):
    return read(f"common/scripted_effects/szse_{name}.txt")


def block(text, key):
    """Extract a named script block, including nested arithmetic."""
    text = re.sub(r"#[^\n]*", "", text)
    match = re.search(rf"\b{re.escape(key)}\s*=\s*\{{", text)
    if not match:
        raise AssertionError(f"Missing {key}")
    depth = 1
    for i in range(match.end(), len(text)):
        depth += (text[i] == "{") - (text[i] == "}")
        if depth == 0:
            return text[match.end():i]
    raise AssertionError(f"Unclosed {key}")


def formula(file, key):
    return block(read(f"common/script_values/szse_{file}.txt"), key)


def checked(n):
    if not -(2**63) <= n < 2**63:
        raise OverflowError(n)
    return n


def calculate(expr, env):
    """Evaluate positive arithmetic in raw 5-decimal units, checking intermediates."""
    tokens = iter(re.findall(r"[^{}\s=]+|[{}]", expr + " }"))

    def evaluate():
        acc = 0
        for op in tokens:
            if op == "}":
                return acc
            arg = next(tokens)
            if op == "floor" and arg == "yes":
                acc -= acc % SCALE
                continue
            if arg == "{":
                n = evaluate()
            else:
                n = env[arg] if arg in env else int(Decimal(arg) * SCALE)
            if op == "value":
                acc = n
            elif op == "add":
                acc += n
            elif op == "subtract":
                acc -= n
            elif op == "multiply":
                acc = checked(acc * n) // SCALE
            elif op == "divide":
                acc = checked(acc * SCALE) // n
            elif op == "modulo":
                acc %= n
            elif op == "max":
                acc = min(acc, n)
            elif op == "min":
                acc = max(acc, n)
            else:
                raise AssertionError(op)
            checked(acc)
        raise AssertionError("Missing closing brace")

    return evaluate()


class Settlement(unittest.TestCase):
    def test_quotes_and_positions(self):
        cases = [("trading", "szse_tr_quote_value", "scope:szse_tr_quote_qty",
                  "var:szse_cap_price", 5_000_000, 105_000),
                 ("cycle", "szse_cycle_market_cap_source", "var:szse_reg_shares",
                  "var:szse_cap_price", 100_000_000, 100_000),
                 ("ext_foreign", "szse_fex_player_value", "szse_fex_player_shares",
                  "szse_fex_price", 15_000_000, 10_000)]
        for pool in POOLS:
            field = "company_shares" if pool == "company" else pool
            cases.append(("market", f"szse_mkt_reg_{pool}_value", f"var:szse_reg_{field}",
                          "var:szse_cap_price", 100_000_000, 100_000))
        for pool in (*POOLS, "founder"):
            cases.append(("trading", f"szse_tr_{pool}_expected_escrow", f"szse_tr_{pool}_quantity",
                          f"var:szse_tr_{pool}_limit", 1_000_000, 105_000))
        for file, name, qty, price, size, top in cases:
            expr = formula(file, name)
            with self.assertRaises(OverflowError):
                calculate(f"value = {qty} multiply = {price}", {qty: size*SCALE, price: top*SCALE})
            for q in (0, 1, 999, 1000, 1001, 99_999, 100_000, size-1, size):
                for px in (1000, 12345, 99999, 100*SCALE, top*SCALE-1, top*SCALE):
                    with self.subTest(name=name, q=q, px=px):
                        self.assertEqual(calculate(expr, {qty: q*SCALE, price: px}), q*px)

    def test_fill_is_priced_once_before_funding(self):
        auction = effect("trading").split("szse_sc_commit_auction_effect = yes")[0]
        credit = effect("securities_credit")
        for pool in (*POOLS, "founder"):
            self.assertIn(f"name = szse_tr_{pool}_pay value = szse_tr_quote_value", auction)
        for pool in POOLS:
            self.assertIn(f"name = szse_sc_{pool}_draw value = var:szse_tr_{pool}_pay", credit)
            self.assertEqual(credit.count(f"szse_sc_{pool}_sale_credit value = szse_tr_quote_value"), 2)
        self.assertIn("szse_tr_state_receipt_cash value = var:szse_tr_state_pay", effect("order_controls"))

    def test_collateral_uses_capped_delta(self):
        for pool in POOLS:
            name = f"szse_sc_{pool}_position"
            expr = formula("securities_credit", name)
            delta = f"prev.{name} subtract = scope:szse_tr_prior_collateral"
            self.assertEqual(effect("trading").count(delta), 2)
            self.assertIn(f"szse_sc_{pool}_collateral add = prev.{name}", effect("securities_credit"))
            for old, new, expected in [(600, 0, -500), (480, 600, 20), (700, 600, 0)]:
                field = f"szse_mkt_reg_{pool}_value"
                unit = 1_000_000 * SCALE
                before = calculate(expr, {field: old*unit})
                after = calculate(expr, {field: new*unit})
                self.assertEqual(after-before, expected*unit)

    def test_dividend_adjustment_matches_rebuild(self):
        text = effect("finance_readings")
        bound = block(text, "name = fr_old_max_shares value")
        for pool, field, tag in [("state", "state", "st"), ("company", "company_shares", "co"),
                                 ("household", "household", "hh")]:
            diff = block(text, f"name = fr_diff_{tag} value")
            cap = 500_000_000 * SCALE
            for q, px, after in [(100_000_000, 100_000*SCALE, 5*SCALE), (5_001, 100_000*SCALE, 99_972*SCALE),
                                 (1_001, 12345, 12344), (100_000_000, 1_000, 500)]:
                env = {"szse_fr_price_before": px, "var:szse_reg_"+field: q*SCALE,
                       f"szse_sc_{pool}_position": min(q*after, cap)}
                env["scope:fr_old_max_shares"] = calculate(bound, env)
                self.assertEqual(calculate(diff, env), min(q*px, cap) - min(q*after, cap))

    def test_debt_write_down_keeps_cents(self):
        cut = block(effect("ext_v09_diplomacy"), "name = real_cut value")
        env = {"scope:lot_sh": 36*SCALE, "scope:p_px": 1_099_000, "scope:max_cut": 400*SCALE}
        self.assertEqual(calculate(cut, env), 39_564_000)

    def test_large_forced_sale_rounds_up_only_for_a_shortfall(self):
        for pool in POOLS:
            name = f"szse_sc_{pool}_large_sale_whole"
            need = f"var:szse_reg_issuer.szse_sc_{pool}_sale_need"
            qty = formula("securities_credit", f"szse_sc_{pool}_sale_qty")
            self.assertIn(f"{need} > {name}_value", qty)
            for cash, px, expected in [(900_000_000, 1000, 900_000), (900_000_001, 1000, 900_001),
                                       (999_999_999, 100, 1_000_000)]:
                env = {need: cash*SCALE, "var:szse_cap_price": px*SCALE}
                env[name] = calculate(formula("securities_credit", name), env)
                proceeds = calculate(formula("securities_credit", name+"_value"), env)
                self.assertEqual(min(1_000_000, env[name]//SCALE + (proceeds < env[need])), expected)

    def test_delisting_conserves_cash(self):
        text = effect("ext_macro_impact")
        parts = {n: block(text, f"name = liq_{n} value") for n in ("scaled", "st", "co", "hh", "rem")}
        for shares in [(100_000_000, 0, 0, 0), (1, 1, 1, 0), (0, 0, 0, 1), (3, 5, 7, 11)]:
            for cash in (1, 999_999_999*SCALE+12345, 1_000_000_000*SCALE):
                env = {"var:szse_reg_issuer_cash": cash, "var:szse_reg_shares": sum(shares)*SCALE}
                for field, q in zip(("state", "company_shares", "household", "founder"), shares):
                    env["var:szse_reg_"+field] = q*SCALE
                for name, expr in parts.items():
                    env["scope:liq_"+name] = calculate(expr, env)
                payouts = [env["scope:liq_"+n] for n in ("st", "co", "hh", "rem")]
                self.assertGreaterEqual(min(payouts), 0)
                self.assertEqual(sum(payouts), cash)
                if shares[0] == sum(shares) and cash % SCALE == 0:
                    self.assertEqual(payouts[0], cash)
        self.assertLess(text.index("add = scope:liq_hh"), text.index("name = szse_reg_issuer_cash value = 0"))

    def test_conversion_and_issuance_guards(self):
        body = block(effect("ext_governance"), "szse_ext_co_debt_to_equity_effect")
        payment = body.index("name = szse_state_cash subtract")
        for condition in (">= 1", "<= 1000000", "<= scope:d2e_sh_room"):
            self.assertLess(body.index("scope:d2e_new_sh "+condition), payment)
        calls = {"capital": 1, "company_actions": 1, "auto_financing": 1,
                 "ext_governance": 3, "ext_v11_expansion": 1}
        for file, count in calls.items():
            self.assertEqual(effect(file).count("szse_fr_issue_invalidate_effect = yes"), count)
        reset = block(effect("finance_readings"), "szse_fr_issue_invalidate_effect")
        for pool in POOLS:
            self.assertIn(f"szse_fr_{pool}_dirty value = 1", reset)

    def test_bond_actions_and_labels(self):
        gui = read("gui/szse_visuals.gui")
        for bank in (1, 2, 3):
            for pool in POOLS:
                self.assertIn(f"GetScriptedGui('szse_cb_b{bank}_{pool}_subscribe').Execute", gui)
        self.assertIn("GetScriptedGui('szse_cb_repay').Execute", gui)
        for lang in ("english", "simp_chinese"):
            labels = read(f"localization/{lang}/szse_corporate_bonds_l_{lang}.yml")
            for key in re.findall(r'text = "(SZSE_CB_\w+)"', gui):
                self.assertIn(key+":", labels)
