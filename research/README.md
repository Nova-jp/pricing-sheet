# research — 分析(私用PC)

JGB現物・OIS(TONA)スワップ・ASW・発行量の分析(PCA・GBDT等)。ブック(`engine/`)と同じリポジトリに置くのは、
カーブの引き方・規約・プライサーを`engine`の1か所にそろえるため。`research`はブックより上の層で、`engine`の
どこを使ってもよい(逆は不可)。決まりは`research/CLAUDE.md`、層の図は`docs/architecture.md`の「層と依存の向き」。

| 置き場所 | 中身 |
|---|---|
| `quant/` | 分析の部品。ノートブックはここを呼んで図を見るだけにする |
| `quant/sources/` | 外部からの取得(ここだけが外部に繋ぐ)。`lseg_swaps.py`=LSEGのOIS引け値→本体と同じ引き方のカーブ(`data/swap.db`)、`neon.py`=Neonの国債の引け値・銘柄・発行量・市中残存額・日銀保有(`data/neon.db`) |
| `quant/*.py` | `paths.py`=手元のDBの置き場所、`swap_panel.py`=OISの固定年限のゼロ・フォワード・パー、`jgb_fit.py`=国債の日次カーブのフィット(B-スプライン)と銘柄ごとのずれ(`data/jgb_fit.db`)、`jgb_tenor.py`=種類ごとの代表年限の利回り(新発を外した既発2本の内挿、`docs/jgb_curve.md`)、`pca_rv.py`=ローリングPCAで説明できないずれ(z)と戻り方、`direction.py`=GBDTの方向の予測(walk-forward・purge) |
| `notebooks/` | `first_look.ipynb`=叩き台の分析(可視化・PCAのずれ・GBDT)、`vol_strategies.ipynb`・`vol_lab.py`=ボラサーフェスの戦略 |
| `data/` | 手元のDB・計算結果(gitignore) |
| `docs/` | 研究の決めごと・理由・文献・結果(`docs/README.md`) |
| `../tests/test_research_*.py`・`../tests/test_layers.py` | テスト(全テストと一緒に走る。scipy・pandasが無い環境では一部skip) |

## データの作り方(私用PC、順に実行)

```
python -m research.quant.sources.lseg_swaps   # LSEG Workspace を起動しておく。2022-01-04〜昨日、足りない分だけ
python -m research.quant.sources.neon         # 2021-06-01〜、足りない分と直近14日
python -m research.quant.jgb_fit              # 国債のフィット(まだの日だけ、1日0.4秒)
```

分析はこの3つのDBだけを読み、LSEG・Neonには行かない(重さと、取るたびに値が変わるのを避ける)。

## 環境

私用PCの分析用のvenv(本体とは別)に、本体の`requirements.txt`と`research/requirements.txt`を入れる。
ノートブックはリポジトリの直下(またはworktreeの直下)から`jupyter lab`で開く。
データは直下の`data/historical.db`(朝バッチのSQLite)と、Neon(`quant/sources/`。直下の`.env`の接続文字列)。

## OISの固定年限(`curves/swap_panel.py`)

保存カーブ(`HistoricalStore.load`、ブックと同じカーブ)から、日付×年限の表を作る。

- 起点は各日のスポット日(T+2)。年限 t 年の点はスポット日+round(365 t)暦日、年数はACT/365F。
  営業日でなく暦日で測るので、週末・祝日をまたいでも長さが変わらない。
- `zero`: 連続複利ゼロ。`fwd`: 隣り合う年限の区間の連続複利フォワード(`5Y5Y`=5年後から5年)。
  `par`: スポット起算・標準の規約のOISのパーレート(満期はModified Followingで、気配と同じもの。
  気配の年限では気配に機械精度で戻る)。
- `daily_changes_bp`で隣り合う保存日の差(bp)、`pca`で主成分(`engine.common.pca`と同じ符号の向き)。

```python
from engine.common.historical_store import HistoricalStore
from engine.common.paths import HISTORICAL_DB_PATH
from research.quant import swap_panel as sp

store = HistoricalStore(HISTORICAL_DB_PATH)
zero = sp.panel(store, measure=sp.ZERO)          # 日付×年限(%)
ratio, loadings, scores = sp.pca(sp.daily_changes_bp(zero))
```
