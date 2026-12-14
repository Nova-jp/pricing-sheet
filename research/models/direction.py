"""カーブの方向の予測(GBDT=LightGBM)を、先読みしない時系列の検証で試す。

検証は前に伸ばしていく walk-forward: テストの区間ごとに、それより前のデータだけで学習する。
目的変数は horizon 日先までの変化なので、学習の最後の horizon 日は目的変数がテスト期間に重なる。
その分を学習から抜く(purge)。比べる相手は「いつも多い方」「直近のモメンタムの向き」「ロジスティック回帰」。
"""

from __future__ import annotations

from typing import Dict, List

import numpy as np
import pandas as pd


def target_change(series: pd.Series, horizon: int) -> pd.Series:
    """horizon 日先(保存日の数え方)までの変化(bp)。"""
    return (series.shift(-horizon) - series) * 100.0


def walk_forward(features: pd.DataFrame, target: pd.Series, horizon: int, first_test: str,
                 test_block: int = 60, min_train: int = 250, params: Dict | None = None) -> pd.DataFrame:
    """上がる(1)/下がる(0)の確率を walk-forward で出す。返り値: 日付ごとの予測と実績。"""
    import lightgbm as lgb
    from sklearn.linear_model import LogisticRegression
    from sklearn.pipeline import make_pipeline
    from sklearn.preprocessing import StandardScaler
    from sklearn.impute import SimpleImputer

    params = params or dict(n_estimators=200, learning_rate=0.03, num_leaves=7, min_child_samples=30,
                            subsample=0.8, subsample_freq=1, colsample_bytree=0.8, reg_lambda=5.0, verbose=-1)
    data = features.join(target.rename("y"), how="inner").dropna(subset=["y"])
    data = data[data["y"] != 0]
    idx = data.index
    start = idx.searchsorted(pd.Timestamp(first_test))
    rows: List[pd.DataFrame] = []
    for s in range(start, len(idx), test_block):
        e = min(s + test_block, len(idx))
        train = data.iloc[: max(s - horizon, 0)]  # purge
        if len(train) < min_train:
            continue
        test = data.iloc[s:e]
        xtr, ytr = train.drop(columns="y"), (train["y"] > 0).astype(int)
        xte = test.drop(columns="y")
        gbm = lgb.LGBMClassifier(**params).fit(xtr, ytr)
        lin = make_pipeline(SimpleImputer(), StandardScaler(), LogisticRegression(C=0.1, max_iter=1000)).fit(xtr, ytr)
        rows.append(pd.DataFrame({
            "y": test["y"], "up": (test["y"] > 0).astype(int),
            "gbm": gbm.predict_proba(xte)[:, 1], "logit": lin.predict_proba(xte)[:, 1],
            "base": float(ytr.mean()),
        }, index=test.index))
    return pd.concat(rows) if rows else pd.DataFrame()


def scores(pred: pd.DataFrame, momentum: pd.Series | None = None) -> pd.DataFrame:
    """的中率・AUC・情報係数(予測確率と実際の変化の順位相関)。"""
    from sklearn.metrics import roc_auc_score

    out = {}
    cols = ["gbm", "logit", "base"]
    if momentum is not None:
        pred = pred.assign(momentum=(momentum.reindex(pred.index) > 0).astype(float))
        cols.append("momentum")
    for c in cols:
        p = pred[c]
        hit = float(((p > 0.5).astype(int) == pred["up"]).mean())
        auc = float(roc_auc_score(pred["up"], p)) if p.nunique() > 1 else np.nan
        ic = float(pd.Series(p).corr(pred["y"], method="spearman")) if p.nunique() > 1 else np.nan
        out[c] = {"hit": hit, "auc": auc, "ic": ic}
    out["n"] = {"hit": len(pred), "auc": np.nan, "ic": np.nan}
    return pd.DataFrame(out).T


def importance(features: pd.DataFrame, target: pd.Series, params: Dict | None = None) -> pd.Series:
    """全期間で学習したときの、特徴量ごとの平均|SHAP|(LightGBM の pred_contrib)。説明用で、検証ではない。"""
    import lightgbm as lgb

    params = params or dict(n_estimators=200, learning_rate=0.03, num_leaves=7, min_child_samples=30,
                            subsample=0.8, subsample_freq=1, colsample_bytree=0.8, reg_lambda=5.0, verbose=-1)
    data = features.join(target.rename("y"), how="inner").dropna(subset=["y"])
    data = data[data["y"] != 0]
    x = data.drop(columns="y")
    m = lgb.LGBMClassifier(**params).fit(x, (data["y"] > 0).astype(int))
    contrib = m.booster_.predict(x, pred_contrib=True)[:, :-1]
    return pd.Series(np.abs(contrib).mean(axis=0), index=x.columns).sort_values(ascending=False)
