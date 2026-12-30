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
            if op == "round" and arg == "yes":
                acc = (acc + SCALE//2)//SCALE * SCALE
                continue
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
        payout = block(text, "szse_ext_liquidation_share_effect")
        self.assertIn("szse_ap_divide_effect = yes", payout)
        self.assertIn("name = szse_ap_total value = var:szse_reg_shares", text)
        self.assertIn("name = szse_ap_request value = var:$HOLDING$", payout)
        calls = re.findall(r"HOLDING = szse_reg_(\w+) PAYOUT = liq_(\w+)", text)
        self.assertEqual(calls, [("state", "st"), ("company_shares", "co"), ("household", "hh")])
        pennies = block(text, "name = szse_ap_budget value")
        pounds = block(payout, "name = $PAYOUT$ value")
        balance = block(text, "name = liq_rem value")
        divide = block(effect("allocations"), "szse_ap_divide_bits_effect")
        bits = [int(b) for b in re.findall(r"szse_ap_bit value = (\d+) \} szse_ap_bit_step_effect", divide)]
        self.assertEqual(bits, [1 << i for i in reversed(range(47))])

        for shares in [(1, 99_999_999, 0, 0), (1, 1, 1, 0), (0, 0, 0, 1), (3, 5, 7, 11)]:
            for cash in (1, 99_000, 999_999_999*SCALE+12345, 10**9*SCALE, 10**12*SCALE):
                env = {"var:szse_reg_issuer_cash": cash}
                use_cents = cash <= 10**9*SCALE
                budget = calculate(pennies, env)//SCALE if use_cents else cash//SCALE
                for (_, tag), q in zip(calls, shares):
                    # Mirror the binary allocator with the bit sequence read from the mod.
                    result = rem = 0
                    for bit in bits:
                        carry, rem = divmod(2*rem + (q if budget & bit else 0), sum(shares))
                        result = 2*result + carry
                    env["var:szse_ap_result"] = checked(result*SCALE)
                    value = calculate(pounds, env) if use_cents else result*SCALE
                    self.assertEqual(value, budget*q//sum(shares) * (1000 if use_cents else SCALE))
                    env["scope:liq_"+tag] = value
                residue = calculate(balance, env)
                self.assertGreaterEqual(residue, 0)
                self.assertEqual(sum(env["scope:liq_"+tag] for _, tag in calls) + residue, cash)
        self.assertLess(text.index("add = scope:liq_hh"), text.index("name = szse_reg_issuer_cash value = 0"))

    def test_delisted_positions_leave_nav_and_credit(self):
        archive = block(effect("registry"), "szse_reg_reconcile_effect")
        self.assertIn("name = szse_reg_listed value = 0", archive)
        self.assertIn("szse_fr_issue_invalidate_effect = yes", archive)
        for pool in POOLS:
            self.assertIn("var:szse_reg_listed = 1", formula("market", f"szse_mkt_{pool}_securities"))
        cache = block(effect("securities_credit"), "szse_sc_cache_record_effect")
        self.assertIn("OR = { var:szse_reg_status = 1 var:szse_reg_issuer_cash > 0 }", cache)

    def test_sale_removes_collateral_before_repayment(self):
        for pool in POOLS:
            sale = effect("trading").split(f"szse_tr_{pool}_closed_side = 2", 1)[1]
            repay = sale.index(f"szse_sc_{pool}_repay_effect = yes")
            self.assertLess(sale.index(f"szse_sc_{pool}_collateral add"), repay)
            self.assertLess(sale.index(f"szse_sc_{pool}_shares subtract"), repay)
            self.assertLess(sale.index(f"szse_{pool}_cash add"), repay)

    def test_split_keeps_dividend_base_and_only_current_history(self):
        price = formula("cycle", "szse_cycle_market_cap_source")
        dividend = formula("dividends", "szse_div_gross_raw")
        for q, px, expected in [(10**6, 29*SCALE, 2_900_000), (10**8, 29_000, 2_900_000),
                                (10**8, 100_000*SCALE, 800_000_000)]:
            cap = calculate(price, {"var:szse_reg_shares": q*SCALE, "var:szse_cap_price": px})
            env = {"szse_cycle_market_cap_source": cap, "szse_pd_div_cash": 800_000_000*SCALE,
                   "var:szse_reg_shares": q*SCALE, "var:szse_cap_price": px}
            self.assertEqual(calculate(dividend, env), expected*SCALE)
        split = block(effect("ext_governance"), "szse_ext_stock_split_effect")
        ready = formula("securities_credit", "szse_sc_history_ready_safe")
        for body in (split, ready):
            self.assertIn("szse_sc_revision_safe = szse_auto_revision", body)
        self.assertLess(split.index("name = szse_sc_revision add"), split.index("name = szse_cap_mechanical_revision add"))

    def test_high_value_market_and_capital(self):
        macro = effect("ext_v08_coupling")
        cap = calculate(block(macro, "name = co_mcap value"), {
            "szse_cycle_market_cap_source": 10**13*SCALE,
            "var:szse_reg_shares": 10**8*SCALE, "var:szse_cap_price": 100_000*SCALE})
        ratio = block(macro.split("name = w_ratio_now", 1)[1], "value")
        self.assertEqual(calculate(ratio, {"scope:mcap_sum": cap, "gdp": 5_000_000*SCALE}), 400*SCALE)
        self.assertEqual(calculate(formula("capital", "szse_cap_strategic_pounds"),
                                   {"var:szse_cap_minimum": 10**9*SCALE}), 10_000_000*SCALE)
        env = {"szse_auto_paid_principal": 1_500_000_000*SCALE, "szse_auto_total_in": 100_000_000*SCALE,
               "var:szse_auto_company_principal_snapshot": 900_000_000*SCALE}
        env["szse_auto_principal_after_in"] = calculate(formula("autonomy", "szse_auto_principal_after_in"), env)
        self.assertEqual(calculate(formula("autonomy", "szse_auto_company_in_raw"), env), 60_000_000*SCALE)

    def test_large_funding_buffers(self):
        for pool, rate in (("company", 25000), ("household", 33333)):
            name = f"szse_auto_{pool}_exposure"
            reserve = formula("autonomy", name+"_reserve")
            for exposure in (1, 99999*SCALE+678, 10**10*SCALE+99, 10**13*SCALE):
                self.assertEqual(calculate(reserve, {name: exposure}), exposure*rate//SCALE)

    def test_bank_recap_respects_room_at_original_nav(self):
        bank = effect("ext_v13_bank_telegraph")
        nav = block(bank, "szse_ext_v13_nav_floor_effect")
        room = formula("ext_v13_bank_telegraph", "szse_v13_recap_unit_room")
        self.assertIn("szse_ap_divide_bits_effect = yes", nav)
        self.assertIn("max = scope:rc_res_room", block(bank, "szse_ext_v13_resolution_funding_effect"))
        self.assertIn("max = scope:rc_cap", block(bank, "szse_ext_v13_bank_bailin_single_effect"))

        def allocation(count, rate, base, limit):
            if not count:
                return 0
            env = {"scope:nav_n": count*SCALE, "scope:nav_rate": rate*SCALE,
                   "scope:nav_base": base*SCALE, "$LIMIT$": limit*SCALE}
            env["scope:nav_r"] = calculate(block(nav, "name = nav_r value"), env)
            if rate > 800_000_000 and base < 1:
                quotient = nav
            elif rate > 800_000_000:
                quotient = nav.split("else_if = {", 1)[1]
            else:
                quotient = nav.split("else = {", 1)[1]
            env["scope:nav_q"] = calculate(block(quotient, "name = nav_q value"), env)
            if env["scope:nav_q"]*count > limit*SCALE:
                return limit
            env["scope:nav_value"] = calculate(block(nav, "name = nav_value value"), env)
            env["var:szse_ap_result"] = (count*env["scope:nav_r"]//env["scope:nav_base"])*SCALE
            tail = nav.split("szse_ap_divide_bits_effect = yes", 1)[1]
            return calculate(block(tail, "name = nav_value value"), env)//SCALE

        for units, expected in [(750_000_000, 3333), (900_000_000, 1111), (10**9, 0)]:
            available = calculate(room, {"scope:rc_pre_u": units*SCALE})//SCALE
            cash = allocation(available, 10_000, units, 500_000)
            self.assertEqual(cash, expected)
            company = cash*60//100
            state = cash-company if cash-company >= 1000 else 0
            issued = [allocation(x, units, 10_000, 800_000_000) for x in (state, company)]
            self.assertEqual(issued, [x*units//10_000 for x in (state, company)])
            self.assertLessEqual(sum(issued), available)

    def test_repayment_preview_matches_accrual(self):
        preview = formula("corporate_bonds", "szse_cb_owed_today_cents")
        accrue = block(effect("corporate_bonds"), "szse_cb_accrue_effect")
        self.assertEqual(block(preview, "limit").split(), block(accrue, "limit").split())
        self.assertIn("value = szse_cb_owed_cents", preview)
        rounded = preview[preview.index("value = {"):preview.rindex("}")]
        raw = formula("corporate_bonds", "szse_cb_owed_today_raw")
        for owed, accrual in [(0, 0), (900, 13698), (9_999_999_900, 1200)]:
            due = calculate(raw, {"var:szse_cb_owed": owed, "szse_cb_accrual": accrual})
            self.assertEqual(calculate(rounded, {"szse_cb_owed_today_raw": due}), (owed+accrual)//1000*1000)
        days = formula("corporate_bonds", "szse_cb_company_contract_days_left")
        self.assertIn("var:szse_cb_status = 1", days)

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
        for amount in (1000, 10000, 100000):
            self.assertIn(
                f"EqualTo_CFixedPoint(GetPlayer.MakeScope.ScriptValue('szse_banking_amount'), '(CFixedPoint){amount}')",
                gui,
            )

    def test_pr1_p2_followup_guards(self):
        # 1. Event recap options check reserve/unit headroom & require real spent >= threshold
        v08_ev = read("events/szse_v08_crisis_events.txt")
        self.assertIn("var:szse_banking_b1_reserves <= 999990000", v08_ev)
        self.assertIn("var:szse_banking_b2_reserves <= 999985000", v08_ev)
        self.assertIn("scope:recap_spent >= 10000", v08_ev)
        self.assertIn("scope:recap_spent >= 5000", v08_ev)
        story_ev = read("events/szse_story_events.txt")
        self.assertIn("var:szse_banking_b1_reserves <= 999985000", story_ev)
        self.assertIn("var:szse_banking_b1_reserves <= 999980000", story_ev)
        self.assertEqual(story_ev.count("scope:recap_spent >= 5000"), 2)

        # 2. NAV floor extreme fractional-unit guard returns LIMIT+1; syndicate takeover requires real equity injection
        bank = effect("ext_v13_bank_telegraph")
        self.assertIn("name = nav_q value = { value = $LIMIT$ add = 1 }", bank)
        self.assertIn("scope:nav_q > scope:nav_q_lim", bank)
        res = block(bank, "szse_ext_v13_resolution_funding_effect")
        self.assertIn("limit = { OR = { scope:eq_st >= 1 scope:eq_co >= 1 } }", res)

        # 3. Autonomy bond_ratio & free_units and corporate_bonds cents use overflow-safe reciprocal scaling
        auto = read("common/script_values/szse_autonomy.txt")
        self.assertEqual(auto.count("szse_as_company_assets > 800000000000"), 2)
        self.assertEqual(auto.count("szse_as_household_assets > 800000000000"), 2)
        for fn in ("szse_auto_company_free_units", "szse_auto_household_free_units"):
            self.assertNotIn("divide = 100000", formula("autonomy", fn))
        for fn in ("szse_cb_owed_cents", "szse_cb_pay", "szse_cb_owed_today_cents"):
            self.assertNotIn("divide = 100000", formula("corporate_bonds", fn))
        # Numerical check at 950M (above 922.34M divide=100000 cliff)
        preview = formula("corporate_bonds", "szse_cb_owed_today_cents")
        rounded = preview[preview.index("value = {"):preview.rindex("}")]
        self.assertEqual(calculate(rounded, {"szse_cb_owed_today_raw": 950_000_000_12345}), 950_000_000_12000)

        # 4. Fullscreen company & subject rows clear szse_ui_sub_tr
        ext_gui = read("gui/szse_ext_panels.gui")
        vis_gui = read("gui/szse_visuals.gui")
        self.assertIn("Clear('szse_ui_sub_tr')", ext_gui.split("type szse_ext_full_subject_row", 1)[1].split("type szse_ext_full_subject_order", 1)[0])
        self.assertIn("Clear('szse_ui_sub_tr')", vis_gui.split("type szse_full_company_row", 1)[1].split("text = \"SZSE_D_LISTED\"", 1)[0])

    def test_bugfix_bundle_20261230(self):
        # 1. Credit rating atomic components + REO deduplication cap (-24 max)
        bus = read("common/script_values/szse_ext_v08_bus.txt")
        for part in ("szse_cr_part_rank", "szse_cr_part_mod_debt", "szse_cr_part_vanilla_debt",
                     "szse_cr_part_default_hist", "szse_cr_part_inst_macro", "szse_cr_part_inflation", "szse_cr_part_reo"):
            self.assertIn(f"add = {part}", block(bus, "szse_ext_calc_credit_rating"))
        reo_cr = block(bus, "szse_cr_part_reo")
        self.assertIn("min = -24", reo_cr)
        self.assertIn("scaled_debt >= 0.70", reo_cr)
        self.assertIn("szse_ext_v10_infl_t3", reo_cr)

        # 2. Yield curve 5Y single-source interpolation + REO yield cap (+2.50% max)
        ext_b = read("common/script_values/szse_ext_bonds.txt")
        self.assertIn("max = 2.5", block(ext_b, "szse_ext_reo_yield_adj"))
        self.assertIn("szse_ext_reo_yield_adj", block(ext_b, "szse_ext_bond_rate_1y"))
        self.assertIn("szse_ext_war_yield_penalty", block(ext_b, "szse_ext_bond_rate_1y"))
        r5 = block(ext_b, "szse_ext_bond_rate_5y")
        self.assertIn("szse_ext_bond_rate_1y", r5)
        self.assertIn("szse_ext_bond_rate_10y_natural", r5)
        # Verify smooth monotonic curve numerically under REO stress (1Y=2.83, 5Y=4.67, 10Y=6.19, 30Y=7.04)
        env_yc = {
            "szse_ext_bond_rate_1y": int(2.83 * SCALE),
            "szse_ext_bond_rate_10y_natural": int(6.19 * SCALE),
            "szse_v12_ycc_active": 0,
            "szse_v12_ycc_effective_cut": 0,
        }
        r5_val = calculate(r5.split("if = {", 1)[0] + "}", env_yc)
        self.assertGreater(r5_val, env_yc["szse_ext_bond_rate_1y"])
        self.assertLess(r5_val, env_yc["szse_ext_bond_rate_10y_natural"])

        # 3. Private pool inflow throttle, symmetric outflow, overflow safety >£1B & £100B caps
        auto_sv = read("common/script_values/szse_autonomy.txt")
        for fn in ("szse_auto_total_in", "szse_auto_total_out", "szse_auto_company_in",
                   "szse_auto_company_out", "szse_auto_household_in", "szse_auto_household_out"):
            self.assertNotIn("divide = 100000", formula("autonomy", fn))
        self.assertIn("multiply = szse_auto_inflow_throttle", formula("autonomy", "szse_auto_total_in_raw"))
        self.assertIn("max = 20000", formula("autonomy", "szse_auto_company_out_raw"))
        self.assertIn("max = 20000", formula("autonomy", "szse_auto_household_out_raw"))
        # Numerical overflow check at £2B cash / £5B combined idle
        env_big = {"szse_banking_company_liquid": 2_000_000_000 * SCALE, "szse_fe_deposit_target": int(0.25 * SCALE)}
        self.assertEqual(calculate(formula("banking", "szse_banking_company_target"), env_big), 500_000_000 * SCALE)
        self.assertEqual(calculate(formula("banking", "szse_banking_company_buffer"), env_big), 200_000_000 * SCALE)
        env_bud = {
            "szse_banking_company_idle": 3_000_000_000 * SCALE,
            "szse_banking_household_idle": 2_000_000_000 * SCALE,
            "szse_fe_flow_factor": SCALE,
            "szse_banking_company_funding_room": 500_000_000 * SCALE,
            "szse_banking_household_funding_room": 500_000_000 * SCALE,
        }
        self.assertEqual(calculate(formula("banking", "szse_banking_management_budget"), env_bud), 50_000 * SCALE)
        bank_tr = read("common/scripted_triggers/szse_banking.txt")
        self.assertIn("OR = { szse_banking_b1_valid = yes szse_banking_b2_valid = yes szse_banking_b3_valid = yes }", bank_tr)
        self.assertIn("var:szse_company_cash <= 100000000000 var:szse_household_cash <= 100000000000", bank_tr)
        cb_tr = read("common/scripted_triggers/szse_corporate_bonds.txt")
        self.assertNotIn("var:szse_company_cash <= 1000000000 ", cb_tr)
        self.assertNotIn("var:szse_household_cash <= 1000000000 ", cb_tr)

        # 4. EV21 always-available customs receivership option & aligned cordial gunboat threshold
        v09_ev = read("events/szse_v09_events.txt")
        self.assertNotIn("relations:root < 55", v09_ev)
        ev21 = block(v09_ev, "szse_v09_events.21")
        self.assertIn("name = SZSE_V09_EV21_D_OPT", ev21)
        self.assertIn("szse_ext_v09_collect_customs_effect = yes", ev21)
        self.assertIn("szse_banking_b3_valid = yes", ev21)

        # 5. Bank legacy equity self-heal, contagion floor/shield, and guarded remove_modifier
        v13_eff = effect("ext_v13_bank_telegraph")
        self.assertIn("szse_banking_b3_assets > szse_banking_b3_liabilities", v13_eff)
        self.assertIn("if = { limit = { has_modifier = szse_ext_bank_run_panic } remove_modifier = szse_ext_bank_run_panic }", v13_eff)
        v08_eff = effect("ext_v08_coupling")
        self.assertIn("if = { limit = { has_modifier = szse_ext_rating_tier_5 } remove_modifier = szse_ext_rating_tier_5 }", v08_eff)
        self.assertIn("NOT = { has_modifier = szse_ext_v13_syndicate_takeover }", v08_eff)
        self.assertIn("var:szse_banking_b3_equity > 25000", v08_eff)
        v10_eff = effect("ext_v10_monetary")
        self.assertIn("if = { limit = { has_modifier = szse_ext_v10_infl_t3 } remove_modifier = szse_ext_v10_infl_t3 }", v10_eff)

        # 6. Reserve tables alignment: no autoresize=yes & split issuer/term lines prevent vertical clipping
        rt_gui = read("gui/szse_reserve_tables.gui")
        self.assertNotIn("autoresize = yes", rt_gui)
        self.assertEqual(rt_gui.count('text = "SZSE_RT_B_ISSUER_ONLY"'), 2)
        self.assertEqual(rt_gui.count('text = "SZSE_RT_B_TERM_ONLY"'), 2)

        # 7. Dual-audit followup P1/P2 guards
        # 7a. 3A self-heal requires units > 0, borrower_deposits = 0, loans/bonds reconciled
        for b in ("b1", "b2", "b3"):
            self.assertIn(f"szse_banking_{b}_units > 0", v13_eff)
            self.assertIn(f"var:szse_banking_{b}_borrower_deposits = 0", v13_eff)
            self.assertIn(f"var:szse_banking_{b}_loans = szse_banking_{b}_recorded_principal", v13_eff)
            self.assertIn(f"var:szse_banking_{b}_bonds = szse_bond_{b}_recorded", v13_eff)
        # 7b. Cash ratio pre-clamped <= 2 before *100; extreme cash=100B / assets=1 never overflows
        for fn in ("szse_auto_idle_cash_pct", "szse_auto_company_cash_pct", "szse_auto_household_cash_pct"):
            f = formula("autonomy", fn)
            self.assertIn("max = 2", f)
            self.assertLess(f.index("max = 2"), f.index("multiply = 100"))
        # 7c. Same-month in/out mutex, £100B in_effect guard, 28d hh_out marker & hh_month_return pre-clamp
        auto_eff = effect("autonomy")
        self.assertIn("var:szse_auto_company_out_plan <= 0 var:szse_company_cash <= { value = 100000000000", auto_eff)
        self.assertIn("var:szse_auto_household_out_plan <= 0 var:szse_household_cash <= { value = 100000000000", auto_eff)
        self.assertIn("name = szse_auto_hh_out_ran_t value = 1 days = 28", auto_eff)
        macro_eff = effect("ext_macro_impact")
        self.assertIn("min = -1 max = 1 multiply = 100", macro_eff)
        self.assertIn("NOT = { has_variable = szse_auto_hh_out_ran_t }", macro_eff)
        # 7d. b3 contagion reserve floor + 18x banking_management bX_valid prefix
        self.assertIn("value = szse_banking_b3_deposits multiply = 0.12", v08_eff)
        bank_eff = effect("banking")
        self.assertEqual(bank_eff.count("szse_banking_b1_valid = yes OR = { szse_banking_b1_units = 0"), 6)
        self.assertEqual(bank_eff.count("szse_banking_b2_valid = yes OR = { szse_banking_b2_units = 0"), 6)
        self.assertEqual(bank_eff.count("szse_banking_b3_valid = yes OR = { szse_banking_b3_units = 0"), 6)
        # 7e. Gunboat cordial alignment, customs before/after conservation & overflow-safe max=312500, EV21 B funding fallback, 1Y policy rate alignment
        v09_eff = effect("ext_v09_diplomacy")
        self.assertNotIn("relations:root < 55", v09_eff)
        self.assertIn("max = 312500 multiply = 0.08", v09_eff)
        self.assertIn("name = garn_before value = investment_pool", v09_eff)
        self.assertIn("name = garn_act", v09_eff)
        self.assertIn("NOT = { has_variable = szse_v09_collect_cd } investment_pool >= 1000", v09_eff)
        self.assertIn("value = szse_banking_policy_rate", block(ext_b, "szse_ext_bond_rate_1y"))
        self.assertIn("var:szse_state_cash >= 5000", ev21)
