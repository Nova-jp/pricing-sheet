# pricing_sheet

JPY OIS(TONA)スワップのプライシングシート。Excel(UDF専用、VBAなし) +
Python/QuantLib + LSEG Workspace(データの供給元、詳細は`docs/decisions.md`)。現物オプションのブック
`BondOption.xlsm`(`engine/bond_option/`、`docs/bond_option.md`)と、ポジション・リスク管理の
`PositionSheet.xlsm`(`engine/position/`、`docs/position.md`)、リアルタイムの画面`LiveScreen.xlsm`(`engine/live_screen/`、
`docs/live_screen.md`。自動計算・RtGet)、国債先物オプションの板`FutOption.xlsm`(`engine/fut_option/`、`docs/fut_option.md`。
自動計算・RtGet)、配布用の単独ブック`BojSpotCurve.xlsx`(Excelの数式だけ。`tools/boj_spot_curve_book.py`で作る、
`docs/boj_spot_curve.md`)も含む。
詳細設計・運用情報は`docs/`配下を参照(このファイルは要点のみ、肥大化させない)。

## 一番大事なこと: 間違いは必ず指摘する

- ユーザーの指示・前提・説明に誤りや矛盾(計算の定義・金融商品の性質・前の指示との食い違い等)があると思ったら、
  遠慮せず、作り始める前にはっきり指摘して確かめる。指示どおりだからと黙って作らない。間違いを放置しない。
- 自分の作ったものの誤り・確かめていないこと・既存のコードの問題に気づいたときも、同じく必ず報告する。

- 全体構成・データフロー・モジュール一覧: `docs/architecture.md`
- UDFの作り方(全ブック共通。UDFを作る・変えるときは必ず読む): `docs/udf.md`
- ブックにまたがる設計判断とその理由: `docs/decisions.md`
- ブックごとの構成と判断: `docs/pricing.md`・`docs/analysis.md`・`docs/bond_option.md`・`docs/position.md`
- 保留中の項目: `docs/roadmap.md`(済んだら消す)
- docsには今も有効なことだけを書く。判断を置き換えたら古い記述は消して書き換える(経緯は`git log -p`とPR)
- Windowsセットアップ手順: `docs/setup_windows.md`
- 環境固有の運用値: `OPERATIONS.md`(gitignore対象、直接見るか
  ユーザーに確認する。コード中にハードコードしない)

## 触ってよい範囲

- `engine/`(共有の`common/`と、ブックごとの並列パッケージ)、`PricingSheet.py`、
  `PricingSheet.xlsm`、`historical_data.xlsx`、`historical_curve.toml`、`settings.toml`、`tests/`、`docs/`、
  `tools/`、`templates/`、`research/`が本プロジェクト。分析ブック`SwapAnalysis.xlsm`・`SwapAnalysis.py`
  (`engine/pca/`・`engine/vol/`・`engine/boj/`・`engine/fwd/`・`engine/fut/`、PCA・IV vs HV・BOJ会合・
  Fwdの監視・国債先物のベーシス等、pricingとは別ブック)も含む。
  - `engine/common/` — pricing/historical/boj/pcaのどこからも使う共有エンジン・データ層
  - `engine/swap_pricing/` — PricingSheet.xlsm固有のUDF(機能ごとに`pricing/`・`historical/`・
    `asw/`に分割、薄い再エクスポート層`udf.py`)
  - `engine/pca/` — SwapAnalysis.xlsm固有のPCA分析のUDF(推定は`engine/common/pca.py`)
  - `engine/vol/` — SwapAnalysis.xlsm固有のIV vs HV(hv/udf。FwdのHVはDBのカーブから)
  - `engine/boj/` — SwapAnalysis.xlsm固有のBOJ会合スワップとスポットのずれ(meeting_curve/udf)
  - `engine/fwd/` — SwapAnalysis.xlsm固有のFwdの監視(FwdMonitor。history/udf)
  - `engine/fut/` — SwapAnalysis.xlsm固有の長期国債先物のベーシス・インボイススプレッド(FutBasis・FutInvoice。history/udf)。先物の規約は`engine/common/jgb_futures.py`
  - `engine/bond_option/` — BondOption.xlsm固有の現物オプション(table/udf)。計算の部品は`engine/common/option/bond/`(pricer/vol/hv、PositionSheetも使う)、JGBの規約は`engine/common/bond.py`
  - `engine/position/` — PositionSheet.xlsm固有のポジション・リスク管理(intraday/bonds/bond_options/futures_options/trades/forwards/vega/udf)。
    `common/`だけを使う
  - `engine/live_screen/` — LiveScreen.xlsm固有のリアルタイムの画面(day_length/vol/udf)。`common/`だけを使う
  - `engine/fut_option/` — FutOption.xlsm固有の国債先物オプションの板と約定のグリークス(board/udf)。`common/`だけを使う
- `research/` — 私用PCで動かす分析(ブック・UDFとは別の区画。決まりは`research/CLAUDE.md`)。
  ノートブック(`research/notebooks/`)は**出力を消してからコミットする**

## 層と依存の向き(必ず守る。詳しくは`docs/architecture.md`、`tests/test_layers.py`が確かめる)

ディレクトリとは別に、何が何を使ってよいかを層で決めている。上は下のどこを使ってもよく、下から上は使わない。

```
 research/(私用PC)       engine のどこを使ってもよい。Neon・LSEG検索への直接の接続は research/quant/sources/ だけ
 ───────────────
 ブックごとのパッケージ    swap_pricing・pca・fwd・position…。兄弟どうしは使い合わない(要るものは common へ)
 ───────────────
 engine/common/           全員の土台。外部は LSEG と手元の SQLite だけ
```

- 本体(`engine/`・`tools/`・直下のブックの`.py`)は`research`とNeonを使わない(本体は会社PCで動く)。
- 研究で作った計算をブックでも使うときは`engine/`へ移す(Neon・研究用のパッケージに頼っていないかを確かめる)。

## 設計方針(必ず守る)

- **UDFを作る・引数を変えるときは、先に`docs/udf.md`(全ブック共通の作り方)を読んで守る**。要点:
  - UDF専用、VBAなし。UDFにするのはQuantLibが要る計算とDBの読み出しだけで、四則演算はExcelの数式。
    「高度な計算が必要そうなら、勝手にUDF化・複雑化せず先に相談する」。
  - **今日・DB・ライブのレートで結果が変わるUDFは、Controlシートの`TradeDate`を引数で受け取る**(UDFの中で黙って今日やDBを
    見ない。日付の空欄はエラー)。日付で結果が変わらないUDFは例外として作ってよいが、理由をdocstringに書く。
    `TODAY()`・volatileの評価日は使わない(volatileは`docs/udf.md`に挙げたものだけ)。
  - VBAのRunPython/マクロボタンでUDFセルを静的値で上書きするような実装は絶対に作らない(過去に実際に事故が起きた設計)。
    例外: PositionSheetのデータの取得・計算の開始のボタンはVBAで作ってよい(ユーザー了承。書き込み先は専用の領域)。
  - `PricingSheet.py`等のワークブックと同名の.pyは再エクスポート専用(xlwings(Windows)の制約)。
    配列を返すUDFに`@xw.ret(expand="table")`を使わない。
- **デルタ・グリークスはすべて金利1bpあたり**(デルタ = 1bp上がったときのPVの変化)。単価あたりのBlackのデルタは
  計算の途中の値で、デルタとして見せない・比べない(`docs/decisions.md`の「デルタ・グリークスは金利1bpあたり」)。
- 価格計算の値はQuantLibを正とし、手計算の再実装による検証ロジックは作らない。カーブは`engine/common/market.py`で全UDFが共有し、
  UDFごと・行ごとにブートストラップしない。
- データの供給元はLSEG Workspace(`historical_data.xlsx`と、Python APIのデスクトップセッション。リアルタイムは常駐の
  フィード`engine/common/live_feed.py`、JGBの銘柄情報・引け値は`engine/common/jgb_source.py`)。ヒストリカルは手動実行のバッチ
  (`python -m engine.common.morning_batch`)が日次カーブ等を`data/historical.db`に保存し、
  日中のUDFはそれを読むだけ。カーブの引き方は`curve.CURVE_BUILDERS`に閉じ込め、保存・評価側は
  日付→DFしか扱わない(引き方に依存させない)。
- `historical_data.xlsx`(LSEG生データ、過去起算のTONAフィキシング供給元)は
  LSEG Workspaceの`RDP.HistoricalPricing`と
  Excel標準関数だけで構成する。

## 開発の進め方(指示がなくても毎回この手順)

- 作業ごとに最新の`main`(`git pull`済み)からブランチを切る(`feature/…`・`fix/…`・`perf/…`)。
  `main`の上で直接コミットしない。同じファイルを触る開発は並行させず、前のPRのマージ後に始める。
  アプリが作ったworktree(`claude/…`)はローカルの`main`から切られるので、開始時に`git fetch`して
  HEADが`origin/main`と同じかを確かめる(古ければ`git rebase origin/main`)。
- 複数のセッションが同時に動くので、**コードの開発はセッションごとに`git worktree`で別のフォルダを作って行う**
  (例 `git worktree add ../pricing-sheet-<名前> -b feature/<名前> origin/main`)。同じフォルダで`git checkout`すると
  他のセッションのブランチ・未コミットの変更を巻き込む。マージ後は`git worktree remove`で片付ける。
  - 直下のブック(`.xlsm`/`.xlsx`)と`data/`のDBはgit管理外なので、worktreeには無い。**ブックやExcelのCOMを触る作業は
    1つずつ順番に行う**(Excelは同名のブックを同時に開けない)。
  - worktreeを作ったら、直下の`data/historical.db`をworktreeの`data/`にコピーして使う(本物のDBは書き換えない)。
    バッチを試すときは`--xlsx`で直下の`historical_data.xlsx`を指定して作り直す。`live.db`はコピーしない
    (worktreeのコードも直下の`data/live.db`を読む。フィードは直下で1本だけ動かす)。
  - 確かめ方は2段: worktreeごとにテスト・実DBの比較・UDFの直接呼び出しで確かめ(並行してよい)、Excelでの確認は
    1つずつ(他の同名のブックを閉じ、直下のブックをworktreeにコピーして開き、開いたブックのフルパスとUDFサーバの
    起動フォルダを確かめる)。PRの説明に「Pythonでの確認」「Excelでの確認」を分けて書く。マージ後は直下で`git pull`
    してUDFサーバを再起動し、直下のブックで確かめる。
  - **直下のブックはmainの雛形より古いことがある**(マージした変更の当て忘れ。gitは気づかない)。ブックをworktreeに
    コピーする前に`python -m tools.template --compare`で`origin/main`の雛形と比べ、`-`の行(mainにあってブックに無い)が
    マージ済みの変更なら先に直下へ当てる。雛形を作ったら`--diff`で意図した変更だけかを確かめ、PRの説明に書く。
  - ブックをスクリプトで書き換える前のバックアップは直下ではなく`backups/`(gitignore済み)に
    `<ブック名>_backup_<日付>_before_<作業>`で作り、PRのマージと直下のブックでの確認が済んだら消す。
  - コミットの直前に`git status -sb`で今のブランチを確かめる。
- 変更後は全テスト(`python -m unittest discover -s tests`)を流す。計算に関わる変更は、
  実DBで変更前後の結果が一致することも確かめる。
- コミット・push・PRの作成はユーザーの了承を得てから行う。マージ後はリモートと
  ローカルのブランチを消す。

## リポジトリはPublic(コミット前に必ず確認)

- 秘密情報・環境固有の値(接続文字列、社内のパス等)は
  絶対にコードやdocs/に書かない。運用値は`OPERATIONS.md`(gitignore済み)にのみ書く。
- **LSEGのデータはコミットしない**(LSEGコンテンツは再配布禁止)。直下のブック(`PricingSheet.xlsm`・
  `SwapAnalysis.xlsm`・`historical_data.xlsx`)は作業用で、データが入るため`.gitignore`済み。
  コミットするのは`python -m tools.template`で作った`templates/`の雛形だけ(数式の計算結果・
  スピル結果・LSEGの受信領域・グラフ/外部リンク/RTDのキャッシュ・ローカルのパス・作成者名を消したもの)。
  ブックの構成(シート・数式)を変えたら、Excelで保存して閉じてから`python -m tools.template`を実行し、
  `templates/`をコミットする。雛形を手で編集・掃除しない。雛形の横の`templates/<ブック>.txt`は構造(数式・定義名等)の
  テキストで、同時に作られる(PRの差分で読む。手で直さない。`docs/architecture.md`)。
- 検査(`python -m tools.template --check`)はpre-commitフック(`git config core.hooksPath .githooks`で
  有効化。クローンごとに1回)とGitHub Actionsで走る。検査で「知らない部品」が出たら、データが入る
  場所かを確かめて`tools/template.py`の規則か許可の一覧に加える(検査を緩めて通さない)。
  LSEGアドインが値として書き込むシートを増やしたら`RECEIVE_AREAS`に宣言する。
- 数式をCOMで書き換えるときは`.Formula2`を使う(`.Formula`だと旧式の数式になり、配列UDFが
  スピルせず1セルしか返らない。検査が配列UDFのセルの動的配列(`cm`属性)を確かめる)。

## その他

- コメント・ドキュメント・コミュニケーションは日本語。
- 市場レートの正確な逆算(ブートストラップの精度)は本プロジェクトの
  ハード要件。カーブ関連の変更をする際は、既存の検証済み許容誤差
  (機械精度〜0.1bp未満)を落とさないこと。
