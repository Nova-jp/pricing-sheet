# 研究のコードの構成

## 決めたこと(2026-12-14)

- 計算はモジュールに置き、ノートブックは**設定を変えて呼び、図を見るだけ**にする。設定は小さなデータクラス
  (例 `FitSpec`)にまとめ、ノートブックの先頭のセルで変える。重い計算の結果は設定の名前ごとに`research/data/`に
  保存して、同じ設定なら読み直すだけにする。
- 部品は`research/quant/`の1つのパッケージにまとめ、`research/`の直下は説明・ノートブック・データ・docsだけにする
  (ユーザー判断)。**煩雑にしない**(ユーザー 2026-12-14): `quant/`の中は平らに置き、細かいサブパッケージは作らない。
  ファイルが大きくなったとき・2つ目のモデル(NSS等)が入ったときに初めて分ける。
- `engine`でできること(債券の規約・キャッシュフロー・経過利子・受渡日、OISのカーブの引き方と保存、パーレート、
  主成分の固有値分解)は`engine`を呼ぶだけにし、`quant/`には研究に固有のもの(取得・固定年限の表・国債のフィット・
  銘柄の選び方・ずれ・予測)だけを置く。
- 層の決まりは`research/CLAUDE.md`(engineのどこを使ってもよい、外部に繋ぐのは`quant/sources/`だけ)。

```
research/
  quant/
    paths.py        手元のDBの場所(外部に繋がないので sources の外)
    sources/        外部からの取得(lseg_swaps: LSEG → data/swap.db、neon: Neon → data/neon.db)
    swap_panel.py   OISの固定年限(保存カーブ → ゼロ・フォワード・パーの表)
    jgb_fit.py      国債のカーブのフィット(Steeley)・銘柄のずれ・期間全体の保存(data/jgb_fit.db)
    jgb_tenor.py    種類ごとの代表年限の利回り(新発の枠を外し、既発2本を残存で按分)
    pca_rv.py       ローリングPCAの残差とz、戻り方
    direction.py    GBDTの方向の予測(walk-forward・purge・SHAP)
  notebooks/  data/  docs/
```

## 次にやること

1. 国債のフィットでも新発の枠を外す(`jgb_tenor.prior_slots`と同じ決まり)。全銘柄(今の叩き台)と比べるもの=
   固定年限の水準、新発の日の跳ね(`findings.md`)、銘柄のずれ、RMSE。外した銘柄の重みを上げる期間は未決。
2. 同じ銘柄の日次変化(`jgb_curve.md`)を作り、PCAの入力にする。
