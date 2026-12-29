"""Domestic bank and bond settlement checks for the offline test suite."""
import unittest

if __package__:
    from .test_round9 import SCALE, POOLS, block, calculate, effect, formula, read
else:
    from test_round9 import SCALE, POOLS, block, calculate, effect, formula, read


class Banking(unittest.TestCase):
    def test_regular_capitalization_at_pre_issue_nav(self):
        script = effect("banking")
        issue = block(script, "szse_banking_capitalize_effect")
        self.assertIn("szse_ap_divide_bits_effect = yes", issue)
        self.assertLess(issue.index("var:szse_banking_units_transfer <="),
                        issue.index("name = szse_$POOL$_cash subtract"))
        for bank in (1, 2, 3):
            for pool in POOLS:
                caller = block(script, f"szse_banking_b{bank}_{pool}_capitalize_effect")
                self.assertIn(f"BANK = b{bank} POOL = {pool}", caller)
        for units, equity, cash in (
            (80_000_000*SCALE, 80_000_000*SCALE, 1_000),
            (500_000_000*SCALE, 500_000_000*SCALE, 1_000),
            (900_000_000*SCALE+123, 987_654_321*SCALE+72, 100_000),
            (1_000*SCALE, 3_000_000_000*SCALE, 1_000),
            (123_456*SCALE+789, 1_234*SCALE+7, 10_000),
        ):
            with self.subTest(units=units, equity=equity, cash=cash):
                env = {"var:szse_banking_transfer": cash*SCALE,
                       "szse_banking_$BANK$_units": units, "var:szse_ap_den": equity}
                src = calculate(block(issue, "name = szse_ap_src value"), env)
                mul = calculate(block(issue, "name = szse_ap_mul value"), env)
                env["var:szse_ap_mul"] = mul
                quotient = issue if units > 800_000_000*SCALE else issue.split("else =", 1)[1]
                env["scope:bank_issue_q"] = calculate(block(quotient, "name = bank_issue_q value"), env)
                env["var:szse_ap_result"] = (src//SCALE * mul//equity)*SCALE
                result = calculate(block(issue, "name = szse_banking_units_transfer value"), env)
                self.assertEqual(result, cash*SCALE*units//equity)

    def test_partial_payment_and_recovery_keep_cents(self):
        request = 999_999_999*SCALE+12345
        for room in (0, 999, 5555, 800_000_001*SCALE+43210, request):
            env = {"var:szse_banking_request": request, "szse_banking_owed_cents": 0,
                   "var:szse_banking_principal": request, "szse_cr_contract_payment_cash": request,
                   "szse_banking_payment_room": room}
            raw = calculate(formula("banking", "szse_banking_pay_raw"), env)
            self.assertEqual(raw, room)
            for file, name in (("banking", "szse_banking_pay"), ("credit_recovery", "szse_cr_recovery_payable")):
                self.assertEqual(calculate(formula(file, name), {name+"_raw": raw}), room//1000*1000)

    def test_holder_capacity_is_not_issuer_default(self):
        triggers = read("common/scripted_triggers/szse_corporate_bonds.txt")
        self.assertNotIn("var:szse_reg_issuer_cash <=", block(triggers, "szse_cb_payment_ready"))
        self.assertIn("var:szse_reg_issuer_cash <=", block(triggers, "szse_cb_record_ready"))
        tick = block(effect("corporate_bonds"), "szse_cb_contract_tick_effect")
        self.assertLess(tick.index("szse_cb_accrue_effect"), tick.index("szse_cb_payment_ready"))
        self.assertLess(tick.index("szse_cb_holder_room >= 0.01"), tick.index("name = szse_cb_missed add"))

    def test_sovereign_proceeds_follow_verified_registration(self):
        subscribe = block(effect("bonds"), "szse_bond_subscribe_effect")
        register = block(effect("bonds"), "szse_bond_register_lot_effect")
        self.assertNotIn("add_treasury", subscribe)
        self.assertLess(register.index("clear_saved_scope = szse_bond_new"), register.index("create_container"))
        for check in ("exists = scope:szse_bond_new", "var:szse_bond_id =", "var:szse_bond_principal ="):
            self.assertLess(register.index(check), register.index("add_treasury"))
        refund = subscribe.split("var:szse_bond_registered = 0", 1)[1]
        for pool in POOLS:
            self.assertIn(f"name = szse_{pool}_cash add", refund)
        self.assertIn("add_investment_pool", refund)
        self.assertIn("szse_bond_bank_rollback_effect = yes", refund)
        rollback = block(effect("bonds"), "szse_bond_bank_rollback_effect")
        self.assertNotIn("add_treasury", rollback)
        for bank in (1, 2, 3):
            self.assertIn(f"szse_banking_b{bank}_reserves add = scope:szse_bond_issuer.var:szse_bond_purchase", rollback)
