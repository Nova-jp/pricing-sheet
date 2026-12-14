"""ローリングPCAで「説明できないずれ」を年限ごとに出す(PCAバタフライ)。

各日 t について、t より前の window 日の日次変化で主成分を推定し(先読みしない)、その期間の平均の
カーブからの乖離を上位 k 本の主成分で復元する。実際との差(残差、bp)が「k本のファクターで説明できない
ずれ」。z は同じ期間の残差の標準偏差で割ったもの。主成分は engine.common.pca.principal_components。
"""

from __future__ import annotations

import numpy as np
import pandas as pd

from engine.common.pca import principal_components


def rolling_residuals(levels: pd.DataFrame, window: int = 250, k: int = 3, min_obs: int = 150):
    """levels: 日付×年限(%)。返り値 (残差bp, z, 寄与率[PC1..k])。"""
    x = levels.dropna(how="any")
    vals = x.to_numpy(float) * 100.0  # bp
    dates = x.index
    res = np.full_like(vals, np.nan)
    z = np.full_like(vals, np.nan)
    ratio = np.full((len(x), k), np.nan)
    for i in range(window, len(x)):
        hist = vals[i - window:i]
        ch = np.diff(hist, axis=0)
        if len(ch) < min_obs:
            continue
        pc = principal_components(ch)
        load = pc.vectors[:, :k]
        mu = hist.mean(axis=0)

        def recon(v):
            return mu + (v - mu) @ load @ load.T

        hist_res = hist - np.array([recon(h) for h in hist])
        r = vals[i] - recon(vals[i])
        sd = hist_res.std(axis=0, ddof=1)
        res[i] = r
        z[i] = r / np.where(sd > 1e-9, sd, np.nan)
        ratio[i] = pc.eigenvalues[:k] / pc.eigenvalues.sum()
    cols = x.columns
    return (pd.DataFrame(res, dates, cols), pd.DataFrame(z, dates, cols),
            pd.DataFrame(ratio, dates, [f"PC{j + 1}" for j in range(k)]))


def reversion_stats(residual_bp: pd.DataFrame, z: pd.DataFrame, horizon: int = 20, z_entry: float = 1.5):
    """ずれが戻るかの確認(年限ごと)。
    - corr: z と その後 horizon 日の残差の変化の相関(マイナスなら戻る)
    - hit: |z|>z_entry の日に、残差が0の方向へ動いた割合
    - half_life: 残差の AR(1) から求めた半減期(日)
    """
    out = {}
    for c in residual_bp.columns:
        r = residual_bp[c].dropna()
        fwd = r.shift(-horizon) - r
        zz = z[c].reindex(r.index)
        m = pd.concat([zz, fwd], axis=1).dropna()
        sig = m[m.iloc[:, 0].abs() > z_entry]
        hit = float((np.sign(sig.iloc[:, 1]) == -np.sign(sig.iloc[:, 0])).mean()) if len(sig) else np.nan
        a = r.to_numpy()
        phi = np.polyfit(a[:-1], a[1:], 1)[0] if len(a) > 30 else np.nan
        hl = np.log(0.5) / np.log(phi) if 0 < phi < 1 else np.inf
        out[c] = {"corr": float(m.corr().iloc[0, 1]) if len(m) > 10 else np.nan, "hit": hit,
                  "n_signal": len(sig), "half_life": hl, "sd_bp": float(r.std())}
    return pd.DataFrame(out).T
