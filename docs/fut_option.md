# 国債先物オプション(`FutOption.xlsm`、`engine/fut_option/`)

長期国債先物オプション(大阪取引所)の板(気配・価格ボラ・bp vol)と、約定のグリークス・デルタヘッジの枚数を見るブック。
FutOptシート1枚と、Control・Holidaysのシート。UDFは`engine/fut_option/`(`FutOption.py`は再エクスポートだけ)で、
`common/`だけに依存する。

**別のブック・自動計算(ユーザー決定 2026-12-14)**: 板はLiveScreen.xlsm(自動計算)→ BondOption.xlsm(手動計算、PR #126)と
移ってきたが、先物オプションは自動計算で見たい・BondOptionの手動計算と混ぜたくないので、専用のブックに分けた。
LiveScreenと同じく**別のExcelのインスタンス**(`excel.exe /x`)で開き、計算方法を**自動**にする(計算方法はExcelの
プロセスごとなので、手動計算のブックに影響しない。ブックの名前が違うのでUDFサーバも別のプロセス)。気配は`RtGet`で直接読み、
値が届くたびに再計算される。
- **再計算を軽くする作り(ユーザー決定 2026-12-15)**: 自動計算では、気配か先物が動くたびに(Excelの`RtGet`の反映は約2秒ごと)
  再計算が走る。重さは主に (1) Excel⇔Pythonの往復の回数(UDFのセル1つごとに1往復、順番に処理される。Python側の計算は
  1回1ms未満)と (2) 再計算される`RtGet`のセルの数で決まる。
  - 気配・先物・時刻で変わる計算は、板1つにつき`FutOptBoard`1回、約定の3行は`FutOptTradeRisk`1回にまとめる(volatile)。
    1回の再計算の往復は4回(それまでは価格ボラ・残りの営業日数・DD・グリークスが別々のUDFで約30〜40回)。限月・CTD・レポの
    UDFは日中に変わらないので別のまま。約定(`FutOptTrades`)は出来高が変わったときだけ計算される。
  - **ストライクの範囲は先物に連動させない**: 中心が先物で動くと、先物が動くたびに ATM → ストライク → RIC → 板の`RtGet`
    全部(表1つで約630セル)と下流のUDFが計算し直される(値が変わらなくてもExcelは下流を全部計算する)。
約定の読み出し(下の「約定時刻・約定時のbp vol」)が重いときは、ControlのTrade ticksをOffにする。

**残存期間の数え方**(ControlのB9 **Time decay**、名前`TimeDecay`。ユーザー決定 2026-12-17): `Continuous`(既定)=
取引最終日の15時までの営業日数を今の時刻で数える(日中も減る)/ `Daily` = 今日の翌営業日から取引最終日までの営業日数(
取引最終日の前営業日は1・当日は0、時刻は見ず営業日の0時に1日減る)。残りが0(Dailyの取引最終日の当日、Continuousの15時)は
時間価値なしとしてエラーにせず、板と約定の価格ボラは空欄(逆算できない)、約定のグリークスは本源的価値のもの(デルタはITMなら±1・
OTMなら0、ガンマ・ベガ・セータは0。Messageに`Expiry day`)、Bus days・DD等はそのまま出す。年率はどちらも252。板の価格ボラ・Bus days、約定のグリークス、約定時のボラ
(`FutOptBoard`・`FutOptTradeRisk`・`FutOptTrades`)が全てこれで数える(数え方は`engine/common/option/term.py`、
[decisions.md](decisions.md)の「満期までの残り」)。このブックの中ではプレミアム→ボラ→グリークスが同じTで閉じているので、
ほかのブックとモードが違ってもよい。

## 板(FutOptシートの10行目〜)

同じ形の表を3つ横に並べる(A:U・W:AQ・AS:BM、既定は1月限・2月限・3月限)。本体は`engine/fut_option/board.py`。

- **気配はLSEGのアドインの`RtGet`で直接読む**(ユーザー決定)。フィード(`LiveQuotes`)は決まったRICしか購読せず、RICが
  限月・中心のストライクで変わるこの板には合わない(読む対象を動的に変えるのは複雑)。先物の気配も`RtGet`。
- **ストライクは中心の上下15本ずつ(0.25刻み、31行)**(ユーザー指示 2026-12-06、それまでは10本ずつ)。中心は Center strike
  (黄色)、**空欄なら前日の清算値(CTDの基準日の Settle、日中は動かない)を0.25に丸めた値**(ユーザー決定 2026-12-15。
  先物で動くとややこしく、再計算も重い)。ATMの行の色・ATM bp vol は今の先物の ATM strike で決める(下流に`RtGet`が無い)。
- **限月の表記**: `Option code` = `JB` + 限月の月コード(F G H J K M N Q U V X Z = 1〜12月)+ 年の下1桁(例 `JBF7` =
  2027年1月限)。表の見出しに`JBF7C (Call)`・`JBF7P (Put)`と限月(Jan 27)、上に取引最終日を出す。
- **気配とbp volを組にして見る**(ユーザー指示 2026-12-05): コール・プットそれぞれ Bid と Ask を枠で区切った組にし、
  **BidとAskの境目から外へ bp vol → プレミアム → サイズ**の左右対称に並べる(Ask size・Ask・bp Ask │ bp Bid・Bid・Bid size。
  ユーザー指示 2026-12-15。Askを左・Bidを右にしたのはユーザー指示 2026-12-22)。価格ボラ(%/年)は計算の途中の値として右の折りたたむ列に置く。
- **bp volの列ごとのヒートマップ**(3色のカラースケール、赤 = 高い・白 = 中央値・青 = 低い): スキューと、どこに良い
  Bid(赤)・Offer(青)が出ているかを見る。4列(コール・プットのbp Bid・bp Ask)は別々に色を付ける。
- **今日の最後の約定(Last trade today)**: 表の両端に4列、気配の側から Last・bp Last・Futures・Time(コールは左端、プットは
  右端で左右対称。ユーザー指示 2026-12-15)。今日約定していない行は空欄(前の日の`CF_LAST`は出さない)。中身は下の
  「約定時刻・約定時のbp vol」。出来高`ACVOL_1`と建玉`OPINT_1`は折りたたむ列(オプションの清算値・LSEGのボラ`IMP_VOLT`は
  やめた。LSEGのボラは暦日ベースの期間で、自前の価格ボラとの差は期間の取り方だけのため)。
- **価格ボラ**(`FutOptBoard`): Black式(割引なし)の%/年。PositionSheetの国債先物オプションと同じ定義
  (`pricer.implied_price_vol`。アメリカン型をヨーロピアンで近似)。F = 上部の Futures used(先物の最後の出合い`CF_LAST`、Futures overrideに入れればその値)、
  T = 取引最終日までの残りの営業日数(Time decayで数える)/ 252。気配が無い・本質的価値以下のセルは空欄。
- **bp vol(bp/営業日)= 価格ボラ × Fwd clean / DD / √252**(シートの式)。先物 ≈ CTDの先渡clean ÷ CFとみなし、
  先物の価格の動き(clean)をCTDの利回りの動きに直す。
  - CTD(`FutOptCtd`): 取引日より前で直近の清算値の日(基準日)の、受渡適格銘柄のうちネットベーシス最小(PositionSheetと同じ、
    `engine/common/futures_ctd.py`)。日中は固定。
  - レポ(CTDの選択にだけ使う): TONA実績の段の推定(`FutOptRepo`、FutBasisシートの自動の段と同じ作り方)。手入力の
    Override(O20)があればそちら(O21の式)。3つの表で共通。
  - Fwd clean = F × CF、受渡日の経過利子 = `JGB_AI(利率, 先物の受渡日, 償還日)`、Fwd dirty = 両者の和(シートの式)。
  - DD = CTDの、**取引最終日の翌営業日(Risk start、`WORKDAY(取引最終日, 1, Holidays)`)を起点にしたDD**(`FutOptBoard`)。
    行使で持つ先物をその日のCTDの現物とみなす([decisions.md](decisions.md)の「国債先物のデュレーション」。ユーザー決定 2026-12-08)。
    Optionシートの現物オプションの「行使後の受渡日」起点の先渡DDと同じ軸なので、bp volを並べて比べられる。
    利回りは Fwd dirty から逆算した受渡日起点の先渡複利(F7と同じ切り捨て)のまま、起点だけを動かす。Fが動けばDDも動く。
  - 採らなかった案: 先物の受渡日起点(先物の価格に厳密に対応するフォワードだが、現物オプション・現物のリスクと軸が合わない。
    1月限でDDが約3%小さく、bp volが約3%大きく出ていた)。
  - MDだけで割る(BondOptionのbp volの式)と、clean ÷ dirtyの分だけ大きく出る(受渡日の経過利子の分、最大0.5%程度)ので、
    DDで割る(ユーザー決定)。

1つ目の表(A:U、上の欄はA:O)の場所(3〜8行目は下の「約定のグリークス」)。2つ目・3つ目は22列ずつ右にずれる。上部は常に出す3行と、計算の途中の値を折りたたむ行に分ける
(ユーザー指示 2026-12-05〜06)。

- **先物の価格 = 最後の出合い**(`CF_LAST`、小数2桁。千円単位で約定するのでMidより出合いを使う、ユーザー決定)。
  Futures override(黄色)に入れるとその値を使い(Futures used、上書き中は紫)、ATM・価格ボラ・bp vol・Fwdはすべてそれで計算する。
- **オプションのプレミアムは銭**(ユーザー指示 2026-12-22): 板のBid・Ask・Last、約定の行のPremium・Premium override(入力も銭)・
  Last trade priceを銭(円 × 100)で出す。LSEGの気配は円なので`RtGet`の値をシートで × 100 し、UDF(`FutOptBoard`・
  `FutOptTradeRisk`)へは ÷ 100 して円で渡す(UDFと`FutOptTrades`の中は円のまま)。先物の価格は円のまま。
- **プレミアムの上書き**: Bid・Askのセル(`RtGet`の式)に直接値を打ち込むと、そのbp volはその値で計算される。上書きした
  プレミアムとそのbp volは紫の太字・点線の枠(条件付き書式、式でないセル)。戻すときは上下の行の式をコピーする(Ctrl+Dなど)。
  中心のストライクが動くと上書きした値は別のストライクに残るが、警告は出さない(見ればわかるので、簡単さを優先。ユーザー決定)。
- Chg vs settle = Futures used − LSEGの先物の`SETTLE`。ATM bp vol = ATMの行のbp volの4つ(コール・プットのBid・Ask)の平均。
  1bp (sen) = DD ÷ CF(CTDの利回り1bpあたりの先物の値幅、銭。DDはRisk start起点)。
- Status: LSEGの原資産・取引最終日が規則と違う、またはCTDの基準日(DBの最後の清算値の日)が`TradeDate`の前の営業日より古いと、
  その内容を赤字で出す(問題が無ければ OK)。

| 場所 | 中身 |
|---|---|
| A10:O13(常に出す) | Option month・Center strike(黄色)、Underlying、Status / Futures last・Futures override(黄色)・Futures used・Chg vs settle / Expiry・Bus days・CTD・Fwd yield / ATM bp vol・1bp (sen) |
| A15:O22(行のグループで折りたたむ) | 原資産・取引最終日・受渡日(`FutOptContract`)・Option code・先物の Bid・Ask・Last・Settle(`RtGet`) / CTDの基準日・清算値・銘柄・利率・償還日・CF(`FutOptCtd`)・ATMのストライク・使う中心 / Fwd clean・受渡日の経過利子・Fwd dirty・先渡の複利・DD・MD(`FutOptBoard`の1行目)・Risk start(取引最終日の翌営業日、DDの起点) / LSEGの答え合わせ(`UNDERLYING`・`EXPIR_DATE`)・レポ(`FutOptRepo`・Override(黄色)・使う値、1つ目の表だけで3つの表に共通) |
| A:U(24〜57行) | コールの Time・Futures・bp Last・Last / Ask size・Ask・bp Ask / bp Bid・Bid・Bid size / Strike / プットの Ask size・Ask・bp Ask / bp Bid・Bid・Bid size / Last・bp Last・Futures・Time(ATMの行は色付き、bp volはヒートマップ) |
| BO:EQ(折りたたみ) | 表ごとに27列: コール・プットのRIC(数式で組み立てる)、`FutOptBoard`(価格ボラのBid・Ask×コール・プットと、1行目に Bus days・Fwd yield・DD・MD)、コール・プットの Volume(`ACVOL_1`)・OI(`OPINT_1`)、コール・プットの今日の最後の約定(`FutOptTrades`の time・price・size・futures・vol・message) |
| FF:GQ | 約定のグリークスの3行の計算の途中の値(`FutOptTradeRisk`はFZ:GI) |

- RICは`JGB{ストライク×10の4桁}{月コード}{年の下1桁}`、月コードはコールが A〜L、プットが M〜X(1〜12月)。例
  `JGB1280L6` = 2026年12月限 128.00 コール。
- 限月は毎月。原資産はその月以降で一番近い3・6・9・12月限(1・2月限は3月限)、取引最終日は限月の前月の最終営業日
  (規則は`engine/common/jgb_futures.py`、LSEGの2026-11-28の値と一致)。

## 約定のグリークス(3〜8行目、2026-12-14、ユーザー決定)

約定した(する)先物オプションの、デルタヘッジの先物の枚数とグリークスを見る。3行(5〜7行目)に入れ、8行目が合計。
入力は黄色: Code(例 `JBH7`)・C/P・Strike・B/S(Buy/Sell)・Lots・Premium override、右の Futures override・CTD override。

- **プレミアム** = Premium override(紫)、空欄ならその銘柄の気配のMid(`RtGet`の BID・ASK)。そのプレミアムから
  Black式(割引なし)の価格ボラを逆算し、そのボラでのグリークス(`FutOptTradeRisk`、3行を1回で。板の価格ボラと同じ定義)。
- **コンベンション(板と同じ)**: 原資産 = 限月の規則(1・2月限は3月限)、先物の値 = 原資産の`CF_LAST`(Futures override で上書き)、
  CTD = 前日の引けのネットベーシス最小(CTD override に銘柄コードを入れるとその銘柄。CTDが入れ替わりそうなとき)、
  レポは板のO21、DD = CTDの**行使日(取引最終日の翌営業日)起点**のDD(板の bp vol と同じ軸、ユーザー決定)。
  残りの期間 = 取引最終日までの営業日数(Time decayで数える)/ 252。
- **単位・符号はBondOption・PositionSheetと同じ**: n = 枚数(Buyは+、Sellは−。1枚 = 先物の額面1億円なので、BondOptionの
  Notional(億円)と同じ数)。デルタ・ガンマは先物の価格について(Δ・Γ)、CTDの利回りへは DD / CF で直す(先物 = CTD / CF。
  CTDのコンベクシティは入れない)。
- **グリークスは百万円単位のデルタ・ガンマ・ベガ・セータ、枚数はデルタ(Hedge)だけ**(ユーザー指示 2026-12-22。
  Gamma (lots/bp)はやめた)。列は I Price vol (%)・J Hedge・K〜N グリークス・P PV(8行目が合計。Price volは合計しない)。
  オプション1枚あたりのDelta (%)は、デルタは金利1bpあたりだけを見せる決まり(`docs/decisions.md`の「デルタ・グリークスは
  金利1bpあたり」)でやめ、その場所に価格ボラ(AAと同じ値)を出す(2026-12-22、ユーザー指示)。計算用の表の単価あたりの値は
  GD `Price delta`・GE `Price gamma`。
  | 列 | 式 |
  |---|---|
  | Price vol (%) | 約定の価格から逆算した価格ボラ(AA列と同じ) |
  | Hedge (lots) | −Δ × n(デルタを消すのに売買する先物の枚数。+ = 買い) |
  | Delta (mn JPY/bp) | −Δ × DD / CF × n / 100(BondOptionの`OPT_DELTA_MN`のDDを DD / CF にしたもの) |
  | Gamma (mn JPY/bp^2) | Γ × (DD / CF / 100)² × n(`OPT_GAMMA_MN`と同じ形) |
  | Vega (mn JPY/normal vol bp) | ν × DD / (F × CF) × n(ν は価格ボラ1%あたり。年率のノーマルvol 1bp = 価格ボラ DD / (F × CF) %) |
  | Theta (mn JPY/bd) | θ × n(1営業日) |
  | PV (mn JPY) | プレミアム(円)× n(シートは銭 ÷ 100) |
  | bp vol | 価格ボラ × F × CF / DD / √252(板と同じ、bp/営業日) |
- Message: どこで計算できないか(Codeの形・気配が無い・CTD・プレミアムが本源的価値以下 等)と、約定の読み出しのメッセージ。
- 計算の途中の値は右の FF:GQ(限月・原資産・RIC・気配・CTD・Fwd・DD・Black式のグリークス・約定)。

## 約定時刻・約定時のbp vol(2026-12-14、ユーザー決定)

今日の最後の約定がいつ・いくらで付き、そのときの先物と bp vol がいくらかを見る。`FutOptTrades`がLSEGのティックの履歴
(`engine/common/tick_source.py`、`get_history(interval="tick")`)から、前営業日の15:30(夜間取引の始まりの前)から今までの
**最後の約定**(EVENT_TYPE が trade。板寄せ・清算値の行は数えない)の時刻・値・枚数と、**その時刻以前の先物の最後の約定値**
(板の Futures used と同じく出合い。ユーザー決定 2026-12-15。約定の前10分のティック、無ければ前営業日の15:30から)を読み、
その先物と約定時刻からの残りの期間(Time decayで数える。Dailyなら今日の日付で数える)で価格ボラを逆算する。
bp vol = 価格ボラ × 約定時の先物 × CF / DD / √252(CF・DDは今のもの)。

- **日中のUDFからLSEGを読む例外**([decisions.md](decisions.md)の「日中のUDFからLSEGを読む」)。読むのは今日の出来高
  (`ACVOL_1`)がある行だけで、出来高が変わるまで読み直さない(UDFサーバの中のキャッシュ)。1行で2回の問い合わせ(1回1〜2秒)
  なので、開いた直後は出来高のある行の数だけ待つ(Workspaceのセッションは最初の1回だけ開く、数秒)。失敗した行はその行の
  Messageに出し、60秒後の再計算で読み直す。
- ControlのB8 **Trade ticks**(名前`TradeTicks`、On/Off)。Offなら読まない(空欄)。
- 板は表の両端の Last trade today の4列(Last・bp Last・Futures・Time)に出す。`FutOptTrades`の結果(size・messageを含む)は
  右の折りたたむ列。結果はUDFサーバのメモリだけに持つ(DBには残さない。開き直すと出来高のある行を読み直す)。
- 重さ: Excelの再計算で`FutOptTrades`が計算されるのは、引数の出来高が変わったとき(=新しい約定)だけ。そのときLSEGを読むのは
  出来高が変わった行だけ(1行で約2〜3秒、その間Excelは止まる)。ストライクは先物で動かないので、先物の動きでは計算されない。
- 約定の行(上の3行)は AB:AD に、その銘柄の今日の最後の約定の時刻・値・bp vol。

## UDF(`engine/fut_option/udf.py`、`FutOption.py`が再エクスポート)

Controlシートの`ValuationDate`・`DbStamp`・`DataStatus`は`engine/common/status_udf.py`、Holidaysシートの`JapanHolidays`は
`engine/common/calendar_udf.py`(BondOptionと共通)。

| UDF | 返す値 |
|---|---|
| `FutOptContract(限月)` | 縦に [原資産の先物のRIC, 取引最終日, 先物の受渡日](暦だけで決まる) |
| `FutOptBoard(先物, ストライク, コールのBid, Ask, プットのBid, Ask, 利率, 償還日, 先渡dirty, 先物の受渡日, リスクの起点, 取引最終日, TimeDecay, 取引日)` | 板1つ。行ごとに [Call vol Bid, Call vol Ask, Put vol Bid, Put vol Ask](価格ボラ%/年)、1行目だけ続けて [Bus days, 先渡複利, DD, MD](volatile。取引日は今日だけ) |
| `FutOptRepo(取引日)` | 縦に [TONAの段のレポ(%), 段の最初の日, 使った実績の最後の日](取引日より前の実績) |
| `FutOptCtd(原資産, レポ, CTDの上書き, 取引日)` | 縦に [基準日, 清算値, CTD, 利率, 償還日, CF](取引日より前で直近の清算値の日の引け。上書きに銘柄コードを入れるとその銘柄、受渡適格でなければエラー。板は空欄を渡す) |
| `FutOptTradeRisk(種類, ストライク, プレミアム, 先物, 利率, 償還日, 先渡dirty, 受渡日, リスクの起点, 取引最終日, TimeDecay, 取引日)` | 約定の行ごとに [先渡複利, DD, MD, 価格ボラ, Δ, Γ, ν(価格ボラ1%), θ(1営業日), Bus days, message](額面100円あたり。volatile。取引日は今日だけ) |
| `FutOptTrades(種類, ストライク, RIC, 出来高, 原資産のRIC, 取引最終日, TimeDecay, 取引日)` | 行ごとに [約定時刻, 値, 枚数, 約定時の先物, 価格ボラ, message](今日の最後の約定。取引日は今日だけ) |

- 気配・今の時刻で計算するUDF(`FutOptBoard`・`FutOptTradeRisk`・`FutOptTrades`)は`TradeDate`が今日でないとエラー(気配は今の値なので、過去の評価日と混ぜない)。
  `FutOptCtd`・`FutOptRepo`はDBの引けだけなので、どの評価日でも計算できる。

## 未確認

- FutOpt: 気配(`BID`・`ASK`・`BIDSIZE`・`ASKSIZE`)が取引時間中に`RtGet`で届くか、自動計算で届くたびに再計算されるか、LSEGの`EXPIR_DATE`の表示の形(Excelでの確認)。
- 約定のグリークス・約定時刻(Excelでの確認。開いた直後の待ち時間、出来高が増えたときに1行だけ読み直すか)。
