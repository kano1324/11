"""Cross-system regressions for treasury, governance and overseas positions."""
import re
import unittest

if __package__:
    from .test_round9 import SCALE, block, calculate, effect, formula, read
else:
    from test_round9 import SCALE, block, calculate, effect, formula, read


class Extensions(unittest.TestCase):
    def test_interest_between_service_days(self):
        day = formula("bonds", "szse_bond_lot_accrual_day")
        accrual = formula("bonds", "szse_bond_lot_accrual")
        live = block(formula("ext_bonds", "szse_ext_bond_lot_interest"), "if")
        self.assertIn("var:szse_bond_status < 3", block(live, "limit"))
        for today, due, elapsed in ((100, 180, 0), (110, 180, 10), (118, 115, 15)):
            env = {"game_date": today*SCALE, "var:szse_bond_due": due*SCALE,
                   "var:szse_bond_last_accrual": 100*SCALE, "var:szse_bond_principal": 36_500*SCALE,
                   "var:szse_bond_coupon": 5*SCALE, "var:szse_bond_owed": SCALE//2,
                   "szse_bond_lot_carry": 3*SCALE}
            env["szse_bond_lot_accrual_day"] = calculate(day, env)
            env["szse_bond_lot_accrual"] = calculate(accrual, env)
            interest = calculate(live.split("}", 1)[1], env)
            self.assertEqual(interest, (5*elapsed+3)*SCALE + SCALE//2)
            for file, name, clean in (
                ("ext_bonds", "szse_ext_bond_lot_buy_dirty", "szse_ext_bond_lot_buy_price"),
                ("ext_bonds", "szse_ext_bond_lot_sell_dirty", "szse_ext_bond_lot_sell_price"),
                ("ext_v12_secondary_ycc", "szse_v12_sec_ask_dirty", "szse_v12_sec_ask_clean"),
                ("ext_v12_secondary_ycc", "szse_v12_ai_max_bid_dirty", "szse_v12_ai_max_bid_clean"),
            ):
                quote = calculate(formula(file, name), {clean: 36_500*SCALE,
                                                        "szse_ext_bond_lot_interest": interest})
                self.assertEqual(quote, 36_500*SCALE + interest)
        for file in ("ext_bonds", "ext_v10_monetary"):
            self.assertIn("name = bb_owed value = szse_ext_bond_lot_interest", effect(file))

    def test_coupon_carry_consumed_once(self):
        lock = block(effect("ext_bonds"), "szse_ext_lock_coupon_effect")
        self.assertLess(lock.index("szse_bond_lot_accrual"), lock.index("szse_bond_last_accrual"))
        pay = block(effect("bonds"), "szse_bond_lot_service_effect")
        self.assertLess(pay.index("name = szse_bond_owed add"), pay.index("remove_variable = szse_bond_coupon_carry"))
        for file, action, change in (
            ("ext_bonds", "bond_swap", "name = szse_bond_coupon value"),
            ("ext_v09_diplomacy", "v09_collect_debt_to_equity", "name = szse_bond_principal subtract"),
            ("ext_v09_diplomacy", "v09_default_orderly", "name = szse_bond_principal subtract"),
        ):
            body = block(effect(file), f"szse_ext_{action}_effect")
            self.assertLess(body.index("szse_ext_lock_coupon_effect = yes"), body.index(change))
        for path in ("forced", "repudiate"):
            body = block(effect("ext_v09_diplomacy"), f"szse_ext_v09_default_{path}_effect")
            self.assertIn("remove_variable = szse_bond_coupon_carry", body)

    def test_diplomatic_debt_and_secondary_trade_require_settlement(self):
        source = effect("ext_v09_diplomacy")
        mint = block(source, "szse_ext_v09_mint_diplomatic_bond_effect")
        for check in ("var:szse_bond_id =", "var:szse_bond_buyer =", "var:szse_bond_principal ="):
            self.assertLess(mint.index(check), mint.index("name = mint_ok value = 1"))
        for name, action in (("directed_loan", "name = szse_state_cash subtract = 50000"),
                             ("securitize_reparations", "name = szse_v09_rep_securitized")):
            body = block(source, f"szse_ext_v09_{name}_effect")
            self.assertLess(body.index("szse_ext_v09_mint_diplomatic_bond_effect"), body.index("scope:mint_ok = 1"))
            self.assertLess(body.index("scope:mint_ok = 1"), body.index(action))
        conversion = block(source, "szse_ext_v09_collect_debt_to_equity_effect")
        self.assertLess(conversion.index("var:szse_fex_lot_target ="), conversion.index("name = szse_bond_principal subtract"))
        transfer = block(effect("ext_v12_secondary_ycc"), "szse_ext_v12_sec_execute_buyer_transfer_effect")
        self.assertLess(transfer.index("var:szse_v12_pool_delta > 0"), transfer.index("name = szse_bond_holdings"))

    def test_sovereign_fund_and_special_dividend(self):
        governance = effect("ext_governance")
        for source in (governance, effect("ext_v11_expansion")):
            self.assertIn("szse_ext_capital_controls_active = 0", source)
            self.assertIn("var:szse_reg_issuer_cash <= 999990000", source)
            after = source.split("szse_bond_subscribe_effect = yes", 1)[1]
            self.assertIn("szse_ext_swf_cash_result_effect = yes", after)
        den = block(governance, "name = sp_den value")
        for field, abbr in (("state", "st"), ("company_shares", "co"), ("household", "hh"), ("founder", "fd")):
            expr = block(governance, f"name = sp_{abbr} value")
            for total, qty in ((100_000_000, 500), (1, 1), (67_890_123, 2_345_678), (100_000_000, 100_000_000)):
                env = {"scope:sp_den": calculate(den, {"var:szse_reg_shares": total*SCALE}),
                       f"var:szse_reg_{field}": qty*SCALE, "scope:sp_pool": 200_000*SCALE}
                self.assertEqual(calculate(expr, env), 200_000*qty//total*SCALE)

    def test_locked_repo_deposits(self):
        bank = effect("ext_v13_bank_telegraph")
        self.assertIn("szse_ext_$SRC$_free_state_deposits", block(bank.split("name = ib_st_mv", 1)[1], "value"))
        for k in ("b_dep", "c_st"):
            self.assertIn("szse_ext_$BANK$_free_state_deposits", block(bank, f"name = {k} value"))
        repo = effect("ext_bonds")
        for b in (1, 2, 3):
            free = formula("ext_governance", f"szse_ext_b{b}_free_state_deposits")
            self.assertIn(f"var:szse_ext_repo_bank = {b}", block(free, "limit"))
            locked = free.split("if =", 1)[0] + block(free, "if").split("}", 1)[1]
            field = f"var:szse_banking_b{b}_state_deposits"
            for amount in (0, 10000, 13000):
                self.assertEqual(calculate(locked, {field: amount*SCALE, "szse_ext_repo_principal": 10000*SCALE}),
                                 max(0, amount-10000)*SCALE)
            payment = block(repo.split(f"var:szse_ext_repo_bank = {b} ", 1)[1], "name = rp_pay_p value")
            actual = calculate(payment, {field: 11000*SCALE, f"var:szse_banking_b{b}_reserves": 15000*SCALE,
                                         "scope:rp_prin": 10000*SCALE+SCALE//2})
            self.assertEqual(actual, 10000*SCALE+SCALE//2)

    def test_overseas_exit_lots(self):
        source = effect("ext_foreign")
        for kind in ("war", "rep"):
            for pool in ("co", "hh"):
                key = f"{kind}_{pool}"
                size = block(source, f"name = {key}_sh_sold value")
                pay = block(source, f"name = {key}_pay value")
                for shares, price, cash in ((1, 90000, 100), (9, 125000, 100), (10, 12500000, 124),
                                            (1_500_000, 10000*SCALE, 3_000_000_000)):
                    env = {"investment_pool": cash*SCALE, f"scope:{kind}_px": price, f"scope:{key}_sh": shares*SCALE}
                    qty = calculate(size, env)
                    self.assertEqual(qty, min(shares, min(cash, 800_000_000)*SCALE//price)*SCALE)
                    env[f"scope:{key}_sh_sold"] = qty
                    self.assertEqual(calculate(pay, env), qty//SCALE*price)
        for pool in ("adr", "hh"):
            self.assertNotIn(f"var:szse_fex_lot_{pool}_sh >= 10 ", source)
        gc = block(source, "szse_fex_gc_player_lots_effect")
        self.assertEqual(gc.count("is_ai = no"), 1)  # GC owner only, never drop a live player target.
        self.assertIn("var:szse_fex_lot_frozen_div <= 0", gc)
        self.assertEqual(gc.count("type = szse_financial_sanction"), 2)

    def test_legacy_positions_survive_market_reentry(self):
        source = effect("ext_foreign")
        migrate = block(source, "szse_fex_migrate_legacy_lots_effect")
        month = block(source, "szse_ext_global_markets_month_effect")
        reset = "name = szse_fex_player_shares value = 0"
        self.assertNotIn(reset, month)
        self.assertLess(migrate.index("exists = scope:szse_fex_lot"), migrate.index(reset))
        self.assertLess(migrate.index("name = szse_fex_lot_shares add"), migrate.index(reset))
        self.assertIn("remove_variable = szse_fex_v14_migrated", migrate)
        for company in migrate.split("every_company =")[1:]:
            self.assertLess(company.index("exists = scope:szse_fex_co_lot"),
                            company.index("name = szse_fex_co_v14_migrated value = 1"))

    def test_frozen_ipo_recovery(self):
        count = formula("capital", "szse_cap_active_count")
        tick = block(effect("capital"), "szse_cap_tick_effect")
        for path in (count, tick):
            self.assertIn("variable = szse_reg_entries", path)
            self.assertIn("var:szse_reg_issuer = scope:szse_cap_pending_country", path)
            self.assertIn("var:szse_cap_status = 2", path)
            self.assertNotIn("every_company", path)
        self.assertIn("szse_cap_refund_effect = yes", tick)
        arm = block(effect("capital"), "szse_cap_schedule_effect")
        self.assertIn("szse_cap_today > var:szse_cap_next_tick", arm)
        self.assertIn("name = szse_cap_next_tick value = szse_ipo_tomorrow", arm)
        event = block(read("events/szse_capital.txt"), "immediate")
        self.assertIn("szse_cap_today >= var:szse_cap_next_tick", event)
        self.assertLess(event.index("remove_variable = szse_cap_next_tick"), event.index("szse_cap_tick_effect = yes"))
        self.assertLess(event.index("szse_cap_tick_effect = yes"), event.index("szse_cap_schedule_effect = yes"))

    def test_calendar_recovery_uses_normal_tick(self):
        timer = block(effect("calendar"), "szse_calendar_ensure_effect")
        event = block(read("events/szse_calendar.txt"), "immediate")
        for entry in (timer, event):
            self.assertEqual(entry.count("szse_calendar_tick_effect = yes"), 1)
            self.assertIn("has_variable = szse_calendar_next", entry)
        tick = block(effect("calendar"), "szse_calendar_tick_effect")
        self.assertLess(tick.index("szse_reg_reconcile_effect"), tick.index("szse_banking_tick_effect"))
        calls = re.findall(r"(szse_\w+_effect) = yes", tick)
        self.assertEqual(len(calls), len(set(calls)))
        self.assertIn("szse_ext_global_markets_month_effect", calls)
