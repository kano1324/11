"""IPO and retail funding checks using the exchange's raw fixed-point evaluator."""
import unittest

if __package__:
    from .test_round9 import POOLS, SCALE, block, calculate, effect, formula, read
else:
    from test_round9 import POOLS, SCALE, block, calculate, effect, formula, read


class Enterprise(unittest.TestCase):
    def test_asset_cap(self):
        assets = formula("capital", "szse_cap_assets")
        for unit in (10_000, 12_500):
            for qty in (0, 1, 73_787, 79_999, 80_000, 100_000, 130_000):
                env = {"var:szse_reg_company.var:szse_fin_owned": qty*SCALE,
                       "szse_cap_asset_unit": unit*SCALE}
                self.assertEqual(calculate(assets, env), min(1_000_000_000, qty*unit)*SCALE)

    def test_restricted_proceeds(self):
        restricted = formula("capital", "szse_cap_restrict_pounds")
        for cents in (1, 99_999, 100_000, 100_001, 2_400_000_000, 99_999_999_999, 100_000_000_000):
            for share in (0, 70, 80, 90, 100):
                env = {"var:szse_cp_proceeds": cents*SCALE,
                       "var:szse_cap_expansion_share": share*SCALE}
                self.assertEqual(calculate(restricted, env), cents*share//100 * (SCALE//100))

    def test_frozen_cash_round_trip(self):
        plan = block(effect("capital"), "szse_cap_plan_effect")
        deliver = block(effect("capital"), "szse_cap_deliver_effect")
        for pool in POOLS:
            freeze = block(plan, f"name = szse_cp_{pool}_cents value")
            refund = block(deliver, f"name = szse_{pool}_cash add")
            for cents in (1, 899_999_999, 900_000_001, 1_000_000_000, 33_333_333_300):
                pounds = cents*(SCALE//100)
                escrow = calculate(freeze, {f"var:szse_cap_{pool}_amount": pounds})
                self.assertEqual(escrow, cents*SCALE)
                self.assertEqual(calculate(refund, {f"prev.var:szse_cp_{pool}_refund": escrow}), pounds)

    def test_grant_migration_and_repayment(self):
        repayable = formula("values", "szse_household_grant_repayable")
        fallback = block(repayable, "else_if").split("}", 1)[1]
        for returned in (0, 4000, 5000, 6000):
            env = {"var:szse_household_grant_inflow": 5000*SCALE,
                   "szse_household_grant_returned_display": returned*SCALE}
            self.assertEqual(calculate(fallback, env), max(0, 5000-returned)*SCALE)
        funding = effect("pool_funding")
        init = block(funding, "szse_pool_funding_initialize_effect")
        self.assertIn("name = szse_household_grant_outstanding value = szse_household_grant_repayable", init)
        repay = block(funding, "szse_household_grant_return_effect")
        self.assertIn("szse_state_withdraw_capacity >= szse_household_grant_amount", block(repay, "limit"))
        self.assertIn("name = szse_pool_source_actual value = szse_household_grant_amount", repay)
        self.assertEqual(repay.count("add_treasury = var:szse_pool_source_actual"), 1)
        for field in ("cash", "grant_outstanding"):
            self.assertIn(f"name = szse_household_{field} subtract = var:szse_pool_source_actual", repay)
        self.assertIn("name = szse_household_grant_returned add = var:szse_pool_source_actual", repay)

    def test_monthly_profit_and_pricing(self):
        estimate = formula("finance_cache", "szse_fin_period_estimate")
        for days in (28, 29, 30, 31, 62, 365):
            for weekly in (1, 7000*SCALE-1, 30_000_000*SCALE, 40_000_000*SCALE+1):
                for sign in (-1, 1):
                    env = {"var:szse_fin_weekly": sign*weekly, "szse_fin_period_days": days*SCALE}
                    self.assertEqual(calculate(estimate, env), sign*weekly*days//7)
        factor = block(formula("capital", "szse_cap_profit_factor"), "if").rsplit("}", 1)[1]
        for profit, expected in ((-180_000_000, 70), (10_000_000, 106), (180_000_000, 130)):
            env = {"var:szse_reg_company.var:szse_fin_ema": profit*SCALE,
                   "szse_cap_assets": 1_000_000_000*SCALE}
            self.assertEqual(calculate(factor, env), expected*(SCALE//100))

    def test_high_leverage_fragility(self):
        fragility = formula("cycle", "szse_cycle_fragility_source")
        for leverage, expected in ((0, 0), (2, 40), (5, 100), (1_000_000_000, 100)):
            env = {"szse_cycle_leverage_source": leverage*SCALE}
            self.assertEqual(calculate(fragility, env), expected*(SCALE//100))

    def test_auction_deadline_recovery(self):
        scheduler = block(effect("trading"), "szse_tr_order_schedule_effect")
        self.assertIn("NOT = { has_variable = szse_tr_order_next }", scheduler)
        event = block(read("events/szse_trading.txt"), "immediate")
        self.assertIn("has_variable = szse_tr_order_next", block(event, "limit"))
        self.assertLess(event.index("remove_variable = szse_tr_order_next"),
                        event.index("szse_tr_order_tick_effect = yes"))
