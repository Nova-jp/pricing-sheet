"""
長期国債先物そのもの(Raw_JGBのInsTypeが`債券先物`の行)のデルタ・ガンマと、限月ごとの1枚あたりのデルタ(PositionSheet)。
CTDの dP・d2P(ctd_for)は先物オプション(futures_options.py)も使う。

■ 行の読み方(Futシート)
  Name `長国先物(10)27-03` = 2027年3月限。Yesterday = 前日の残の枚数(符号つき、1枚 = 額面1億円)。Maturity = 受渡決済期日
  (限月の受渡日と照合し、違えばMessage)。Closing Mark Pr = 引けの評価値(DBの清算値と並べて見るだけ)。

■ 計算(すべて基準日の引け。日中は動かさず、CTDも選び直さない。2026-12-20、ユーザー指示)
  先物 ≈ CTDの単価 ÷ 交換係数(CF)とみなし、CTDの複利1bpあたりの単価の変化 dP・2階 d2P(bonds.bond_risk、基準日のスポット
  受渡起点。docs/decisions.md の「国債先物のデュレーション」)から、シートで
    1枚あたりのデルタ = 100 × dP / CF / 100 = dP / CF(百万円/bp)、デルタ = 枚数 × dP / CF、ガンマ = 枚数 × d2P / CF
  とする。CTD = 基準日の受渡適格銘柄のうちネットベーシス最小(engine/common/futures_ctd.py、レポはSetupの1セル)。
  dP / CF は「額面100円あたりの円/bp」と同じ数字なので、先物の動き(円)÷ (dP / CF) が先物のMove(bp)になり、
  デルタ × Move = 枚数 × 動き(円)(百万円)で先物の値動きのPLと一致する(Positionの先物の行)。
  取引最終日が基準日以前の限月(受渡に入ったもの)は Expired として計算しない。
"""

import re
from datetime import date
from typing import Dict, List, NamedTuple, Optional, Sequence

import QuantLib as ql

from engine.common import futures_ctd, jgb_futures
from engine.common.conventions import CALENDAR
from engine.position.bonds import BondPosition, bond_risk

LOT_FACE = 100.0  # 1枚 = 先物の額面1億円 = 100百万円
CONTRACTS = 2  # 限月の表に並べる数(基準日の翌営業日の期近と、その次。フィードのJGBc1・JGBc2に当たる)
_NAME = re.compile(r"^長国先物\s*[(（]\s*10\s*[)）]\s*(\d{2})\s*-\s*(\d{2})$")

CONTRACT_HEADER = ["Contract", "Delivery", "Futures", "CTD", "CF", "dP", "d2P", "Message"]
HEADER = ["Contract", "Delivery", "Last trade", "Futures", "CTD", "CF", "dP", "d2P", "Message"]


class Ctd(NamedTuple):
    code: str
    conversion_factor: float
    dp: float  # 額面100円あたりの複利1bpの単価の変化(円/bp)
    d2p: float


def ctd_for(store, contract: jgb_futures.Contract, futures_price: float, base_date: date, repo: float) -> Ctd:
    """基準日の受渡適格銘柄(DBの引け値)からCTDを決め(engine/common/futures_ctd.py)、その dP・d2P を返す。"""
    row = futures_ctd.ctd_row(store, contract, futures_price, base_date, repo)
    r = bond_risk(store, BondPosition(row.code, 100.0), base_date)
    return Ctd(row.code, row.conversion_factor, r.dp, r.d2p)


def parse_name(name) -> jgb_futures.Contract:
    """`長国先物(10)27-03` → 2027年3月限。"""
    m = _NAME.match(str(name or "").strip())
    if m is None:
        raise ValueError(f"先物の銘柄名を読めません(例 長国先物(10)27-03): {name!r}")
    contract = jgb_futures.Contract(2000 + int(m.group(1)), int(m.group(2)))
    if contract.month not in jgb_futures.MONTH_CODES:
        raise ValueError(f"限月は3・6・9・12月です: {name!r}")
    return contract


def next_contracts(base_date: date, n: int = CONTRACTS) -> List[jgb_futures.Contract]:
    """基準日の翌営業日の期近から n 限月(引けの次に取引する限月。取引最終日まではその限月)。"""
    nxt = CALENDAR.advance(ql.Date.from_date(base_date), 1, ql.Days).to_date()
    out = [jgb_futures.front_contract(nxt)]
    while len(out) < n:
        out.append(out[-1].next())
    return out


class _Calc:
    """清算値の読み出しと、限月ごとのCTDの使い回し。"""

    def __init__(self, store, base_date: date, repo: Optional[float]):
        self.store, self.base_date, self.repo = store, base_date, repo
        self._settles: Optional[Dict] = None
        self._ctds: Dict = {}

    def settle(self, contract: jgb_futures.Contract) -> float:
        if self._settles is None:
            self._settles = self.store.fut_settles()
        price = self._settles.get(contract.label, {}).get(self.base_date)
        if price is None:
            raise ValueError(f"{contract.label}限の{self.base_date}の清算値がDBにありません(朝バッチ)")
        return price

    def ctd(self, contract: jgb_futures.Contract, price: float) -> Ctd:
        if self.repo is None:
            raise ValueError("レポが空です(SetupのRepo)")
        if contract not in self._ctds:
            self._ctds[contract] = ctd_for(self.store, contract, price, self.base_date, self.repo)
        return self._ctds[contract]


def contract_rows(store, base_date: date, repo: Optional[float]) -> List[list]:
    """限月ごとの CONTRACT_HEADER の値(next_contracts の並び、額面100円あたり)。計算できない限月はMessageに理由。"""
    calc = _Calc(store, base_date, repo)
    out: List[list] = []
    for c in next_contracts(base_date):
        row = [c.label, jgb_futures.delivery_date(c)] + [""] * (len(CONTRACT_HEADER) - 2)
        try:
            price = calc.settle(c)
            row[2] = price
            ctd = calc.ctd(c, price)
            row[3:7] = [ctd.code, ctd.conversion_factor, ctd.dp, ctd.d2p]
        except Exception as e:  # 限月ごとにメッセージを出して他の限月は続ける
            row[-1] = str(e)
        out.append(row)
    return out


def risk_rows(store, names: Sequence, maturities: Sequence, base_date: date, repo: Optional[float]) -> List[list]:
    """行ごとの HEADER の値(額面100円あたり。枚数・符号・百万円への換算はシート)。Nameが空欄の行は空欄、
    エラーの行はMessageに理由。シートはRaw_JGBのInsTypeが債券先物の行だけを渡す。"""
    calc = _Calc(store, base_date, repo)
    blank = [""] * len(HEADER)
    out: List[list] = []
    for name, maturity in zip(names, maturities):
        if name is None or str(name).strip() == "":
            out.append(blank)
            continue
        row = [""] * len(HEADER)
        try:
            c = parse_name(name)
            delivery, last = jgb_futures.delivery_date(c), jgb_futures.last_trade_date(c)
            row[0:3] = [c.label, delivery, last]
            if maturity is not None and maturity != delivery:
                raise ValueError(f"Maturity({maturity})が{c.label}限の受渡日({delivery})と違います")
            if last <= base_date:
                raise ValueError(f"Expired (last trade {last})")
            price = calc.settle(c)
            row[3] = price
            ctd = calc.ctd(c, price)
            row[4:8] = [ctd.code, ctd.conversion_factor, ctd.dp, ctd.d2p]
        except Exception as e:  # 行ごとにメッセージを出して他の行は続ける
            row[-1] = str(e)
        out.append(row)
    return out
