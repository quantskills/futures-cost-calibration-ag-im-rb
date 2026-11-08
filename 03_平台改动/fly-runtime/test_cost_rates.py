import unittest
from fly.trade_filters import cost_estimate, measured_rates, opening_filter
from fly.contest import cost_filter_available


GATE_SETTINGS = {'cost_filter_multiplier': 2.0, 'signal_confirmations': 1,
                 'min_signal_margin': 0, 'reentry_cooldown_minutes': 0, 'trade_period_minutes': 1}
GATE_DECISION = {'choice': {'action': 'LONG'}, 'symbol': 'ag2612', 'decision_id': 'd1',
                 'signal_bar': '2026-11-06 10:30', 'filter_config': GATE_SETTINGS}


def bars(n=20, hi=10.0, lo=9.0, close=9.5):
    return [{'high': hi, 'low': lo, 'close': close} for _ in range(n)]


class MeasuredRatesTests(unittest.TestCase):
    def test_rates_loaded_for_three_products(self):
        for product in ('ag', 'im', 'rb'):
            rates = measured_rates(product)
            self.assertTrue(rates, f'{product} 缺少实测费率')
            self.assertGreater(float(rates['commission']), 0)
            self.assertEqual(float(rates['slippage_ticks']), 0)

    def test_contract_case_and_suffix(self):
        self.assertEqual(measured_rates('AG')['contract_multiplier'], 15)
        self.assertEqual(measured_rates('im2612')['contract_multiplier'], 200)
        self.assertEqual(measured_rates('rb_f')['contract_multiplier'], 10)

    def test_unknown_product_is_empty(self):
        self.assertEqual(measured_rates('zz9999'), {})


class CostEstimateTests(unittest.TestCase):
    def test_measured_fallback_gives_known_cost(self):
        # 不提供任何费率参数，应回落到实测表
        opt = cost_estimate({}, 5000.0, 4999.0, 5001.0, bars(), product='ag')
        self.assertTrue(opt['known'], opt)
        self.assertEqual(opt['fee_source'], 'counter_measured')
        self.assertEqual(opt['slippage_source'], 'counter_measured')
        self.assertEqual(opt['slippage_ticks'], 0)
        # fee = (开仓 + max(平仓,平今)) = 2 × 5000×15×5.1e-5
        self.assertAlmostEqual(opt['roundtrip_fee_per_lot'], 2 * 5000 * 15 * 5.1e-5, places=6)
        # cost = fee + 价差×乘数（实测滑点 0）
        self.assertAlmostEqual(opt['cost_per_lot'], opt['roundtrip_fee_per_lot'] + 2 * 15, places=6)

    def test_im_uses_larger_multiplier_and_tick(self):
        im = cost_estimate({}, 6500.0, 6499.8, 6500.2, bars(), product='im')
        self.assertTrue(im['known'], im)
        # 0.2 tick × 200 = 40 元/点差档；费率 2.4e-5 × 6500 × 200 × 2
        self.assertAlmostEqual(im['roundtrip_fee_per_lot'], 2 * 6500 * 200 * 2.4e-5, places=4)
        self.assertAlmostEqual(im['cost_per_lot'], im['roundtrip_fee_per_lot'] + 0.4 * 200, places=4)

    def test_config_overrides_measured(self):
        cfg = {'commission': 1e-4, 'commission_close': 1e-4, 'commission_close_today': 1e-4,
               'contract_multiplier': 15, 'price_tick': 1.0}
        opt = cost_estimate(cfg, 1000.0, 999.0, 1001.0, bars(), product='ag')
        self.assertEqual(opt['fee_source'], 'config')
        # 未配置滑点 → 实测表 slippage 0（因为 product 可查）
        self.assertEqual(opt['slippage_ticks'], 0)

    def test_explicit_slippage_wins(self):
        cfg = {'commission': 1e-4, 'commission_close': 1e-4, 'commission_close_today': 1e-4,
               'contract_multiplier': 15, 'price_tick': 1.0, 'slippage_ticks': 2}
        opt = cost_estimate(cfg, 1000.0, 999.0, 1001.0, bars(), product='ag')
        self.assertEqual(opt['slippage_ticks'], 2)
        self.assertEqual(opt['slippage_source'], 'config')
        self.assertAlmostEqual(opt['cost_per_lot'], opt['roundtrip_fee_per_lot'] + (2 + 2) * 15, places=6)

    def test_unknown_product_and_no_config_is_unknown(self):
        opt = cost_estimate({}, 1000.0, 999.0, 1001.0, bars(), product='zz9999')
        self.assertFalse(opt['known'])
        self.assertIn('缺少', opt['reason'])

    def test_short_bars_is_unknown_but_reports_source(self):
        opt = cost_estimate({}, 1000.0, 999.0, 1001.0, bars(n=5), product='ag')
        self.assertFalse(opt['known'])
        self.assertEqual(opt['fee_source'], 'counter_measured')

    def test_invalid_book_is_unknown(self):
        opt = cost_estimate({}, 1000.0, 1001.0, 999.0, bars(), product='ag')
        self.assertFalse(opt['known'])


class CostGateTests(unittest.TestCase):
    def test_gate_available_for_measured_products(self):
        for product in ('ag', 'im', 'rb'):
            self.assertTrue(cost_filter_available(product))
        self.assertFalse(cost_filter_available('zz'))

    def gate_inputs(self):
        import time
        from fly.history import timestamp
        settings = {'cost_filter_multiplier': 2.0, 'signal_confirmations': 1,
                    'min_signal_margin': 0, 'reentry_cooldown_minutes': 0, 'trade_period_minutes': 1}
        bar = timestamp(time.time() - 95)   # 落在 now-60..now-120 的合法窗内
        decision = {'choice': {'action': 'LONG', 'scores': {'LONG': 1, 'SHORT': 0, 'CLOSE': 0, 'WAIT': 0}},
                    'symbol': 'ag2612', 'decision_id': 'd1', 'signal_bar': bar,
                    'filter_config': settings, 'engine': 'neural'}
        return settings, decision, bar

    def run_gate(self, cost):
        import time
        settings, decision, bar = self.gate_inputs()
        return opening_filter({}, decision, settings, 'ag', time.time(), 0, cost)[1]

    def test_gate_blocks_when_ratio_below_multiplier(self):
        trace = self.run_gate({'known': True, 'room_cost_ratio': 1.0})
        self.assertFalse(trace['allowed'])
        self.assertIn('低于', trace['reason'])

    def test_gate_passes_when_ratio_above_multiplier(self):
        trace = self.run_gate({'known': True, 'room_cost_ratio': 3.0})
        self.assertTrue(trace['allowed'], trace)

    def test_gate_pauses_when_cost_unknown(self):
        trace = self.run_gate(None)
        self.assertFalse(trace['allowed'])
        self.assertIn('成本参数不完整', trace['reason'])

    def test_close_is_never_blocked_by_cost(self):
        import time
        settings, decision, bar = self.gate_inputs()
        decision['choice']['action'] = 'CLOSE'
        trace = opening_filter({}, decision, settings, 'ag', time.time(), 0, None)[1]
        self.assertTrue(trace['allowed'], trace)


if __name__ == '__main__':
    unittest.main()
