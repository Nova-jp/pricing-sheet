"""PositionSheetの長期国債先物(engine/position/futures.py、PosFutRisk・PosFutContracts)のテスト。"""

import sys
import tempfile
import unittest
from datetime import date
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from engine.common import jgb_futures, udf_common  # noqa: E402
from engine.common.historical_store import HistoricalStore  # noqa: E402
from engine.common.jgb_source import JgbClose, JgbRecord  # noqa: E402
from engine.position import futures as fu, udf  # noqa: E402
from engine.position.bonds import BondPosition, bond_risk  # noqa: E402

BASE = date(2026, 11, 10)
FUT_DEC, FUT_MAR = 128.10, 127.40
REPO = 0.5
COL = {h: i for i, h in enumerate(fu.HEADER)}
CCOL = {h: i for i, h in enumerate(fu.CONTRACT_HEADER)}


class FuturesTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.store = HistoricalStore(Path(self.tmp.name) / "historical.db")
        self.store.save_jgb_bonds([
            JgbRecord("JB375", "JP03750067=", "XX1", 1.1, date(2034, 6, 20)),
            JgbRecord("JB380", "JP03800067=", "XX2", 1.7, date(2035, 9, 20)),
        ])
        self.store.save_jgb_closes([JgbClose(BASE, "JB375", 1.55), JgbClose(BASE, "JB380", 1.70)])
        self.store.save_fut_settles([(BASE, "2026-12", FUT_DEC), (BASE, "2027-03", FUT_MAR)])

    def tearDown(self):
        self.tmp.cleanup()

    def test_parse_name(self):
        self.assertEqual(fu.parse_name("長国先物(10)27-03"), jgb_futures.Contract(2027, 3))
        self.assertEqual(fu.parse_name(" 長国先物（10）26-12 "), jgb_futures.Contract(2026, 12))  # 全角の括弧
        for bad in ("長国先物(10)27-04", "債先2612C127.50", "利付国債  20#161 OTC Opt", None):
            with self.assertRaises(ValueError):
                fu.parse_name(bad)

    def test_next_contracts(self):
        # 2612限の取引最終日は2026-12-14(受渡12/21の5営業日前)。基準日が前の営業日(金曜)なら翌営業日はまだ2612限
        self.assertEqual(jgb_futures.last_trade_date(jgb_futures.Contract(2026, 12)), date(2026, 12, 14))
        self.assertEqual([c.label for c in fu.next_contracts(date(2026, 12, 11))], ["2026-12", "2027-03"])
        self.assertEqual([c.label for c in fu.next_contracts(date(2026, 12, 14))], ["2027-03", "2027-06"])

    def test_rows(self):
        names = ["", "長国先物(10)26-12", "長国先物(10)27-03", "長国先物(10)27-03", "長国先物(10)26-09", "債先2612C127.50"]
        maturities = [None, date(2026, 12, 21), date(2027, 3, 23), date(2027, 3, 22), None, None]
        with self.store:
            rows = fu.risk_rows(self.store, names, maturities, BASE, REPO)
            ref_dec = fu.ctd_for(self.store, jgb_futures.Contract(2026, 12), FUT_DEC, BASE, REPO)
            ref = bond_risk(self.store, BondPosition(ref_dec.code, 100.0), BASE)
        self.assertEqual(rows[0], [""] * len(fu.HEADER))  # 空行
        r = rows[1]
        self.assertEqual(r[COL["Message"]], "")
        self.assertEqual(r[0:4], ["2026-12", date(2026, 12, 21), date(2026, 12, 14), FUT_DEC])
        self.assertEqual(r[COL["CTD"]], ref_dec.code)
        self.assertAlmostEqual(r[COL["dP"]], ref.dp)  # CTDの dP は現物のデルタと同じ計算
        self.assertAlmostEqual(r[COL["d2P"]], ref.d2p)
        self.assertEqual(rows[2][COL["Message"]], "")
        self.assertEqual(rows[2][COL["Futures"]], FUT_MAR)
        self.assertIn("受渡日", rows[3][COL["Message"]])  # Maturityが受渡日と違う
        self.assertIn("Expired", rows[4][COL["Message"]])  # 取引最終日が基準日以前
        self.assertIn("読めません", rows[5][COL["Message"]])
        # シートの換算: 1枚あたりのデルタ = dP / CF。ロングは金利が上がると損(マイナス)、0.05〜0.15百万円/bp
        per_lot = r[COL["dP"]] / r[COL["CF"]]
        self.assertTrue(-0.15 < per_lot < -0.05, per_lot)
        # 先物の動き(円)÷ 1枚あたりのデルタ = Move(bp)。デルタ × Move = 枚数 × 動き(百万円)
        lots, move_yen = 105, 0.12
        self.assertAlmostEqual(lots * per_lot * (move_yen / per_lot), lots * move_yen)

    def test_missing_settle_and_repo(self):
        with self.store:
            rows = fu.risk_rows(self.store, ["長国先物(10)27-06", "長国先物(10)26-12"], [None, None], BASE, None)
        self.assertIn("清算値", rows[0][-1])
        self.assertIn("レポ", rows[1][-1])
        self.assertEqual(rows[1][COL["Futures"]], FUT_DEC)  # 清算値までは出す

    def test_contract_rows(self):
        with self.store:
            rows = fu.contract_rows(self.store, BASE, REPO)
            other = fu.risk_rows(self.store, ["長国先物(10)26-12"], [None], BASE, REPO)[0]
        self.assertEqual([r[0] for r in rows], ["2026-12", "2027-03"])
        self.assertEqual(rows[0][CCOL["Message"]], "")
        self.assertEqual(rows[0][CCOL["CTD"]], other[COL["CTD"]])  # 行ごとの計算と同じCTD
        self.assertEqual(rows[0][CCOL["dP"]], other[COL["dP"]])
        self.assertEqual(rows[1][CCOL["Futures"]], FUT_MAR)
        with self.store:
            later = fu.contract_rows(self.store, date(2026, 11, 11), REPO)  # 清算値が無い日
        self.assertIn("清算値", later[0][-1])

    def test_udfs(self):
        with mock.patch.object(udf_common, "_historical_store", lambda: self.store), \
                mock.patch.object(udf, "_db_key", lambda: None):
            risk = udf.PosFutRisk(["", "長国先物(10)26-12"], ["", date(2026, 12, 21)], BASE, REPO)
            contracts = udf.PosFutContracts(BASE, REPO)
        self.assertEqual(risk[0], fu.HEADER)
        self.assertEqual(len(risk), 3)
        self.assertEqual(risk[1], [""] * len(fu.HEADER))
        self.assertEqual(risk[2][-1], "")
        self.assertEqual(contracts[0], fu.CONTRACT_HEADER)
        self.assertEqual(len(contracts), 1 + fu.CONTRACTS)


if __name__ == "__main__":
    unittest.main()
