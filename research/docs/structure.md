# 研究のコードの構成

## 決めたこと(2026-12-14)

- 計算はモジュールに置き、ノートブックは**設定を変えて呼び、図を見るだけ**にする。設定は小さなデータクラス
  (例 `FitSpec`)にまとめ、ノートブックの先頭のセルで変える。重い計算の結果は設定の名前ごとに`research/data/`に
  保存して、同じ設定なら読み直すだけにする。
- 部品は`research/quant/`の1つのパッケージにまとめ、`research/`の直下は説明・ノートブック・データ・docsだけにする
  (ユーザー判断)。今の`research/sources/`・`curves/`・`models/`は`quant/`の下へ移す。
- 層の決まりは`research/CLAUDE.md`(engineのどこを使ってもよい、外部に繋ぐのは`quant/sources/`だけ)。移したら
  `tests/test_layers.py`の場所の指定・`docs/architecture.md`・`CLAUDE.md`・`docs/decisions.md`の記述も合わせる。

```
research/
  quant/
    paths.py        手元のDBの場所(今の sources/paths.py。外部に繋がないので sources の外へ)
    sources/        外部からの取得(LSEG・Neon → data/*.db)
    data.py         手元のDB → pandasの表(OISの固定年限、JSDAの引け値、銘柄、発行・市中残存額、日銀保有)
    curves/
      swap_panel.py OISの固定年限(今のまま)
      jgb/
        bonds.py    BondQuote(回号・種類・発行日を持つ)、キャッシュフロー、感応度
        universe.py 銘柄の選び方。ルールの部品(残存の下限・種類・新発からの経過で重みを上げる…)を組み合わせ、
                    銘柄ごとに重み(0〜1)と除外の理由を返す
        models.py   曲線のモデル(Steeley、後でNSS)。「キャッシュフローと価格・重み → 割引関数」で差し替える
        spec.py     FitSpec(名前・選び方・モデル・重みの付け方)
        run.py      期間全体を設定ごとに保存、同じ銘柄の日次変化、2つの設定の比較
    pca/            推定(全期間・ローリング)、残差とz、戻り方の検定(今の models/pca_rv.py)
    features/       GBDTの特徴量(公表の遅れのずらしはここで一括)
    models/         予測(walk-forward・purge・評価・SHAP。今の models/direction.py)
  notebooks/        01_データ確認 / 02_国債フィット / 03_PCA / 04_GBDT
  data/  docs/
```

## 次にやること

1. 上のとおりに移す(中身は変えない。全テスト・叩き台のノートブックが同じ結果になることを確かめる)。
2. 国債のフィットを部品に分け、最初の設定を3つ作って比べる: 全銘柄(今の叩き台)/新発を外す/新発を外して経過で
   重みを上げる。比べるもの=固定年限の水準、新発の日の跳ね(`findings.md`)、銘柄のずれ、RMSE。新発は`neon.db`の
   `bonds.issue_date`(初回)と`supply_event`(リオープン)で判定できる。
3. 同じ銘柄の日次変化(`jgb_curve.md`)を`run.py`に作り、PCAの入力にする。
