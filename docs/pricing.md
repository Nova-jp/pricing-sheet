# プライシングシート(`PricingSheet.xlsm`、`engine/swap_pricing/`)

任意のコンベンションのJPY OIS(TONA)スワップの、パーレート・PV・デルタ・リスクの合算(RiskGrid)と、
ヒストリカルなレート推移(アウトライト・カーブ・フライ)、JGBのASW(ヒストリカル・プライサー)。
横断的な方針(UDFの分担・カーブ・評価日・ライブのレート)は[decisions.md](decisions.md)。

シート: `Main` / `pricing` / `HistChart` / `ASW` / `ASWPricer` / `_xlwings.conf`。ASW以外のフロントシートの1行目は
取得モードの欄([architecture.md](architecture.md)の「データフロー」)。

## コード

`PricingSheet.py`は`engine/swap_pricing/udf.py`の再エクスポートだけ。`udf.py`自体も薄い再エクスポート層で、
実体はシート(機能)ごとに分かれている。共有部分は`engine/common/udf_common.py`。

| ファイル | 役割 |
|---|---|
| `udf.py` | Excelから呼べるUDFの単一の窓口(`Ping`以外の実体は下のモジュール) |
| `pricing/udf.py` | Main/pricingシートのUDF: `PricingTable`(pricing表全体)/`FairRate`/`SwapPV`/`SwapDelta`/`SwapAnnuityDelta`/`NotionalForDelta`(1行用)/`RiskGrid`/`MarketInfo`。どれも下の部品を組み合わせるだけ |
| `pricing/row.py` | 1行分のセルの値→取引条件の型(`swap_terms`・`swap_params`)。start列のテナー・営業日数の読み替えもここ |
| `pricing/measures.py` | 列ごとの計算: `par`(想定元本1・固定金利なしの評価)/`fair_rate`/`pv`/`parallel_delta_mm`/`annuity_delta_mm`/`notional_for_delta`/`upfront`(リクーポン)。`par`の結果・PVを渡すと評価をやり直さない(PricingTableは1行3回の評価) |
| `pricing/table.py` | PricingTableの本体: 見出し名で列を探し、tenorかendが入っている行だけ計算し、行ごとのエラーをmessageに閉じ込める |
| `historical/pricer.py` | 保存済みの日次カーブから、任意コンベンションのヒストリカル・パーレート系列を計算(ブートストラップしない)。FIXED/ROLLING(下の「ヒストリカル」) |
| `historical/udf.py` | HistChartシートのUDF: `HistoricalRate`/`HistoricalRates`/`HedgeHistoricalRates` |
| `historical/hedge.py` | ヘッジの重ね表示用に、スポットのテナーごとのパーレートを指定した日付の並びで返す(`historical/pricer.py`と同じ経路、標準の規約) |
| `asw/udf.py` | ASWシートの`AswHistoricalRate`/`AswHistoricalRates`(DBの`asw_quotes`を読むだけ)、ASWPricerシートの`AswPricingTable`・`AswUnwindTable`・`AswCloseTable`・`AswInvoiceTable` |
| `asw/pricer.py` | ASWPricerの計算: 現物の単価・複利(スポット受渡T+1。発行日前の新発債は発行日。新発債の銘柄情報・引け値は`data/new_issues.toml`。`bond.compound_yield`)、複利1bpのBPV(`bond.dollar_duration`)、par-par ASW(`ql.AssetSwap`)。MMSは`pricing/measures.py`の`par` |
| `asw/table.py` | `AswPricingTable`の本体(pricing表と同じく見出し名で列を探し、bondが入っている行だけ、行ごとのエラーはmessageへ) |
| `asw/unwind.py` | `AswUnwindTable`の本体: 約定済みのMMSのアンワインドPV(pricing表のPVと同じ`measures.pv`) |
| `asw/close.py` | `AswCloseTable`の本体: 引け時点の複利とMMS(DBに保存した引け日のカーブ、ライブのレートに依存しない) |
| `asw/invoice.py` | `AswInvoiceTable`の本体: 上の欄の長期国債先物のインボイススプレッド(CTDの選択、先物インプライド複利・フォワードMMS、朝バッチのDBの引け)。定義は`engine/common/invoice_spread.py` |

テスト: `test_market_risk.py`(カーブの共有・デルタ・RiskGrid・評価日・startのテナー・HistChart)、`test_past_start.py`、
`test_imm.py`、`test_historical.py`、`test_hedge.py`、`test_asw.py`、`test_asw_pricer.py`。

## Controlシート(先頭)

全ブック共通の形([udf.md](udf.md)の「評価日」)。全UDFの評価日とHistChartの基準日は`TradeDate`を参照する。
- `AswCloseTable`はライブのレートを受けないので、朝バッチを流した後も評価日を入れ直すまで前の引けのまま残る。
  B6が`DB has newer data`で知らせる。
- 評価日が今日ならライブのレート、過去日ならヒストリカルDBのその日のレート(O/Nはその日のTONA実績)でカーブを組む。
  **過去日でもテナーはMainの採否フラグで選ぶ**(ユーザー選択。今日と過去日で同じグリッドになり比べやすい。DBの
  `historical_curve.toml`の選択とは異なることがある)。

## Mainシート

- B5: `=MarketInfo(TAKE($M$3#,,3), TradeDate)`(カーブの元データとテナー数)。
- A11:B54: カーブのテナー。A=Ticker(`live_feed.toml`の`"swap"`と同じ表記。O/N〜40Y、RD、M1〜M9)、
  B=**採否フラグ**(`1`/空欄=使う、`0`=使わない)。会合スワップ(RD・M1〜M9)は`0`(メインのカーブには使わず
  `curve.EXCLUDED_MEETING_TENORS`で`skipped_tenors`に計上。会合スワップの分析はSwapAnalysisのBOJシート)。
  フラグ0のテナーはカーブにもデルタのバンプにも入らない(RiskGridでは空欄)。
  フラグはブックごとの設定なのでフィードには持たせず、このブックではMainの1か所に置く(定数なので、Shift+F9で
  他のシートから参照しても問題ない)。
- 各シートのカーブ用の範囲(`=LET(q,ライブ#,t,Main!$A$11:$A$54,HSTACK(Main!$B$11:$B$54,t,INDEX(q,XMATCH(t,INDEX(q,,1)),{2,3,4})))`
  =採否/Ticker/値/起算日/満期日)がこの並びでライブのレートを引き当て、UDFには`TAKE(範囲#,,3)`を渡す。
  ライブのレート・カーブ用の範囲のセル: Main H3/M3、pricing AI4/AN4(LCH: BA4/BF4)、HistChart AJ3/AO3、ASWPricer AQ13/AV13(先物はAQ6)。

## ブローカーの切り替え(pricing!F1)

- **pricing!F1(定義名`Broker`、`Tradition`/`Totan`)で、ブック全体のライブのレートを一括で切り替える**(ユーザー指示。
  index列のような行ごとの選択にはしない)。定義名`LiveSwap`=`IF(Broker="Totan","swap_totan","swap")`、
  `LiveSwapLCH`=`IF(Broker="Totan","swap_lch_totan","swap_lch")`を、各シートの`LiveQuotes`/`LiveSnapshot`/`LiveInfo`の第1引数に渡す。
  UDFは変えない(四則演算・分岐はExcelに任せる)。カーブのキャッシュはレートの内容で見るので、切り替えれば引き直される。
- **東短はリアルタイムだけ**(ユーザー指示)。評価日が過去日のカーブ・HistChartのヒストリカル・ASWはBrokerに関係なくDB(Tradition)を使う。
- SwapAnalysis・BondOption・PositionSheetは切り替えない(`"swap"`のまま)。ブック同士を参照させない。
- 手動計算なので、切り替えた後はシートごとにShift+F9(B1のLive/Fixedと同じ)。B1が`Fixed`のシートは、そのブローカーで最後に
  Liveで読んだ値を返し、一度も読んでいなければエラーになる(黙って他のブローカーの値を使わない)。
- 東短に21Mは無い(Mainの`MarketInfo`に「値なし・未使用: 21m」と出る)。BID/ASKの幅は常に1bpで、使うのはミッド。

## pricingシート

列A-Y: `Client / risk_flag / remarks / notional / delta(target) / adj_notional / start / tenor / end / fix rate /
fix freq / fix dcf / index / float freq / roll conv / target fixrate / spred / fly / pay/rec / PV / delta(bump) /
delta(annuity) / traded rate / coupon / upfront`。Z列はmessage(その行を計算できなかった理由)。1行目は取得モード、2行目はシート見出し、3行目が表の見出し、
取引は4〜103行目の100行。入力セル(A〜E・G〜O・S・W・X列)は薄黄色。A列はClient(カウンターパーティーの名前、自由記入。BondOptionのOption!Aと同じ。UDFには渡さない)。spred・flyは1行上/下のtarget fixrateのExcel数式。
- **表示形式(ユーザー指示)**: レートの入力(fix rate・traded rate・coupon)は`0.000"%"`(値は%の単位のままで、パーセント形式にすると100倍で表示されるため文字の%を付ける)。日付はブック全体で`yyyy/mm/dd`(Controlの評価日、start/end、各シートのライブのレート・カーブ用の範囲のStart/End、HistChart・ASW・ASWPricerの日付)。「Updated」(D1)の時刻は`m/d hh:mm:ss`のまま。
float dcfの列は持たない(TONAの変動脚の日数計算はQuantLibが指標`ql.Tonar`に固定し、入力しても使われない)。

- **表全体を1回のUDF`PricingTable`で計算する**。行ごとのUDFを並べると再計算がUDFのセル数で決まり、Liveでは
  Shift+F9のたびに約120セル(約20秒)かかっていた。Python側は100行で約1.3秒。
  - 出力の列(F・P・T・U・V・Y・Z)は入力の列の間にあるので、右の計算領域AT3
    `=PricingTable(HSTACK($B$3:$E$103,$G$3:$O$103,$S$3:$S$103,$W$3:$X$103),TAKE($AN$4#,,3),評価日,TAKE($BF$4#,,3))`
    (AT:AZ。upfrontはmessageの後ろの7列目)にスピルさせ、左の列は`=AT4`のように参照するだけ(ユーザーの案)。入力の列だけを`HSTACK`で渡す
    (出力の列を含む範囲を渡すと循環参照。`CHOOSECOLS`で除いても範囲全体を参照するので循環する)。列は見出し名で探す。
  - **計算はtenorかendが入っている行だけ**。flag列は持たない(表全体が1回のUDFなので、行を絞ってもUDFの呼び出し
    (1回約170ms)は減らず、省けるのは1行約13msのPython側の計算だけ。BondOptionと同じく入力のある行を計算する。ユーザー判断)。
    PV・delta系はnotionalのある行、adj_notionalはdelta(target)のある行だけ。
  - 1行用のUDF(`FairRate`等)も同じ部品の組み合わせとして残す(HistChartのヘッジの縮尺が`SwapAnnuityDelta`を使う)。
  - レート系とデルタ系にUDFを分けない(手動計算では全部が終わってから表示されるので、呼び出しが増えるだけ。ユーザー了承)。
- **delta(annuity)・adj_notionalはアニュイティ(想定元本1あたり、正)にnotionalを掛けて出す**。delta(bump)・RiskGridは
  カーブのバンプ。フォワード物では両者が一致しない(どちらに揃えるかは[roadmap.md](roadmap.md)の15)。
- **index列(M、`JSCC`/`LCH`、空欄=JSCC)で行ごとにカーブを選ぶ**(ユーザー指示)。`LCH`の行はTraditionのLCHの
  アウトライト`JPY{テナー}OISL=TRDT`(フィードの`"swap_lch"`、BA4→BF4。Brokerが東短なら`"swap_lch_totan"`)で引いたカーブで計算する。
  - LCHもJSCCも変動側は同じTONAで規約も同じなので、違うのは元のレートだけ。指標・スワップの組み方・デルタの計算は
    そのまま使い、同じ`bootstrap_curve`でもう1本引く(指標を引数に取る一般化はしない)。ベーシス(`JPYTOLJ{テナー}S=TKFX`)から
    足し算で作る案もあったが、アウトライトが取れるのでそれを使う(ユーザーの希望)。
  - **ライブ(評価日が今日)だけ**。LCHのレートの履歴が無いので、過去の評価日でLCHの行を選ぶとその行をエラーにする
    (JSCCのDBのレートで黙って代用しない)。ヒストリカルは[roadmap.md](roadmap.md)の2。
  - 1行用のUDFは渡された範囲のカーブで計算するので、過去の評価日ではDBのJSCCのレートになる(シートではPricingTableを使う)。
- **start/endの入力**:
  - 日付、IMMコード(H/M/U/Z+2桁年、例 `M27`。第3水曜)。
  - startだけ、テナー(`10y`): 評価日のスポット日+tenor(休日調整前)を起算日にする(`10y`+tenor`20y`で10y20y)。
    `ql.MakeOIS`のフォワードスタート(`spotDate + forwardStart`)と同じ扱いにして、QuantLibの標準と食い違わないようにするため。
  - startだけ、営業日数(`2bd`・`10bd`): 評価日(休日なら翌営業日)からN営業日後(`ql.Japan`)。スポット日と同じ数え方なので
    `2bd`は常にスポット日と一致する。テナーの`2d`(暦日)とは別。
- **roll conv列(O)の既定は数式**で、startとendが両方IMMコードなら`IMM`、それ以外は`STD`。UDFは値にそのまま従う
  (UDF側で自動判定すると、STDで計算したいときに選べなくなる)。startだけIMMコード+tenorのとき、満期をIMM日へ寄せない
  (ユーザー判断)。上書きを戻すときは上下の行から数式をコピーする。
- **リスクの合算`RiskGrid`(AB3)**: `=RiskGrid(pricing!$B$3:$S$103, TAKE($AN$4#,,3), 評価日, TAKE($BF$4#,,3))`が、risk_flag=1の
  全行のテナー別デルタ(1bpあたり、百万円)の合計をMainのテナーの並びでTicker/Deltaの2列にスピルする。AF3が全テナーの合計、
  AF4が参考としてdelta(bump)のrisk_flag=1の合計。数式の先頭に`@`を付けない(先頭の1セルしか出ない)。
  - 行ごとのグリッドはやめて全行の合算を1つのUDFで出す(ユーザー指示)。マクロではなくUDFなのは、入力が変わったときだけ
    再計算され古い値が残らないため。重さはカーブの共有で解決する(副作用が要るときに改めてマクロを検討する)。
  - LCHの行はLCHのカーブのテナーを動かし、同じTickerの行に足す(同じTONAのレートの感応度なので清算機関で分けない)。
  - バンプするのはカーブに実際に使っているテナーだけ(ユーザー指示)。
  - 計算時間(33テナー×100行で約9〜10秒)は[roadmap.md](roadmap.md)の4。
- **リクーポン(W:Y、約定後の処理)**: 約定レート(traded rate、%)で約定した取引をクーポン(coupon、%)で記帳するときの
  アップフロント(upfront、円)。表の右端に置く(ユーザー指示)。計算はtraded rateかcouponが入っている行だけで、
  notional・traded rate・couponの3つが要る(足りなければmessage)。規約・pay/rec・index(カーブ)はその行の列。
  - **upfront = 符号×notional×アニュイティ×(coupon − traded rate)**(PAY=+、REC=−)。固定脚のPVは固定金利に比例し
    変動脚はクーポンによらないので、QuantLibで「couponで組んだPV − traded rateで組んだPV」を出すのと厳密に一致する。
    アニュイティはparの評価(fixedLegBPS)をそのまま使い、評価は増えない(`measures.upfront`)。
  - **自分が受け取る側を+**(ユーザー判断)。PAYでcoupon < traded rateなら支払い(−)。
  - **受け渡しはスポット日(T+2)**(ユーザー判断)。評価日の価値をスポット日のDFで割る。フォワードスタートでもスポット日。
  - **約定レートは別の列**(ユーザー判断)。fix rate(J列)を流用しないので、PV・delta系の見え方は変わらない。
    カーブの水準はtraded rateに入っていて、今のカーブが効くのはアニュイティだけ(2次の影響)。約定日の翌日以降に出すときは
    評価日(`TradeDate`)を約定日にすると、その日のDBのカーブになる。
  - **端数は丸めない**(UDFは丸めない値を返す。丸めるならExcelの`ROUND`)。

## ヒストリカル(HistChartシートのUDF)

データは日次カーブDB。DBが無いとエラー。

- **任意のコンベンションのヒストリカルはFIXED/ROLLINGをmode引数で選ぶ**(ユーザー指示: 「同じ取引の過去の値」と
  「一定期間の推移」はどちらも要る)。入力の種類(日付・IMMコード・空欄・tenor・営業日数)に関係なく、まず基準日
  (通常は評価日)の取引の起算日・満期日の2つの日付に直す(空欄のstartは基準日のスポット日)。
  - FIXED: その2つの日付の取引を過去の各日で評価する。満期後の日付は系列から外す。
  - ROLLING: 基準日の取引の「スポット日→起算日」「起算日→満期日」の**営業日数**(`ql.Japan`、休日調整後の日付で数える)を
    保って、各過去日のスポット日へ平行移動する(ユーザー判断)。土日祝の並びでスワップの長さが変わり、それが変化に混ざると
    分析の支障になるため。暦日数は一定にならない(Z27→Z28で249営業日一定、暦日は371〜381日)ので、dcfで測る期間の長さと
    パーレートには日ごとの差が残る(1年物で最大約3%の期間差。暦日固定と比べたうえで営業日固定を選んだ)。
    start空欄+tenorの標準アウトライトも同じ扱いで、満期日が「スポット日+tenor」から数日ずれる日がある(ユーザー了承)。
  - **roll convがIMMの脚をROLLINGで計算するとエラー**(移動後の日付は第3水曜でなくなる。ユーザー指示)。
  - 過去日Dの計算にはD当日以降のTONA実績を渡さない(リアルタイムと同じ扱い)。
- **カーブ・フライは脚をまとめて計算する`HistoricalRates`(最大3脚)+Excelの四則演算**。日付ごとにカーブを1回だけ復元して
  全脚を評価する。期間内のDBの全日付を必ず返し、計算できない日は空欄にするので、脚・系列の間で日付が揃い突き合わせが要らない。
- `HistoricalRate(start, tenor, end, fix_freq, fix_dcf, float_freq, roll_conv, mode, 基準日, [from], [to])`は1本だけの確認用
  (Date/Rate/Start/Endの4列)。
- **基準日(`TradeDate`)より後の日付は返さない**(`HistoricalRate`・`HistoricalRates`・`HedgeHistoricalRates`。ASWシートと同じ
  `udf_common._history_range`)。終了日の空欄・基準日より後は基準日まで、開始日の空欄はDBの最初から。過去の評価日を入れると、
  その日に見えていた値になる([decisions.md](decisions.md)の「評価日」)。
- **最新日(今日)はDBの引け値ではなくライブのレートで計算する**(ユーザー指示)。`HistoricalRates`・`HedgeHistoricalRates`の
  最後の引数`real_time_range`にカーブ用の範囲を渡すと、基準日が今日で今日が営業日のとき、pricingと同じカーブで今日の行を加える。
  基準日=取引日のときは今の気配を見たいため。今日が休日なら加えない(直前の営業日と同じ値の点が増えるだけ)。日付軸(脚なしの呼び出し)
  にも同じ範囲を渡して並びを揃える。
- **昨日までの結果はUDFが覚え、今日の1行だけを毎回計算する**(ユーザー判断)。キーは引数・今日の日付・DB(パス・更新時刻・サイズ)で
  最大8件(覚えるのは数値だけで1MB未満)。Liveでレートが変わるたびの全期間の計算(約24秒)が約0.2秒になる。
  - 採らなかった案: 昨日までと今日を別のセルに分けてVSTACKでつなぐ。昨日までのセルをライブにつながらない場所に置く必要があり、
    日付が変わった・DBが変わったときに自動で再計算されず古い値が黙って残る。
  - 覚えている結果を使う呼び出しは評価日を切り替えないので、pricingのカーブを手放さない(`release_curves`は全期間を計算するときだけ)。
  - 系列の条件を変えたときの速さは[roadmap.md](roadmap.md)の7。

## HistChartシート

pricingシートの行を指定して、最大3系列(アウトライト/カーブ/フライ)のヒストリカルを1枚のグラフで比較する。

- 共通設定: B4=基準日(`=TradeDate`。必須で、空欄・未来日はエラー)、B5/B6=計算期間(B6の空欄は基準日まで)、B7=単位(カーブ/フライが1本でもあれば全系列bp、
  アウトライトだけなら%)、B8=倍率。**軸は1本**(系列ごとの第2軸の動的な切り替えにはVBAが要る)。
- 系列表(10〜12行): 表示(○/×)・行A/B/C(pricingのExcel行番号)・モード(系列ごと)・系列名。種類は行番号の数で決まる
  (1つ=アウトライト、2つ=カーブ`B−A`、3つ=フライ`2B−A−C`。pricingのspred/flyと同じ符号)。
- 脚の確認表(16〜24行): `LET(v,INDEX(pricing!列,行),IF(v="","",v))`(空セルをINDEXで参照すると0になるため)。
  表示×の系列は脚を空にし、UDFは計算しない。
- 計算領域(29行〜): 系列ごとに`=LET(r,HistoricalRates(脚3行×8列, モード, B4, B5, B6, TAKE($AR$3#,,3)),…SORTBY(…,-1))`。
  **新しい日付を上にする並べ替えはExcelの`SORTBY`**(ユーザー指示。UDFは昇順で返す)。P列が日付軸、Q〜S列が系列値
  (計算できない日は`#N/A`で線を出さない)。
- グラフ`HistChart_Chart`の系列は名前`HistChart_Date`/`HistChart_S1〜S3`(スピル行数に追随)。未使用の系列は凡例に空の項目が
  残る(VBAなしでは消せない)。

### ヘッジ(4本目の系列)

フローの取引をpricingで計算し、RiskGridを見てユーザーがヘッジ(スポットのアウトライト・カーブ・フライの組み合わせ)を決める。
そのヘッジの過去の値動きをフローのヒストリカルに重ね、ヘッジで消えていないリスクがどう動いたかを見る。

- **ヘッジの線は仮想金利`V(t) = Σ d_i × r_i(t)`**。d_iはテナーiのバンプデルタ(RiskGridと同じ定義の百万円/bp、手入力)、
  r_iはテナーiのスポット金利。ΔVはそのグリッドの一次の損益そのもので、組み合わせにレートの概念が無くても1本の線になる。
  一次近似で十分(100bp超動いた1年間でも完全ヘッジとの乖離は1〜2bp)。
- **フローの線は既存の`HistoricalRates`のまま**(フォワード・カーブ・フライには正確な定義がある。ユーザー判断)。
- **縮尺はフローのアニュイティデルタで割って合わせる**(ユーザー判断)。at-marketでは「バケットデルタ_i = アニュイティデルタ ×
  ∂(パーレート)/∂r_i」なので、アニュイティで割るとヘッジの1bpがフローのパーレートの1bpに対応する。バンプデルタで割ると
  フォワード物で縮尺がずれる(10y10yで完全ヘッジの最大の乖離がアニュイティ2.2bp/バンプ11.2bp)。
- **入力はフローと同じ符号(ヘッジで再現するリスク)**。符号付きのdelta(annuity)(PAY=+、REC=−)で割り、
  `H = 系列1(スタート日) + ΔV × 倍率 ÷ 縮尺`。実際に執行するヘッジ取引は逆の符号。
- **縮尺・水準は系列1に揃える**。縮尺の既定はアウトライト=行A、カーブ=行B、フライ=行Bの1/2のdelta(annuity)
  (DV01ニュートラルなら、カーブは脚1本分、フライは胴体R・両ウィング−R/2で損益=R/2×Δフライ)。系列1の行の取引条件・notional・
  pay/recから`SwapAnnuityDelta`で計算する(チャート用の行にはPV・delta系の数式が無いことがあるため。pay/rec空欄はPAY)。
  手で上書きできる。水準は系列1とヘッジの両方に値がある最も古い日で合わせる。
- **モードは選べる。既定は系列1のモード**。FIXEDのヘッジは基準日に取引したスポットのスワップを日付固定で評価する。
- **欠損日は穴埋めしない**。その日のカーブに使っていないテナー(DBの`used_tenors`)は空欄にし、入力したテナーのどれかが
  空欄の日は線を出さない。使えるのはスポットのテナー(1W〜40Y)だけ。
- 配置: AD4〜AE8が設定(表示・モード・縮尺・スタート日・状態のメッセージ)、AD9〜AJ43が縦のグリッド(Ticker・フロー
  (`pricing!$AB$3#`)・棒・ヘッジ入力AG10:AG42・棒・残差・棒、43行目が合計)。U30で0以外のテナーだけを`FILTER`して
  `HedgeHistoricalRates`を呼び、`BYROW`でΣを計算する。T30(名前`HistChart_H`)がグラフ用。残差の線の見せ方は未決定。
- **棒グラフ**: フロー・ヘッジ入力・残差の右隣の列(AF・AH・AJ。値を参照して数値は隠す)に条件付き書式のデータバー
  (2026-11-29、ユーザー指示。pricing・PositionSheetと同じ形)。軸はセルの中央、プラスは右へ青、マイナスは左へ赤。
  **3列で1つの書式にして縮尺を共通にする**(フローとヘッジの大きさ、残差の残り具合を見比べるため)。合計の行には付けない。

## ASWシート

JGB銘柄別のASWスプレッド(DBの`asw_quotes`、朝バッチがその日のカーブと引け値から計算した値。[decisions.md](decisions.md))のヒストリカルを、最大3系列で1枚のグラフに重ねる。

- **HistChartと同じ「脚A/B/C→アウトライト・カーブ・フライ」の構成**(ユーザー要望)で、pricingの行番号の代わりに銘柄を指定する。
  カーブ・フライの計算はExcelの数式で、UDFは各脚のASWだけを返す。
- **銘柄は「接頭辞+回号」(`JB380`)の手入力で、9桁のbond_codeへの読み替えはExcelの数式**(ユーザー判断)。bond_codeは
  「回号5桁+種別4桁」で、接頭辞→種別の対応表(H15:J24、JN=0042・JS=0045・JB=0067・JL=0069・JX=0068・JU=0054。行を足せる)を
  引く。文字列の加工と表引きだけなのでUDFにしない。満期年などで選べるようにするには銘柄マスタの取得が要る(要るようになったら相談)。
- **値は%単位、表示はbp(倍率100)**。スプレッドなのでアウトライトもbp。
- **PA/SAはシート全体で1つ**(B3)。系列ごとにすると、カーブ・フライで違うコンベンションの値を混ぜられてしまう。
- **ROLLING/FIXEDの区別もライブのレートの参照も無い**(銘柄ごとに日付→値が決まっているだけ。ASWは朝バッチの計算だけで、
  DBと同じく昨日の引けまで。期間はカーブと引け値のそろう日だけ)。
- **複数銘柄の日付は和集合で揃え、値の無い脚だけ空欄**(日付ごとに「ある銘柄だけ」に絞ると脚の対応がずれる)。
  系列ごとに日付が違うので、P列で3系列の日付の和集合(`SORT(UNIQUE(VSTACK(…)),,-1)`)を作り、Q〜S列で`XLOOKUP`する。
- **評価日(`TradeDate`)を末尾の引数で受け取り、評価日より後の日付は返さない**(終了日B5の空欄・評価日より後は評価日まで。
  開始日B4の空欄はDBの最初から)。DBを読むので、評価日を入れ直したときに読み直される(朝バッチの後に入れ直せば新しい日が入る。
  [decisions.md](decisions.md)の「評価日」)。
- DBは`historical_store.asw_quotes_for(bond_code, from, to)`で銘柄・期間を絞って読む(`bond_code`にインデックス。
  全銘柄×全日付で、全件読みは重い)。
- グラフ`ASW_Chart`の系列は名前`ASW_Date`/`ASW_S1〜S3`。

## ASWPricerシート

アセットスワップのプライサー。1行=1銘柄の表で、ASW = 現物の複利 − MMS を出す。

- **定義はNeonの`ASW_data`と同じ: ASW = 現物の複利 − MMS**(ユーザー指示)。書き込み元(ユーザーの別プロジェクトの
  `QuantLibHelper.calculate_mms`)を読んで規約を合わせた: MMSは起算日=スポット(T+2)、満期日=償還日(休日調整)、償還日から
  遡る日程(Backward)、固定側Act/365でPA/SA、変動側も同じ頻度。現物側はNeonではJSDAの平均値の複利だが、こちらはJSDAを
  取れないので、引け値(DB)の単利+スライド→単価→半年複利(うるう日除き/365、小数3桁切り捨て)。2026-09-25のDBで、PAとSAの差が
  Neonと0.01bpの範囲で一致した。
- **スワップの側はpricingのパーレートと同じ経路・同じカーブ**。規約は行ごとに選べる(ユーザー要望)。roll convに`BWD`
  (`ql.DateGeneration.Backward`)を追加した(STD/EOM/IMMはForwardで、MMSの支払日を利払日にそろえられない)。
- **ASW(bp)の引き算はシートの式**(W=(S−V)×100)。
- **par-par ASWは参考値**(ユーザー要望)。`ql.AssetSwap`(parAssetSwap=True)のfairSpread。TONAでは変動側の日程を渡す必要がある。
  `bond.schedule`(NullCalendar)のままだと受渡日が土曜になるので日本のカレンダーで組んだ債券を使う。起算日が評価日より前の行は
  計算しない(変動側の実績を登録しないため)。
- **delta→想定元本はpricing表と同じ`notional_for_delta`をMMSに適用**。スポット起算のMMSのPV・デルタは出さない(ユーザー判断。約定済みのMMSのPVは下のUnwind)。
- **約定したASWからMMSのレートとノーショナルを出す(Traded ASW、AF:AI)**。入力は現物のノーショナル(億円)と約定ASW(bp)、スライドは既存のC列。
  MMSのレート = 複利 − 約定ASW/100、MMSのノーショナル = 現物のノーショナル × hedge ratio(どちらもシートの式。UDFの入力範囲は変えない)。
  - 現物のリスクは**その銘柄の複利の修正デュレーション×利含み単価**(`bond bpv`、複利1bpあたり。カーブはバンプしない。ユーザー判断)。ASWを固定するとMMSの1bpは複利の1bpなので、
    ASWの定義(複利 − MMS)と整合する。単利の1bp・カーブの平行シフト+Zスプレッド固定は採らない。
  - スワップ側は`adj_notional`と同じアニュイティデルタ。`hedge ratio` = `bond bpv`に合うMMSの想定元本/現物の額面で、PAY/RECによらず正の数。
    向きはK列(現物を買うならPAY)。現物はT+1受渡時点の価値、スワップのアニュイティは評価日時点で、その差(1日分の割引)は無視する。端数は丸めない。
- **約定済みのMMSのアンワインドPV(Unwind、AJ:AN)**。入力はtrade start(約定当初の起算日)・traded MMS rate(約定時のMMSのレート、%)・
  notional override(億円)。そのMMSを評価日のカーブで評価したPV(円)を出す。
  - **計算はpricing表のPVと同じ`measures.pv`**(評価日時点の価値。起算日が過去なら評価日前日までのTONA実績をDBから使い、欠けていればエラー)。
    実際のアンワインドの受渡(T+2)までの割引は無視する(ユーザー了承)。
  - **満期日は償還日で、エンド日の入力は持たない**(ユーザー判断。MMSの定義と同じ)。規約・pay/recはその行のG〜K列。
  - **スワップの額面の既定はTraded ASWのswap notional(現物の額面×hedge ratio)、手で上書きできる**(ユーザー指示)。
    AM(swap notional used) = override があればその値、なければAI(シートの式)。hedge ratioは評価日のものなので、約定時の額面を使うなら上書きする。
  - **別のUDF`AswUnwindTable`にする**。額面の既定値が`AswPricingTable`の出力(hedge ratio)から来るので、同じUDFの入力にすると循環参照になる。
    入力は`HSTACK`でmaturity(`AswPricingTable`の出力のM列)・G:K・AJ:AMを渡し、列は見出し名で探す(末尾の単位「 (100M)」等は無視)。
  - 計算は約定の3つの入力がそろった行だけ。par-par ASWは出さない(ユーザー判断)。
- **引けのASW(Close)**。現物もスワップも引けの日にそろえたASWと、今のASWとの差を出す(ユーザー要望)。
  - 現物は評価日以前で直近の引け値の単利をそのまま使い(スライド・yield overrideは使わない)、**引け日のスポット受渡(T+1)**で
    単価・複利を出す。MMSは**引け日のスポット(T+2)**〜償還日で、規約はその行のG〜J列。Neonの`ASW_data`と同じく各日の受渡で計算する
    (今日の受渡のまま引けのカーブを当てると1日分のキャリーが混ざる)。過去日の評価日のAswPricingTable(スライドなし)と1e-5bp以内で一致する。
  - カーブは**朝バッチがDBに保存した引け日のカーブ**(`historical_store.load`、HistoricalRates等と同じ)。ライブのカーブのキャッシュ
    (`market.curve_set`、清算機関ごとに1組)には入れない(入れるとライブのカーブが追い出され、次のShift+F9で組み直しになる)。
  - **別のUDF`AswCloseTable`にし、ライブのレートの範囲を引数に取らない**(ユーザー判断)。AswPricingTableはvolatileの`LiveQuotes`に
    依存するのでShift+F9のたびに計算し直されるが、引けの値は銘柄・規約・評価日が変わったときだけ計算すればよい。入力は計算に使う列
    (bond・G:J)だけを`HSTACK`で渡す(slide等を入れると、それを変えるたびに計算し直される)。
  - 朝バッチでDBが新しい日になっても、評価日を入れ直すまでは前の引けのまま(ControlのB6が`DB has newer data`で知らせる)。
  - 引けのASW(bp) = (close compound yield − close swap rate)×100 と、今のASWとの差はシートの式。
- **配置はBondOptionのOptionシートにならう**(2026-11-15)。1〜4行目が取得モードと説明、5〜10行目がインボイススプレッドの欄(下)、
  11行目がブロック名の帯(灰色)、12行目が見出し、13〜62行目(50行)が1行1銘柄(枠の固定は12行目・B列まで)。入力は黄色。縦の太線はブロックの境目、横の細線は5行ごと。ブロックは Bond input(A:D)・MMS terms(E:K)・
  Bond (spot T+1)(L:S)・MMS / ASW(T:AA)・Close(AB:AE)・Traded ASW(AF:AI)・Unwind(AJ:AN)・Status(AO、3つのUDFのmessageを`TEXTJOIN`)。
  計算用(AQ:CA)は折りたたみ: AQ13ライブ・AV13カーブ・BB12`=AswPricingTable($B$12:$K$62,TAKE($AV$13#,,3),評価日)`・
  BU12`=AswUnwindTable(HSTACK(…),TAKE($AV$13#,,3),評価日)`・BY12`=AswCloseTable(HSTACK($B$12:$B$62,$G$12:$J$62),評価日)`。計算するのはbondが入っている行だけ(pricing表と同じく
  flag列は持たない。A列は見出しだけ)。
  ASW(bp)の引き算はW列、引けのASW・差はAD・AE列の式。
- **インボイススプレッド(上の欄、`AswInvoiceTable`)**。長期国債先物の期近・期先のインボイススプレッドをリアルタイムで見る
  (ユーザー指示 2026-11-29「ASWPricerの上に場所を取って」)。定義(CTDの先物インプライド複利 − フォワードMMS)と理由は
  [analysis.md](analysis.md)の「長期国債先物のインボイススプレッド」、ヒストリカルはSwapAnalysisのFutInvoiceシート。
  - 1行 = 1限月。contractは`C1`・`C2`(評価日の期近・期先。取引最終日の翌日に次の限月)か`2026-12`。
  - 先物の価格はフィードの`"fut"`(`JGBc1`・`JGBc2`のBID・ASK・CF_LAST・受渡日)をシートの式で引き、ミッド(片側なら約定)を渡す。
    price overrideがあればその値。フィードの受渡日が限月の受渡日と違えばmessageでエラー(LSEGのcNが思っている限月か確かめる)。
  - CTDは受渡適格銘柄の評価日以前で直近の引け値(DB、昨日まで)・レポ(repo override、空欄は直近のTONA実績)・今の先物価格で
    ネットベーシス最小の銘柄。ctd overrideで銘柄を指定できる(受渡適格でなければエラー)。
  - MMSはPA/SAの両方を出す。カーブはASW表と同じ(`TAKE($AT$13#,,3)`)。引け(close)は朝バッチのDB(`fut_invoice`)の評価日以前で
    直近のその限月の値(CTDもその日のもの)。インボイススプレッド・引けとの差(bp)はシートの式。
  - 配置: 5行目が帯、6行目が見出し、7・8行目がC1・C2(A列のcontract・F列のprice override・H:I列のctd/repo overrideが黄色の入力)、
    9行目が説明。B:Eはフィードの行(AQ6`=IF($B$1="Fixed",LiveSnapshot("fut"),LiveQuotes("fut"))`)をcontractで引いた値、Gが使う先物価格。
    BB6`=AswInvoiceTable(HSTACK($A$6:$A$8,$G$6:$G$8,$E$6:$E$8,$H$6:$I$8),TAKE($AV$13#,,3),評価日)`(BB:BY)の値をJ:AE列に並べ、
    スプレッド(Q:R)・引けのスプレッド(V:W)・前日比(X:Y)・ref rateの引けからの差(AB)・ネットベーシスの銭(AC)はシートの式。リファレンスはZ:AB(下の「リファレンス」)。
- **リファレンス(ref tenor・ref rate)**。ASW・インボイススプレッドが何年のスワップに対してかの目安として、償還日に一番近い年限の
  スポットのスワップとそのレートを並べる(ユーザー指示 2026-12-04)。銘柄の表はMMS / ASWのZ:AA(その銘柄の償還日)、
  インボイススプレッドの欄はZ:AA(CTDの償還日。フォワードではなく今のスポット)。本体は`engine/common/reference_rate.py`で、
  `AswPricingTable`・`AswInvoiceTable`の出力の列(message の前)。
  - 候補は**カーブに使っているテナー(Mainの採否フラグ≠0)のうち1Y以上**(12M/24M/36Mは1Y/2Y/3Yと表示、15M・18M・21Mも含む)。
    O/N・週物・1年未満の月物・会合スワップは使わない(ユーザー判断)。
  - 各テナーの満期日 = スポット日 + 期間(日本のカレンダー、Modified Following)で、**償還日との日数の差が一番小さい**テナー。
    同じ差なら短いほう。
  - レートはカーブに使ったクォートそのもの(ライブのレート、過去の評価日ならDBのその日のレート)。カーブから引き直さない。
  - **インボイススプレッドの欄だけ、ref rateの前日引けからの差(ref chg (bp)、AB)を並べる**(ユーザー指示 2026-12-20)。
    引けは同じテナー(今のref tenorのまま、引けの日に選び直さない)の、評価日以前で直近のDBの生レート(`quotes`、朝バッチの引け)で、
    `AswInvoiceTable`の出力の`ref close`(BX)。差 = (ref rate − ref close)×100 はシートの式。ライブのレートと引け(ONIPE)は
    配信元が違うことがあり、その差も含む。過去の評価日ではその日のDBのレートどうしなので0になる(引けの他の列と同じく評価日以前で直近)。
