# research(分析の区画)

私用PCで動かす分析。ブック(会社PCの`engine/`・`.xlsm`)とは用途が別で、混ぜない。
直下の`CLAUDE.md`の決まり(Public・LSEGのデータをコミットしない・日本語・コミットは了承後等)はここでも守る。
構成と使い方は`research/README.md`。研究の決めごと・理由・文献・結果は`research/docs/`(書き方は`research/docs/README.md`)。

## 研究のドキュメント

- 研究で決めたこと(例 日次変化は同じ銘柄で測る)と理由、調べた文献、分かった結果は、その都度`research/docs/`に
  書き足す。会話の中だけで終わらせない。必要かつ十分な量にし、今も有効なことだけを残す(変えたら書き換える)。
- 結果の数字には、日付・データ・設定を添える。

## 層(必ず守る。図と理由は`docs/architecture.md`の「層と依存の向き」、`tests/test_layers.py`が確かめる)

- `research`はブックより上の層。`engine`のどこ(`common`もブックごとの計算も)を使ってよい。
  カーブの引き方・規約・プライサーは`engine`のものを使い、`research`で作り直さない(保存カーブは
  `HistoricalStore.load`。ブックと同じ値になる)。Excelとのつなぎ(`udf.py`)より、その下の計算のモジュールを使う。
- `engine/`・`tools/`・ブックの`.py`から`research`を使わない。
- Neon・LSEG検索など外部への直接の接続は`research/quant/sources/`にだけ置く。それ以外の部品(カーブ・特徴量・モデル)は
  データ(表・ストア)を引数で受け取る形にする。
- 新しい計算はまず`research`で作り、ブックでも使うと決まったら`engine/`へ移す(そのとき会社PCで動くか=
  Neon・追加のパッケージに頼っていないかを確かめる)。
- 追加のパッケージは`research/requirements.txt`(会社PCには入れない)。pandas等が要るテストは、無い環境では
  skipにする(会社PCの全テストを壊さない)。

## データ・出力

- 手元のキャッシュ・書き出し・計算結果は`research/data/`(gitignore済み)。DB・Neon・LSEGの値をコミットしない。
- ノートブック(`research/notebooks/`)は出力を消してからコミットする(`tools.template --check`が止める)。
- Neonの接続文字列は直下の`.env`(gitignore済み)から読む。コードやdocsに書かない。Neonは読むだけ
  (書き込みは別の作業で、ユーザーの了承とバックアップが要る)。
