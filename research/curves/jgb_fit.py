"""国債の日次カーブのフィット(割引関数の3次B-スプライン、価格で最小二乗。Steeley 1991)と、銘柄ごとのずれ。

■ モデル
  割引関数 d(t) = 1 + Σ_k β_k (B_k(t) − B_k(0))(d(0)=1 を満たす)。t は受渡日(T+1)からの年数(ACT/365F)。
  銘柄 i の利含み単価 = Σ_j CF_ij d(t_ij) は β について線形なので、重み付き最小二乗で1回で解ける。
  重みは 1/(価格の金利感応度) にして、価格の誤差を利回りの誤差(bp)に揃える。
  同じ償還日で利率の違う銘柄も、キャッシュフローが違うだけなので、そのまま一緒にフィットできる。

■ ずれ(rich/cheap)
  ずれ(bp) = (モデル価格 − 市場価格) / Σ CF·t·d(t) × 10,000。プラス=市場の価格が安い(利回りが高い)=割安。

■ 叩き台の決まり(暫定。ドメインの判断で変える)
  残存 MIN_YEARS 年未満・GX債(グリーニアムで別の曲線)・物価連動・変動は使わない。
  ノットは KNOTS(年)。単価は JSDA の平均値(経過利子を含まない)、経過利子は engine.common.bond。
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import date
from typing import Dict, List, Optional, Sequence

import numpy as np
from scipy.interpolate import BSpline

from engine.common.bond import Jgb, accrued_interest, coupon_dates, settlement_date

KNOTS: Sequence[float] = (0.0, 1.0, 2.0, 3.0, 5.0, 7.0, 10.0, 15.0, 20.0, 30.0, 41.0)
DEGREE = 3
MIN_YEARS = 1.0
EXCLUDE_KINDS = ("0057", "0058")  # GX債


@dataclass(frozen=True)
class BondQuote:
    code: str
    coupon: float
    maturity: date
    clean: float


@dataclass
class DayFit:
    trade_date: date
    settle: date
    beta: np.ndarray
    residual_bp: Dict[str, float]  # 銘柄 → ずれ(bp、プラス=割安)
    used: List[str]
    rmse_bp: float

    def discount(self, t) -> np.ndarray:
        return _discount(self.beta, np.asarray(t, dtype=float))

    def zero(self, years: Sequence[float]) -> np.ndarray:
        """連続複利ゼロ(%、受渡日起点 ACT/365F)。"""
        t = np.asarray(years, dtype=float)
        return -np.log(self.discount(t)) / t * 100.0

    def par(self, years: Sequence[float]) -> np.ndarray:
        """半年利払いのパー利回り(%)。"""
        out = []
        for y in years:
            ts = np.arange(0.5, y + 1e-9, 0.5)
            d = self.discount(ts)
            out.append(2.0 * (1.0 - d[-1]) / d.sum() * 100.0)
        return np.array(out)


def _basis():
    k = np.concatenate([[KNOTS[0]] * DEGREE, KNOTS, [KNOTS[-1]] * DEGREE])
    n = len(k) - DEGREE - 1
    return k, n


def _design(t: np.ndarray) -> np.ndarray:
    k, n = _basis()
    t = np.clip(t, KNOTS[0], KNOTS[-1])
    b = BSpline.design_matrix(t, k, DEGREE).toarray()
    b0 = BSpline.design_matrix(np.array([0.0]), k, DEGREE).toarray()
    return b - b0


def _discount(beta: np.ndarray, t: np.ndarray) -> np.ndarray:
    flat = t.ravel()
    return (1.0 + _design(flat) @ beta).reshape(t.shape)


def _cashflows(q: BondQuote, settle: date):
    bond = Jgb(q.coupon, q.maturity)
    dates = coupon_dates(bond, settle, q.maturity)
    if not dates or dates[-1] != q.maturity:
        dates.append(q.maturity)
    t = np.array([(d - settle).days / 365.0 for d in dates])
    cf = np.full(len(dates), q.coupon / 2.0)
    cf[-1] += 100.0
    return t, cf, q.clean + accrued_interest(bond, settle)


def fit_day(trade_date: date, quotes: Sequence[BondQuote], min_years: float = MIN_YEARS,
            ridge: float = 1e-8) -> Optional[DayFit]:
    settle = settlement_date(trade_date, 1)
    rows, rhs, w, flows, codes = [], [], [], [], []
    for q in quotes:
        if q.code[-4:] in EXCLUDE_KINDS or q.clean is None:
            continue
        if (q.maturity - settle).days / 365.0 < min_years:
            continue
        t, cf, dirty = _cashflows(q, settle)
        x = cf @ _design(t)  # Σ_j CF_j (B_k(t_j) − B_k(0))
        rows.append(x)
        rhs.append(dirty - cf.sum())
        flows.append((t, cf, dirty))
        codes.append(q.code)
    if len(codes) < _basis()[1] + 3:
        return None
    a, b = np.array(rows), np.array(rhs)
    beta = np.zeros(a.shape[1])
    for _ in range(2):  # 重み(感応度)は前回のフィットのカーブで計算し直す
        sens = np.array([(cf * t * _discount(beta, t)).sum() for t, cf, _ in flows])
        wt = 1.0 / np.maximum(sens, 1e-6)
        aw, bw = a * wt[:, None], b * wt
        beta = np.linalg.solve(aw.T @ aw + ridge * np.eye(a.shape[1]), aw.T @ bw)
    model = np.array([(cf * _discount(beta, t)).sum() for t, cf, _ in flows])
    sens = np.array([(cf * t * _discount(beta, t)).sum() for t, cf, _ in flows])
    market = np.array([f[2] for f in flows])
    resid = (model - market) / sens * 1e4
    return DayFit(trade_date, settle, beta, dict(zip(codes, resid)), codes, float(np.sqrt(np.mean(resid ** 2))))


def load_quotes(con, start: Optional[date] = None, end: Optional[date] = None) -> Dict[date, List[BondQuote]]:
    """neon.db の closes → {取引日: [BondQuote]}。"""
    sql = "SELECT trade_date, bond_code, coupon, due_date, price FROM closes WHERE price IS NOT NULL"
    args = []
    if start:
        sql += " AND trade_date >= ?"; args.append(start.isoformat())
    if end:
        sql += " AND trade_date <= ?"; args.append(end.isoformat())
    out: Dict[date, List[BondQuote]] = {}
    for d, code, cpn, mat, px in con.execute(sql, args):
        out.setdefault(date.fromisoformat(d), []).append(BondQuote(code, cpn, date.fromisoformat(mat), px))
    return out


# ---------------------------------------------------------------- 期間全体(結果は research/data/jgb_fit.db)

TENORS: Sequence[float] = (1, 2, 3, 4, 5, 6, 7, 8, 9, 10, 12, 15, 20, 25, 30, 40)

_SCHEMA = """
CREATE TABLE IF NOT EXISTS fits (trade_date TEXT PRIMARY KEY, settle TEXT, n INTEGER, rmse_bp REAL, beta TEXT);
CREATE TABLE IF NOT EXISTS curve (trade_date TEXT, measure TEXT, tenor REAL, value REAL,
    PRIMARY KEY (trade_date, measure, tenor));
CREATE TABLE IF NOT EXISTS residual (trade_date TEXT, bond_code TEXT, bp REAL, PRIMARY KEY (trade_date, bond_code));
"""


def fit_range(neon_db, out_db, start: Optional[date] = None, end: Optional[date] = None, log=print) -> int:
    """neon.db の引け値を日ごとにフィットし、パー・ゼロ・銘柄のずれを out_db に保存する(既にある日は飛ばす)。"""
    import json
    import sqlite3

    src = sqlite3.connect(neon_db)
    dst = sqlite3.connect(out_db)
    dst.executescript(_SCHEMA)
    done = {r[0] for r in dst.execute("SELECT trade_date FROM fits")}
    quotes = load_quotes(src, start, end)
    n = 0
    for d in sorted(quotes):
        if d.isoformat() in done:
            continue
        fit = fit_day(d, quotes[d])
        if fit is None:
            continue
        iso = d.isoformat()
        dst.execute("INSERT INTO fits VALUES (?,?,?,?,?)",
                    (iso, fit.settle.isoformat(), len(fit.used), fit.rmse_bp, json.dumps(fit.beta.tolist())))
        rows = [(iso, "par", t, v) for t, v in zip(TENORS, fit.par(TENORS))]
        rows += [(iso, "zero", t, v) for t, v in zip(TENORS, fit.zero(TENORS))]
        dst.executemany("INSERT INTO curve VALUES (?,?,?,?)", rows)
        dst.executemany("INSERT INTO residual VALUES (?,?,?)", [(iso, c, v) for c, v in fit.residual_bp.items()])
        n += 1
        if n % 100 == 0:
            dst.commit()
            log(f"{n}日 ({iso})")
    dst.commit()
    log(f"フィット {n}日を追加")
    return n


if __name__ == "__main__":
    from research.sources.paths import DATA_DIR, NEON_DB_PATH

    fit_range(NEON_DB_PATH, DATA_DIR / "jgb_fit.db", start=date(2021, 12, 1))
