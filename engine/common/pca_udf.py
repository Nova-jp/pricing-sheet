"""
主成分分析(PCA)のUDFのうち、分析ブック(SwapAnalysis.xlsmのPCAシート)とPositionSheet.xlsm(下段の
マーケットの枠・PcaRiskシート)が共有するもの: 推定(PcaModel・PcaEigen・PcaWindow)・差分のσ(PcaResidStd)・
復元日の実績(PcaActual・PcaActualInfo)。各ブックの同名の.pyが再エクスポートする。PCAシートだけのUDF(PcaGrid等)は
engine/pca/udf.py に置き、推定のキャッシュ(_estimate_cached)はここのものを共有する。

設計方針・引数の説明は engine/pca/udf.py の先頭と同じ(復元・差分はExcelの数式)。
"""

from functools import lru_cache
from typing import List, Optional

import xlwings as xw

from engine.common import pca, udf_common
from engine.common.history import UNIT_BP, VOL, load_history, normalize_label, parse_dataset


def _count(value, what: str) -> int:
    try:
        n = float(value)
    except (TypeError, ValueError):
        raise ValueError(f"{what}は整数です: {value!r}")
    if n != int(n):
        raise ValueError(f"{what}は整数です: {value!r}")
    return int(n)


def _window(value) -> int:
    return _count(value, "window(営業日数)")


def _sigma_days(value) -> Optional[int]:
    return None if udf_common._is_blank(value) else _count(value, "σの日数(営業日数)")


@lru_cache(maxsize=16)
def _estimate_cached(dataset, labels, mode, standardize, window, until, db_key) -> pca.PcaModel:
    return pca.estimate(
        load_history(dataset), labels, mode, standardize, window, until, UNIT_BP[dataset],
    )


@lru_cache(maxsize=128)
def _resid_std_cached(dataset, labels, mode, standardize, window, until, db_key, k, n_days):
    model = _estimate_cached(dataset, labels, mode, standardize, window, until, db_key)
    return tuple(pca.residual_std(load_history(dataset), model, k, n_days, UNIT_BP[dataset]))


def _window_end(value):
    return udf_common._required_date(value, "推定の最終日(Window end)")


def _model_key(labels, pca_mode, standardize, window, window_end, dataset) -> tuple:
    """_estimate_cached の引数。"""
    return (
        parse_dataset(dataset), udf_common._labels(labels), pca.parse_mode(pca_mode),
        pca.parse_standardize(standardize), _window(window), _window_end(window_end), udf_common._db_key(),
    )


def _model(labels, pca_mode, standardize, window, window_end, dataset) -> pca.PcaModel:
    return _estimate_cached(*_model_key(labels, pca_mode, standardize, window, window_end, dataset))


def _model_row(model: pca.PcaModel, i: int, label: str) -> list:
    """PcaModel・PcaGridの銘柄ごとの行 [銘柄, Mean, Scale, Std, PC1, …]。"""
    return [label, float(model.mean[i]), float(model.scale[i]), float(model.std[i])] + [
        float(v) for v in model.vectors[i]
    ]


@xw.func
@xw.arg("labels", ndim=1)
def PcaModel(labels, pca_mode, standardize, window, window_end, dataset="swap") -> List[list]:
    """
    平均・スケールと主成分ベクトル。見出し行 [Label, Mean, Scale, Std, PC1, …, PCm] + 銘柄ごとの行。
    Mean: windowのサンプルの平均 μ(値の単位。日次変化モードは変化の平均)。
    Scale: 標準化ありは標準偏差 σ、なしは1。
    Std: windowのサンプルの標準偏差(値の単位。標準化の有無によらない。グラフの平均±1σ用)。
    PCj: 第j主成分の単位ベクトル(全銘柄数m本。Excel側でTAKEしてk本使う)。
    """
    model = _model(labels, pca_mode, standardize, window, window_end, dataset)
    m = len(model.labels)
    header = ["Label", "Mean", "Scale", "Std"] + [f"PC{j + 1}" for j in range(m)]
    return [header] + [
        _model_row(model, i, label) for i, label in enumerate(udf_common._labels(labels))
    ]


@xw.func
@xw.arg("labels", ndim=1)
def PcaEigen(labels, pca_mode, standardize, window, window_end, dataset="swap") -> List[list]:
    """固有値(降順。標準化なしはbp²、ありは単位なし)。見出し行 [PC, Eigenvalue] + 主成分ごとの行。
    寄与率・累積寄与率はExcelの数式で計算する。引数はPcaModelと同じ。"""
    model = _model(labels, pca_mode, standardize, window, window_end, dataset)
    return [["PC", "Eigenvalue"]] + [
        [f"PC{j + 1}", float(v)] for j, v in enumerate(model.eigenvalues)
    ]


@xw.func
@xw.arg("labels", ndim=1)
def PcaResidStd(labels, pca_mode, standardize, window, k, window_end, sigma_days=None,
                dataset="swap") -> List[list]:
    """
    差分(実績 − k本での復元)の標準偏差(bp、銘柄の並びの縦1列。差分のグラフの±1σ)。
    主成分ベクトル・平均・スケールは推定のまま固定し、推定終了日からさかのぼった sigma_days 個の
    サンプル(空欄=windowと同じ数)の各日を k 本で復元した差分から計算する。引数はPcaModel+k・sigma_days。
    """
    values = _resid_std_cached(
        *_model_key(labels, pca_mode, standardize, window, window_end, dataset),
        _count(k, "主成分数k"), _sigma_days(sigma_days),
    )
    return [[float(v)] for v in values]


@xw.func
@xw.arg("labels", ndim=1)
def PcaWindow(labels, pca_mode, standardize, window, window_end, dataset="swap") -> List[list]:
    """推定に使ったwindowの情報(項目/値の2列。項目名は英語: 開始日・終了日・サンプル数・除外した営業日数・警告)。
    End は推定に使った最後の日(推定の最終日以前で銘柄がそろった直近の日)。引数はPcaModelと同じ。"""
    model = _model(labels, pca_mode, standardize, window, window_end, dataset)
    warning = pca.gap_warning(model.end, _window_end(window_end))
    return [
        ["Start", model.start],
        ["End", model.end],
        ["Samples", model.n_samples],
        ["Excluded days", model.excluded_days],
        ["Warning", warning],
    ]


def _live_value(row, dataset: str):
    """ライブの行の値。ボラはフィードの [銘柄, RIC, vol, プレミアム] の3列目(2列なら2列目)、スワップは最後の列
    (シートは CHOOSECOLS(…,1,2) の [銘柄, レート] を渡す)。"""
    if dataset == VOL and len(row) > 2:
        return row[2]
    return row[-1]


def _observe(labels, pca_mode, recon_date, real_time_range, dataset):
    """復元日の実績。復元日が今日ならRealTimeのライブの値、過去の日付ならDBのその日の引け値。"""
    dataset = parse_dataset(dataset)
    history = load_history(dataset)
    as_of = udf_common._required_date(recon_date, "復元日(Recon date)")
    if as_of == udf_common._today():
        source, level = "RealTime", {}
        for r in real_time_range or []:
            if r is None or len(r) < 2 or udf_common._is_blank(r[0]):
                continue
            try:
                level[normalize_label(r[0])] = float(_live_value(r, dataset))
            except (TypeError, ValueError):
                pass  # 空欄・エラー値は欠損(選択銘柄が欠けていれば pca.observe がエラーにする)
    else:
        source, level = f"DB({as_of})", history.get(as_of)
        if level is None:
            raise ValueError(f"{as_of}の値がDBにありません(休日か、取り込み期間外)")
    obs = pca.observe(history, udf_common._labels(labels), pca.parse_mode(pca_mode), as_of, level, source)
    return obs, as_of, source


@xw.func
@xw.arg("labels", ndim=1)
@xw.arg("real_time_range", ndim=2)
def PcaActual(labels, pca_mode, recon_date, real_time_range=None, dataset="swap") -> List[list]:
    """
    復元日の実績(銘柄の並びの縦1列、値の単位)。レベルは水準、日次変化は
    「復元日の水準 − DBの前営業日(なければ直近の日)の水準」。

    recon_date が今日ならRealTimeのライブの値(real_time_range: 1列目=銘柄、値はスワップなら最後の列・
    ボラならフィードの3列目(4列目はプレミアム))、
    過去の日付ならDBのその日の引け値(スワップのO/Nはその日のTONA実績)。選択銘柄が1本でも
    欠けていればエラーにする(欠けた銘柄を別の値で代用しない)。
    """
    obs, _, _ = _observe(labels, pca_mode, recon_date, real_time_range, dataset)
    return [[float(v)] for v in obs.values]


@xw.func
@xw.arg("labels", ndim=1)
@xw.arg("real_time_range", ndim=2)
def PcaActualInfo(labels, pca_mode, recon_date, real_time_range=None,
                  dataset="swap") -> List[list]:
    """復元日の実績の情報(項目/値の2列。項目名は英語: 復元日・実績の元・変化の基準日・警告)。引数はPcaActualと同じ。"""
    obs, as_of, source = _observe(labels, pca_mode, recon_date, real_time_range, dataset)
    return [
        ["Recon date", as_of],
        ["Source", source],
        ["Change base", obs.base_date or ""],
        ["Warning", obs.warning],
    ]
