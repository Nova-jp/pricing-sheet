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
  `Raw_IR`・`Raw_IRVOL`のA1にそのまま貼る。現物オプションの全約定は`Raw_BondOption`、現物の保有銘柄・国債先物オプションは`Raw_JGB`(下の「現物」・「国債先物オプション」)、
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
  Daily = その日から満期日までの営業日数(両端を含む、満期日は1)。
- **会社のファイルの形が変わっても直すのはSetupだけ**: 列は見出しの名前で探す(Setupの列名 → 列番号)。
- **CloseのリスクはBond・Swap・ASW held・TIBORのDO spread**(XVAは含まない。ユーザー確認)。Swap = 会社の`delta_derivative_base`、Bond = Raw_JGB・
  Raw_BondOption・国債先物オプションからこちらで計算(会社の`delta_bond_base`はJGBシートで照合するだけ)、ASW held = 会社のASWのポジション(下の「ASW held」)、DO spread = 会社のTIBORのポジション(下の「TIBORのDO spread」)。
- **グリッドのピラーはマーケットの基準(ライブのカーブの34本)**。会社のファイルに無いテナー(4M・5M・15M等)の
  Closeの列は空欄。
- **グリッドに無いテナーは長いほうへまとめる**(2026-12-17、ユーザー指示。`engine/position/pillars.py`)。計算(バンプ・現物の
  区間分け)はカーブの全部のテナーで行い、UDFに渡したピラーの並びに無いテナーのリスクは、按分せず長さがそれ以上で一番短い
  ピラーに全部載せる(4M → 6M、15M → 18M、21M → 24M、O/N・1W → 1M、いちばん長いピラーより先はいちばん長いピラー)。
  ガンマ(対角)もそのまま足す(まとめたピラーどうしの交差の項は入らない)。34本を全部渡せば今までと同じ。
  組み替え後のブックは1年以下を1M・2M・3M・6M・9M・12Mにし、15M・21Mを外す予定。
- **引けのレートは朝バッチのDB**(`PosCloseRates`。他のブックと仕組みを揃える。ユーザー指示、2026-11-08)。
- **金利のMoveはスワップと現物で別**(2026-11-10、ユーザー指示)。スワップはライブ − 引け(上書き可)、現物は手入力の
  `Bond move`(複利のbp。空欄ならMoveなし)。JGBのリアルタイムが無いため。現物オプションも現物のMoveを使う。
- **PLは引けのリスクからの近似**(2026-11-10、ユーザーと決定): デルタ × Move + ½ × ガンマ × Move²(ピラーごと、スワップと現物で
  別)、ASW held × ASWの動き(現物の動き − スワップの動き)、現物オプション・国債先物オプションのセータ × 基準日からの営業日数、
  スワップションのベガ × Vol move、今日のDoneの取引(OISはライブのカーブのPV、現物は約定の利回りからの動き)。計算はShift+F9(他の列と同じ)。
- **今のデルタは一次式 `基準日のデルタ + 基準日のガンマ × Move(bp)`**(ピラーごと。2026-11-05)。他のピラーの動きによる
  デルタの変化(クロスガンマ)は入れない。満期が近いオプションはこの式では足りない(ストライクをまたぐとデルタが
  段差のように変わる)ので、満期が近いオプションはNow・PLではこの式を使わず、Splitの`Near expiry`で別に見る
  (Closeには入れたまま。下の「満期が近いオプション」)。
- **VBAは貼り付けのような操作だけ**。今のブックにマクロは無い(xlwingsのUDFの呼び出しだけ)。
- 計算するのはPositionシートのShift+F9のとき(手動計算)。ライブの読み込み(`LiveQuotes`)もPositionシートに置く
  (Shift+F9は開いているシートしか計算しない)。会社のファイルを貼り直したときは、Setupも計算するのでF9を押す。

## ブックの構成

| シート | 中身 |
|---|---|
| Position | 管理の1枚。上段の左(C:G)にMove、H:QにNow total(Position・Trades・Total)、S:AQにその分解(Split: ASW・Fwd・Custom 1/2・Near expiry・Residual)、AR:AVにNowのガンマ、AY:BPにClose(左のAXにピラー名をもう一度。スワップ・ASW held・TIBORのDO spreadは会社の値、現物・現物オプション・国債先物オプションはRaw_JGB・Raw_BondOptionから計算)、BR:BYにピラーごとのPL、CA:CDに今日のDoneの取引、CF:CQにベガ(会社の値・ボラのMove・ベガのPL・まとめたグリッド)、CU:DB・DD:DQ・DS:EFにライブのレート・ボラと引けのボラ・計算用の表(折りたたみ)。39〜41行目にNow totalとSplitの列ごとのPL、下段(42行目〜)に今日の取引の入力、BR42:BS55にPLのまとめ |
| Control | 取引日(B3)・`TradeDate`(B4)・`DbStamp`(B5)・`DataStatus`(B6)・`BaseDate`(B7)・Time decay(B8、`TimeDecay`) |
| Setup | 満期が近いオプションを外す日数(H4:K4。I4が営業日数、J4が境目の日付 = 名前`ExpiryCutoff`)・現物・先物オプションのレポ(H7:K7。I7が上書き、空欄なら基準日のO/Nの引け。使う値はJ7、K7がどちらか)・HVの窓・`Raw_BondOption`の列名、`Raw_JGB`の列名(L10:N17)、先物オプションのリスクを載せるピラー(I9)、`Raw_Swaption`の列名(P10:R25)、会社のファイルの列名(黄色)と列番号、項目ごとの「生シートの合計」と「グリッドの合計」の差、ASW heldのdataset・列名と合計の比較(A23:F24)、TIBORのDO spreadのdatasetと合計の比較(H20:M24)、ピラーの表(A26:D60。カーブの採否・会社のテナーの表記・生シートの行番号)、ベガのバケットの表(G26:K43) |
| BondOpt | 現物オプションの約定ごとのグリークスと、ピラーへの分解(下の「現物オプション」) |
| JGB | 現物の保有銘柄(Raw_JGB)の銘柄ごとのデルタ・ガンマと、ピラーごとの合計・会社のbondとの差(下の「現物」)。Holding Typeが`OPT`の行は読まない |
| FutOpt | Raw_JGBの国債先物オプション(Holding Typeが`OPT`の行)の行ごとのグリークスと合計(下の「国債先物オプション」) |
| Swaption | Raw_Swaptionの約定ごとの会社の値(百万円)と、満期が近いもののピラーごとの引けのデルタ・ガンマ・満期のデルタ(ITMなら100%・OTMなら0)、ベガの格子から外す分(下の「満期が近いオプション」) |
| Expiry | 満期が近いオプションの一覧(ストライク・大きさ・ストライクまでの距離・満期のデルタ(ITMなら100%・OTMなら0)・PL)と、ピラーごとの表(Positionが読む。下の「満期が近いオプション」) |
| CurveMap | 基準日の引けの現物のカーブに、銘柄ごとのデルタを矢印で載せたグラフ(下の「現物のカーブとデルタの矢印」) |
| Raw_IR / Raw_IRVOL / Raw_Swaption / Raw_BondOption / Raw_JGB | 会社のシートの貼り付け先(全行が雛形で消える受信領域) |
| Risk / Market / IR | 組み替え中の裏の計算(下の「裏の計算の層」)。今のPositionシートはまだ使っていない |

## 裏の計算の層(組み替え中、2026-12-17、ユーザーと決定)

Positionシートが表示と計算を兼ね、他のシートを細かく参照していたので、裏の計算を層に分け直している。メインのシートは
ユーザーが後で作り直し、**Risk・Market・Controlだけを読む**。作り直すまでは今のPositionシートと並べて置く(今の値は変えない)。

- **層**: 生シート(貼るだけ)→ 商品ごとの計算シート(IR・JGB・BondOpt・FutOpt・Swaption)→ Risk(ピラーごとの和)。
  Closeの層(生シートと基準日だけで決まる重い計算。貼り直したらF9)と、Nowの層(Move・ライブ・今日の取引。メインのシートで
  Shift+F9)を分ける。満期が近いもののITMの判定・今の本源的価値もNowの層で、メインのシートのIFで行う(ユーザー指示)。
- **グリッドのピラー**: Setup T27:T50(名前`GridPillars`、年数`GridYears`)。1年以下は1M・2M・3M・6M・9M・12M、15M・21Mは無し
  (34本のカーブのピラーより粗い)。グリッドに無いテナーは長いほうへまとめる(上の方針、`engine/position/pillars.py`。会社の
  Raw_IRのテナーもIRシートの数式で同じ決まり)。
- **基準日のカーブ**: Marketの A4:C37(名前`CloseCurve`、フラグ・ピラー・空欄)。過去の日付はフラグだけを使ってDBから引くので、
  ライブのレートは要らない。BondOpt・Swaptionの基準日のUDFも、Positionのライブの範囲ではなくこれを使う。
  Marketには引けのレート(`PosCloseRates`)・引けのボラ(`PosCloseVols`)・暦日ベースへの掛け目(基準日)も置く。
- **計算シートの共通の形(全部同じ列)**:
  - CA:CG のピラーのグリッド(4行目から`GridPillars`の並び、2行目が合計): Delta・Gamma・Theta(満期が近くない行)、
    Near delta・Near gamma・Near theta(満期が近い行)。Close = 両方の和。Expiredの行はどちらにも入れない。
    スワップションの引けのデルタ・ガンマは会社の値(IRのSwap)に全部入っているので、Swaptionシートは満期が近い分
    (フォワードスワップの形で分けた会社のデルタ・ガンマ)をNearに置き、満期が近くない分の列にその逆の符号を置く
    (Closeへの寄与は0。IRの値を「満期が近い分」と「残り」に分けるだけ)。
  - CI5:DW の満期が近い行の表(CI6にスピル): Product・ID・Underlying・Expiry・Type・Side・Strike・Size・Kind(Bond/Swap)・
    Pillar・ITM sign・Dist. close (bp)・Exercise delta・Close delta・Close gamma・Theta・Intrinsic close と、CZから
    ピラーごとの行使されたときのデルタ(百万円/bp)。メインのシートでは
    `今のITM = ITM sign × (Dist. close − Move) > 0`、`今の本源的価値 = −Exercise delta × (Dist. close − Move)`(ITMのとき)、
    Move = ピラーごとのデルタで重みを付けたMove(現物・先物オプションは1本のピラーなのでそのピラーのBond move、
    スワップションは原資産のフォワードスワップのピラーのSwap moveの加重)とする。本源的価値は単価で計算し直さない
    線形の近似(満期が近いので差は凸性の分だけ)。
  - ベガのあるシート(IR・Swaption)は CA31:CL49 にベガの格子(行 = Setup G27:G43、列 = Setup J27:J37、百万円 / bp vol)。
- **IRシート**: Raw_IRの全行をA6に正規化して並べ(dataset・テナー・年数・ピラー・百万円の値)、ピラーごとに`SUMIFS`。
  CB:CC = Swap(OISの`delta_derivative_base`・`gamma_derivative_base`)、CH = ASW held、CI:CK = DO 1M・3M・6M、
  CL:CM = 会社のbond(照合用)。29行目に生シートの合計との差(グリッドに載らない行があると0にならない)。
- **Risk**: 4〜27行目がピラーごとの Bond(JGB + BondOpt + FutOpt)・Swap(IR + Swaption)のデルタ・ガンマ・Nearの分・Theta、
  ASW held・DO・会社のbondとの差、28行目が合計。31行目〜がベガ(IR − 満期が近いスワップション)、53行目〜が全商品の
  満期が近い行(各シートのCI6を縦に並べたもの)。

### Positionシートの上段(ピラー34本 × 4〜37行目、38行目が合計、39〜41行目がPL)

並びは左から Move → Now total → Split(Now totalの分解)→ Nowのガンマ → 細い列 → Close → 細い列 → PL で、どこでもBondが先・Swapが後・ASWはSwapの後(2026-11-23・11-24、ユーザー指示)。
**Close = 貼った生シート(会社のファイル・Raw_JGB・Raw_BondOption)の引け地点のポジション、Now total = Position(Close + ガンマによる
デルタの変化 Γ × Move)+ Trades(今日の取引、下段のDone)**。現物オプションは引け地点のデータなのでCloseのBondに入る(2026-11-23、ユーザー指示)。
Closeはボンド・スワップ・ASW held・DO spreadを同列に置く。Now totalの右の太い枠(Split)でNow totalをASW・Fwd・Custom・満期が近いオプション・残差に分ける
(2026-11-29・12-14、ユーザーと決定)。Now total(H:Q)とSplit(S:AQ)はそれぞれ太い枠で囲み、中の項目(Position・Trades・Total・ASW・Fwd・
Custom 1・Custom 2・Near expiry・Residual Delta)ごとと、Pillar・Move・Gamma・Close Delta・Close Gammaは太線で囲む。Now total・Splitのピラーの行の間には横線を引かない(見出しの下と合計の上だけ。2026-11-29、ユーザー指示)。

| 列 | 中身 |
|---|---|
| B2 / C2 / E2 | Live/Fixed、ライブの値が最後に変わった時刻(`LiveInfo`)、ライブの状態(`Live: OK`かエラーの理由。赤字) |
| C `Bond move (bp)` | 手入力(黄色)。現物の複利の利回りの、基準日の引けからの動き(bp)。空欄ならMoveなし(0) |
| D `Swap move (bp)` | `=IF(上書き<>"", 上書き, (Live − Close) × 100)`。どちらかが空欄なら空欄(ガンマの分は0) |
| E:G(折りたたみ) | `Live (%)`: CQ列のライブの値をピラー名で引く(フィードが止まっていればエラー。0や空欄にしない)。`Close (%)`: DBの基準日の引け(`PosCloseRates`、O/NはTONA実績。DBに無いピラーは空欄)。`Move override`: 手入力(黄色)、空欄ならライブを使う |
| H:Q | Now total(下の「Now totalと分解」) |
| R / AW / BQ | 細い列(Now totalとSplit、NowとClose、CloseとPLの区切り) |
| S:AQ | Split(下の「Now totalと分解」)。S `ASW Sep. input`・V `Fwd nY1Y`・Z/AB・AD/AF `Custom 1/2` のBond・Swapが手入力(黄色)。Z2・AD2はCustomの名前(黄色)。X:Y(折りたたみ)はFwdの想定元本とスポット換算(`PosForwardSpotDeltas`、X4にスピル) |
| AR:AV `Gamma` | Bond(Close + 今日のDone)・棒、Swap(同じ)・棒、Total。満期が近いオプションのガンマは入れない(0とみなす)。分解しない |
| AX `Pillar` | ピラー名(B列と同じ)。Closeの左にもう一度出す(見やすさのため。2026-11-29、ユーザー指示) |
| AY:BK / BL:BP | Close: Delta Bond・棒、Swap・棒、ASW・棒、DO 1M・棒、DO 3M・棒、DO 6M・棒、Total / Gamma Bond・棒、Swap・棒、Total。Swapは会社の値(Raw_IR)。ASWは会社のASW held(下の「ASW held」)、DOは会社のTIBORのDO spread(下の「TIBORのDO spread」)。TotalはBond + Swap(ASW・DOは入れない)。分解する前の合計で、満期が近いオプションも引けのデルタ・ガンマで入る。Swapは会社の値そのまま。Bondは現物(Raw_JGBから計算、JGBシートのS:T)+ 現物オプション(Raw_BondOptionから計算、BondOptのBB:BC)+ 国債先物オプション(FutOptの合計、SetupのI9のピラーの行だけ)+ 満期が近い現物・先物オプション(ExpiryのBU:BV) |
| BR:BY | ピラーごとのPL(下の「PL」) |
| CA:CD | 今日のDoneの取引のピラーごとの [Delta Swap, Delta Bond, Gamma Swap, Gamma Bond](`PosIntradayGrid`) |
| CF:CQ | ベガ(下の「ベガとベガのPL」) |
| CU:CX / CZ:DB | ライブの読み込み(Fixedなら`LiveSnapshot`)/ 日中の取引のUDFに渡すカーブの範囲(フラグ・ピラー・レート) |
| DD:DF / DH:DQ | ライブのボラ(`SwaptionVolRows(LiveQuotes("vol_stdev"), TimeDecay, TradeDate)`、Fixedなら`LiveSnapshot`)/ 基準日の引けのボラ(`PosCloseVols`、原資産1Y〜30Y) |
| DS / DT / DV:EF | 暦日ベースへの掛け目(ライブ = 今日、引け = 基準日。`PosVolCalendarFactor`)/ 会社のベガの格子(円、`PosVegaGrid`) |

- **棒グラフ**: 値の右隣の列(N・P・U・W・AA・AC・AE・AG・AI・AK・AM・AO・AQ・AS・AU・AZ・BB・BD・BF・BH・BJ・BM・BO。値を参照して数値は隠す)に
  条件付き書式のデータバー。対象はNow totalのTotal(Bond・Swap)・分解(ASW・Fwd・Custom・Near expiry)・残差(Bond・Swap・Total)・Nowのガンマ
  (Bond・Swap)・Closeのデルタ(Bond・Swap・ASW・DO 1M・3M・6M)・ガンマ(Bond・Swap)(2026-11-23・11-24、ユーザー指示)。PLはBY。
  軸はセルの中央、プラスは右へ青、マイナスは左へ赤。
- **先物オプションの目印**: 先物オプションの分が入っている行(SetupのI9のピラー)のH・M・AH・AL・AR・AY・BL列は、数値の後ろに` F`が付き
  太字になる(条件付き書式の表示形式。列は増やさない。2026-11-23、ユーザー指示)。条件は、その列の値に先物オプションの分が入っていること
  (満期が近くないものはFutOptのY3・Z3、満期が近いものはExpiryのAN3・AO3・AP3が0でない)。
- **リスクに入っていない行の表示**: Closeの見出し(AY1)に、BondOpt・JGB・FutOptでリスクに入っていない行(BondOptは
  期限切れを除く)と、計算はしたが警告のある行の数を`>> Not in risk: BondOpt 2, JGB 1, FutOpt 0 | Warnings: 3`の形で赤字で出す
  (無ければ`Close (日付)`だけ。2026-11-23、ユーザー決定。列は増やさない)。どの行かは各シートのMessage列(赤字)で見る。
  満期が近い行があれば、続けて`>> Near expiry (in Close; Now / PL via Split Near expiry, see Expiry): BondOpt 1, FutOpt 0, Swaption 0`を出す。
  Closeの中身の説明はAY39。
- **エラーは隠さない**: ライブ・引け値・日中のUDFがエラーなら、Nowの列もエラーになる。フィードが止まっている間に
  計算したいときはB2を`Fixed`にする(そのシートが最後にLiveで読んだレートで計算する)。
- **下段との列の重なり**: 上段のH:Rは下段の今日の取引の入力(B44:R93)と同じ列なので、折りたたむのはX:Y(Fwdの想定元本・スポット換算)だけにする。

### Now totalと分解(H:AQ、2026-11-29・12-14、ユーザーと決定)

今日の取引のリスクも今のポジションに入れて管理し、その合計(Now total)を右の太い枠(Split)で分解する。取引ごとに分解先は
指定しない(分解の手入力は合計に対して入れる)。

**Now total(H:Q)**

| 列 | 中身 |
|---|---|
| H・I `Position` Bond / Swap | 引けのポジションの今のデルタ = 満期が近いオプションを除いた Close のデルタ + 同じくガンマ × Move(Bond は Bond move、Swap は Swap move)+ 満期が近いオプションの満期のデルタ(今ITMなら100%、OTMなら0。Expiry の BY・BZ。下の「満期が近いオプション」) |
| J `Position` ASW held | Close の ASW held(BC)。今日の取引では変わらない |
| K・L `Trades (Done)` Bond / Swap | 今日のDoneの取引のデルタ(CB・CA。ライブのカーブで計算した今のデルタ) |
| M:P `Total` Bond / Swap | Position + Trades と棒 |
| Q `Total` | Bond + Swap(ASW heldは入れない。CloseのTotalと同じ) |

**Split(S:AQ)**: 入力はピラーの行ごと(黄色、百万円/bp、符号はシートのデルタと同じ = 金利が1bp上がったときのPVの変化)。区分ごとに値と棒の2列。

- **ASW(S:U)**: S `Sep. input` はボンド・スワップのうちASWとして分けて管理する量S。ボンド側とスワップ側の両方からそのまま取り除き
  (ボンドに `+S`、スワップに `−S` が載っている分を引く。2で割らない。2026-11-23、ユーザー指示)、ASWに足す。
  T `Held + sep.` = ASW held(J)+ S が分解のASWのリスク(2026-11-24、ユーザー指示)。ASW heldはもともとBond・Swapに
  入っていないので、Bond・Swapから引くのはSだけ。
- **Fwd nY1Y(V:W、X:Yは折りたたみ)**: その行のピラーの年限先から1年のFwd(5Yの行 → 5Y1Y、6Mの行 → 6M1Y、O/Nの行 → スポットの1Y)で取り除く
  リスク。値の列は入れたnY1Yのリスクそのもの。**スワップだけ**から引く。`PosForwardSpotDeltas`(`engine/position/forwards.py`)が、
  日中の取引と同じ規約・バンプ(標準のOIS、`risk.bucketed_deltas`、Nowと同じカーブ)で、ピラーごとのデルタの合計が入れたリスクになる
  想定元本(X列、百万円、Recが正)を決め、ピラーごとのデルタ(スポット換算、Y列)を全行で足して返す。スポットに直すと入れた
  リスクより大きく見える(5Y1Yに+1.0 → 6Yに大きくプラス、5Yに大きくマイナス、合計は+1.0)。12Yより先はカーブの補間の比率で
  近くのピラーに分かれる。
- **Custom 1・2(Z:AC・AD:AG)**: 任意のポジションとして取り出すリスク。BondとSwapに1列ずつ入れ、入れた量をそれぞれの側から引く
  (2026-11-24、ユーザー指示)。名前はZ2・AD2に入れる。
- **Near expiry(AH:AK、2026-12-14、ユーザーと決定)**: 満期が近いオプションの満期のデルタ(今ITMなら100%、OTMなら0。手入力ではない)。AH `Bond opt` =
  現物オプション + 国債先物オプション(ExpiryのBY)、AJ `Swaption`(ExpiryのBZ)。ガンマは0。下の「満期が近いオプション」。
- **Residual(AL:AQ)**: Bond = `Total Bond − S − Custom 1 Bond − Custom 2 Bond − Near Bond opt`、
  Swap = `Total Swap + S − Fwd spot − Custom 1 Swap − Custom 2 Swap − Near Swaption`、Total = BondとSwapの和(ASWは平行の動きでは効かないので入れない)。
  差し引きで出すので、分解の合計はいつもNow totalと一致する。
- 先の予定(ユーザー構想): Fwdの仕組みの見直し、カーブ・フライでの分解、それぞれのリスクをPCAで見る。

**列ごとのPL(39〜41行目、百万円)**: 全部を「引けから持っていた」扱いのPL(39行目)で出し、取引の分だけ、実際のPLとの差を
40行目に置く(2026-11-29、ユーザーと決定)。取引の実際のPL = 取引のリスク × 引けからのMove − 約定のレートと引けの差の分で、
後ろの分は約定の時点で決まる(相場が動いても2次の分しか変わらない)ため、1行に分けると上の行を全部「リスク × 引けからのMove」で揃えられる。

| 行 | Now total | Split |
|---|---|---|
| 39 `PL from close` | Position Bond = ピラーごとのPLのBond Delta + Gamma + Theta(BT・BU・BVの合計)+ 満期が近い現物・先物オプションのPL(AH39)、Position Swap = Swap Delta + Gamma(BR・BS)+ スワップションのベガのPL(CQ44)+ 満期が近いスワップションのPL(AJ39)、ASW held = BW。Trades Bond / Swap = Σ(取引のデルタ × Move + ½ × 取引のガンマ × Move²)。Total = Position + Trades、Q = Bond + Swap + ASW held | ASW = ASW heldのPL + Σ S ×(Bond move − Swap move)(S39がSの分、T39が合計)。Fwd = Σ スポット換算 × Swap move。Custom = Σ 入力 × Move(Bond は Bond move、Swap は Swap move)。Near expiry = 本源的価値の差 + 引けのセータ × 営業日数(Expiryの合計、下の「満期が近いオプション」)。Residual Bond = Total Bond のPL − Σ S × Bond move − Custom Bond − Near Bond opt、Residual Swap = Total Swap のPL + Σ S × Swap move − Fwd − Custom Swap − Near Swaption(満期が近いもの以外のガンマ・セータ・ベガは残差に入る) |
| 40 `Trade entry vs close` | Trades・Totalの列だけ。実際の取引のPL(PLのまとめのDoneのOIS・現物)− 39行目のTrades | 空欄(分解しない) |
| 41 `PL` | 39 + 40。Tradesの列が取引の実際のPL、Q41がPLのまとめのTotal(BS54)と一致 | — |

分解の39行目の合計(ASW・Fwd・Custom・Near expiry・Residual Total)はQ39と一致する。

### ASW held(Close BC、2026-11-23、ユーザーと決定)

- 会社のファイルのエキゾチックなASWのポジションのリスク。Raw_IRのdataset `CURVE.JPY.GOVT`(SetupのB23)の
  `delta_derivative_base`(B24)を百万円/bpで、テナー名でピラーに合わせる(OISと違い行は抜けがある)。`rate_base`はASWの水準(小数、0.0016 = 16bp)で、使わない。
- 符号はシートのデルタと同じで、正ならボンドが正・スワップが負のリスク(−7.77 = 現物を買ってスワップをPayするASWのロング)。
- ボンド・スワップ・ASW heldの3つが引けで持っているリスク(ユーザー指示)。ASW heldはCloseのBond・Swapには入れず、
  Close(BC)・Now totalのASW held(J)・分解のASW(T)・PL(BW)の別の列に置く。ガンマは入れない。
- チェック: SetupのD24:F24で「生シートの合計」と「表の合計」の差(Positionのピラーに無いテナーの行があると0にならない)。

### TIBORのDO spread(Close BE:BJ、2026-11-26・11-29、ユーザーと決定)

- TIBORのポジションはOISとの差分(DTIBOR − TONAのベーシス、DO spread)で管理する(ユーザー指示)。引け地点のデータなのでCloseの
  デルタの中(ASWとTotalの間)に、1M・3M・6MのDTIBORごとに会社のファイルのリスクを置く(2026-11-29、ユーザー指示)。
  Raw_IRのdataset `CURVE.JPY.DTIBOR.1M`・`.3M`・`.6M`(SetupのI22:I24、黄色)の、OISと同じリスクの列(SetupのB12
  `delta_derivative_base`)を百万円/bpで、テナー名(Company tenor)でピラーに合わせる(ASW heldと同じ引き方)。符号は会社のファイルのまま。
- CloseのTotal・Bond・Swap・Now total・分解には入れない(会社のデルタがDO spreadの1bpか、TIBORのレートの1bpかが未確認のため。
  下の「前提・未確認」)。ガンマは入れない。
- チェック: SetupのK22:M24で「生シートの合計」と「表の合計」の差(Positionのピラーに無いテナーの行があると0にならない)。
- 次の予定(PR②): DO spreadのMove(引けとライブ。列は折りたたみ)とPL。1年未満のテナーはMoveを補わない(ユーザー指示)。
  ライブはTraditionで取れる(アウトライト `JPSB6D{t}=TRDT`・`JPAM3D{t}=TRDT`・`JPAM1D{t}=TRDT`、スプレッド `JPYSB{n}DTO{t}S=TRDT`)。

### PL(BR:BY・BR42:BS55、2026-11-10、ユーザーと決定)

基準日の引けのリスクに今の動きを掛けた近似(百万円)。どれもシートの四則演算で、Shift+F9で動く。上段の太線の右に、
見出し`PL (approx. since base-date close, mn JPY)`・`PL Swap / Bond / Bond opt / ASW / Total`と太線で囲んで置く(上段の値の
計算には使わない。上段のCloseとMoveから計算する)。引けのポジションそのもののPLで、分解(Split)の付け替えはしない
(分解ごとのPLはSplitの39行目。2026-11-29)。満期が近いオプションは引けのリスクからの近似が効かないので、ピラーごとの列には入れず
(Closeから除いて計算する)、本源的価値とセータのPLをまとめの行に置く(2026-12-14)。

| 列 | 式(ピラーごと) |
|---|---|
| BR・BS `Swap Delta / Gamma` | 満期が近いものを除いた Close のデルタ Swap × Swap move、½ × 同じくガンマ Swap × Swap move² |
| BT・BU `Bond Delta / Gamma` | 満期が近いものを除いた Close のデルタ Bond(現物オプションを含む)× Bond move、½ × 同じくガンマ Bond × Bond move² |
| BV `Theta` | 現物オプションのセータ(1営業日、原資産のピラー。BondOptのBD)と先物オプションのセータ(I9のピラー)× 基準日からの営業日数(BS55、`PosBusinessDays`)。満期が近いものは入れない |
| BW `ASW Delta` | Close の ASW held ×(Bond move − Swap move)。ピラーのASWの動き = 現物の動き − スワップの動き |
| BX・BY | 合計と棒グラフ |

- **まとめ(BR42:BS54)**: 上の列の合計、スワップションのベガのPL(CQ44)、今日のDoneのOIS・現物(R列の行ごとのPLの合計)、満期が近い現物・先物オプションとスワップションのPL(AH39・AJ39)、合計。
- **今日の取引の行ごとのPL(R列)**: OISは`PosIntradayRisk`のPV(ライブのカーブ、約定の固定金利)。現物は
  `DV01 × m + ½ × ガンマ × m²`、m = 載せたピラーのBond move − Trade move(約定の複利 − 引けの複利)。What-ifの行にも出すが、
  まとめはDoneだけ。
- 今日の取引は引けのリスク(会社のファイル)に入っていないので、ピラーごとのPLの列には入れない(Now totalのTradesの列で見る)。

### ベガとベガのPL(CF:CQ、2026-11-09・11-10・11-13、ユーザーと決定)

- **格子**: 満期17本(1W・2W・1M・3M・6M・9M・1Y・2Y・3Y・4Y・5Y・7Y・10Y・15Y・20Y・25Y・30Y)× 原資産11本(6M・1Y・2Y・3Y・
  4Y・5Y・7Y・10Y・15Y・20Y・30Y)。**スワップション(会社の値)だけ**で、現物オプションのベガは入れない(2026-11-10、ユーザー指示。
  約定ごとのベガはBondOptシートに残す)。満期25Y・30Yはスワップションのボラが配信されていない(枠だけ。MoveとPLは空欄)。
  15Yx30Y・20Yx30Yは満期+原資産が40年を超えるので朝バッチ・フィードの格子に入れていない(同じく空欄)。
- **4〜20行目 Vega**: 会社のベガ(`PosVegaGrid`、DV4にスピル)÷ 10^6(百万円 / 暦日の年率のvol 1bp)から、満期が近い
  スワップションのベガ(SwaptionシートのAC4、同じ格子)を引いた値。会社の満期・原資産の表記を
  年数にし(D = 日/365、W = 7日/365、M = 月/12、Y = 年)、格子の点に年数で線形に分ける。点ちょうどならその点、1Wより短い
  満期は1Wに全部、原資産6Mより短い原資産は6Mに全部、最も長い点より先は最も長い点に全部(例 満期10D → 1Wと2Wに4:3、
  原資産6Y → 5Yと7Yに半分ずつ、原資産9M → 6Mと1Yに半分ずつ)。
  SetupのD22:F22で「生シートの合計」と「表の合計 + 外した分」の差を見る(表記を読めない行があると0にならない)。
- **24〜40行目 Vol move (bp)**: `ライブのvol × 掛け目(今日) − 基準日の引けのvol × 掛け目(基準日)`。どちらのvolも
  TraditionのATMストラドルのプレミアムから`engine/common/option/swaption/convert.py`で換算した営業日ベースのノーマルvol(ライブはフィードの
  σ√T(`"vol_stdev"`)を`SwaptionVolRows`がTime decayの日数で割った値、引けは朝バッチのDBの`vol_quotes`を`PosCloseVols`が σ√T に戻して
  Time decayの基準日の日数で割り直した値。Continuousならどちらも今までどおり)で、掛け目 √(営業日数/252) × √(365/暦日数)
  (`PosVolCalendarFactor`。営業日数・暦日数ともTime decayの数え方。Continuousの今日は今の時刻で満期日の15時までの残りを数える。
  `engine/common/option/term.py`)で**暦日ベース**に
  直してから差を取る。会社のベガが暦日の年率のvolで微分した値のため(2026-11-10、ユーザー指示)。1W・2Wの行は1Mの行の
  値を使う(市場のボラが無いので1Mを延ばす)。原資産6Mの列は同じ満期の1Yの値を使う(LSEGのどのブローカーにも原資産6Mの
  クオートが無い。2026-11-13に確認し、ユーザーと決定)。どちらかが空欄なら空欄、フィードが止まればエラー。上書きの列は作らない
  (セルごとの普通の数式なので、手で値に書き換えればPL・まとめたグリッドもその値で動く)。
- **46〜62行目 Vega PL**: `ベガ × Move`(百万円)。合計はCQ44で、PLのまとめに入る。
- **64行目〜・84行目〜 まとめたグリッド**: ベガとPLを、Setupの表(G26:K43、黄色=バケットの名前)のバケットごとに
  合計する。表は元と同じ17×11のマスで、バケットのまとまりを罫線で囲み、まとまりの右下のマスに合計を書く(他のマスは
  空欄。ユーザー指示、2026-11-09)。罫線と合計の位置はSetupの表から決める(罫線は条件付き書式。格子の何行目・何列目かは見出しのセルの位置から数えるので、行・列を挿入してもずれない)ので、区切りを変えても
  ついてくる。同じバケットは続けて並べる。初期値は満期 1W–6M / 9M–2Y / 3Y–5Y / 7Y–10Y / 15Y–30Y、原資産 6M–2Y / 3Y–5Y / 7Y–10Y / 15Y–30Y。
  Setupの表の並びはPositionのベガの表と同じにする。
- **色**: ベガ・PL・まとめたグリッドにヒートマップ(いちばん小さい値=赤、0=白、いちばん大きい値=青)。
  中の数字は黒(マイナスも赤にしない。2026-11-23、ユーザー指示)。
- 各表の右上に合計。CF1:CK1に現物オプション・先物オプションのセータの合計(百万円/日。満期が近いものは除く)。

### 単位(2026-11-04、ユーザー指示)

会社のファイルのデルタ・ガンマ・ベガは円。生シートは円のまま、Positionシートは百万円(10^6で割る。ベガは2026-11-09、ユーザー指示)。日中の取引のUDFは
百万円。デルタ・ガンマ・ベガの表示はカンマ区切りの小数1桁、マイナスは赤(2026-11-08、ユーザー指示。
日本語版Excelなので`NumberFormatLocal`で`[赤]`を使う)。ヒートマップを載せたベガの表だけは`#,##0.0;-#,##0.0`(黒)。

### 会社のファイルからの抽出(Setup)

- 列: Setupの列名(黄色)を生シートの1行目から`XMATCH`で探し、列番号を出す(見つからなければ`#N/A`)。
- 行: ピラーの表の「Company tenor」(会社のファイルのテナーの表記。12M → `1Y`・18M → `1.5Y`等。空欄=ファイルに無い
  ピラー)で、datasetとテナーの列が両方一致する行を`XMATCH`で引き、生シートの行番号(Raw row)を出す(無ければ
  `NOT FOUND`)。行の並び・行数には依存しない(2026-11-24、ユーザー指示。行の順番で読むと、会社のファイルで
  テナーが1つ増減しただけで後ろのピラーが全部ずれたため)。ASW held(Position BC)も同じ表記で引く。生シートは書き換えない。
- 見つからないチェック: Raw rowが`NOT FOUND`のピラーがあれば`n not found`(Setup!D7)。datasetにピラーの表に無い
  テナーの行があるときは、項目ごとの「生シートの合計」と「グリッドの合計」の差が0にならない(下)。
- 値: `INDEX(Raw_IR, 行番号, 列番号) / 10^6`。
- チェック: 項目ごとに「生シートの合計(datasetの全行)」と「グリッドの合計」の差を出す(ベガは
  グリッドに満期が近いスワップションの外した分を足し戻して比べる)。グリッドに入らない行
  (表に無いテナー、重複)があると差が0にならない。
- ベガ: datasetの行を`PosVegaGrid`で格子に振り分ける(上の「ベガとベガのPL」)。

## 現物オプション(BondOptシート、`engine/position/bond_options.py`、2026-11-10、ユーザーと決定)

会社のファイルに入っていないので、`Raw_BondOption`に貼った全約定から基準日の引けの値でグリークスを計算し、Positionの
CloseのBondのデルタ・ガンマ(引け地点のポジション)とセータ(PL)に足す。ベガは約定ごとの表示だけで、Positionのベガの格子には入れない(2026-11-10、ユーザー指示)。リアルタイムでは計算しない(F9で計算)。計算の部品はBondOption.xlsmと同じ
(`engine/common/option/bond/`。式は[bond_option.md](bond_option.md))。分担もBondOptionと同じで、中身のある計算は表UDF
(右の折りたたみのAH:AZにスピル)、表示の列はそれを参照し、符号・額面・単位の換算はシートの数式にする。

- **入力**: `Raw_BondOption`の列を見出しの名前で引く(SetupのH10:J18)。Bond = `JGBCode`、Type = `OptionType`(CALL/PUT)、
  Side = `BuySell`(B/S)、Expiry = `ExerciseDate`、Settle = `EffectiveDate`(行使後の受渡日)、Strike(clean単価)、
  Notional(円、表示は百万円)。行使日が基準日以前の約定は計算しない(Messageに`Expired`)。200行まで。
- **満期が近い行(AG `Near expiry`)**: 行使日が取引日以後でSetupのJ4(`ExpiryCutoff`)以前の行に`Near`、取引日より前の行に`Expired`(計算に使わない)。Nearの行のグリークスは計算するが、
  ピラーへの分解(BB3)と合計(AA3:AE3 `Total ex near`)には入れず、Expiryシートを通してPositionに渡す(下の「満期が近いオプション」)。
- **行ごとのピラー・dP(`PosBondOptPillars`、BF5にスピル)**: 原資産の銘柄を載せるピラーと、額面100円あたりの複利1bpの
  単価の変化 dP・2階 d2P(ピラーへの分解と同じ値)。Expiryシートで使う。
- **市場(`PosBondOptMarket`)**: 取引日 = 基準日。利率・償還日はDBの銘柄情報、スポット単価は基準日の引けの単利(DB)から
  F1(起点 = 基準日のT+1)、先渡はSetupのレポ(J7。空欄なら基準日のO/Nの引けになる。上の「ブックの構成」)でF6、MD・DDはF7・F8。ボラは基準日のDBのスワップションのvolから
  BondOptionと同じ補間 × Vol ratio(窓はSetupの`HV window`)。T = 営業日数/252。T・補間の満期の軸・DBのvolはTime decayの数え方(上の「B8 Time decay」)。
- **グリークス(`PosBondOptGreeks`)**: Black式(割引なし)のプレミアム・デルタ・ガンマ・ベガ(価格ボラ1%あたり)・
  セータ(1営業日、先渡・ボラはそのまま)。額面100円あたり。
- **ポジション(シートの数式、百万円)**: PV = 符号 × プレミアム/100 × 額面、デルタ換算の額面 = 符号 × デルタ × 額面、
  価格のガンマ = 符号 × ガンマ × 額面、ベガ(スワップションのvol 1bpあたり)= 符号 × ベガ × MD/100 × Vol ratio × 額面/100、
  セータ = 符号 × セータ/100 × 額面。符号はBuy = +1、Sell = −1。
- **ピラーへの分解(`PosBondRiskGrid`、BB3にスピル [Delta, Gamma, Theta]、行はPositionと同じ)**: 原資産の現物の修正デュレーション・
  コンベクシティ(下の「現物」、基準日の引けの単利から)にチェーンルールで写す。デルタ = E × dP / 100、
  ガンマ = (G × dP² + E × d2P) / 100(E = デルタ換算の額面、G = 価格のガンマ、dP・d2P = 額面100円あたりの複利1bpの
  単価の変化とその2階)。銘柄の満期が入る区間の長いほうのピラーに全部載せる。先渡と現物の単価の比
  (1 + レポ × 期間)は1とみなす。
- **セータ**: デルタと同じく原資産の銘柄のピラーに載せる(百万円/営業日。PositionのPLのTheta列)。
- Vol ratioのHVの窓に足りる引け値の履歴が無い銘柄も、リスクから抜かない(2026-11-23、ユーザー決定。`hv.py`)。日次変化が
  5個以上あればある分で計算し、5個未満なら比を1(スワップションのボラのまま)にする。どちらもMessageに警告
  (`HV 12d (< window 20)`・`… → Vol ratio 1`)が出る。朝バッチを流せば`settings.toml`の開始日からの過去分が揃う。

## 国債先物オプション(FutOptシート、`engine/position/futures_options.py`、2026-11-23、ユーザーと決定)

会社のファイルの`Raw_JGB`に、現物と同じ表で長期国債先物オプションの残が入る(Holding Type `OPT+`/`OPT-`、Name
`債先2612C127.50` = 2026年12月限の先物のコール、ストライク127.50)。デルタ・ガンマは入っていないので、基準日の引けの値で
計算し、PositionのCloseのBond(デルタ・ガンマ)とPLのセータに足す。JGBシートはこの行を現物として読まない。

- **入力**: Raw_JGBの列を見出しの名前で引く(SetupのL10:N17)。Holding Typeが`OPT`で始まる行だけをFutOptのA6にFILTERで並べる
  (Name・Holding Type・枚数 = `Yesterday`・取引最終日 = `Maturity`・引けの評価値 = `Closing Mark Pr`)。枚数は符号つきで、
  1枚 = 先物の額面1億円(ユーザー確認)。0枚の行も並ぶ(リスクは0)。
- **計算(`PosFutOptRisk`)**: 先物の価格 = DBの基準日の清算値(`fut_settles`)、T = 取引最終日までの営業日数/252(Time decayの数え方)、
  ボラ = 会社の評価値を再現するBlack式(割引なし)の価格ボラ、グリークスは現物オプションと同じ`pricer.black_greeks`。
  アメリカン型をヨーロピアンで近似する(ユーザー了承)。
- **金利のリスクへの換算**: 先物 ≈ CTDの単価 ÷ 交換係数(CF)とみなす。CTD = 基準日の受渡適格銘柄のうちネットベーシス最小
  (`engine/common/futures_ctd.py`、BondOptionのFutOptと共用。レポはSetupのJ7 = 現物オプションと同じ)。CTDの複利1bpあたりの単価の変化 dP・2階 d2P(現物と同じ
  `bonds.bond_risk`。基準日のスポット受渡起点。先物は持った日のCTDの現物とみなす、[decisions.md](decisions.md)の「国債先物のデュレーション」)で、シートで
  `CTD換算の額面 = 枚数 × 100 × デルタ / CF`、`デルタ = CTD換算の額面 × dP / 100`、
  `ガンマ = (枚数 × 100 × ガンマ / CF² × dP² + CTD換算の額面 × d2P) / 100`。セータ・ベガ・PV(百万円)= 枚数 × 額面100円あたりの値。
- **載せるピラー**: CTDの満期の区間ではなく、SetupのI9で決めた1つのピラー(初期値7Y)に全部載せる。ロールの近くで2つの
  限月があっても同じピラーにまとめる(ユーザー指示)。ベガは表示だけで、スワップションのベガの格子には入れない。
- **満期が近い行(AD `Near expiry`)**: 取引最終日が取引日以後でSetupのJ4以前の行に`Near`、取引日より前の行に`Expired`(計算に使わない)。合計(Y3:AC3 `Total ex near`。
  PositionのCloseのBondとPLのセータが読む)に入れず、Expiryシートを通してPositionに渡す。
- 今日の取引の表には先物オプションを入れられない(後回し、ユーザー了承)。

## 現物(`engine/position/bonds.py`、2026-11-10、ユーザーと決定)

会社のファイルの現物(`Raw_JGB`)・日中の現物の取引・現物オプションの原資産で共通。カーブはバンプしない。

- **デルタ・ガンマ**: 単利から利含み単価 P(スポット受渡 T+1)を出し、P に合う半年複利(切り捨てない)での修正デュレーション
  MD・コンベクシティ C から、額面100円あたり dP = −MD × P × 1bp、d2P = C × P × 1bp²。デルタ = dP × 額面/100、
  ガンマ = d2P × 額面/100(百万円/bp、百万円/bp²)。複利が1bp動いたときの単価の変化そのもの(実銘柄で一致を確認)。
  単価を掛けるのは、MDが価格の変化率で円にするには価格が要るため(額面だけだと単価の低い銘柄でずれる。JX68で約2倍)。
- **ピラー**: 按分しない。満期が入る区間の長いほうのピラーに全部載せる(残存2.6年 → 3Y)。ピラーの日付 = スワップの
  スポット日 + テナー(休日調整前)、ピラーの日付ちょうどならそのピラー。最も長いピラーより先は最も長いピラー。O/Nは使わない。
- **Move**: PositionのC列の手入力の`Bond move`(複利のbp、空欄ならMoveなし)を掛ける(JGBのリアルタイムが無いため。
  2026-11-10、ユーザー指示)。
- **ブック(JGBシート)**: A:Dに`Raw_JGB`の列(SetupのL10:N14の列名で引く。500行まで)、F5に`PosJgbRisk`の銘柄ごとの表、S3に`PosJgbGrid`のピラーごとの合計(行はPositionと同じ)。U:Xに会社のbond(Raw_IRの`delta_bond_base`・`gamma_bond_base`)と差。PositionのCloseのBond(AY・BL列)はS:Tに現物オプションと国債先物オプションを足した値なので、Now(Close + ガンマ × Move + 今日のDone)も計算した値で動く。SetupのE13・E15は会社のbondの「生シートの合計」と「グリッドの合計」の比較のまま(JGBシートのU38・V38)。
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
  (BondOptの約定ごとの `Delta face × dP / 100`、DZ列のdP。Closeに入れているのと同じ値。満期が近い行も入れ、Expiredは入れない)。
  国債先物オプションと今日の取引は載せない。
- **向きと長さ**: デルタがマイナス(ロング)なら下向き、プラス(ショート)なら上向き(ユーザー指示)。長さ = デルタ ÷ 全銘柄で一番大きい
  |デルタ| × B3 `Max arrow (bp)`(黄色、初期値40)。一番長い矢印のデルタはB4とグラフのタイトル(A6)に出る。
  矢印はグラフの誤差範囲(プラス側だけ、値はAM列の符号つきの%、矢じり付き)で描く(VBA・図形は使わない)。
- **カレントの補助線**: 年限ごとに回号が一番大きい銘柄(`Current`)の6点を、残存年数の順に点線の直線で結ぶ(ユーザー指示。
  上書きの入力欄は作らない)。DBの銘柄情報に新発が入っていないと1つ前の回号になる。
- **チェック**: B5 `Held, not on curve` = JGB・BondOptの銘柄のうちカーブに無いもの(矢印が出ない)の数。0より大きければ赤。
- 計算: JGB・BondOptの値を使うので、生シートを貼り直したらF9(Shift+F9は開いているシートだけ)。
  グラフ用の表は AI:AW(Years・デルタ・矢印の長さ・年限ごとの縦軸の値・カレントの点)。

## 日中の取引(`engine/position/intraday.py`)

- OIS: 標準のOIS(`trades.py`の規約)。Start空欄=スポット、Tenor/Endは`10Y`か満期日、SideはPay/Rec、Rate空欄=パー。
- 現物(Bond): 上の「現物」の修正デュレーション・コンベクシティ。SideはBuy/Sell(買い=ロング)、Rateは約定の
  単利(空欄=DBの引け値)。PLのために、載せたピラーと`Trade move`(約定の複利 − DBの引けの複利、bp)も返す。
- OISのデルタ: ピラーを1本ずつ+0.1bp動かしたPVの差を1bpあたりに(PricingSheetのRiskGridと同じ)。
- OISのガンマ: 同じピラーを±0.1bp動かした2階の中心差分(対角のガンマ、百万円/bp²)。
- 同じ取引の表とカーブなら、`PosIntradayRisk`と`PosIntradayGrid`は1回の計算結果を共有する(`_intraday_cache`)。

## UDF

| UDF | 中身 |
|---|---|
| `PosIntradayRisk` | 行ごとの [Rate, PV, DV01, Gamma, Pillar, Trade move, Message]。エラーの行はMessageに理由を出し、他の行は続ける |
| `PosIntradayGrid` | ピラーごとの [Delta Swap, Delta Bond, Gamma Swap, Gamma Bond]。statusでDone / What-if / Allを選ぶ |
| `PosForwardSpotDeltas` | Fwd nY1Yのリスクのピラーごとの [想定元本, スポット換算のデルタ](上の「デルタの分解」) |
| `PosCloseRates` | DBのその日の引け値(ピラーの並びの縦1列) |
| `PosCloseVols` | DBのその日のスワップションのvol(行=満期、列=原資産。無い点は空欄。Time decayの数え方に直す) |
| `SwaptionVolRows` | フィードの σ√T の行をTime decayの日数で割ったvolの行(フィードの`"vol"`と同じ形。BondOptionと共通、`engine/common/swaption_vol_udf.py`) |
| `PosVolCalendarFactor` | 満期ごとの暦日ベースへの掛け目(ライブは取引日、引けは基準日。Time decayの数え方。取引日が今日なら今の時刻で数えるのでvolatile) |
| `PosVegaGrid` | 会社のベガ(Raw_IRVOLの列)を格子に振り分けた合計(円) |
| `PosBusinessDays` | 基準日から取引日までの営業日数(セータのPL) |
| `PosBaseDate` | 基準日(取引日より前でDBにカーブがある直近の日付) |
| `ValuationDate` / `DbStamp` / `DataStatus` | Controlシートの取引日・DBの朝バッチの実行時刻・状態(全ブック共通。[udf.md](udf.md)の「評価日」) |
| `PosBondOptMarket` / `PosBondOptGreeks` | 現物オプションの行ごとの市場の値・グリークス(上の「現物オプション」) |
| `PosBondRiskGrid` | 現物オプションのピラーごとのデルタ・ガンマ・セータ |
| `PosFutOptRisk` | 国債先物オプションの行ごとの [Contract, Type, Strike, Futures, T, Vol (%), Premium, Delta, Gamma, Vega, Theta, CTD, CF, dP, d2P, Message](下の「国債先物オプション」) |
| `PosSwaptionRates` | スワップションの行ごとの [Fwd rate (%), Rec delta / mn, Message](原資産のフォワードスワップのパーレートと、想定元本1百万円の固定受けのデルタ。引けはBaseDate、今はTradeDate) |
| `PosSwaptionGrid` | 外すスワップションの会社のデルタ・ガンマを、フォワードスワップのピラー別デルタの形でピラーに分けた [Delta, Gamma] |
| `PosBondOptPillars` | 現物オプションの行ごとの [Pillar, dP, d2P](Expiryシートの満期のデルタ・距離)。省略可の`pillars`を渡すと、Pillarをその並びにまとめた名前にする |
| `PosSwaptionPillarDeltas` | スワップションの行ごとの、原資産のフォワードスワップの想定元本1百万円・固定受けのピラーごとのデルタ(見出し行 = ピラー、基準日のカーブ)。満期が近いものの行使されたときのデルタをピラーに分けるのに使う |
| `PosExpiryCutoff` | 満期が近いとして外す境目の日付 = 取引日の N 営業日後(0なら取引日) |
| `PosBusinessDaysTo` | 取引日から各日付までの営業日数(取引日 = 0) |
| `PosJgbRisk` / `PosJgbGrid` | Raw_JGBの行ごとの [Code, Coupon, Maturity, Yield, Compound, MD, Convexity, Pillar, Delta, Gamma, Message] / ピラーごとの [Delta, Gamma] |
| `PosJgbCurve` | 基準日の引けの全銘柄の [Code, Kind, Maturity, Years, Simple, Compound, Close date, Current](CurveMapのカーブの点。Currentは年限ごとに回号が一番大きい銘柄 = カレントの補助線。`engine/position/jgb_curve.py`。DBの基準日以前の最新の引けの日の銘柄だけ、複利・残存年数はスポット受渡(T+1)起点で現物のリスクと同じ) |

## 前提・未確認

- 会社のTIBOR(`CURVE.JPY.DTIBOR.*`)のデルタが、DO spread(OISを止めてTIBORだけ)の1bpか、TIBORのレートの1bp(OISの分も含む)か。
- 会社のガンマの定義(対角か、パラレルに1bp動いたときのピラーごとのデルタの変化か)・符号。こちらの日中の
  ガンマは対角。ピラーの間に満期があるスワップは、普通のOISでも対角のガンマが補間の非線形性で大きく出る
  (実DBの100億の22Yで20y −6.87、25y −6.69百万円/bp²。パラレルのガンマではない。2026-11-07の検証)。
- 会社のファイルの日中の取引の列は使わない(ユーザー確認)。
- Raw_JGBのInstrument IDの決まり・`Holding Type`の意味は見本1行からの推定。
  会社のbondのデルタ(Raw_IRの`delta_bond_base`)がデュレーション基準か、単価を掛けているか、どのテナーに載せているかも未照合。
- 会社のベガの単位(円 / 暦日の年率のvol 1bpを想定)と、満期・原資産の表記(見本は`3M`・`1Y`の形。1W・2Wは`1W`・`2W`を想定)。
- 引けのレート(DBの引け=ONIPE、15時の確定値)とライブ(ONI、Tradition)は系列が違う。相場が動かなくてもMoveが
  少し出る可能性がある(未測定)。
- 会社のスワップションのセータ(Raw_SwaptionのTheta)が1暦日か1営業日か(満期が近いもののPLで営業日数を掛けている)。
- 現物オプションのガンマ(チェーンルールの対角)が会社のガンマの定義と同じか。先渡と現物の単価の比(1 + レポ × 期間)を
  1とみなしてよいか(1か月で1.0003程度)。

## 満期が近いオプション(Expiryシート、2026-12-06・12-14、ユーザーと決定)

満期の直前のオプションは、ストライクをまたぐかどうかで結果がほぼ決まり(行使されれば額面分の現物・先物・スワップ、
されなければ0)、デルタ・ガンマは段差のようになって意味がない。そこで満期が近いものは、Closeには引けのデルタ・ガンマのまま入れ
(分解する前の合計)、Now・PLでは引けのリスクからの近似をやめて、Splitの`Near expiry`(AH:AK)で別に見る(2026-12-14、ユーザー指示)。
現物オプションと国債先物オプションはまとめて`Bond opt`、スワップションは`Swaption`。

- **範囲**: 満期(現物オプションは行使日、先物オプションは取引最終日)が取引日以後で、取引日の N 営業日後以前
  (SetupのI4 = N、黄色。0なら取引日に満期のものだけ。J4が境目の日付 `ExpiryCutoff` = `PosExpiryCutoff(TradeDate, N)`)。
  営業日で数える(ユーザー決定)。
- **満期を過ぎた行(`Expired`、2026-12-14、ユーザー指示)**: 満期が取引日より前の行は、Nearの列(BondOpt AG・FutOpt AD・
  Swaption P)に`Expired`と出し、計算に使わない(Close・Now・PL・Expiryのどれにも入れない)。オプションのポジションのファイルを
  貼り直し忘れて、満期を迎えたものが残っていても入らないようにするため。基準日以前のものは、もともと計算もしない
  (BondOptのMessage・FutOptのエラーも`Expired`)。スワップションは会社の値(Raw_IR)をそのまま使うので、Swapの合計からは引かない
  (基準日の引けのファイルなら、満期を過ぎたものは入っていない)。
- J4が日付でない(エラー・文字列)ときは、Nearの列(BondOpt AG・FutOpt AD・Swaption P)が`#N/A`になり、Closeの合計もエラーになる
  (数値と文字列の比較は常にTRUEなので、確かめないと全部Nearになって黙って外れる)。
- **デルタ**: `Delta (0/100%)`。脚はどれもコールかプットの1本なので、今の原資産(`Now`の列)でITMなら行使されたときの
  デルタ(100%)、OTMなら0(ストライクちょうどは0)。ストライクをまたぐと100%と0が入れ替わる(2026-12-15、ユーザー指示)。
  ストラドル等は脚ごとに判定するので、ITMの側の脚だけが100%で残る。ガンマは0。
  - ITMかOTMかは今の原資産で決める。現物・先物オプションは引け + Moveなのでライブが無くても出る。スワップションは今の
    フォワードスワップのレート(Swaption V列、TradeDateのライブのカーブ)を使うので、ライブが無いと満期が近い行のQ列が`#N/A`になる。
    `#N/A`はその行(SwaptionのQ列・Expiryの一覧)だけに出し、ピラーごとの表(AO3・ExpiryのBZ)にはその行を入れない(0で抜ける)。
    ピラーごとの表に`#N/A`を流すと、1行のせいでPositionのNow Swap・Total・Residual・PLの全ピラーが`#N/A`になるため
    (2026-12-16、ユーザー指示)。
- **PL**: `今の本源的価値 − 引けの本源的価値 + 引けのセータ × 基準日からの営業日数`(百万円)。ボラで評価し直さず、原資産を
  Moveの分だけずらした本源的価値の差を取り(満期が近いので時間価値はわずか)、時間価値の減少は引けのセータで追う
  (2026-12-14、ユーザーと決定)。満期の当日はセータ(引けで微分した値)が実際に消える時間価値より小さく出る
  (残り1営業日のATMで半分程度)が、補正しない。
- **Positionへの渡し方**: Expiryシートのピラーごとの表(BT:BZ、行はPositionと同じ)を、Positionが読むだけ。
  スワップションの列(BW・BX・BZ)はSwaptionのZ3・AO3のスピルを`N()`で読む(計算できなかったときは0。上と同じ理由で
  `#N/A`を全ピラーに広げない)。
  - Close(AY・BL・BA・BN): 現物・先物オプションの引けのデルタ・ガンマ(BU・BV)をBondに足す。Swapは会社の値そのまま
    (満期が近いスワップションも入っている)。
  - Now(H・I)・Nowのガンマ(AR・AT)・ピラーごとのPL(BR:BU): Closeから満期が近い分(BU:BX)を引き、Nowのデルタには
    満期のデルタ(BY・BZ)を足す。
  - Split(AH・AJ): 満期のデルタ(BY・BZ)。39行目にPL(ExpiryのU3 + AT3、BR3)。PLのまとめ(BR52・BR53)とNow totalの
    PositionのPL(H39・I39)にも入る。
- 外さないもの: 満期が近いスワップションのベガは、今までどおりベガの格子から外す(PLにボラの動きを入れないため)。
  セータのPL(BV)・Theta列には入れない(ExpiryのPLに入っている)。
- **Expiryシート**: 満期が近い約定を1行ずつ並べる(A6が現物オプション、Y6が先物オプション、AW6がスワップション。FILTERのスピル)。
  3行目が合計。

| 列 | 中身 |
|---|---|
| Expiry / Days (bd) | 満期日と、取引日からの営業日数(`PosBusinessDaysTo`、取引日 = 0) |
| Strike / Notional・Lots | ストライク(clean単価・先物の価格)と大きさ(額面百万円・枚数) |
| Fwd close・Futures close | 基準日の引けの原資産(現物は先渡のclean、先物は清算値) |
| Pillar / Bond move | 載せるピラー(現物は原資産の銘柄の区間、先物はSetupのI9)と、そのピラーのPositionのBond move |
| Dist. close / now (bp) | ストライクまでの距離を複利の利回りのbpで: 引け = (ストライク − 引けの原資産)÷ dP(先物は × CF)、今 = 引け − Bond move。マイナス = 金利がその分下がるとストライク |
| Now | 今の原資産(引け + dP × Bond move、先物は ÷ CF)でITMかOTMか |
| Delta (0/100%) | 今ITMなら、行使されたときに持つ現物・先物のデルタ(符号 × Call +1・Put −1 × 額面 × dP / 100、先物は × 100 / CF)。OTMなら0。PositionのNowとSplitが使う |
| Close delta / gamma / Theta | 基準日の引けのデルタ・ガンマ・セータ(Closeに入る値) |
| Intrinsic close / now / PL | 引けの原資産・今の原資産(上のNow)での本源的価値と、PL = 今 − 引け + セータ × 営業日数(PositionのBS55)。百万円 |

### スワップション(Swaptionシート、`engine/position/swaptions.py`、2026-12-06、ユーザーと決定)

- **入力**: `Raw_Swaption`(会社のファイル、全部のスワップション)の列を見出しの名前で引く(SetupのP10:R25、黄色)。ID・OptionType(P/R)・
  BuySell(B/S)・ExerciseDate・EffectiveDate・EndDate(原資産のスワップの開始日・終了日)・Strike(小数)・Lifetime・
  UnderlyingMaturity(満期・原資産の年数)・Notional・PV・Delta・Gamma・Theta・Vega(円)。200行まで。行使されるとスワップになる
  (ユーザー確認)。
- **会社の値の向き(ユーザー確認、実データの4本で確かめた)**: 売買の符号が掛かった約定のポジションの値で、デルタは
  Raw_IRと同じ向き(金利が1bp上がったときのPVの変化。Payerの買いがプラス)。ガンマは1bpあたりのデルタの変化で、売りは
  マイナス。深いITMでは原資産のスワップの凸性が出る(Payerの買い = 固定払いはマイナス、Payerの売りはプラス)。
  PVはまだ払っていないプレミアムを含むようで、深いOTMの買いでもマイナスになる(使わない。PLは本源的価値で出す)。
- **ピラーへの分け方**: 満期が近い行(P `Near`)の会社のデルタ・ガンマ(Z3)と、満期のデルタ(Q列 = 今ITMなら − 売買 ×
  Payer +1・Receiver −1 × 想定元本 × 固定受けの1百万円あたりのデルタ、OTMなら0、AO3。ガンマ0)を、原資産のフォワードスワップ(標準のOIS、
  基準日のカーブ)のピラーごとのデルタの形で分ける(`PosSwaptionGrid`。開始日のピラーに逆の符号、終了日のピラーに大きく載る)。
  行使されたときのデルタを分けたものは、原資産のスワップのピラーごとのデルタそのもの。会社のRaw_IRがスワップションの
  デルタをどう割り振ったかとは形が違いうるので、ピラーごとの残差に少し出る(合計は合う)。
  ベガはLifetime × UnderlyingMaturityで、会社のベガと同じ格子に振り分け(`PosVegaGrid`、AC4)、ベガの格子(CG4:CQ20)から
  引く(ベガのPLも一緒に外れる)。Setupのベガの合計の比較(E22)は、外した分を足し戻して生シートの合計と比べる。
- **Expiryの欄(AW6)**: ストライクと、フォワードスワップのパーレート(`PosSwaptionRates`、引け = BaseDate、今 = TradeDate)の差(bp)、
  ITM/OTM(PayerはFwd > Strike)、満期のデルタ(Q列)、会社のデルタ・ガンマ・セータ・ベガ、本源的価値(− 売買 ×
  max(Payer +1・Receiver −1 ×(Fwd − Strike), 0)× 想定元本 × 固定受けの1百万円あたりのデルタ。引けは引けのカーブの値、今はライブ)とPL。
  フィードが止まっている等でライブのカーブが無いときは、Fwd now・本源的価値・PLが`#N/A`になる(FILTERは空欄を0にするので、
  空欄を`NA()`にしてから並べる。0のまま黙ってPLに入れない)。
- 満期とストライクの位置・大きさを全部のオプションで見るシートは別に作る(ユーザー構想、roadmapの20)。
