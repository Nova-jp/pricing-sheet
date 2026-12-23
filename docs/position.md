# ポジション・リスク管理(PositionSheet.xlsm)

会社のリスク(基準日の引けの値)と、今日の取引のリスク(ライブのカーブでこちらが計算)と、会社のファイルに入っていない
現物オプションのリスク(約定から引けの値でこちらが計算)を合わせて、デルタ・ガンマ・ベガと、基準日の引けからの
おおよそのPLを管理するブック。

コード: `engine/position/`(`common/`だけに依存)、`PositionSheet.py`(再エクスポート)。
テスト: `tests/test_position.py`・`tests/test_position_bond_option.py`・`tests/test_position_futopt.py`・`tests/test_position_swaption.py`。

## 方針(ユーザーと決定)

- **UDFはQuantLibが要る計算とデータの読み出しだけ**(2026-11-08)。今のデルタ(基準日のデルタ + ガンマ × Move +
  今日の取引)・会社のリスクの抽出・合計は、Excelの1行ずつの普通の数式(四則演算・XLOOKUP・INDEX・FILTER)にする。
  名前付きの数式(LAMBDA)は使わない。値を手で上書きしても他のセルが壊れないように、Nowの列はスピルにしない。
- **会社のデータは生シートに丸ごと貼る**: 会社のファイル(デルタ・ガンマのシートと、ベガのシート)を
  `Raw_IR`・`Raw_IRVOL`のA1にそのまま貼る。現物オプションの全約定は`Raw_BondOption`、現物の保有銘柄・国債先物・国債先物オプションは`Raw_JGB`(行の種類は`InsType`の列で分ける。下の「Raw_JGBの振り分け」)、
  `Raw_Swaption`は全部のスワップションの約定と会社のグリークス(下の「満期が近いオプション」。満期が近いものだけ使う)。生シートと取引日(Control!B3)は雛形では消す
  (`tools/template.py`の`RECEIVE_AREAS`)。Setupの列名・dataset名・テナーの対応(黄色のセル)は社内データではないので雛形に残す。
  生シートの作り物の見本は`templates/raw_samples/PositionSheet/`にあり、雛形から作ったブックに
  `python -m tools.raw_sample load PositionSheet.xlsm`で貼る(2026-11-23、ユーザー了承。`docs/architecture.md`)。
- **先頭のControlシート(全ブック共通の形)のB3に取引日を入れ(毎朝Ctrl+;)、基準日はその前の直近の引け**。B4
  の名前`TradeDate`のほかに、B7 `=PosBaseDate(TradeDate)`が名前`BaseDate`(取引日より前でDBにカーブがある直近の日 =
  取引日が今日なら朝バッチが置いた昨日の引け。2026-11-18、ユーザー了承)。今日やDBで結果が変わるUDFは、すべて
  `TradeDate`か`BaseDate`を引数で受け取る(今日の取引の`PosIntradayRisk`・`PosIntradayGrid`・ライブのvolの掛け目
  `PosVolCalendarFactor`・セータの日数`PosBusinessDays`は`TradeDate`)。過去の基準日で見たいときは、B3にその翌営業日を入れる。
  Controlシートの形は[udf.md](udf.md)の「評価日」。
- **B8 Time decay(名前`TimeDecay`、`Continuous`(既定)/`Daily`、ユーザー決定 2026-12-17)**: このブックのオプションの満期までの
  日数の数え方(`engine/common/option/term.py`)。現物オプション・先物オプションの T、ボラの格子の満期の軸、スワップションのvol
  (ライブ・引け)と暦日ベースへの掛け目を、全部この数え方にそろえる。Continuous = 満期日の15時まで(今日は時刻で減る、過去の日は引け時点)、
  Daily = その日の翌営業日から満期日までの営業日数(満期日の当日は0)。リスクは基準日(営業日の引け)で計算するので、
  このブックではどちらも同じ日数になる(Continuousとの違いは今日のスワップションのvolの日中の減り方だけ)。
- **会社のファイルの形が変わっても直すのはSetupだけ**: 列は見出しの名前で探す(Setupの列名 → 列番号)。
- **CloseのリスクはBond・Swap・ASW held・TIBORのDO spread**(XVAは含まない。ユーザー確認)。Swap = 会社の`delta_derivative_base`、Bond = Raw_JGB・
  Raw_BondOption・国債先物オプションからこちらで計算(会社の`delta_bond_base`はJGBシートで照合するだけ)、ASW held = 会社のASWのポジション(下の「ASW held」)、DO spread = 会社のTIBORのポジション(下の「TIBORのDO spread」)。
- **リスクのピラーはグリッドの24本**(`GridPillars`、1年以下は1M・2M・3M・6M・9M・12M、2026-12-17、ユーザー指示)。カーブ・バンプは
  ライブのカーブの34本のまま。
- **グリッドに無いテナーは長いほうへまとめる**(2026-12-17、ユーザー指示。`engine/position/pillars.py`)。計算(バンプ・現物の
  区間分け)はカーブの全部のテナーで行い、UDFに渡したピラーの並びに無いテナーのリスクは、按分せず長さがそれ以上で一番短い
  ピラーに全部載せる(4M → 6M、15M → 18M、21M → 24M、O/N・1W → 1M、いちばん長いピラーより先はいちばん長いピラー)。
  まとめたテナーのMoveは、まとめた先のピラーのMoveを使う。
- **ガンマはオプションだけ、BondとSwapは対の構成**(2026-12-21、ユーザー指示): 現物・スワップ・先物のコンベクシティは持たない
  (BondOption・FutOptionのガンマも同じ定義)。
  - デルタ(今)= 引けのデルタ(現物・スワップ・オプション)+ **オプションのガンマ × Move** + 今日の取引 + 満期が近い分。
  - ガンマ: Bond = 現物オプション(BondOpt。7Yには国債先物オプション(FutOpt)も入る)、Swap = スワップション(Swaption)。
    現物・先物オプションは 価格のガンマ × dP² だけで、原資産のコンベクシティの項(デルタ × d2P)は入れない。
  - 理由: 先物のPLは先物の値動き(銭)そのものから出すので、コンベクシティを足すと二重計上になる。現物だけ外すと、会社のスワップの
    ガンマ(`gamma_derivative_base`。ふつうのスワップのコンベクシティを含む)が残り、ASWで実際には無いショートガンマに見える。
  - 見えなくなるもの: 超長期を片側で大きく持ったときのコンベクシティ(40年100億円で約0.057百万円/bp²、10bpで約3百万円)。
  - スワップションのガンマは会社の値なので、深いITMでは原資産のスワップの凸性が残る(分けられない)。
- **引けのレートは朝バッチのDB**(`PosCloseRates`。他のブックと仕組みを揃える。ユーザー指示、2026-11-08)。
- **金利のMoveはスワップと現物で別**(2026-11-10、ユーザー指示)。スワップはライブ − 引け、現物はカレントのライブ − 引け(スライド)を
  ピラーへ直線で按分した値(2026-12-17、ユーザー指示。下の「Positionシート」)。どちらもピラーごとに上書きできる。現物オプションも
  現物のMoveを使う。国債先物・先物オプションは先物の値動き(銭)。TIBORはDO spreadのライブ − 引け。
- **PLは引けのリスクからの近似**(2026-11-10、ユーザーと決定): デルタ × Move + ½ × ガンマ × Move²(ピラーごと、スワップと現物で
  別)、ASW × ASWの動き(現物の動き − スワップの動き)、DO spreadのデルタ × DO move、オプション(スワップション・現物・先物)のセータ ×
  基準日からの営業日数、スワップションのベガ × Vol move。今日の取引のPLは、メインのシートの列のPLには入れない(2026-12-17、ユーザー指示。
  別の仕組みで作る予定。行ごとのPLは取引の表のAB列)。計算はShift+F9。
- **今のデルタは一次式 `基準日のデルタ + 基準日のガンマ × Move(bp)`**(ピラーごと。2026-11-05)。他のピラーの動きによる
  デルタの変化(クロスガンマ)は入れない。満期が近いオプションはこの式では足りない(ストライクをまたぐとデルタが
  段差のように変わる)ので、満期が近いオプションはCurrent・PLではこの式を使わず、`Near`の列で別に見る
  (Closeには入れたまま、その分を`Near in close`に並べる。下の「満期が近いオプション」)。
- **VBAは貼り付けのような操作だけ**。今のブックにマクロは無い(xlwingsのUDFの呼び出しだけ)。
- 計算するのはPositionシートのShift+F9のとき(手動計算)。ライブの読み込み(`LiveQuotes`)もPositionシートに置く
  (Shift+F9は開いているシートしか計算しない)。会社のファイルを貼り直したときは、Setupも計算するのでF9を押す。

## ブックの構成

| シート | 中身 |
|---|---|
| Position | 管理の1枚(下の「Positionシート」)。左からMove、Current(Residual・Gamma x move・Trades・Near)、Gamma・Trades gamma・Carved out、Fixed(ASW・Custom 1/2・Fly・TIBOR DO)、Vega、Close(Near in closeを並べる)。Closeの下(BK32〜)に満期が近いオプションの一覧とITM/OTMの選択。国債先物は7Yの行に入れる。29行目に列ごとのPL、A32にPLのまとめ、A46に先物の表(限月ごとの枚数・銭・PL)、下段のM31:AAにマーケットの枠(PCAの差分×2・カレントのASW・Fwd)、M78〜に今日の取引の入力(現物・スワップ、その下に先物・先物オプション・現物オプション・スワップション)、右の折りたたみ(BZ:IT)に計算用の表 |
| Report | 報告用の1枚(単位は千円)。ピラーを縦に、ボンドとスワップの表(引けのデルタ・今日の増減・今のデルタ・バケット・PL。満期が近いものを除く)、TIBOR DO、ベガ、PLのまとめ(Bond・Swap × Delta・Gamma・Vega・Theta・Near expiry + DO)、満期が近いオプションの一覧を並べる(下の「報告用シート」) |
| Control | 取引日(B3)・`TradeDate`(B4)・`DbStamp`(B5)・`DataStatus`(B6)・`BaseDate`(B7)・Time decay(B8、`TimeDecay`) |
| Setup | 満期が近いオプションを外す日数(H4:K4。I4が営業日数、J4が境目の日付 = 名前`ExpiryCutoff`)・現物・先物オプションのレポ(H7:K7。I7が上書き、空欄なら基準日のO/Nの引け。使う値はJ7、K7がどちらか)・HVの窓・`Raw_BondOption`の列名、`Raw_JGB`の列名(L10:N19)とInsTypeの値 → シートの表(T9:V15)、`Raw_Swaption`の列名(P10:R25)、会社のファイルの列名(黄色)と列番号、項目ごとの「生シートの合計」と「グリッドの合計」の差、ASW heldのdataset・列名と合計の比較(A23:F24)、TIBORのDO spreadのdatasetと合計の比較(H20:M24)、ピラーの表(A26:D60。カーブの採否・会社のテナーの表記・生シートの行番号)、ベガのバケットの表(G26:K43) |
| BondOpt | 現物オプションの約定ごとのグリークスと、ピラーへの分解(下の「現物オプション」) |
| JGB | 現物の保有銘柄(Raw_JGBのInsTypeが`債券`の行)の銘柄ごとのデルタと、ピラーごとの合計・会社のbondとの差(下の「現物」) |
| FutOpt | Raw_JGBの国債先物オプション(InsTypeが`債券先物オプション`の行)の行ごとのグリークスと合計(下の「国債先物オプション」) |
| Fut | Raw_JGBの国債先物(InsTypeが`債券先物`の行)の行ごとのデルタと合計(下の「国債先物」) |
| Swaption | Raw_Swaptionの約定ごとの会社の値(百万円)と、満期が近いもののピラーごとの引けのデルタ・ガンマ・行使されたときのデルタ、ベガの格子から外す分(下の「満期が近いオプション」) |
| CurveMap | 基準日の引けの現物のカーブに、銘柄ごとのデルタを矢印で載せたグラフ(下の「現物のカーブとデルタの矢印」) |
| StrikeMap | オプションのガンマの溜まり場を、満期 × ATMからの距離の表で見る(下の「ストライクマップ」) |
| Options | オプションを商品ごとに満期の近い順に並べ、グリークスとストライクの位置を見る(下の「オプションの一覧」) |
| PcaRisk | スワップ+国債のPCAで、主成分ごと(PC1〜PC4・残り)のリスクを1σあたりの百万円で見る(下の「主成分ごとのリスク」) |
| Raw_IR / Raw_IRVOL / Raw_Swaption / Raw_BondOption / Raw_JGB | 会社のシートの貼り付け先(全行が雛形で消える受信領域) |
| Risk / Market / IR | 裏の計算(下の「裏の計算の層」)。Positionが読む |

## 裏の計算の層(2026-12-17、ユーザーと決定)

Positionシートが表示と計算を兼ね、他のシートを細かく参照していたので、裏の計算を層に分けた。メインのシート(Position)は
**Risk・Market・Controlだけを読む**(グリッドのピラーの名前とベガのバケットの表はSetup)。

- **層**: 生シート(貼るだけ)→ 商品ごとの計算シート(IR・JGB・BondOpt・FutOpt・Swaption)→ Risk(ピラーごとの和)。
  Closeの層(生シートと基準日だけで決まる重い計算。貼り直したらF9)と、Nowの層(Move・ライブ・今日の取引。メインのシートで
  Shift+F9)を分ける。満期が近いもののITMの判定・今の本源的価値もNowの層で、メインのシートのIFで行う(ユーザー指示)。
- **グリッドのピラー**: Setup T27:T50(名前`GridPillars`、年数`GridYears`)。1年以下は1M・2M・3M・6M・9M・12M、15M・21Mは無し
  (34本のカーブのピラーより粗い)。グリッドに無いテナーは長いほうへまとめる(上の方針、`engine/position/pillars.py`。会社の
  Raw_IRのテナーもIRシートの数式で同じ決まり)。
- **基準日のカーブ**: Marketの A4:C37(名前`CloseCurve`、フラグ・ピラー・空欄)。過去の日付はフラグだけを使ってDBから引くので、
  ライブのレートは要らない。BondOpt・Swaptionの基準日のUDFも、Positionのライブの範囲ではなくこれを使う。
  Marketには引けのレート(`PosCloseRates`)・引けのボラ(`PosCloseVols`)・暦日ベースへの掛け目(基準日)・引けのDO spread
  (V4、`PosCloseDoSpreads`)・引けの現物の全銘柄(Z4、`PosJgbCurve`。Bond slideのカレントの引け)も置く。
- **計算シートの共通の形(全部同じ列)**:
  - CA:CG のピラーのグリッド(4行目から`GridPillars`の並び、2行目が合計): Delta・Gamma・Theta(満期が近くない行)、
    Near delta・Near gamma・Near theta(満期が近い行)。Close = 両方の和。Expiredの行はどちらにも入れない。
    スワップションの引けのデルタは会社の値(IRのSwap)に全部入っているので、Swaptionシートは満期が近い分
    (フォワードスワップの形で分けた会社のデルタ)をNearに置き、満期が近くない分の列にその逆の符号を置く
    (Closeへの寄与は0。IRの値を「満期が近い分」と「残り」に分けるだけ)。ガンマはSwaptionシートの満期が近くない分(CC)と
    近い分(CF)がSwapのガンマの全部。JGBシートのガンマの列は0。
  - CI5:DW の満期が近い行の表(CI6にスピル): Product・ID・Underlying・Expiry・Type・Side・Strike・Size・Kind(Bond/Swap)・
    Pillar・ITM sign・Dist. close (bp)・Exercise delta・Close delta・Close gamma・Theta・Intrinsic close と、CZから
    ピラーごとの行使されたときのデルタ(百万円/bp)。メインのシートでは
    `今のITM = ITM sign × (Dist. close − Move) > 0`とし、
    Move = ピラーごとのデルタで重みを付けたMove(現物オプションは1本のピラーなのでそのピラーのBond move、先物オプションはその限月の銭をbpに直した値、
    スワップションは原資産のフォワードスワップのピラーのSwap moveの加重)とする(下の「満期が近いオプション」)。
  - ベガのあるシート(IR・Swaption)は CA31:CM49 にベガの格子(行 = Setup G27:G43、列 = Setup J27:J38、百万円 / bp vol)。
    BondOpt・FutOptは EC:EO(ED4にスピル、22行目が合計)にボンドのベガの格子(下の「ボンドのベガ」。CI6の満期が近い行の表が
    長くなっても重ならないよう、右に置く)。
- **IRシート**: Raw_IRの全行をA6に正規化して並べ(dataset・テナー・年数・ピラー・百万円の値)、ピラーごとに`SUMIFS`。
  CB = Swap(OISの`delta_derivative_base`)、CC = 会社のガンマ(`gamma_derivative_base`。照合用で、リスクには使わない)、CH = ASW held、CI:CK = DO 1M・3M・6M、
  CL:CM = 会社のbond(照合用)。29行目に生シートの合計との差(グリッドに載らない行があると0にならない)。
- **Risk**: 4〜27行目がピラーごとの Bond(JGB + BondOpt)・Swap(IR + Swaption)のデルタ・Nearの分・Theta、ガンマ(Bond = BondOpt、Swap = Swaption)、
  ASW held・DO・会社のbondとの差、28行目が合計(ピラーの分だけ)。29行目が国債先物(Fut + FutOpt。PositionのCloseの7Yに足し、
  7Yの行のPLで7Yのbpから外す分。下の「国債先物は7Yの行に入れる」)。31行目〜がベガ(B33 = 合計 = スワップション + ボンド、Positionが読む。P33 = スワップション = IR − 満期が近いスワップション、
  AC33 = ボンド = BondOpt + FutOpt。50行目が合計。12列なので3つの格子の間を1列ずつ空けてある)、53行目〜が全商品の
  満期が近い行(各シートのCI6を縦に並べたもの)。U2:W6が商品ごとのセータの合計(満期が近いものを含み、Expiredを除く)と、
  セータが空欄・エラーの行の数(0でなければ、その分PLに入っていない)。

### Positionシート(メインの1枚、2026-12-17、ユーザーと決定)

行はグリッドのピラー24本(4〜27行目、`GridPillars`。7Yの行に国債先物を含む。下の「国債先物は7Yの行に入れる」)、28行目が合計、29行目が各列のPL(百万円、基準日の引けからの近似)。
左から **Move → Current(日中に動かす)→ Gamma → Fixed(半分固定)→ Vega → Close(基準日の引け)**。
読むのはRisk・Market・Controlと、Setupの名前(`GridPillars`・`GridYears`)とベガのバケットの表だけ。Bondが先・Swapが後。

**全体の関係**(2026-12-21、ユーザーと決定。どの部品もこのシートの列にあり、足し算・引き算だけで追える):
`Residual = Close − Near in close − Carved out`、`Current = Residual + Gamma x move + Trades + Near`、
`Fixed = Carved out + ASW heldの脚`(TIBORは合計に入れない)、`Gamma = Closeのガンマ − Near in closeのガンマ`。
満期が近いものは、引けの分を1回引いて(Near in close)、今の分を1回足す(Near)だけ。
したがって `Current + Fixed = Close − Near in close + ASW held の脚 + Γ × Move + 今日の取引 + Near`。
ASW heldは会社のClose(Bond・Swap)には入っていない別のリスクなので、Fixedの合計に脚として入る分だけ、Current + FixedとCloseのBond・Swapが違う
(Closeは会社の値そのままで、ASW heldを別の列に置くため。CloseのBond・Swapに足すとCloseのPLでASWを二重に数える)。

| 列 | 中身 |
|---|---|
| A `Pillar` | `GridPillars`(Setup T27:T50) |
| B `Bond move (bp)` | `=IF(上書き<>"", 上書き, Bond slide)`。現物・現物オプションのMove(7Yの先物・先物オプションのPLは先物の表の銭) |
| C `Swap move (bp)` | `=IF(上書き<>"", 上書き, (Live − Close) × 100)`。どちらかが空欄なら空欄(PLは0) |
| D:K(折りたたみ) | D `Bond slide`(下)、E `Bond override`(黄色)、F `Swap live (%)`(フィードの`swap`)、G `Swap close (%)`(Marketの`PosCloseRates`)、H `Swap override`(黄色)、I:K `DO 1M/3M/6M` のMove(bp、ライブ`do_1m`等 − Marketの`PosCloseDoSpreads`。1年未満は空欄) |
| M:N `Current` | Residual + Gamma x move + Trades + Near |
| O:P `Residual` | Close(BL:BM)− Near in close(BP:BQ)− Carved out(AC:AD) |
| Q:R `Gamma x move` | Gamma(X:Y)× Move(Bond は Bond move、Swap は Swap move)。PLは出さない(下) |
| S:T `Trades` | 今日の取引のデルタ。現物・スワップ(`PosIntradayGrid`、ライブのカーブ)+ 今日のオプション(現物オプションは原資産のピラー、スワップションは`PosSwaptionTradeGrid`、先物・先物オプションは7Y。下の「今日の取引」)。入力の行はどれも約定済み。PLは出さない(PLのまとめのTradesの行) |
| U:V `Near` | 満期が近いオプションの今のデルタ(使う判定がITMなら行使されたときのデルタ、OTMなら0。下の「満期が近いオプション」)。Bond = 現物・先物オプション、Swap = スワップション |
| X:Y `Gamma` | Closeのガンマ(BN:BO)− Near in closeのガンマ(BR:BS)。オプションだけ。今日の取引の分は入れない(Trades gamma) |
| Z:AA `Trades gamma` | 今日約定したオプションのガンマ(現物オプション・先物オプションはBond、スワップションはSwap。2026-12-22、ユーザー指示)。Gamma x move・ガンマのPLには入れない(PLは`-`) |
| AC:AD `Carved out` | Bond・SwapからFixedへ切り出した量 = ASWの切り出し(Sep. input。Bond +・Swap −)+ Custom 1 + Custom 2 + Fly |
| AF:AG `Fixed total` | Bond = ASW held + Carved out、Swap = −ASW held + Carved out(ASWは正ならボンドが正・スワップが負) |
| AH:AU(折りたたみ) | AH `ASW Held`(会社のASW held)、AI `Sep. input`(黄色、ボンド・スワップからASWとして切り出す量)、AJ `ASW` = Held + Sep.、AK:AN Custom 1・2 の Bond・Swap(黄色、名前はAK2・AM2)、AO:AR `Fly`(AO:AP 入力 Bond・Swap(黄色)、AQ:AR それを翼に分けたデルタ。下の「Fly」)、AS:AU `TIBOR DO 1M/3M/6M`(会社のDO spreadのデルタ。Fixedの合計に入れない) |
| AW:BI `Vega` | 下の「ベガとベガのPL」 |
| BK:BW `Close` | ピラー名、Delta Bond・Swap(BL:BM)、Gamma Bond・Swap(BN:BO)、`Near in close`(BP:BS。そのうち満期が近いオプションの分の Delta Bond・Swap、Gamma Bond・Swap。RiskのNearの列)、ASW held(BS)、TIBOR DO 1M・3M・6M(BU:BW)。Riskの値そのまま(満期が近いものを含む、分解する前の合計)。BL30がCloseの各列のPLの合計。BK32〜に満期が近いオプションの一覧 |
| BZ:IT(折りたたみ) | 計算用: ライブのスワップ(BZ、`LiveQuotes("swap")`、Fixedなら`LiveSnapshot`)、日中の取引のUDFに渡すカーブの範囲(CE:CG、34本)、ライブの現物のカレント(CI)とスライドの表(CO:CW)、ライブのDO(CY・DD・DI)、ライブのvol(DN)と暦日の掛け目(DT)、基準日からの営業日数(DV)、今日の取引のピラーごとの合計(DX)、マーケットの枠(EC:FO)、先物の限月の表(FR:GD、下の「国債先物は7Yの行に入れる」)、PLに使うBondのMove(FZ)、満期が近いオプションのピラーごとの行使されたときのデルタ(GH:HV)、今日のオプションのピラーごとのデルタ・ガンマ(HX:ID)、今日のオプションのUDFの出力(IF148・IF173・IF198) |

- **Bond slide(D列、2026-12-17、ユーザー指示)**: 常駐フィードの`"jgb"`(カレントの2・5・10・20・30・40年、単利のミッド)と、
  同じ銘柄コードの基準日の引けの単利(Marketの`PosJgbCurve`)の差(bp)をカレントのスライドとし、残存年数(同じく`PosJgbCurve`の
  Years)を横軸に、グリッドのピラーの年数(`GridYears`)へ直線で按分する。いちばん短いカレントより短いピラー・いちばん長いものより
  長いピラーは端の値のまま。上書き(E列)があればそちらを使う。
  - 単利の差を複利のMoveとして使う(大体の値。カレントのライブはTradewebのコンポジットでBBではない。`docs/decisions.md`)。
  - ライブが無い・引けがDBに無い(新発で朝バッチの前など)カレントは按分から外し、A30に`Bond slide missing: 40Y`のように赤字で出す。
    全部無ければD列はエラー(上書きした行だけが使える)。
- **状態(A30)**: `Live: OK`(スワップのライブ。読めなければその理由)・Bond slide・先物(限月ごとの銭)・満期が近いオプションの状態(件数・手で選んだ件数・
  一覧に無い選択の件数)。正常でないものがあれば赤字。
- **PL(29行目)**: どの列も「その列のリスク × そのMove」を行ごとに足した値。合計の列は中の項目のPLの和になる。
  BondのMoveは折りたたみのFY列(= B列)を掛ける。7Yの行の先物の分だけは例外で、先物の表の 枚数 × 銭 で出す(下の「7Yの行のPL」)。
  - Residual: Σ Residual × Move。セータは入れない(2026-12-21からPLのまとめに置く。下)。
  - Gamma x move・Trades の列はPLを出さない(`-`)。Γ × Move のデルタに Move を掛けると ΓM² で、正しいガンマのPL ½ΓM² の2倍になるため。
    ガンマのPL(½ × Γ × Move²、満期が近いものを除く)はGammaの列の下だけに出す(2026-12-17、ユーザー指示)。
    今日の取引のPLは計算の仕方が違うので、ここには書かずPLのまとめのTradesの行に出す(ユーザー指示)。Trades gamma も`-`。
  - Near: 一覧のPLの和(行使されたときのデルタ × ITMの側で動いた幅。下の「満期が近いオプション」)。
  - Current のPL = Residual + Near。
  - Fixed: ASW = Σ ASW ×(Bond move − Swap move)、Custom = Σ 入力 × Move(Bond は Bond move、Swap は Swap move)、Fly = Σ 翼に分けたデルタ × Move(同じ)、Fixed total = その和。
  - TIBOR DO: Σ DOのデルタ × DO move(1M・3M・6Mごと)。Fixedの合計には入れない。
  - Close: Delta = Σ デルタ × Move、Gamma = ½ × Σ ガンマ × Move²、ASW = Σ ASW held ×(Bond move − Swap move)、DO = Σ DO × DO move。
    満期が近いものも引けのグリークスのまま入る(Currentとは近似が違う)。セータ・ベガは入れない。
- **PLのまとめ(A32:C45、2026-12-21、ユーザーと決定)**: Residual・Near・Theta(スワップション・現物オプション・先物オプション)・Gamma・Fixed・
  TIBOR DO・Vega・Trades とその合計(B43)、参考にCloseの各列のPLの合計(B44)、基準日からの営業日数(B45)。
  - Vega(B41、`Vega swptn`、2026-12-23、ユーザー指示): スワップションのベガのPLだけ(RiskのP33 × Vol move AX33:BI49)。
    ボンドのベガ(現物・先物オプション)のPLは、こちらのvolのマーク次第で決まるので合計から外す。ベガの表(AW:BI)と29行目のAX29は
    ボンドを含めた合計のまま(見るためのもの)。
  - スワップ・現物(リニア)のセータ(キャリー・ロールダウン)はどこにも入れていない。Thetaはオプションだけ。
  - Trades(B42、2026-12-22、ユーザー指示): 今日の取引のうち現物・スワップ(下段の表のAB列)と国債先物(先物の表のR144)の約定からのPL。
    オプションのPLは入れない(C42に注記)。
  - Theta = 引けのセータの合計(RiskのU2:W6)× 基準日からの営業日数。満期が近いかどうかで分けず、Expired以外の全部のオプションの分。
    2026-12-21より前は、満期が近くないスワップションのセータがどこにも入っていなかった。
  - セータが計算できない行があると、C列にその件数を赤で出す。
- **Fly(AO:AR、2026-12-20、ユーザーと決定)**: Custom 1・2に続く3つ目の取り除き。バタフライのリスクをResidualから抜く。
  - AO:AP(黄色)に中心のピラーで抜く量(Bond・Swap)を入れる。AQ:AR = 入力を中心に、両隣のピラー(翼)に逆の符号で分けたデルタ。
    Fixedの合計に入り、Residualから引く(Customと同じ向き)。例: 5Yに200 → Fixed 5Y +200・4Y −100・6Y −100、Residual 5Y −200・4Y +100・6Y +100。
  - 翼は`GridPillars`の隣のピラー、重みは傾き中立(左 = (x右 − x中心)/(x右 − x左)、右 = (x中心 − x左)/(x右 − x左)、xは`GridYears`)。
    デルタの合計も、年数で重みを付けた合計(傾き)も0。24M〜11Yは翼が±1年で½ずつ(年ギャップのフライ)。12Yは11Y ¾・15Y ¼、
    20Yは15Y・25Y ½ずつ、18Mは12M・24M ½ずつ。いくつ入れても足し合わせる。
  - 翼が片方しか無い1M・40Yに入れたら、その行のFlyを`#N/A`にする(黙って捨てない)。
  - PL = Σ AQ:AR × Move(BondはFY、SwapはC)。入力の列のPLは`-`。
- **国債先物は7Yの行に入れる(2026-12-22、ユーザー指示)**: 国債先物(Futシート)と国債先物オプション(FutOptシート)のリスク
  (Riskの29行目)を、7YのCloseのBond(BL16・BN16・BP16・BR16 = Riskの7Y + Riskの29行目)に足す。そこからResidual・Gamma・
  Current等の7Yにも入る。A16・BK16(ReportのC16)は表示形式で`7Y + fut`と出す(値は`7Y`のまま。ピラー名で引く式を壊さない)。
  - 理由: CTDは7年前後で、リスクを見るには7Yに入っていればよい(先物だけの行を置くと、銭とbpが同じ列に混ざる)。
    PLは先物の値動きから出したいので、下の表で 枚数 × 銭 を見せる。
- **先物の表(A46:C64、2026-12-22、ユーザー指示)**: 限月ごと(B = 期近、C = 期先。`PosFutContracts`の2本)に縦に並べる。
  | 行 | 中身 |
  |---|---|
  | 46 `JGB fut (7Y)` | 限月(2703の形) |
  | 47 `CTD`・48 `Delta/lot (mn/bp)` | CTD、1枚(額面1億円)あたりのデルタ = dP ÷ CF(ロングはマイナス。×100で銭/bp) |
  | 49 `Settle`・50 `Live` | 基準日の清算値、ライブ(フィードの`fut`を受渡日(DELIV_DATE)で限月に合わせ、直近の約定、無ければBIDとASKのミッドを1銭に丸めた値) |
  | 51 `Override (sen)` | 上書き(黄色、銭) |
  | 52 `Move (sen)` | 上書き、無ければ ライブ − 清算値(1銭刻み)。どちらも無ければ0 |
  | 53 `Fut lots`・54 `Opt fut equiv. lots`・55 `Lots` | 先物の枚数(Fut)、先物オプションの 枚数 × 単価のデルタ = 先物換算の枚数(満期が近くない分。FutOptのAH)、その和 |
  | 56 `Delta PL (mn)` | **Lots × Move(銭)× 0.01**(1銭 × 額面1億円 = 1万円) |
  | 57 `Opt fut lots per 1 yen` | 先物オプションの 枚数 × 価格のガンマ(先物が1円動くと何枚分デルタが変わるか。満期が近くない分。FutOptのAI) |
  | 58 `Gamma x move (lots)`・59 `Gamma PL (mn)` | ガンマ × 銭/100、**½ × ガンマ ×(銭/100)²** |
  | 60・61 `Near opt fut equiv. lots / fut lots per 1 yen` | 満期が近い先物オプションの分(CloseのPLにだけ使う。CurrentはNearの一覧) |
  | 62 `Check (mn/bp)` | Riskの29行目の満期が近くない分 − Σ Lots × 1枚あたりのデルタ。0でなければ表に無い限月を持っている(`lots missing`、A30も赤) |
  | 63・64 `Lots (calc)`・`Delta (calc)` | 手元の計算用。枚数(黄色)を入れると百万円/bp。PositionのリスクとPLには足さない |
  - 限月ごとにその限月の銭で動かす。持っている限月にライブも上書きも無ければ
    Move 0で、A30に`no live price for 2703 (move = 0)`と赤で出す。
  - 計算は折りたたみのFR:GD(`PosFutContracts`の限月の表、`LiveQuotes("fut")`、限月ごとのライブ・銭・1枚あたりのデルタ)。
- **7Yの行のPL(2026-12-22、ユーザー了承の例外)**: 7Yの行だけは、PLの式がRiskの29行目(7Yに足した先物の分)を読む。
  先物の分を7Yのbpから外し、先物の表のPLを足す:
  Residual = Σ Residual × Move −(先物のデルタ − 満期が近い分)× 7YのMove + Σ Delta PL、
  Gamma = ½ Σ Gamma × Move² − ½ × 先物オプションのガンマ × 7YのMove² + Σ Gamma PL、CloseのDelta・Gammaも同じ形(満期が近い分を含む)。
  7YのGamma x move(Q16)も、先物オプションの分は Gamma x move (lots) × 1枚あたりのデルタ。ReportのQ16・R16も同じ(Reportは満期が近い分を除く。下の「報告用シート」)。
  - 満期が近い先物オプションの今のITM/OTMの判定・PL(Nearの一覧)は、その限月の銭を 1枚あたりのデルタ でbpに直して使う(折りたたみのGD・GI29)。
  - 限月が1本なら、以前の「デルタ × bpに直したMove」とPLは同じ(2026-12-22、見本データで機械精度まで一致を確認)。
- **今日の取引(下段、M78:AB129)**: M:T が入力(黄色、Product・Start・Tenor/End・Code・Notional・Side・Rate・Note。50行)、
  U79に`PosIntradayRisk`(Rate・PV・DV01・Pillar・Trade move・Message)、AB列に行ごとのPL(OISはPV、現物はDV01 × m、
  m = 載せたピラーのBond move − Trade move)。入力の範囲は雛形で消す(`RECEIVE_AREAS`)。
  - 入れる行はどれも約定済みの取引(検討中の取引を分ける状態の列は持たない。2026-12-22、ユーザー指示。PCAでの試算は
    PcaRiskのManualの列でする)。
- **今日の先物・オプションの入力欄(下段、2026-12-22、ユーザーと決定)**: 上の表は現物・スワップ(リニア)用で、その下に4つの表を置く。
  入力(黄色)は雛形で消す(`RECEIVE_AREAS`)。今日約定したものは満期が近いオプションの扱い(ITM/OTM)をせず、どれも同じに扱う。
  | 表 | 入力 | 結果 |
  |---|---|---|
  | 先物(M132:S144) | Contract(空欄 = 期近、B46:C46の`2706`の形)・Lots(+ 買い)・Price・Note | Live(先物の表の50行目)・PL = 枚数 ×(ライブ − 約定値)(1枚 = 額面1億円、百万円)・Delta = 枚数 × 1枚あたりのデルタ |
  | 先物オプション(M147:AF169) | Code(`JBH7`か`2703`)・C/P・Strike・Lots・Premium (sen)・bp vol・Fut at trade・Note | Expiry・Price vol・bp vol・Delta (lots)・Delta・Gamma・Vega・Theta・Message |
  | 現物オプション(M172:AG194) | Bond・C/P・Strike・Expiry・Settle(空欄 = 満期の翌営業日)・Face (mn)・Premium (sen)・bp vol・Slide (bp)・Note | Pillar・Price vol・bp vol・Delta・Gamma・Vega・Theta・Message |
  | スワップション(M197:AF219) | Expiry(`1Y`か日付)・Tail(`10Y`か満期日)・Type(Payer/Receiver/Straddle)・Strike (%)・Notional (mn)・Premium (bp)・Vol (bp)・Fwd at trade (%)・Note | Fwd now・Normal vol・bp vol・Delta・Gamma・Vega・Theta・Message |
  - ボラはプレミアムか、ボラ(先物・現物オプションは営業日ベースのbp vol(bp/日)、スワップションは営業日ベースのノーマルvol(bp/年))の
    どちらか一方を入れる(両方・どちらも無い行はMessageに理由)。プレミアムから出すときは約定時の原資産が要る(先物オプションは
    Fut at trade、現物オプションはSlide(約定時の単利 − 基準日の引け、空欄 = 0)、スワップションはFwd at trade)。
  - T は取引日から満期までの営業日数(Time decayの数え方。約定の時刻は見ない)。日中にボラが動かないように、約定時の原資産と
    プレミアムからボラを固定し、グリークスは**今の原資産**(先物のライブ、今のBond slide、ライブのカーブ)でそのボラで計算する。
  - 換算はそれぞれのシートと同じ: 先物オプションはFutOpt(CTDのdP・CF。bp vol = 価格のvol × F × CF ÷ (|dP| × 100) ÷ √252)、
    現物オプションはBondOpt(先渡はSetupのレポ、bp vol = 価格のvol × 100 ÷ (√252 × MD))、スワップションはBachelier
    (価値 = 想定元本 × アニュイティ × 式、プレミアムはフォワードのプレミアム(想定元本のbp)、Payerの買いのデルタが+)。
    デルタ・ガンマは金利1bpあたり。
  - **リスクの載せ方**: デルタはPositionの`Trades`(S:T)、ガンマは`Trades gamma`(Z:AA)に足す。先物・先物オプションは7Yの行、
    現物オプションは原資産の銘柄のピラー、スワップションは原資産のフォワードスワップのピラー別デルタの形で分ける(`PosSwaptionTradeGrid`)。
    ベガ・セータは各表の合計の行だけ(ベガの格子(AW:BI)はベガのPLに使うので入れない)。
  - **PL**: 現物・スワップ・先物だけ(PLのまとめのTrades)。オプションのPLは出さない(ユーザー指示。仕組みがややこしいため)。
  - UDFの出力は折りたたみのIF148・IF173・IF198にスピルし、表には`CHOOSECOLS`で見せる列だけを並べる(W・AB・AEの細い列を避ける)。
- **折りたたみ**: D:K(Moveの内訳)、AH:AU(Fixedの各項目)、BZ:IT(計算用)。合計の列は左。下段の枠は折りたたまない列(M:AG)に置く。
  W・AB・AEは細い区切りの列なので、下段の新しい表(先物オプション・現物オプション・スワップション)の結果はそこを避けて並べる。
- **棒(データバー)**: 4〜27行目のリスクの列(Current・Residual・Gamma x move・Trades・Near・Gamma・Carved out・Fixedの各項目・
  Closeの各列)に、プラスは青・マイナスは赤の棒を値のセルにそのまま付ける(2026-12-18、ユーザー指示)。
- **エラーは隠さない**: ライブ・引け値・日中のUDFがエラーなら、その列もエラーになる。フィードが止まっている間に計算したいときは
  B1を`Fixed`にする(このシートが最後にLiveで読んだ値で計算する)。
- Fwd nY1Yの分解(`PosForwardSpotDeltas`)は、今のシートでは使っていない(2026-12-17、ユーザー指示で一旦やめた。UDFは残す)。

### マーケットの枠(下段 M32:AA76、2026-12-18、ユーザーと決定)

ポジションの下で、マーケットの今の値を見る枠。計算は折りたたみのEC:FO。

- **PCAの差分のグラフ ×2(M33:S61・U33:AA61、2026-12-18、ユーザー指示)**: 差分 = 実績 − k本での復元(bp)と
  ±1σ(グラフの形は下)。UDFと復元の数式もPCAシートと同じ(`PcaModel`・`PcaResidStd`・
  `PcaActual`、`engine/common/pca_udf.py`。復元 = 平均 + スケール × V_k V_kᵀ (実績 − 平均)/スケール)。
  - テナーは枠ごとの`Tenors`(Q36・Y36、初期値 `Swap + JGB` と `Swap`)で選ぶ(2026-12-22、ユーザー指示)。`Swap` は
    6M・12M・18M・24M・36M・4Y〜12Y・15Y・20Y・25Y・30Y・35Y・40Yの20本(dataset `"swap"`)。`Swap + JGB` はPcaRiskと同じ
    26本(スワップ20本+国債の代表年限6本を年数の順、`PcaR_Labels`、dataset `"swap_jgb"`)を1回で回す。現物の差分は
    「スワップ・国債の共通の主成分で説明できない、国債側のずれ(ASWの動きを含む)」として読む。主成分を26本で作るので、
    同じWindowでもスワップの差分・σは`Swap`のときと変わる。国債の値が欠ける日はサンプルから外れる(PcaRiskと同じ)。
  - 現物の今日の実績(FG15:FJ22、2つの枠で共有): 代表年限のDBの基準日の引け(`PcaActual(…,"Level",BaseDate,,"swap_jgb")`)+
    同じ種類のカレントのスライド(bp)をそのまま足す(JGB10Y ← 10年カレント。年数での按分はしない、ユーザー指示)。スライドは
    カレントのASWの枠と同じ値で、手で直すときはその Slide override(P67:P72)に入れる(ASWの枠とPCAの両方に効く)。
    単利の差を複利の動きとして使う大体の値(Bond slideと同じ近似)。Changeモードでは現物の実績がスライドそのものになる。
    スライドが無い(ライブ・引けが無い)種類があると、`PcaActual`が「RealTimeに値がない銘柄」のエラーになる(P34に出る)。
  - 枠ごとに選ぶのは Tenors・Window(営業日、初期値 250 と 60)・Mode(Level/Change)・k だけ。標準化は No 固定、推定の最終日は
    基準日、差分のσの日数は Window と同じ。実績は TradeDate(今日ならライブのスワップ`$BY$4#`と上の現物、過去の日ならDB)。
  - 表は出さず、数値は折りたたみの EC:FH(テナー・推定・実績・復元・差分・±σ・窓の情報)。`PcaModel`はPC5まで(`TAKE(…,,9)`。
    kは1〜5)。グラフは非表示のセルも描く設定。
  - **グラフは横軸 = スワップの20本の年限で、スワップと現物を重ねる**(2026-12-23、ユーザー指示)。系列はスワップの差分(青の棒)・
    現物の差分(橙の棒、横に並ぶ)・スワップの±1σ(青の破線)・現物の±1σ(橙の横棒の印、6点だけなので線は引かない)。
    現物は名目の年限の目盛りに置く(JGB2Y → 2Y、JGB40Y → 40Y。PcaRiskの`Years`の残存 1.75・37.5 等ではない)。
    `Swap`のときは現物の系列が全部`#N/A`で棒が無い。グラフ用の表は EN6:ET25・EN36:ET55(1つのスピル。テナー・スワップの差分・
    ±σ・現物の差分・±σ)で、20行で固定なのでグラフは範囲で直接参照する。
- **カレントのASW(M64:U73)**: 2Y〜40Yの6行。銘柄コードはフィード(`"jgb"`)から自動で出す。現物は「何bp甘い・強い」で入れる
  (2026-12-18、ユーザー指示):
  - Slide live = 単利のライブ − 基準日の引け(bp、+ = 甘い。Bond slideの表 CO:CT と同じ値)。Slide override(黄色)に入れればそちらを使う。
  - Bond simple = 基準日の引けの単利 + スライド。スワップはマーケットの値を正とするので上書きしない。
  - ASW = 現物の複利 − MMS(`PosAswRates`、定義は朝バッチの`asw_quotes`と同じ。MMSのPA/SAはN65で選ぶ)。
    Close = 基準日のDBの`asw_quotes`(`PosCloseAsw`)、Diff = 今 − Close(bp)。
  - 引けが無い銘柄(朝バッチの前の新発など)はスライドも Bond も`#N/A`。計算できない行の理由と、DBに引けのASWが無い銘柄の数は
    M73に赤字で出す。
- **Fwd(W64:Z76)**: 1y1y〜10y1y(黄色、書き換え可)。今 = 取引日のスポット日 + N年から M年の標準のOISをライブのカーブで
  (分析ブックの`FwdLive`と同じ取引)、Close = 同じ取引を基準日のカーブ(`CloseCurve`)で評価した値(`PosForwardRates`)。
  Diff = 今 − Close(bp)は1日分のロールダウンを含まない。

### ベガとベガのPL(AW:BI、2026-11-09・11-10・11-13、ユーザーと決定)

- **格子**: 満期17本(1W・2W・1M・3M・6M・9M・1Y・2Y・3Y・4Y・5Y・7Y・10Y・15Y・20Y・25Y・30Y)× 原資産12本(6M・1Y・2Y・3Y・
  4Y・5Y・7Y・10Y・15Y・20Y・25Y・30Y。25Yは2026-12-23に追加、ユーザー指示。それまでは20Yと30Yに半分ずつ入っていた)。**スワップション(会社の値)とボンド(現物オプション・国債先物オプション、こちらで計算)の
  合計**(2026-12-20、ユーザー指示。それまではスワップションだけだった)。内訳のスワップションとボンドの格子も並べる
  (下の「ボンドのベガ」)。Vol move・PL・まとめたグリッドは合計の格子で計算する。
- **4〜20行目 Vega**: Riskの合計のベガ(スワップション + ボンド。百万円 / 暦日の年率のvol 1bp)。スワップションの分は
  IRシートの会社のベガ − 満期が近いスワップションのベガで、以下の振り分けはその会社の値のもの。
  会社の満期・原資産の表記を年数にし(D = 日/365、W = 7日/365、M = 月/12、Y = 年)、格子の点に年数で線形に分ける(`PosVegaGrid`)。
  点ちょうどならその点、1Wより短い満期は1Wに全部、原資産6Mより短い原資産は6Mに全部、最も長い点より先は最も長い点に全部。
  SetupのD22:F22で「生シートの合計」と「表の合計 + 外した分」の差を見る(表記を読めない行があると0にならない)。
  28行目が合計、29行目がベガのPLの合計(PLのまとめに入る)。
- **行・列の合計(2026-12-23、ユーザー指示)**: 合計に意味のある格子(Vega・Vega PL・まとめたグリッド2つ・スワップションとボンドの内訳)に、
  右(BJ列。表とCloseの間の列を広げた)に行(満期)ごとの合計、下(21・70・90・110・130・150行目)に列(原資産)ごとの合計、角に全体の合計。
  まとめたグリッドはバケットの右下のマスにしか値が無いので、行の合計 = その行が下端のバケットの合計。Vol moveの格子(volの変化幅)には付けない。
  28・29行目の合計はそのまま残す(B41・Reportから読まれている。21・70行目の角と同じ値)。
- **33〜49行目 Vol move (bp)**: `ライブのvol × 掛け目(今日) − 基準日の引けのvol × 掛け目(基準日)`。どちらのvolも
  TraditionのATMストラドルのプレミアムから`engine/common/option/swaption/convert.py`で換算した営業日ベースのノーマルvol(ライブはフィードの
  σ√T(`"vol_stdev"`)を`SwaptionVolRows`がTime decayの日数で割った値、引けはMarketの`PosCloseVols`)で、掛け目 √(営業日数/252) × √(365/暦日数)
  (`PosVolCalendarFactor`。ライブはこのシートのDT、引けはMarketのS5)で**暦日ベース**に直してから差を取る。会社のベガが暦日の年率の
  volで微分した値のため(2026-11-10、ユーザー指示)。
  - 市場のボラが無いマスは内側の値をそのまま伸ばす(原資産の向きを先に埋め、そのあと満期の向き): 原資産6Mの列は同じ満期の1Y
    (LSEGのどのブローカーにも原資産6Mのクオートが無い。2026-11-13に確認し、ユーザーと決定)、原資産25Yの列と15Y・20Y × 30Yは
    同じ満期の20Y(25Yは朝バッチ・フィードの格子に無い。15Yx30Y・20Yx30Yは満期+原資産が40年を超えるので格子に入れていない)、
    1W・2Wの行は1Mの行、満期25Y・30Yの行は20Yの行(スワップションのボラが配信されていない)。2026-12-23、ユーザー指示で全部埋める
    (それまで25Y・30Yの行と15Y・20Y × 30Yは空欄でPLも出なかった)。LSEGに原資産25Yのクオートがあれば朝バッチ・フィードに足して置き換える(未確認)。
  - どちらかが空欄なら空欄、
  フィードが止まればエラー。上書きの列は作らない(セルごとの普通の数式なので、手で値に書き換えればPL・まとめたグリッドもその値で動く)。
- **53〜69行目 Vega PL**: `ベガ × Move`(百万円)。
- **73行目〜・93行目〜 まとめたグリッド**: ベガとPLを、Setupの表(G26:K43・J26:K38、黄色=バケットの名前)のバケットごとに
  合計する。表は元と同じ17×12のマスで、バケットのまとまりを罫線で囲み、まとまりの右下のマスに合計を書く(他のマスは
  空欄。ユーザー指示、2026-11-09)。罫線と合計の位置はSetupの表から決める(罫線は条件付き書式。格子の何行目・何列目かは見出しのセルの位置から数える)ので、区切りを変えても
  ついてくる。同じバケットは続けて並べる。初期値は満期 1W–6M / 9M–2Y / 3Y–5Y / 7Y–10Y / 15Y–30Y、原資産 6M–2Y / 3Y–5Y / 7Y–10Y / 15Y–30Y。
  Setupの表の並びはPositionのベガの表と同じにする。
- **色**: ベガ・PL・まとめたグリッドにヒートマップ(いちばん小さい値=赤、0=白、いちばん大きい値=青)。
  中の数字は黒(マイナスも赤にしない。2026-11-23、ユーザー指示)。

### ボンドのベガ(2026-12-20、ユーザーと決定。`engine/position/bond_vega.py`)

現物オプションと国債先物オプションのベガを、スワップションと同じ格子(満期17本 × 原資産12本)に振り分ける。

- **約定ごとのベガ**: 現物オプションはBondOptのAD列(百万円 / 補間したスワップションのvol 1bp。`符号 × ベガ × MD/100 × Vol ratio × 額面/100`)。
  国債先物オプションはFutOptの新しい列で、価格のvol 1%あたりのベガ(AB)をCTDの利回りのbp volに直す:
  `Vega (bp vol) = AB × 100 × |dP| ÷ (CF × 先物価格)`(価格のvol σ_P(%)= 利回りのvol(bp)× |dP/CF| ÷ 先物 × 100)。
  先物オプションのボラは会社の評価値から逆算した価格のvolでスワップションの格子とはつながっていないが、**利回りのvolが
  補間したスワップションのvolと同じだけ動くとみなす**(近似。ユーザー指示)。
- **格子の点への分け方**: 現物オプションのボラは、基準日のDBのスワップションのvolの格子から補間している(`engine/common/option/bond/vol.py`。
  満期 = オプションの満期(先物オプションは取引最終日)、原資産 = 満期 → 償還日(先物オプションはCTDの償還日)。原資産の向きはvolの線形、
  満期の向きは分散 σ²t の線形、格子の外は端の値)。約定ごとのベガを、**この補間の点ごとの微分** ∂σ/∂σ_点 で各点に分ける。
  したがって Σ 点のベガ × 点のVol move = 約定のベガ × 補間したvolの動き(一次)で、ベガのPLが価格に使ったvolの動きとそろう。
  分散の補間のため、点の重みの和はちょうど1にはならない(格子が平らなら1)。1M未満の満期は1Mの点、30Y超の原資産は30Yの点に全部載る。
- **暦日ベースへの換算**: DBのvolは営業日ベース、格子(会社のベガ・Vol move)は暦日ベース。点の満期の掛け目 f(`PosVolCalendarFactor`と同じ
  √(営業日数/252) × √(365/暦日数)、基準日)で `ベガ_暦日 = ベガ_営業日 ÷ f` にしてから格子に入れる。
- **DBの点 → 格子**: DBの点の原資産 6Y・8Y・9Y は格子に無いので、会社のベガと同じく年数で前後の点に線形に分ける(8Y → 7Y 2/3・10Y 1/3)。
  DBに原資産25Yの点は無いので、残存25Y前後の銘柄のベガも20Yと30Yの点(格子の20Y・30Y列)に入り、格子の25Y列には入らない
  (価格に使うvolが20Yと30Yの補間なので、ベガのPLとそろう)。
- **入れないもの**: 満期が近い行・Expiredの行(スワップションと同じ。満期が近いもののPLは`Near`で見る)。Vol ratioは引けで固定とみなす
  (PLにはスワップションのvolの動きだけが入る)。
- **置き場所**: BondOpt・FutOptの ED4 に`PosBondVegaGrid`(銘柄 = 原資産の銘柄・CTD、満期、ベガ。満期が近い行は空欄にして渡す。
  先物オプションの利回りのbp volのベガは FutOpt の AG 列)、RiskのAC33でその和をボンドのベガ、B33でスワップション(P33)との和を合計のベガにする。
  Positionのベガの表(AW:BI、4〜20行目)は合計で、111行目〜にスワップション、131行目〜にボンドの内訳の格子(130・150行目が列の合計、BJ列が行の合計)。

### ASW held(2026-11-23、ユーザーと決定)

- 会社のファイルのエキゾチックなASWのポジションのリスク。Raw_IRのdataset `CURVE.JPY.GOVT`(SetupのB23)の
  `delta_derivative_base`(B24)を百万円/bpで、テナー名でピラーに合わせる(IRシートのCH、RiskのK)。`rate_base`はASWの水準(小数、0.0016 = 16bp)で、使わない。
- 符号はシートのデルタと同じで、正ならボンドが正・スワップが負のリスク(−7.77 = 現物を買ってスワップをPayするASWのロング)。
- ボンド・スワップ・ASW heldの3つが引けで持っているリスク(ユーザー指示)。ASW heldはCloseのBond・Swapには入れず、
  Close(BS)とFixedのASW(AH・AJ)の別の列に置く。Fixedでは手入力の切り出し(AI)と合わせて、ボンドに+・スワップに−の脚として合計に入る。
  ガンマは入れない。
- チェック: SetupのD24:F24で「生シートの合計」と「表の合計」の差(グリッドに無いテナーの行があると0にならない)。

### TIBORのDO spread(2026-11-26・11-29・12-17、ユーザーと決定)

- TIBORのポジションはOISとの差分(DTIBOR − TONAのベーシス、DO spread)で管理する(ユーザー指示)。会社のデルタは**DO spreadの1bp**
  (OISの分は含まない。2026-12-09、ユーザー確認)。Raw_IRのdataset `CURVE.JPY.DTIBOR.1M`・`.3M`・`.6M`(SetupのI22:I24、黄色)の、
  OISと同じリスクの列(SetupのB12 `delta_derivative_base`)を百万円/bpで、テナー名でピラーに合わせる(IRシートのCI:CK、RiskのL:N)。符号は会社のファイルのまま。
- PositionではFixedの中(AS:AU)とClose(BU:BW)に置く。Fixed・CloseのBond・Swapの合計には入れない(2026-12-17、ユーザー指示)。ガンマは入れない。
- **PL**: DOのデルタ × DO move。DO move = ライブ(フィードの`do_1m`・`do_3m`・`do_6m`、Traditionの`JPYSB{n}DTO{t}S=TRDT`のミッド)−
  基準日の引け(Marketの`PosCloseDoSpreads`、DBの`do_spreads`)。1年未満のテナーはMoveを補わない(空欄、PLは0。ユーザー指示)。
- チェック: SetupのK22:M24で「生シートの合計」と「表の合計」の差(グリッドに無いテナーの行があると0にならない)。

### 単位(2026-11-04、ユーザー指示)

会社のファイルのデルタ・ガンマ・ベガは円。生シートは円のまま、Positionシートは百万円(10^6で割る。ベガは2026-11-09、ユーザー指示)。日中の取引のUDFは
百万円。デルタ・ガンマ・ベガの表示はカンマ区切りの小数1桁、マイナスは赤(2026-11-08、ユーザー指示。
日本語版Excelなので`NumberFormatLocal`で`[赤]`を使う)。ヒートマップを載せたベガの表だけは`#,##0.0;-#,##0.0`(黒)。

### 会社のファイルからの抽出(Setup)

- 列: Setupの列名(黄色)を生シートの1行目から`XMATCH`で探し、列番号を出す(見つからなければ`#N/A`)。
- 行: ピラーの表の「Company tenor」(会社のファイルのテナーの表記。12M → `1Y`・18M → `1.5Y`等。空欄=ファイルに無い
  ピラー)で、datasetとテナーの列が両方一致する行を`XMATCH`で引き、生シートの行番号(Raw row)を出す(無ければ
  `NOT FOUND`)。行の並び・行数には依存しない(2026-11-24、ユーザー指示。行の順番で読むと、会社のファイルで
  テナーが1つ増減しただけで後ろのピラーが全部ずれたため)。今はこの行番号は見つからないチェック(D7)にだけ使い、値はIRシートが
  Raw_IRの全行を正規化してピラーごとに足す(上の「裏の計算の層」)。生シートは書き換えない。
- 見つからないチェック: Raw rowが`NOT FOUND`のピラーがあれば`n not found`(Setup!D7)。datasetにピラーの表に無い
  テナーの行があるときは、項目ごとの「生シートの合計」と「グリッドの合計」の差が0にならない(下)。
- チェック: 項目ごとに「生シートの合計(datasetの全行)」と「グリッドの合計」の差を出す(ベガは
  グリッドに満期が近いスワップションの外した分を足し戻して比べる)。グリッドに入らない行
  (表に無いテナー、重複)があると差が0にならない。
- ベガ: datasetの行を`PosVegaGrid`で格子に振り分ける(上の「ベガとベガのPL」)。

## 報告用シート(Reportシート、2026-12-21、ユーザーと決定)

報告用の1枚。Positionシートの管理用の分解(Residual・Fixed・Custom・Fly・Near)は出さず、**ピラーを縦に、ボンドとスワップを
別の表で横に並べる**。読むのはPosition・PcaRisk・Control・Riskと、オプションのデルタの内訳だけBondOpt・FutOpt(新しいUDFは無い。シートの数式だけ)。
**単位は全部千円**(他のシートは百万円。数式で×1000)。3桁カンマ、マイナスは赤、四捨五入で0になる値は`-`。

行はPositionと同じ(4〜27行目 = ピラー24本。7Yは国債先物を含み、C16は`7Y + fut`と出る)、28行目がTotal。

**満期が近いオプションはピラーの表に入れない(2026-12-22、ユーザー決定)**: 引けのデルタ・ガンマ・今のデルタ・PLのどれからも除き、
下の一覧(AK46〜)でPLを見る。Positionの扱い(Closeに入れたまま、Currentで行使されたときのデルタに入れ替える)とは違うが、
報告用だけはこの仕様でよい(ユーザー了承)。そのため、Reportの今のデルタ(N・AD)とバケットはPositionの`Current`と一致しない
(満期が近いものの行使を見込んだデルタは一覧のDeltaで見る)。29行目に満期が近いものの引けのデルタ・ガンマ、30行目に
それを足した値(会社のCloseとの照合用。スワップは − ASW held)を置く。

**ボンド(C:R)**

| 列 | 中身 |
|---|---|
| C | ピラー |
| D | 引けのデルタ(現物 + 先物 + オプション。満期が近いものを除く。Positionの`Close`のBond − `Near in close`) |
| E | ASW held(ボンドの脚、+) |
| F | D + E |
| G | Dのうちオプションの分(内訳。合計には足さない。満期が近いものを除く)。7Yは国債先物オプションを含む |
| H | オプションのガンマ(満期が近いものを除く) |
| I | 空き(昔のリスクの列) |
| J | 今日の新しい取引のデルタ(黄色、千円で直接入力) |
| K | ガンマから出たデルタ = ガンマ × Move(PositionのGamma x move) |
| L | J + K |
| M・N | 今のデルタ = F + L(Mは赤・青の棒だけ、Nが数字) |
| O | Nのバケットごとの合計(バケットのいちばん下の行): 1M–9M / 12M–24M / 36M–5Y / 6Y–8Y / 9Y–12Y / 15Y / 20Y / 25Y / 30Y / 35Y / 40Y |
| P | Move(bp。7Yの先物の銭はPositionの先物の表) |
| Q | デルタのPL = F × Move。Nに掛けるとガンマの分がRと二重になるので、引けのデルタに掛ける。7Yは先物の分(Riskの29行目の満期が近くない分)を外し、Positionの先物の表の 枚数 × 銭 を足す(満期が近い先物オプションの枚数は入れない) |
| R | ガンマのPL = ½ × H × Move²(7Yの先物オプションの分は先物の表のGamma PL) |

**スワップ(V:AI)**: V ピラー、W 引けのデルタ = 会社のSwap(スワップションを含む)− 満期が近いスワップション − ASW held(スワップの脚。会社のSwapには入っていない)、
X スワップションのガンマ、Y・Z 今日の新しいスワップのデルタ・ガンマ(黄色、千円で直接入力)、AA ガンマから出たデルタ(ボンドのKと同じ。
新しいガンマZは入れない。Moveは引けからの動きで、約定の前の分まで掛かるため)、AB = Y + AA、AC・AD 今のデルタ = W + AB(棒と数字)、
AE デルタ・AF ガンマ(X + Z)のバケットごとの合計(区分はボンドと同じ)、AG Move、AH = W × Move、AI = ½ × X × Move²。

- **今日の取引**: 手入力(J・Y・Z)だけ。Positionの`Trades`は入らず、PLにも入れない(引けの時点で持っていないため)。入力は雛形で消す(`RECEIVE_AREAS`)。
- **TIBOR DO(AK:AT)**: 1M・3M・6Mのデルタ・Move・PL。1年未満のMoveは空欄(PLは0)。
- **ベガ(34行目〜)**: 左(C:O)に格子、右(V:AH)にバケットごとの合計。34行目〜 合計のベガ(スワップション + ボンド)、56行目〜 ベガのPL、
  78行目〜 引けから今までのvolの動き(2026-12-22、ユーザー指示で単位を2つ): 左(C:O)= 暦日ベースのnormal vol(会社のベガと同じ基準。
  PositionのVol move)、右(V:AH)= 営業日ベース(252日)のbp vol(ライブ・引けとも換算した元の値。PositionのDNのライブ − Marketの
  `PosCloseVols`)。右の格子は行・列の位置(ROW()・COLUMN())でPositionの満期・原資産とMarketの格子を引くので、格子を動かすときは式も直す。
  市場のボラが無いマスの埋め方は左と同じ(下の「ベガとベガのPL」のVol move)。元はPositionのAW:BI、バケットの区切りはSetupの表。
  ベガとベガのPLの格子(4つ)は、右(P・AI列)に行の合計、下(53・75行目)に列の合計、角に全体の合計(2026-12-23、Positionと同じ。volの動きには付けない)。
- **PLのまとめ(AK34:AN45、2026-12-22、ユーザーと決定)**: 行 = Delta・Gamma・Vega・Theta (ex near)・Near expiry・TIBOR DO・Total、
  列 = Bond・Swap・Total(DOはTotalだけ)。PositionのPLの合計から今日の取引(Trades)を除いた値(B43 − B42)を並べ、差(Difference)が0になることを見る。
  - Delta・Gamma: 上の表のQ・R、AH・AIの合計(満期が近いものを除く)。ASWは1行にせず、ボンドの脚はBond、スワップの脚はSwapのDeltaに入る。
  - Vega: スワップ = スワップションの格子(RiskのP33)に、PositionのVol move(AX33:BI49)を掛けた和(PositionのB41と同じ)。
    ボンドは空欄(2026-12-23、ユーザー指示。ボンドのベガのPLはvolのマーク次第なので入れない。PositionのB41と同じ)。
  - Theta (ex near): Positionのセータ(ボンド = 現物 + 先物オプション、スワップ = スワップション)− 満期が近いもののセータ。
  - Near expiry: 満期が近いもののPL(PositionのU29・V29 = 行使されたときのデルタ × ITM側で動いた幅)+ そのセータ。
    満期が近いもののセータ = RiskのA54の表のTheta (day) × 基準日からの営業日数(Kindが`Swap`ならスワップ、それ以外はボンド)。
  - Delta・Gamma・Thetaの合計の分け方を変えただけなので、Totalは前と同じ(Positionの合計と一致する)。
  - 入っていないもの(AK45に注記): 現物・スワップのキャリー・ロールダウン、ボンドのベガ、今日の取引。
- **満期が近いオプションの一覧(AK46〜、2026-12-22、ユーザーと決定)**: PositionのBK33:BW74の一覧を1本1行で引く(40本まで、AK47に
  Positionの状態の文)。列 = Option・Kind(Bond/Swap。先物オプションはBond)・Ex. delta・ITM close・ITM move・ITM now(bp)・
  Used(ITM/OTM。選ぶのはPositionのBR列)・Delta(採用したデルタ)・PL (intrinsic)・Theta(RiskのA54の表のTheta (day) × 営業日数)・
  PL total。89行目・90行目にBond・Swapの合計(ThetaはRiskの表の全行から。PLのまとめのNear expiry・Thetaが読む)。
- **PCAのリスク(AV2:BB9)**: PcaRiskシートの表(D4:J9)。リスクだけ千円に直す。PcaRiskのManual(手で足したデルタ)は含まない。
- ライブの読み込みはPositionにあるので、Positionで計算してから見る(Shift+F9は開いているシートしか計算しない。Reportを開いてF9)。

## 現物オプション(BondOptシート、`engine/position/bond_options.py`、2026-11-10、ユーザーと決定)

会社のファイルに入っていないので、`Raw_BondOption`に貼った全約定から基準日の引けの値でグリークスを計算し、Positionの
CloseのBondのデルタ・ガンマ(引け地点のポジション)とセータ(PL)に足す。ベガはボンドのベガの格子(下の「ボンドのベガ」)に入れる(2026-12-20、ユーザー指示)。リアルタイムでは計算しない(F9で計算)。計算の部品はBondOption.xlsmと同じ
(`engine/common/option/bond/`。式は[bond_option.md](bond_option.md))。分担もBondOptionと同じで、中身のある計算は表UDF
(右の折りたたみのAH:AZにスピル)、表示の列はそれを参照し、符号・額面・単位の換算はシートの数式にする。

- **入力**: `Raw_BondOption`の列を見出しの名前で引く(SetupのH10:J18)。Bond = `JGBCode`、Type = `OptionType`(CALL/PUT)、
  Side = `BuySell`(B/S)、Expiry = `ExerciseDate`、Settle = `EffectiveDate`(行使後の受渡日)、Strike(clean単価)、
  Notional(円、表示は百万円)。行使日が基準日以前の約定は計算しない(Messageに`Expired`)。200行まで。
- **満期が近い行(AG `Near expiry`)**: 行使日が取引日以後でSetupのJ4(`ExpiryCutoff`)以前の行に`Near`、取引日より前の行に`Expired`(計算に使わない)。Nearの行のグリークスは計算するが、
  ピラーへの分解の満期が近くない列(CB:CD)と合計(Y3:AE3 `Total ex near`)には入れず、Near delta・gamma・theta(CE:CG)と満期が近い行の表(CI6)を通してPositionに渡す(下の「満期が近いオプション」)。
- **行ごとのピラー・dP(`PosBondOptPillars`、BF5にスピル)**: 原資産の銘柄を載せるピラーと、額面100円あたりの複利1bpの
  単価の変化 dP(ピラーへの分解と同じ値)。満期が近い行の表(CI6)の行使されたときのデルタ・距離に使う。
- **市場(`PosBondOptMarket`)**: 取引日 = 基準日。利率・償還日はDBの銘柄情報、スポット単価は基準日の引けの単利(DB)から
  F1(起点 = 基準日のT+1)、先渡はSetupのレポ(J7。空欄なら基準日のO/Nの引けになる。上の「ブックの構成」)でF6、MD・DDはF7・F8。ボラは基準日のDBのスワップションのvolから
  BondOptionと同じ補間 × Vol ratio(窓はSetupの`HV window`)。T = 営業日数/252。T・補間の満期の軸・DBのvolはTime decayの数え方(上の「B8 Time decay」)。
- **グリークス(`PosBondOptGreeks`)**: Black式(割引なし)のプレミアム・デルタ・ガンマ・ベガ(価格ボラ1%あたり)・
  セータ(1営業日、先渡・ボラはそのまま)。額面100円あたり。
- **ポジション(シートの数式、百万円)**: PV = 符号 × プレミアム/100 × 額面、デルタ換算の額面 = 符号 × デルタ × 額面、
  価格のガンマ = 符号 × ガンマ × 額面、ベガ(スワップションのvol 1bpあたり)= 符号 × ベガ × MD/100 × Vol ratio × 額面/100、
  セータ = 符号 × セータ/100 × 額面。符号はBuy = +1、Sell = −1。
  - 列(2026-12-22、ユーザー指示。デルタ・ガンマは金利1bpあたりだけを見せる。`docs/decisions.md`の「デルタ・グリークスは金利1bpあたり」):
    V `Premium`・W `Vega (1% price vol)`・X `Theta (1 day)` は額面100円あたり(計算用の表AU:AYの値)、Y `PV`、
    Z `Bond equiv. face (mn)` = デルタ換算の額面 = 符号 × 単価のデルタ(AV)× 額面、
    AA `Delta (mn/bp)` = Z × dP / 100、AB `Gamma (mn/bp2)` = AC × dP² / 100(dP はDZ列。ピラーへの分解(下)と同じ値。
    買いのコールのデルタはマイナス)、AC `Price gamma x face` = 符号 × 単価のガンマ(AW)× 額面、AD `Vega (bp vol)`、AE `Theta (day)`。
    単価あたりのデルタ・ガンマ(AV・AW `Price delta`・`Price gamma`)は計算用の表にだけ置き、表示の列には出さない。
- **ピラーへの分解(`PosBondRiskGrid`、CB3にスピル [Delta, Gamma, Theta]、行は`GridPillars`)**: 原資産の現物の修正デュレーション
  (下の「現物」、基準日の引けの単利から)にチェーンルールで写す。デルタ = E × dP / 100、
  ガンマ = G × dP² / 100(E = デルタ換算の額面、G = 価格のガンマ、dP = 額面100円あたりの複利1bpの
  単価の変化。原資産のコンベクシティは入れない)。銘柄の満期が入る区間の長いほうのピラーに全部載せる。先渡と現物の単価の比
  (1 + レポ × 期間)は1とみなす。
- **セータ**: デルタと同じく原資産の銘柄のピラーに載せる(百万円/営業日。合計はRiskのU2:W6 → PositionのPLのまとめ)。
- Vol ratioのHVの窓に足りる引け値の履歴が無い銘柄も、リスクから抜かない(2026-11-23、ユーザー決定。`hv.py`)。日次変化が
  5個以上あればある分で計算し、5個未満なら比を1(スワップションのボラのまま)にする。どちらもMessageに警告
  (`HV 12d (< window 20)`・`… → Vol ratio 1`)が出る。朝バッチを流せば`settings.toml`の開始日からの過去分が揃う。

## 国債先物オプション(FutOptシート、`engine/position/futures_options.py`、2026-11-23、ユーザーと決定)

会社のファイルの`Raw_JGB`に、現物と同じ表で長期国債先物オプションの残が入る(InsType `債券先物オプション`、Holding Type `OPT+`/`OPT-`、Name
`債先2612C127.50` = 2026年12月限のオプションのコール、ストライク127.50)。オプションの限月は毎月で、原資産はその月以降で一番近い
3・6・9・12月限の先物(`債先2701…`・`債先2702…` → 2027年3月限。`jgb_futures.option_underlying`)。清算値・CTD・FutOptのContract列は
原資産の先物の限月。デルタ・ガンマは入っていないので、基準日の引けの値で計算し、FutOptのCA4:CG4(1行)からRiskの29行目に入り、Positionの7Yの行に足される。

- **入力**: Raw_JGBの列を見出しの名前で引く(SetupのL10:N19)。InsTypeがSetupのT13(`債券先物オプション`)の行だけをFutOptのA6にFILTERで並べる
  (Name・Holding Type・枚数 = `Yesterday`・取引最終日 = `Maturity`・引けの評価値 = `Closing Mark Pr`)。枚数は符号つきで、
  1枚 = 先物の額面1億円(ユーザー確認)。0枚の行も並ぶ(リスクは0)。
- **計算(`PosFutOptRisk`)**: 先物の価格 = DBの基準日の清算値(`fut_settles`)、T = 取引最終日までの営業日数/252(Time decayの数え方)、
  ボラ = 会社の評価値を再現するBlack式(割引なし)の価格ボラ、グリークスは現物オプションと同じ`pricer.black_greeks`。
  アメリカン型をヨーロピアンで近似する(ユーザー了承)。
- **金利のリスクへの換算**: 先物 ≈ CTDの単価 ÷ 交換係数(CF)とみなす。CTD = 基準日の受渡適格銘柄のうちネットベーシス最小
  (`engine/common/futures_ctd.py`、BondOptionのFutOptと共用。レポはSetupのJ7 = 現物オプションと同じ)。CTDの複利1bpあたりの単価の変化 dP(現物と同じ
  `bonds.bond_risk`。基準日のスポット受渡起点。先物は持った日のCTDの現物とみなす、[decisions.md](decisions.md)の「国債先物のデュレーション」)で、シートで
  `CTD換算の額面 = 枚数 × 100 × デルタ / CF`、`デルタ = CTD換算の額面 × dP / 100`、
  `ガンマ = 枚数 × 100 × ガンマ / CF² × dP² / 100`(CTDのコンベクシティは入れない。½ × ガンマ × Move² = ½ × 枚数 × 価格のガンマ × 動き²)。セータ・ベガ・PV(百万円)= 枚数 × 額面100円あたりの値。
- **載せる行**: Positionの7Yの行に入れ、PLは先物の表の 枚数(AH = 枚数 × デルタ)× 銭、½ × ガンマ(AI = 枚数 × ガンマ)×(銭/100)²
  (2026-12-22、ユーザー指示。上の「国債先物は7Yの行に入れる」)。ベガはCTDの利回りのbp volに直して、
  ボンドのベガの格子に入れる(2026-12-20、ユーザー指示。下の「ボンドのベガ」)。
- **満期が近い行(AD `Near expiry`)**: 取引最終日が取引日以後でSetupのJ4以前の行に`Near`、取引日より前の行に`Expired`(計算に使わない)。合計(Y3:AC3 `Total ex near`。
  グリッドの満期が近くない列)に入れず、Near delta・gammaと満期が近い行の表(CI6)を通してPositionに渡す。
- **評価値の日付の確認(AE:AF、2026-12-20、ユーザー指示)**: 会社の評価値(Closing Mark Pr)が基準日のものでないと、DBの基準日の
  清算値と組み合わせたボラ・グリークスが黙ってずれる(ITMなら本源的価値を割って計算できない)。Raw_JGBの`Term To Maturity`
  (SetupのM18)から 評価値の日付 = 取引最終日 − ROUND(Term To Maturity × 365) を出し(AE)、基準日と違う行・Term To Maturityが空の行を
  AFに赤で出し、A3に行数をまとめる。警告だけで、リスクからは外さない。Term To Maturityが暦日/365(取引最終日まで)なのは見本1行
  (2026-11-30限、0.054795 = 20/365 → 11-10。11-10の清算値でボラが揃う)からの推定で、本物のファイルでは未確認(下の「前提・未確認」)。
- 今日の取引の表には先物オプションを入れられない(後回し、ユーザー了承)。

## 国債先物(Futシート、`engine/position/futures.py`、2026-12-20、ユーザーと決定)

会社のファイルの`Raw_JGB`に、現物と同じ表で長期国債先物の残が入る(InsType `債券先物`、Holding Type `FUT+`、Name `長国先物(10)27-03`
= 2027年3月限、`Yesterday` = 枚数(ユーザー確認)、`Maturity` = 受渡決済期日、`Closing Mark Pr` = 引けの評価値)。

- **入力**: InsTypeがSetupのT12(`債券先物`)の行だけをFutのA6にFILTERで並べる(Name・Holding Type・枚数・受渡日・評価値)。
- **計算(`PosFutRisk`、F5にスピル)**: Nameから限月を読み、Maturityが限月の受渡日と一致するかを確かめる(違えばMessage)。
  取引最終日が基準日以前の限月は`Expired`。清算値 = DBの基準日の`fut_settles`、CTD・CF・dPは国債先物オプションと同じ
  (基準日の引け、ネットベーシス最小、レポはSetupのJ7。日中は選び直さない。ユーザー指示)。
- **リスク(シートの数式、百万円)**: 1枚あたりのデルタ = dP / CF(額面1億円 × dP / 100 / CF)、デルタ = 枚数 × dP / CF。
  ガンマは無い(PLを先物の値動きから出すので、コンベクシティを足すと二重計上になる)。R列に 評価値 − 清算値(銭、会社の評価値と清算値のずれに気づくため)。合計Q3がRiskの29行目に入る。
- PLはPositionの先物の表(枚数 × 銭。上の「Positionシート」の「国債先物は7Yの行に入れる」)。今日の取引の表には先物を入れられない(後回し)。

## Raw_JGBの振り分け(2026-12-20、ユーザーと決定)

`Raw_JGB`の行は**`InsType`の列(会社のファイルのAA列、SetupのM19で列名を引く)だけで分ける**。Holding TypeやInstrument IDの形から
種類を推測しない(先物の行が現物のエラー行になっていた・現物オプションの行が先物オプションのエラー行になっていたため)。
SetupのT9:V15が値 → シートの表で、V列が行数。

| InsType | 読むシート |
|---|---|
| `債券` | JGB(現物) |
| `債券先物` | Fut |
| `債券先物オプション` | FutOpt |
| `現物オプション` | 読まない(現物オプションは`Raw_BondOption`の全約定から計算する) |

表にない値の行(IDがある行)はV15に件数を赤字で出す(どのシートにも入らない)。値は会社のファイルの日本語のまま。

## 現物(`engine/position/bonds.py`、2026-11-10、ユーザーと決定)

会社のファイルの現物(`Raw_JGB`)・日中の現物の取引・現物オプションの原資産で共通。カーブはバンプしない。

- **デルタ**: 単利から利含み単価 P(スポット受渡 T+1)を出し、P に合う半年複利(切り捨てない)での修正デュレーション
  MD から、額面100円あたり dP = −MD × P × 1bp。デルタ = dP × 額面/100(百万円/bp)。コンベクシティは持たない
  (上の「ガンマはオプションだけ」)。複利が1bp動いたときの単価の変化そのもの(実銘柄で一致を確認)。
  単価を掛けるのは、MDが価格の変化率で円にするには価格が要るため(額面だけだと単価の低い銘柄でずれる。JX68で約2倍)。
- **ピラー**: 按分しない。満期が入る区間の長いほうのピラーに全部載せる(残存2.6年 → 3Y)。ピラーの日付 = スワップの
  スポット日 + テナー(休日調整前)、ピラーの日付ちょうどならそのピラー。最も長いピラーより先は最も長いピラー。O/Nは使わない。
- **新発債**: DBにまだ無い銘柄は`data/new_issues.toml`の銘柄情報を使い、受渡日は max(T+1, 発行日)
  (`engine/common/new_issues.py`、[decisions.md](decisions.md)の「ヒストリカルDBと朝バッチ」)。会社の単利が空欄なら、
  引け値はDBとファイル(WIの引け等)の新しいほう。
  現物オプション(BondOpt)・先物のCTDは今までどおりDBの銘柄と引け値だけ。
- **Move**: PositionのB列の`Bond move`(カレントのスライドをピラーへ按分した値か上書き。上の「Positionシート」)を掛ける。
- **ブック(JGBシート)**: A:Dに`Raw_JGB`の列(SetupのL10:N14の列名で引く。500行まで)、F5に`PosJgbRisk`の銘柄ごとの表、CB3に`PosJgbGrid`のピラーごとの合計(`GridPillars`)。会社のbond(Raw_IRの`delta_bond_base`・`gamma_bond_base`)はIRシートのCL:CMに置き、RiskのPで差を見る。SetupのE13・E15は会社のbondの「生シートの合計」と「グリッドの合計」(IRのCL2・CM2)の比較。
- **Raw_JGB(`PosJgbRisk`・`PosJgbGrid`)**: ノーショナルは`Yesterday`(百万円)。銘柄は`Instrument ID`
  `0-02-{回号4桁}-000{種別}`(RIC `JP{回号}00{種別}=`と同じ並び、例 `0-02-0023-00068` → JX23)から引き、`Maturity`と
  DBの償還日を照合する(違えばMessage)。利回りは`Closing Mark S Yld`(単利の小数、0.03825 = 3.825%。100倍して%で使う)、空欄ならDBの基準日の引け値。IDか額面が
  空欄・額面0の行は空欄。償還日だけ・利率+償還日だけでは銘柄が1つに決まらない(DBで7組重なる)のでIDを正にする。

## 現物のカーブとデルタの矢印(CurveMapシート、`engine/position/jgb_curve.py`、2026-12-17、ユーザーと決定)

基準日の引けの全銘柄を「残存年数 × 複利」の点で描き、保有銘柄の上にデルタの大きさの矢印を載せる。数字は書かず、
大きさだけで見る。

- **点**: `PosJgbCurve(BaseDate)`(Z5にスピル)。DBの基準日以前で最新の引けの日に引け値がある銘柄だけ。複利・残存年数は
  スポット受渡(T+1)起点で、現物のリスク(上の「現物」)と同じ計算。**年限(2Y・5Y・10Y・20Y・30Y・40Y、銘柄の種別)ごとに色を分ける**。
- **矢印に載せるもの**: 引けのポジションだけ(ユーザー指示)。銘柄ごとに 現物(JGBシートの`PosJgbRisk`のDelta)+ 現物オプション
  (BondOptの約定ごとの `Delta (mn/bp)`(AA列 = 額面換算 × dP / 100、DZ列のdP)。Closeに入れているのと同じ値。満期が近い行も入れ、Expiredは入れない)。
  国債先物オプションと今日の取引は載せない。
- **向きと長さ**: デルタがマイナス(ロング)なら下向き、プラス(ショート)なら上向き(ユーザー指示)。長さ = デルタ ÷ 全銘柄で一番大きい
  |デルタ| × B3 `Max arrow (bp)`(黄色、初期値40)。一番長い矢印のデルタはB4とグラフのタイトル(A6)に出る。
  矢印はグラフの誤差範囲(プラス側だけ、値はAM列の符号つきの%、矢じり付き)で描く(VBA・図形は使わない)。
- **カレントの補助線**: 年限ごとに回号が一番大きい銘柄(`Current`)の6点を、残存年数の順に点線の直線で結ぶ(ユーザー指示。
  上書きの入力欄は作らない)。DBの銘柄情報に新発が入っていないと1つ前の回号になる。
- **保有銘柄は全部1本の系列(`Position`)**: 点と矢印は保有銘柄すべてに出す(表の範囲の500銘柄まで)。銘柄名のホバーは作らない
  (2026-12-20、ユーザー指示。Excelのホバーは系列名しか出せず、1銘柄1系列にすると系列の上限(1グラフ255本)で出せる数が限られ、
  凡例も銘柄で埋まるため。保有銘柄の一覧はJGB・BondOptシートで見る)。ホバーに長い小数が出ないように、グラフに渡す値は丸める
  (残存年数は小数2桁、複利は小数3桁。セルの表示形式はホバーに効かない)。
- **チェック**: B5 `Held, not on curve` = JGB・BondOptの銘柄のうちカーブに無いもの(矢印が出ない)の数。0より大きければ赤。
- 計算: JGB・BondOptの値を使うので、生シートを貼り直したらF9(Shift+F9は開いているシートだけ)。
  グラフ用の表は AI:AW(Years・デルタ・矢印の長さ・年限ごとの縦軸の値・カレントの点)。

## ストライクマップ(StrikeMapシート、2026-12-18・12-20・12-22、ユーザーと決定)

全部のオプション(スワップション・現物オプション・国債先物オプション)で、どの満期の、引けのATMからどれだけ離れたところに、
どれだけのガンマが溜まっているかを商品ごとの表で見る。シートの数式だけ(行の日付の`PosBusinessDates`と、スワップションの
フォワードの`PosSwaptionRates`のほかはUDFを使わない)。

- **値 = 引けのガンマ**(百万円/bp²。買い +、売り −。2026-12-20、ユーザー決定。12-18の行使されたときのデルタから替えた)。
  「今ガンマがどこに溜まっているか」を見る。ストライクから離れた行・満期の遠い行はほぼ0になり、満期直前のATMは大きく出る
  (引けのTが短いほど1/√Tで大きい)。ストライクの位置・行使されたときのデルタはOptionsシート(下)で見る。
  ガンマはPositionのCloseに入る値と同じ定義(オプションのガンマだけ。会社の値のスワップションだけは原資産の凸性が残る)。
  スワップション = 会社のGamma(Swaption M列)、現物オプション = 価格のガンマ × dP² / 100
  (`PosBondRiskGrid`と同じ式を行ごとに)、先物オプション = FutOpt Z列(CTD換算の同じ形)。同じセルの約定は足す(買いと売りは打ち消し合う)。
- **色**: 0が白、±(その表の最大の|ガンマ|)が赤(マイナス)・青(プラス)の対称の3色(色の幅の両端は数式。最小・最大の値を端にすると、
  片側の符号しか無い表で0が端の色になる)。オプションの無いセルは空欄(数式が""を返す)で色を付けない(ユーザー指示)。
  オプションがあるのにガンマがほぼ0のセル(|ガンマ| ≤ B4 × その表の最大の|ガンマ|、初期値5%)は灰色にして分ける
  (ユーザー指示。条件付き書式の一番上、StopIfTrue)。表示は0.00。
- **入れるもの**: Expired(満期が取引日より前)は入れない。満期が近いもの・今日が満期のものは入れる(位置を見るため)。
- **スワップション・現物オプション(5行目〜・51行目〜)**: 行 = 取引日から40営業日(`PosBusinessDates(TradeDate, 40)`、日本の祝日を飛ばす)と
  `Later`(40営業日以上先)、上に`Total`。満期の行は`PosBusinessDaysTo`の営業日数。列 = ストライク − 引けのATM(金利・利回りのbp、1bp刻みで±20、
  外側に`<-20`・`>+20`。四捨五入。2026-12-22、ユーザー指示で±30から狭めた)。現物オプションは (ストライク − 先渡のclean)÷ dP(BondOptの満期が近い行の表の`Dist. close`と同じ。マイナス = 金利が
  下がるとストライク)、スワップションは ストライク − 原資産のフォワードスワップのパーレート(基準日のカーブ)。
  スワップションは原資産が違っても同じ満期の行に混ぜる(ストライクの位置だけ見る。ユーザー指示)。右端の`ATM (close)`に、その行にある
  原資産ごとのATM(スワップションは`10Y 1.845`= 原資産の年数とフォワードのレート%、現物オプションは銘柄と先渡のclean)を並べる。
  スワップションのフォワードは、Swaptionシートでは満期が近い行の分しか計算しないので、StrikeMapのBP5で満期前の全行を計算する。
- **国債先物オプション(97行目〜)**: 行 = 持っている限月の満期(取引最終日)。列 = ストライクの価格(0.25刻み)で、一番近い限月の
  引けの先物(清算値)に一番近いストライクを中心に±20本(±5円)、外側に`<`・`>`の列(B:AR)。中心のストライクは上の2つの表の0bpと同じ列(W)に
  揃える(2026-12-20、ユーザー指示。本数は上の表のbpの幅に合わせた)。右端(AT)に限月と先物の清算値。
- **Expiring gamma(AS列)**: 行の合計 = その日に満期が来るオプションの引けのガンマの合計(`<`・`>`の列も含む。その日に消えるガンマ。
  2026-12-22、ユーザー指示)。`Total`の行はその表の全部の合計。満期の当日のガンマ(Tが0に近づいて大きくなる)ではなく、今の引けの値。
- **年限の絞り込み(R4〜T4、2026-12-22、ユーザー指示)**: 原資産の年数が R4 以上 T4 以下のオプションだけを表に入れる(空欄 = 制限なし)。
  年数はスワップション = テール(`UnderlyingMaturity`、Swaption I列)、現物オプション = 取引日から銘柄の償還までの年数(÷365.25)、
  先物オプション = 7(Positionで先物を入れる7Yの行に合わせた定数)。計算の表のBZ・CG・CQ列に出る。3つの表・Total・Expiring gammaとも絞り込み後。
  Optionsシートは絞り込まない。
- **0の縦線**: 3つの表とも0bp・中心のストライクの列(W)の左右に細い罫線(表の見出しから最後の行まで)。列の幅を変えたら罫線も動かす
  (±30から±20に狭めたとき旧0の列AGに残っていた。2026-12-23に直した)。
- **チェック**: 各表の右上(AT列)に、表に入らなかった行(フォワード・dPが出ない)の数が出る。
- 計算の表は右(BP:CP。ガンマはBY・CF・CP、行使されたときのデルタはBW・CD・CI)。行は各シート(Swaption・BondOpt・FutOpt)の
  6〜205行目と同じ並び。生シートを貼り直したらF9。

## オプションの一覧(Optionsシート、2026-12-20、ユーザーと決定)

計算シート(Swaption・BondOpt・FutOpt)が生シートから抜き出したオプションを、商品ごとに**満期の近い順**に並べ、グリークスと
ストライクの位置を1行で見る。シートの数式だけ(`SORTBY(FILTER(...))`、営業日数の`PosBusinessDaysTo`のほかはUDFを使わない)。

- **置き方**: 3つの表を横に並べる(A:R スワップション、T:AK 現物オプション、AM:BD 国債先物オプション。縦に並べると行数が
  変わったときにスピルがぶつかる)。5行目が見出し、6行目からスピル、4行目にPV〜Exercise deltaの合計。
- **行**: Expiredを除いた全行(StrikeMapと同じ対象)。並び = 満期 → 原資産(テナー・銘柄・限月)→ ストライク。
- **列**: Expiry・BD(取引日からの営業日数)・Near・ID・Underlying・Type・Side・Size(百万円、先物は枚数)・Strike・ATM (close)・
  Dist (bp)(StrikeMapと同じ距離。先物は (ストライク − 先物)× CF ÷ dP)・Moneyness(ITM/OTM/ATM)・PV・Delta・Gamma
  (StrikeMapの値と同じ)・Vega(スワップション・現物はスワップションのvol 1bp、先物は価格のvol 1%)・Theta・Exercise delta。
  現物オプションのDelta = デルタ換算の額面 × dP / 100(ピラーへの分解と同じ)。
- **色**: Distはデータバー(0が軸)、GammaはStrikeMapと同じ0が白の対称の赤・白・青、Nearの行の満期は太字のオレンジ、ITMは太字。

## 主成分ごとのリスク(PcaRiskシート、2026-12-20、ユーザーと決定)

現物とスワップのデルタを、スワップ+国債のPCAの主成分ごとに分けて、**PC1〜PC4のそれぞれが小さいか**(だいたいニュートラルか)を見る。
単位はバイサイドの実務(Litterman–Scheinkman系の「各成分が1σ動いたときの金額」)に合わせ、**その主成分が日次で+1σ動いたときのPL(百万円)**。

- **PCA**: スワップ20本(6M・12M・18M・24M・36M・4Y〜12Y・15Y・20Y・25Y・30Y・35Y・40Y、下段のPCAの枠と同じ)と、国債の種類ごとの
  代表年限6本(JGB2Y=1.75年・JGB5Y=4.25年・JGB10Y=9.25年・JGB20Y=19.25年・JGB30Y=29.25年・JGB40Y=37.5年、
  `engine/common/jgb_tenor.py`)を合わせた26本を、年数の順に並べて1回で回す(`PcaModel`・`PcaEigen`、dataset `"swap_jgb"`)。
  モードはChange(日次変化、bp)・標準化なしに固定(固有値が日次変化の分散 bp² になるのはこの組み合わせだけ。Levelや標準化ありでは
  円に直せない)。推定の最終日はTradeDate、Window(B4、営業日数)だけを選ぶ(60・100・150・200・250。一覧にない日数も入れられる)。
  銘柄の並び・年数はM4:O29(名前`PcaR_Labels`・`PcaR_Types`・`PcaR_Years`)。
- **デルタ(B5)**: `Current` = PositionのResidual + Gamma x move + Trades + Near + Fixed(O:P + Q:R + S:T + U:V + AC:AD。= Current + Fixed。
  ASWの脚・Custom・Fly・今日の取引を含む今の持ち高)、`Close` = Closeのデルタ + ASW heldの脚(BH + BP、BI − BP。
  CloseのBond・SwapにはASW heldが入っていないため)。Manual(下)は足さない。PositionのTIBOR DO・ベガ・ガンマは入れない(デルタだけ)。
  4〜27行目(ピラー24本。7Yは国債先物を含む)を読む。
- **ピラーごとの内訳(A54:T82、2026-12-22、ユーザー指示)**: 何のリスクが入っているかを見えるようにする表。Bond(D:K)・Swap(M:T)ごとに
  Residual・Gamma x move・Trades・Near・Fixed・Close(Positionの列をそのまま読む。57行目に読んだ列を書く)、Manual、Position (B5)。
  - **Position (B5)(K・T)** = B5で選んだ要素の和(Manualを含まない)。上の表(D4:J10)の計算(AY:BBの按分)とReportはこの列を読む。
  - **Manual(J58:J81・S58:S81、黄色)**: 手で足し引きするデルタ(百万円/bp)。このシートの下の表(Manualの行・Total with manualの行)
    だけで効く試算で、上の表・Report・Positionの数字(Current・PL)は変えない(ユーザー指示)。入力は雛形で消す(`RECEIVE_AREAS`)。
- **要素ごとのリスク(A42:J52)**: 行 = Residual・Gamma x move・Trades (today)・Near expiry・Fixed・Close・Manual・Total with manual
  (= Position (B5) + Manual。Manualが空なら上の表のTotalと同じ)、
  列 = PC1〜PC4(符号つき。上の表と同じ +1σのPL、百万円)・PC5+(大きさだけ)・σ alone(その要素だけを持ったときのσ)・
  σ contrib(Total with manualのσへの寄与 = Σ_j a_kj A_j / σ。a は要素の、A は全体の主成分ごとのリスク。オイラー分解で、足すとそのσになる。
  マイナスならその要素がリスクを減らしている)。PCの列も足すとTotal with manualになる。B5で使わない要素の行は空欄(Currentなら Close、
  Closeなら Residual〜Fixed)。計算は名前`PcaR_Risk`(LAMBDA。ピラーのデルタ Bond・Swap → 主成分ごとの +1σのPL)。
- **ピラーからPCAの銘柄への按分(B6、変えやすいように1か所に閉じ込めた)**: 現物(Bond)のデルタは国債の6本へ、スワップ(Swap)の
  デルタはスワップの20本へ、ピラーの年数(`GridYears`)で載せる。重みの表はBE4(Bond)・CG4(Swap)の25行 × 26列で、決まりは
  名前`PcaR_Weight`(LAMBDA)だけにある。
  - `Linear`(既定): はさむ2本へ年数で直線に按分(例 7Y → JGB5Y 0.45・JGB10Y 0.55、9M → 6M・12M に半分ずつ)。いちばん短い本数より
    短いピラーは全部いちばん短い本へ(現物の1M〜18M → JGB2Y、スワップの1M〜3M → 6M)、いちばん長い本より長いピラーは全部いちばん長い
    本へ(現物の40Y → JGB40Y)。
  - `Longer`: 長さがそれ以上でいちばん短い本へ全部載せる(グリッドのピラーのまとめ方と同じ向き。例 7Y → JGB10Y)。
  - 別の載せ方にするときは`PcaR_Weight`を書き換えるか、B6の選択肢を足して`PcaR_Weight`に分岐を足す(重みの表・リスクの計算は
    そのまま)。行の和は1(デルタの合計は変わらない)。
- **計算(Excelの数式だけ)**: PCAの銘柄ごとのデルタ d(DH:DJ、百万円/bp)= 重みᵀ × ピラーのデルタ。主成分 j のリスク =
  (dᵀ v_j) × √λ_j(DL:DS。v_j は主成分ベクトル、λ_j は固有値 bp²)。主成分は直交しているので、全体のσ²(= dᵀΣd)は
  Σ_j (dᵀv_j)² λ_j にそのまま分かれる。
- **表(D4:J10)**: 行は PC1〜PC4・PC5+・Total σ、列は 1σ max(その主成分の1σの動きの、いちばん動く銘柄の bp)・Bond・Swap・Total
  (百万円)・Share(Totalの分散のうちその行の割合)・Mkt share(市場の分散のうちその主成分の割合 = 寄与率)。PCの行は符号つき
  (PC1は+が金利上昇、PC2は+がスティープ。主成分の符号の決め方は`engine/common/pca.py`)。PC5+とTotal σは大きさだけ
  (2乗和の平方根)。BondとSwapのPCの行は足すとTotalになるが、PC5+・Total σは足し算にならない。
- **グラフ(D14〜、4枚)**: PC1〜PC4の「1σの日次の動き(bp)= v_j × √λ_j」を、横軸を年数にしてスワップ(DU:DY)と国債(EA:EE)の
  2本の線で重ねる。形(ベクトル)と大きさが一緒に見える。2本の線の差が、その主成分に含まれる現物とスワップの差(ASW)の動き。
- **国債の代表年限が欠ける日**: 引け値がどの配信元にも無い日(40年債の2023年など)は作らない(補わない)。その日とその前後の
  日次変化はPCAのサンプルから外れ、窓は過去へ延びる(`PcaWindow`のExcluded days)。2年債の1.75年は、償還済みの銘柄の過去分
  (朝バッチ、設定の開始日以降)があって初めて作れる。

## 日中の取引(`engine/position/intraday.py`)

- OIS: 標準のOIS(`trades.py`の規約)。Start空欄=スポット、Tenor/Endは`10Y`か満期日、SideはPay/Rec、Rate空欄=パー。
- 現物(Bond): 上の「現物」の修正デュレーション。SideはBuy/Sell(買い=ロング)、Rateは約定の
  単利(空欄=DBの引け値)。PLのために、載せたピラーと`Trade move`(約定の複利 − DBの引けの複利、bp)も返す。
- OISのデルタ: ピラーを1本ずつ+0.1bp動かしたPVの差を1bpあたりに(PricingSheetのRiskGridと同じ)。
- ガンマは出さない(上の「ガンマはオプションだけ」)。
- 同じ取引の表とカーブなら、`PosIntradayRisk`と`PosIntradayGrid`は1回の計算結果を共有する(`_intraday_cache`)。

## UDF

| UDF | 中身 |
|---|---|
| `PosIntradayRisk` | 行ごとの [Rate, PV, DV01, Pillar, Trade move, Message]。エラーの行はMessageに理由を出し、他の行は続ける |
| `PosIntradayGrid` | ピラーごとの [Delta Swap, Delta Bond](全部の行の合計。エラーの行は足さない) |
| `PosFutOptTradeRisk` | 今日の先物オプションの行ごとの [Underlying, Expiry, T, Price vol (%), bp vol, Delta (lots), Delta (mn/bp), Gamma (mn/bp2), Vega (mn/bp vol), Theta (mn/bd), Message](`engine/position/option_trades.py`) |
| `PosBondOptTradeRisk` | 今日の現物オプションの行ごとの [Pillar, Close yield, Trade yield, Now yield, Fwd clean, Fwd MD, T, Price vol (%), bp vol, Delta, Gamma, Vega, Theta, Message] |
| `PosSwaptionTradeRisk` / `PosSwaptionTradeGrid` | 今日のスワップションの行ごとの [Expiry date, Start, Fwd now (%), Days, Normal vol, bp vol, Delta, Gamma, Vega, Theta, Message] / ピラーごとの [Delta, Gamma] |
| `PosForwardSpotDeltas` | Fwd nY1Yのリスクのピラーごとの [想定元本, スポット換算のデルタ](今のシートでは使っていない) |
| `PosCloseRates` | DBのその日の引け値(ピラーの並びの縦1列) |
| `PosCloseDoSpreads` | DBのその日のDO spread(行 = ピラー、列 = 1M・3M・6M。1年未満は空欄)。DO moveの基準 |
| `PosCloseVols` | DBのその日のスワップションのvol(行=満期、列=原資産。無い点は空欄。Time decayの数え方に直す) |
| `SwaptionVolRows` | フィードの σ√T の行をTime decayの日数で割ったvolの行(フィードの`"vol"`と同じ形。BondOptionと共通、`engine/common/swaption_vol_udf.py`) |
| `PosVolCalendarFactor` | 満期ごとの暦日ベースへの掛け目(ライブは取引日、引けは基準日。Time decayの数え方。取引日が今日なら今の時刻で数えるのでvolatile) |
| `PosVegaGrid` | 会社のベガ(Raw_IRVOLの列)を格子に振り分けた合計(円) |
| `PosBusinessDays` | 基準日から取引日までの営業日数(セータのPL) |
| `PosBaseDate` | 基準日(取引日より前でDBにカーブがある直近の日付) |
| `ValuationDate` / `DbStamp` / `DataStatus` | Controlシートの取引日・DBの朝バッチの実行時刻・状態(全ブック共通。[udf.md](udf.md)の「評価日」) |
| `PosBondOptMarket` / `PosBondOptGreeks` | 現物オプションの行ごとの市場の値・グリークス(上の「現物オプション」) |
| `PosBondRiskGrid` | 現物オプションのピラーごとのデルタ・ガンマ・セータ |
| `PosBondVegaGrid` | ボンドのベガ(現物オプション・国債先物オプション)をベガの格子に振り分けた合計(百万円 / 暦日ベースのvol 1bp。下の「ボンドのベガ」) |
| `PosFutContracts` | 期近・期先の限月ごとの [Contract, Delivery, Futures, CTD, CF, dP, Message](基準日の引け。Positionの先物の表(A46)) |
| `PosFutRisk` | 国債先物の行ごとの [Contract, Delivery, Last trade, Futures, CTD, CF, dP, Message](上の「国債先物」) |
| `PosFutOptRisk` | 国債先物オプションの行ごとの [Contract, Type, Strike, Futures, T, Price vol (%), Premium, Price delta, Price gamma, Vega (1% price vol), Theta (1bd), CTD, CF, dP, Message](額面100円あたりの単価の微分)(下の「国債先物オプション」) |
| `PosSwaptionRates` | スワップションの行ごとの [Fwd rate (%), Rec delta / mn, Message](原資産のフォワードスワップのパーレートと、想定元本1百万円の固定受けのデルタ。引けはBaseDate、今はTradeDate) |
| `PosSwaptionGrid` | 外すスワップションの会社のデルタ・ガンマを、フォワードスワップのピラー別デルタの形でピラーに分けた [Delta, Gamma] |
| `PosBondOptPillars` | 現物オプションの行ごとの [Pillar, dP](満期が近い行の行使されたときのデルタ・距離)。省略可の`pillars`を渡すと、Pillarをその並びにまとめた名前にする |
| `PosSwaptionPillarDeltas` | スワップションの行ごとの、原資産のフォワードスワップの想定元本1百万円・固定受けのピラーごとのデルタ(見出し行 = ピラー、基準日のカーブ)。満期が近いものの行使されたときのデルタをピラーに分けるのに使う |
| `PosExpiryCutoff` | 満期が近いとして外す境目の日付 = 取引日の N 営業日後(0なら取引日) |
| `PosBusinessDaysTo` | 取引日から各日付までの営業日数(取引日 = 0) |
| `PosBusinessDates` | 取引日から N 個の営業日の日付(1行目 = 取引日。StrikeMapの行) |
| `PosJgbRisk` / `PosJgbGrid` | Raw_JGBの行ごとの [Code, Coupon, Maturity, Yield, Compound, MD, Pillar, Delta, Message] / ピラーごとの [Delta] |
| `PosJgbCurve` | 基準日の引けの全銘柄の [Code, Kind, Maturity, Years, Simple, Compound, Close date, Current](CurveMapのカーブの点、PositionのBond slideのカレントの引け。Currentは年限ごとに回号が一番大きい銘柄 = カレントの補助線。`engine/position/jgb_curve.py`。DBの基準日以前の最新の引けの日の銘柄だけ、複利・残存年数はスポット受渡(T+1)起点で現物のリスクと同じ) |
| `PosAswRates` / `PosCloseAsw` | カレント等の行ごとの [Compound (%), MMS (%), ASW (bp), Message](今) / 基準日のDBのASW(bp)(上の「マーケットの枠」、`engine/position/market_view.py`) |
| `PosForwardRates` | Fwd(NyMy)ごとの、取引日の取引を指定した日のカーブで評価したFwdスワップレート(%) |
| `PcaModel` / `PcaEigen` / `PcaWindow` / `PcaResidStd` / `PcaActual` / `PcaActualInfo` | 分析ブックのPCAシートと共通(`engine/common/pca_udf.py`)。PcaRisk・下段のPCAの枠の`Swap + JGB`は dataset `"swap_jgb"` |

## 前提・未確認

- 会社のスワップションのガンマ(Raw_SwaptionのGamma)が、原資産の金利が1bp動いたときのデルタの変化であること・符号。
- 会社のファイルの日中の取引の列は使わない(ユーザー確認)。
- Raw_JGBの`Term To Maturity`が (取引最終日 − ファイルの日付)/ 365 であること(FutOptの評価値の日付の確認)。見本1行からの推定。
- Raw_JGBのInstrument IDの決まり・`Holding Type`の意味は見本1行からの推定。`InsType`の値(4種類)と先物のNameの形(`長国先物(10)27-03`)は
  ユーザーが入れた見本の行から。
  会社のbondのデルタ(Raw_IRの`delta_bond_base`)がデュレーション基準か、単価を掛けているか、どのテナーに載せているかも未照合。
- 会社のベガの単位(円 / 暦日の年率のvol 1bpを想定)と、満期・原資産の表記(見本は`3M`・`1Y`の形。1W・2Wは`1W`・`2W`を想定)。
- 引けのレート(DBの引け=ONIPE、15時の確定値)とライブ(ONI、Tradition)は系列が違う。相場が動かなくてもMoveが
  少し出る可能性がある(未測定)。
- 会社のスワップションのセータ(Raw_SwaptionのTheta)が1暦日か1営業日か(営業日数を掛けている)。1暦日なら、
  週末をまたぐ分だけPLのTheta(スワップション全部)が小さく出る。
- 先渡と現物の単価の比(1 + レポ × 期間)を
  1とみなしてよいか(1か月で1.0003程度)。

## 満期が近いオプション(2026-12-06・12-14・12-17・12-21、ユーザーと決定)

満期の直前のオプションは、ストライクをまたぐかどうかで結果がほぼ決まり(行使されれば額面分の現物・先物・スワップ、
されなければ0)、デルタ・ガンマは段差のようになって意味がない。そこで満期が近いものは、Closeには引けのデルタ・ガンマのまま入れ
(分解する前の合計)、その分を`Near in close`(BP:BS)に並べて見せる。Current・PLではその分を引き、代わりにPositionの`Near`(U:V)に、
ストライクをまたいだかどうかだけで決めたデルタを足す(2026-12-14・12-17・12-21、ユーザー指示)。

- **範囲**: 満期(現物オプションは行使日、先物オプションは取引最終日)が取引日以後で、取引日の N 営業日後以前
  (SetupのI4 = N、黄色。0なら取引日に満期のものだけ。J4が境目の日付 `ExpiryCutoff` = `PosExpiryCutoff(TradeDate, N)`)。
  営業日で数える(ユーザー決定)。
- **満期を過ぎた行(`Expired`、2026-12-14、ユーザー指示)**: 満期が取引日より前の行は、Nearの列(BondOpt AG・FutOpt AD・
  Swaption P)に`Expired`と出し、計算に使わない(Close・Current・PLのどれにも入れない)。オプションのポジションのファイルを
  貼り直し忘れて、満期を迎えたものが残っていても入らないようにするため。基準日以前のものは、もともと計算もしない
  (BondOptのMessage・FutOptのエラーも`Expired`)。スワップションは会社の値(Raw_IR)をそのまま使うので、Swapの合計からは引かない
  (基準日の引けのファイルなら、満期を過ぎたものは入っていない)。
- J4が日付でない(エラー・文字列)ときは、Nearの列(BondOpt AG・FutOpt AD・Swaption P)が`#N/A`になり、Closeの合計もエラーになる
  (数値と文字列の比較は常にTRUEなので、確かめないと全部Nearになって黙って外れる)。
- **計算シートが渡すもの**: 各計算シートのCI6の表(RiskのA54に縦に並ぶ。上の「裏の計算の層」): Kind(Bond/Swap)・ITM sign・
  Dist. close(ストライクまでの距離、bp)・Exercise delta(行使されたときのデルタ、百万円/bp)・Theta・Intrinsic close と、
  ピラーごとの行使されたときのデルタ。
- **一覧(PositionのBK32:BW74、2026-12-21、ユーザーと決定)**: 満期が近い行を1本1行で、Closeの枠の下に並べる(40本まで。Riskの
  A54の表の順)。グリークスは計算し直さず、各シートの値を引くだけ。

  | 列 | 中身 |
  |---|---|
  | BJ `Option` | 銘柄(スワップションはID)・C/P(スワップションはP/R)・ストライク・満期。先物オプションは名前のまま |
  | BM `Ex. delta` | 行使されたときのデルタ(百万円/bp、売買の符号込み) |
  | BN `ITM close`・BO `ITM move`・BP `ITM now` | 引けでITMだった幅・ITMの側へ動いた幅・今ITMの幅(bp、+ = ITM)。BM = BK + BL |
  | BQ `Auto` | 今ITMの幅が正なら`ITM`、それ以外は`OTM`(ストライクちょうどはOTM) |
  | BR `Choice`(黄色) | 手の選択。空欄 = 自動。プルダウンは`ITM <オプション名>`・`OTM <オプション名>` |
  | BT `Used` | 使う判定 = 選択があればそれ、無ければAuto |
  | BU `Delta` | Usedが`ITM`なら Ex. delta、`OTM`なら0 |
  | BV `PL (mn)` | Ex. delta ×(今ITMの幅の正の部分 − 引けでITMだった幅の正の部分)× 向き |

  - Move = Σ ピラーごとの行使されたときのデルタ × そのピラーのMove ÷ Exercise delta(現物オプションは Bond move、先物オプションはその限月の銭を
    1枚あたりのデルタでbpに直した値、スワップションは Swap move)。ピラーごとのデルタは折りたたみのGH:HV(列 = オプション)。
  - 脚はどれもコールかプットの1本なので、ストラドル等は脚ごとに判定され、ITMの側の脚だけが残る。
  - **選択はオプション名で効く**: 文字列に名前が入っているので、ファイルの貼り直しで行がずれても別のオプションには効かない(選んだ行と
    違う行にあってもよい)。名前の一致するオプションが一覧に無い選択は効かず、取り消し線と、状態(BK33・A30)の`choice(s) not in the list`で
    知らせる。同じ名前の行(同じ銘柄・ストライク・満期の買いと売り等)には、まとめて効く。同じオプションにITMとOTMの両方を選ぶと`#N/A`にする(黙って片方を使わない)。
  - 自動と違う判定を選んだ行は赤い背景。選択の欄はポジションの名前が入るので、雛形では消す(`RECEIVE_AREAS`)。
- **選択が効くのはデルタだけ**(U:V → Current)。PLはいつも相場で決まり、選択では変わらない(ユーザー決定)。
- **デルタ(U:V)**: Usedが`ITM`の行の、ピラーごとの行使されたときのデルタの和。ガンマは0。
- **PL(U29:V29)**: 一覧のBVの和。行使されたときのデルタ × ITMの側で動いた幅だけで、引けのデルタ・ガンマは使わない(本源的価値の差と同じ。
  単価で計算し直さない線形の近似で、満期が近いので差は凸性の分だけ)。セータはPLのまとめのThetaに入る(ニアかどうかで分けない)。
  - セータは基準日の1営業日分 × 営業日数で追う。現物・先物オプションのセータは、満期まで1営業日以内なら残りの時間価値の全部
    (`pricer.py`)。会社の値を使うスワップションが満期直前にどう出るかは未確認(引けで微分した値なら、残り1営業日のATMで
    実際に消える時間価値の半分程度になる)。補正しない。
  - 動きの幅は基準日の引けから今までで測るので、営業日数が2以上のときも途中の動きは見ない。
- 満期が近いスワップションのベガは、ベガの格子から外す(PLにボラの動きを入れないため。RiskのB33)。

### スワップション(Swaptionシート、`engine/position/swaptions.py`、2026-12-06、ユーザーと決定)

- **入力**: `Raw_Swaption`(会社のファイル、全部のスワップション)の列を見出しの名前で引く(SetupのP10:R25、黄色)。ID・OptionType(P/R)・
  BuySell(B/S)・ExerciseDate・EffectiveDate・EndDate(原資産のスワップの開始日・終了日)・Strike(小数)・Lifetime・
  UnderlyingMaturity(満期・原資産の年数)・Notional・PV・Delta・Gamma・Theta・Vega(円)。200行まで。行使されるとスワップになる
  (ユーザー確認)。
- **会社の値の向き(ユーザー確認、実データの4本で確かめた)**: 売買の符号が掛かった約定のポジションの値で、デルタは
  Raw_IRと同じ向き(金利が1bp上がったときのPVの変化。Payerの買いがプラス)。ガンマは1bpあたりのデルタの変化で、売りは
  マイナス。深いITMでは原資産のスワップの凸性が出る(Payerの買い = 固定払いはマイナス、Payerの売りはプラス)。
  PVはまだ払っていないプレミアムを含むようで、深いOTMの買いでもマイナスになる(使わない。PLは本源的価値で出す)。
- **ピラーへの分け方**: 満期が近い行(P `Near`)の会社のデルタ・ガンマを、原資産のフォワードスワップ(標準のOIS、基準日のカーブ)の
  ピラーごとのデルタの形で分ける(`PosSwaptionGrid`、CE3。開始日のピラーに逆の符号、終了日のピラーに大きく載る)。会社のデルタはSwap(IR)に
  全部入っているので、満期が近くない分の列(CB)にその逆の符号を置く(Closeへの寄与は0)。ガンマは満期が近くない行も同じUDFで
  分けてCC3に置く(Swapのガンマの全部)。ピラーの間の交差は持たず、合計が会社のガンマに一致する分け方なので、カーブが平行に
  動いたときに合う近似。Raw_Swaptionが200行を超えたら読まない行のガンマが抜けるので、A3に赤で警告する。
  行使されたときのデルタ(− 売買 × Payer +1・Receiver −1 × 想定元本 × 固定受けの1百万円あたりのデルタ、`PosSwaptionRates`の引け)は、
  原資産のスワップのピラーごとのデルタ(`PosSwaptionPillarDeltas`、EA5)でピラーに分け、CI6の満期が近い行の表に出す。
  ストライクまでの距離 = (ストライク − 引けのフォワードのパーレート)× 100(bp)。今のITMの判定はPositionの一覧で行う(上の「満期が近いオプション」)。
  会社のRaw_IRがスワップションのデルタをどう割り振ったかとは形が違いうるので、ピラーごとの残差に少し出る(合計は合う)。
  ベガはLifetime × UnderlyingMaturityで、会社のベガと同じ格子に振り分け(`PosVegaGrid`、CB33)、RiskのB33で会社のベガから
  引く(ベガのPLも一緒に外れる)。Setupのベガの合計の比較(E22)は、外した分を足し戻して生シートの合計と比べる。
- 満期とストライクの位置・ガンマを全部のオプションで見るのはStrikeMapシートとOptionsシート(上の「ストライクマップ」「オプションの一覧」)。
