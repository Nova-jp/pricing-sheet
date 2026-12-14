# research — 分析(私用PC)

JGB現物・OIS(TONA)スワップ・ASW・発行量の分析(PCA・GBDT等)。ブック(`engine/`)と同じリポジトリに置くのは、
カーブの引き方・規約・プライサーを`engine`の1か所にそろえるため。`research`はブックより上の層で、`engine`の
どこを使ってもよい(逆は不可)。決まりは`research/CLAUDE.md`、層の図は`docs/architecture.md`の「層と依存の向き」。

| 置き場所 | 中身 |
|---|---|
| `curves/` | カーブから分析用の系列を作る。`swap_panel.py`=OISの固定年限のゼロ・フォワード・パー |
| `sources/` | Neon・LSEG・手元のキャッシュの読み出し(外部への接続はここだけ) |
| `notebooks/` | Jupyterノートブックと部品(`vol_strategies.ipynb`・`vol_lab.py`=ボラサーフェスの戦略) |
| `data/` | 手元のキャッシュ・計算結果(gitignore) |
| `../tests/test_research_*.py` | テスト(全テストと一緒に走る。pandasが無い環境では一部skip) |

## 環境

私用PCの分析用のvenvに、本体の`requirements.txt`と`research/requirements.txt`を入れる。
ノートブックはリポジトリの直下(またはworktreeの直下)から`jupyter lab`で開く。
データは直下の`data/historical.db`(朝バッチのSQLite)と、Neon(`sources/`。直下の`.env`の接続文字列)。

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
from research.curves import swap_panel as sp

store = HistoricalStore(HISTORICAL_DB_PATH)
zero = sp.panel(store, measure=sp.ZERO)          # 日付×年限(%)
ratio, loadings, scores = sp.pca(sp.daily_changes_bp(zero))
```
