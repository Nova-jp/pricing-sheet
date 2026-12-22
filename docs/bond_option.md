# 現物オプション・プライサー(`BondOption.xlsm`、`engine/bond_option/`)

国債店頭オプション(ヨーロピアン、現物受渡)のプレミアム・グリークス・価格ボラ・先渡価格・先渡利回りを、1行1オプションで
計算するブック。プットとコールを組むレンジフォワードはRangeFwdシート(1行1組、「レンジフォワード」の節)。長期国債先物オプションの板と bp vol は別のブック`FutOption.xlsm`(自動計算、[fut_option.md](fut_option.md))。

**構成の方針(ユーザー指示)**: LSEGの銘柄データはBondsシートにスピルで出して行ごとに`XLOOKUP`で引き、QuantLibが必要な計算
だけをUDFにし、単利⇔単価・経過利子・受渡日・先渡価格のような四則演算程度の計算はExcelの式(名前付きLAMBDA・`WORKDAY`)にする。
UDFは銘柄コードではなく利率・償還日のセルの値を受け取るので、不具合のときも途中のセルに値を手で入れれば残りが計算される
(ユーザーの要望)。JGBの銘柄情報・引け値は朝バッチがDBに置く([decisions.md](decisions.md)の「データの供給元」)。

計算規則は、ユーザーのプライサー(正)の計算結果(4サンプル。取引の実データを含むのでコミットしない。
`data/bond_option_samples.toml`がローカルにあるときだけ`tests/test_bond_option.py`が照合する)と
照合して特定した。4サンプルとも、入力(ATM単利・スライド・レポ・swap vol・日付)からプレミアムまで小数4桁で一致する。
テストに含まれるサンプル由来の値(`SWAP_VOLS`、JB380の引け値)は公開して問題ない(ユーザー判断。引け値はJSDAも公表している値)。

## 記号と単位

| 記号 | 意味 | 単位 |
|---|---|---|
| c | 表面利率 | % |
| y | 単利 / 複利 | %。市場で取引される単利は5糸(0.005%)刻みの正確な値 |
| P | 単価 | 額面100円あたりの円 |
| r | レポ | %、単利・暦日/365 |
| σy | bp vol(利回りボラ) | bp/日(年率 = ×√252) |
| σP | 価格ボラ | %/年 |
| プレミアム | | 銭(額面100円あたり。= 円 × 100) |
| D(a, b) | うるう日除きの日数: 暦日(a→b) − (a, b]に含まれる2/29の数 | `ql.Actual365Fixed(NoLeap)` |
| ⌊x⌋₃ | 小数3桁で切り捨て(0に近い側、ExcelのROUNDDOWN。負の値の慣行は未確認で暫定) | |

## 日付

| 日付 | 規則 |
|---|---|
| 取引日 t0 | ControlシートのTradeDate(必須。空欄・未来日はエラー) |
| スポット受渡日 s0 | t0のT+1(営業日、`ql.Japan()`)。発行日前の新発債は発行日 |
| 満期日(行使日) te | 入力 |
| 行使後の受渡日 se | teのT+lag(lag = 1または2、行ごとの入力) |
| 利払日 | 償還日から半年ごとに遡る。休日調整なし。初回が変則の銘柄も名目の利払日から経過利子を数える |
| 期間T | 満期までの残りの営業日数 / 252(`engine/common/option/term.py`)。数え方はControlのB8 **Time decay**(名前`TimeDecay`、ユーザー決定 2026-12-17): `Continuous`(既定)= 満期日の15時まで。過去の評価日はその日の引け時点 = t0→teの営業日数(当日を含み満期日を含まない)、今日は今の時刻で日中の残りも数える / `Daily` = t0の翌営業日から満期日までの営業日数(満期日の前営業日は1、満期日の当日は0、時刻は見ない)。満期日の当日は T = 0(下の「満期日の当日」)([decisions.md](decisions.md)の「スワップションのボラ」) |

シートでは、受渡日は`WORKDAY`にHolidaysシートの祝日(`JapanHolidays`、`ql.Japan()`の祝日から土日を除いたもの)を
渡して数える。s0 = `WORKDAY(t0, 1, Holidays)`、se = `WORKDAY(te, lag, Holidays)`。QuantLibの`advance`と2万通りの日付で
一致を確認した。

Tだけは表UDF`OptionTermTable`(AW8にスピル)で、スワップションのvolの換算・ボラの格子の補間と同じ関数
(`engine/common/option/term.py`)から取る。volを割った日数とTの日数がずれると、同じプレミアムを再現できなくなるため。
過去の評価日では以前の式`NETWORKDAYS(t0, te − 1, Holidays)/252`と同じ値になる(テストで確認)。今日の値は時刻で
変わるので、`OptionTermTable`と、ボラの補間の満期の軸を同じ時点で数える`OptionMarketTable`はvolatile(F9のたびに数え直す)。

## 計算式

| | 式 | 実装(シート) | 照合用のPython |
|---|---|---|---|
| F1 単利→単価 | n = D(起点, 償還日)/365、P = ⌊100 × (c + 100/n) / (y + 100/n)⌋₃ | 名前付きLAMBDA `JGB_PRICE(c, y, 起点, 償還日)` | `bond.price_from_simple_yield` |
| F2 単価→単利 | y = ⌊(c + (100 − P)/n) / P × 100⌋₃ | `JGB_YIELD(c, P, 起点, 償還日)` | `bond.simple_yield_from_price` |
| F3 経過利子 | c × 暦日(前回利払日→d)/365 | `JGB_AI(c, d, 償還日)`(前回利払日 = `EDATE(償還日, −6k)` ≤ d の最大) | `bond.accrued_interest`(QuantLibの`accruedAmount`) |
| F4 スポット単価 | F1(y = ATM単利, 起点 = s0) | `JGB_PRICE` | |
| F5 ストライク単価 | 「スキームとストライク」の節 | | |
| F6 先渡価格 | dirty = (P0 + AI(s0)) × (1 + r × 暦日(s0→se)/365) − Σ[s0 < 利払日 ≤ se] c/2 × (1 + r × 暦日(利払日→se)/365)、clean = dirty − AI(se)。丸めない | シートの数式(期中の利払日は`EDATE(償還日, −6k)`で列挙) | `pricer.forward_price` |
| F7 先渡複利 | 先渡dirtyに一致する半年複利(D/365、起点 se)を⌊ ⌋₃ | 表UDF `OptionMarketTable`の1列目 | `pricer.forward_duration`(QuantLibの`bondYield`) |
| F8 先渡MD | DD = −dP/dy(y = F7の切り捨て後、起点 se)、MD = DD / 先渡dirty × 100(分母はF6のdirty) | `OptionMarketTable`の3列目(QuantLibの`duration`) | 同上 |
| F9 価格ボラ | σP = σy × √252 × MD / 100 | シートの数式 | |
| F10 プレミアム | Black式(F = 先渡clean、K = ストライク単価、標準偏差 = σP/100 × √T)。割引なし | 表UDF `PremiumTable`(`ql.blackFormula`) | `pricer.black_premium` |
| F11 ITMバイライトのストライク | K + C(K) = スポット単価 を満たすK(Cはコールのプレミアム、F10)を⌊ ⌋₃ | 表UDF `ItmBuyWriteTable`(`ql.Brent`) | `pricer.itm_buy_write_strike` |
| F12 スポットのDD | スポットdirty(P0 + AI(s0))に合う半年複利(切り捨てない、起点 s0)での DD = −dP/dy(1%あたり)。グリークスの換算に使う | `OptionMarketTable`の2列目(QuantLibの`duration` × dirty) | `pricer.spot_dollar_duration` |
| F13 グリークス | 「グリークス」の節 | 表UDF `GreeksTable`(`ql.BlackCalculator`)+ シートの換算 | `pricer.black_greeks` |
| F14 レンジフォワードのストライク | C(Kc) − P(Kp) = 目標(既定0)を満たす、解く脚のストライクを⌊ ⌋₃(脚ごとのボラ) | 表UDF `RangeForwardTable`(`ql.Brent`) | `pricer.range_forward_strike` |

ATM単利 = 引け値の単利(DB)+ ATMのスライド(bp)/100。

名前付きLAMBDA(ブックの名前の定義):
- `JGB_YEARS(a, m)` = (m − a − (a, m]に含まれる2/29の数)/365(n、F1・F2の年数)
- `JGB_PRICE(c, y, a, m)` = `ROUNDDOWN(ROUND(100*(c+100/n)/(y+100/n), 9), 3)`
- `JGB_YIELD(c, p, a, m)` = `ROUNDDOWN(ROUND((c+(100−p)/n)/p*100, 9), 3)`
- `JGB_PREV_COUPON(d, m)` = d以前で直近の利払日(`EDATE(m, −6k)`の列挙から)
- `JGB_AI(c, d, m)` = c × (d − `JGB_PREV_COUPON(d, m)`)/365
- `JGB_CARRY_COUPONS(c, m, s0, se, r)` = Σ[s0 < 利払日 ≤ se] c/2 × (1 + r/100 × (se − 利払日)/365)(F6の期中の利払)

OptionシートとRangeFwdシートで共通の名前付きLAMBDA(2026-11-29、ユーザー指示。開発で式を変えるときは両方のシートに効く):
- `OPT_STRIKE_BASIS(6つの入力)`・`OPT_STRIKE(basis, 6つの入力, c, m, se, スポット単価, 先渡clean, 先渡単利, ATM単利)`(「スキームとストライク」の表。ITMBWはOptionシートの式で分ける)
- `OPT_REPO(override, side, ラベル)`(overrideが空ならRepoBid/RepoOffer、未設定ならメッセージ)
- `OPT_RATIO(override, UDFの比)`・`OPT_BP_VOL(base, Normal ov, bp ov, Price ov, MD)`・`OPT_NORMAL_VOL(base, Normal ov, bp ov, Price ov, bp vol)`・
  `OPT_PRICE_VOL(Price ov, bp vol, MD)`(「ボラ」のオーバーライド。base = 補間値 × Vol ratio)
- `OPT_DELTA_MN(Δ, DD, 額面)`・`OPT_GAMMA_MN(Γ, DD, 額面)`・`OPT_VEGA_MN(ν, MD, 額面)`(「グリークス」の換算)

置き換えの前後で、Optionシートの10列(K・T・U・Y・AA・AC・AE・AL・AM・AN)が600通りの入力で同じ値になることを確認した。

LAMBDAとF6のシートの式は、Pythonの関数と2,759通り(負の利回り、月末の償還日、レポ20%まで)で一致を確認した
(単価・単利は完全一致、経過利子・先渡価格は1e-13未満の差)。

切り捨ての前の`ROUND(…, 9)`は、浮動小数点の誤差(91.30099999…)で1つ下がらないため(Pythonの`truncate3`と同じ)。
Pythonの`bond.py`・`pricer.forward_price`は、サンプルとの照合(テスト)とシートの式の確認に残している。

### 満期日の当日(T = 0)

時間価値なしとして、エラーにせず計算する([decisions.md](decisions.md)の「満期までの残り」)。
- F10 プレミアム = 本源的価値。グリークスはデルタ = ITMなら±1・OTM(ATMを含む)なら0、ガンマ・ベガ・セータ = 0。
- ボラの補間は一番短い満期の値を出す(T = 0 では使われない)。
- F11 ITMバイライトは f(K) = max(F, K) なので K = スポット単価(プレミアム0)。F14 レンジフォワードは本源的価値で解く
  (固定する脚がOTMで目標0のときは、解く脚のストライクが1つに決まらないので、今までどおりメッセージ)。

## スキームとストライク

| Scheme | 内容 | 種類 |
|---|---|---|
| BW | バイライト(債券を持ってコールを売る) | Call |
| CC | カバードコール | Call |
| TB | ターゲットバイイング(プットを売る) | Put |
| ITMBW | ITMバイライト(ストライク + プレミアム = 購入単価になるストライクで、コールを売る) | Call |

ストライクの指定は6つの入力列に分け、1行につき1つだけ埋める(プルダウンで方式を選ぶと書式がずれるため、ユーザー決定)。
2つ以上埋めた行、ITMBWなのにストライクの入力がある行は、メッセージを出しストライクを#N/Aにする。

| 入力 | ストライク単価K |
|---|---|
| Spot +sen(銭) | ⌊スポット単価 + 入力/100⌋₃ |
| Fwd +sen(銭) | ⌊先渡clean + 入力/100⌋₃ |
| Fwd +bp | F1(y = 先渡単利(下記、切り捨て後の表示の値) + 入力/100, 起点 = se) |
| Fwd price | 入力そのもの(行使後の受渡のclean単価) |
| ATM +bp | F1(y = ATM単利 + 入力/100, 起点 = se) |
| Yield(%) | F1(y = 入力, 起点 = se) |
| (ITMBW、入力なし) | F11(F = 先渡clean、目標 = スポット単価) |

表示のストライク単利は F2(P = K, 起点 = se)、先渡単利(Fwd yield simple、確認用の表示)は F2(P = 先渡clean, 起点 = se)。

**起点はすべて se(2026-10-27、ユーザー決定)**: 単利⇔単価の換算は、ストライクを作るときも表示も行使後の受渡日 se を起点にする
(先渡cleanも se の単価なので、先渡・ストライク・表示の単利が同じ受渡日で揃う)。客先から受けた先渡の単利⇔単価
(JL156、エンド2026/11/26・2027/1/26 × 2.80%・2.85%)が、受渡日 = エンドのT+1営業日を起点にした換算と4値すべて
0.000円で一致したため(te起点では0.004〜0.005円、T+2起点では0.004〜0.013円ずれる)。lag = 2の行も se(te+2営業日)。
これで入力の単利と表示のストライク単利は一致する(単価の0.001円の切り捨てが単利の0.001%を超える残存1年未満を除く)。
Fwd +bpの+0bpは、先渡単利を0.001%で切り捨ててから戻すので、Kと先渡cleanが0.00x円ずれることは残る。

それまで(2026-10-22〜)はプライサーのサンプルに合わせ、ストライクを作るときだけ te(満期日、シートでは`INT(Expiry)`)を
起点にしていた。サンプルは te 起点でだけ一致し、se 起点ではKが0.003〜0.009円ずれる(JN487 put 1M 99.321→99.324、
JB380 call 1M 91.360→91.364、6M 91.684→91.693)。プライサーの誤りと思われるが、ユーザーが後日検証するので、
サンプル(ローカルの`data/bond_option_samples.toml`)の値は残し、テストはプレミアムの照合にだけプライサーのKを使う。

**F11(ITMBW)**: f(K) = K + C(K) はKについて単調増加(傾き 1 − N(d2) > 0)で、K → 0 で先渡価格、K = 目標で目標以上
になる。そのため解があるのは「スポット単価 > 先渡clean(キャリーが正)」のときだけで、そうでなければエラーにする。
解はふつう K < 先渡(ITM)。0.001円で切り捨てる(ユーザー確認済み)。シートでは確認のため K + プレミアム も表示する。

### QuantLibを使わない式(F1・F2・F6)の理由
- **単利**: `ql.Simple`の利回りは各キャッシュフローを 1/(1+y·t) で割り引く別の定義で、JGBの単利
  (c + (100−P)/n)/P に当たるものはQuantLibに無い(1.43で確認)。
- **先渡価格**: `ql.BondForward`は期中の利払を曲線のDFで割り引き(c(1+rT)/(1+r·tc))、JGBのレポの慣行
  c(1+r(T−tc))と合わない(レポ20%・6Mで約0.0011円)。スポット価格も曲線から計算する作りで、市場の単価を入れられない。
- 日数・経過利子・利払日・営業日・複利・デュレーション・Black式はQuantLib。

### 否定した候補(検算の記録)
- 先渡MDを30/360やActualActual、うるう日込みのActual365Fixedの半年複利で計算する方法(わずかにずれる)。
- QuantLibの債券のクーポン額(日数比例でc/2ちょうどではない)をc/2ちょうどにする方法。プライサーとの一致(MD・価格ボラ)が
  悪くなるので、プライサーも日数比例で計算していると判断し、QuantLibのままにした。

## グリークス(2026-11-14、ユーザー決定)

F10のBlack式(割引なし)を、先渡clean F・価格ボラ σP・期間 T で微分したもの(`GreeksTable`、額面100円あたりの円)を、
シートの式で金利・ノーマルvol・額面に換える。**デルタ・ガンマは金利1bpあたりだけを見せる**(単価あたりのΔ・Γは計算用の表
`Price delta`・`Price gamma`にだけ置く。`docs/decisions.md`の「デルタ・グリークスは金利1bpあたり」、2026-12-22 ユーザー指示で
Delta (%)の列はやめた)。すべて**額面(Notional、億円)を掛けた百万円**(10億の10年スワップの
デルタがおよそ1になる大きさ。額面100円あたりの円 × 額面(億円)= 百万円)。オプションの買いの向きの値で、売り
(BW・CC・TB・ITMBWはこちらが売り)の符号は付けない。額面が空欄の行は空欄。

| 表示 | 単位 | 式(Δ・Γ・ν・θ は`GreeksTable`の値、N = 額面(億円)) |
|---|---|---|
| Delta (mn JPY/spot bp) | 百万円/bp | −Δ × DD/100 × N(**スポットの複利**が1bp上がったときのプレミアムの変化。DD/100 = 1bpあたりの現物の円、F12) |
| Gamma (mn JPY/spot bp²) | 百万円/bp² | Γ × (DD/100)² × N(F12。オプションのガンマだけで、現物のコンベクシティは入れない) |
| Vega (mn JPY/normal vol bp) | 百万円/bp | ν × √(252/VolDays) × MD/100 × N(ν = 価格ボラ1%あたりの円。Normal vol(AA)1bp = 価格ボラ √(252/VolDays) × MD/100 %) |
| Theta (mn JPY/bd) | 百万円/営業日 | θ × N(Tを1営業日縮めた値との差。先渡・ボラは据え置き、キャリーは入れない。満期まで1営業日以内なら本源的価値との差) |

- デルタ・ガンマの金利は**スポットの複利**(F12)で、PositionSheetの現物・現物オプション(`bonds.py`の dP)と同じ値
  (2026-12-21、ユーザー決定)。ガンマもPositionSheetと同じで、オプションの価格のガンマだけ
  (コンベクシティは持たない。全ブック共通、2026-12-21、ユーザー指示。`docs/position.md`の「ガンマはオプションだけ」)。現物のDV01で割ればそのままヘッジの額面になる。以前は先渡の複利の1bpで、先渡のほうが
  デュレーションが短い分だけ小さく出ていた(ATMで10年債の3Mが約2%、2年債の6Mが約25%)。
  - 先渡と現物の単価の比(1 + レポ × 期間)は1とみなす(PositionSheetと同じ近似。レポ1.5%の6Mで0.7%、12Mで1.5%小さく出る)。
  - ベガは先渡MD(F8)のまま。価格ボラを先渡MDで作っているため。
- ストライクを動かしたときは、6つの入力列でストライクを変えれば、プレミアムとグリークスがそのストライクで計算される。
  ボラはストライクによらない(スマイルなし。必要ならボラのoverrideで行ごとに入れる)。

## レンジフォワード(RangeFwdシート、2026-11-29、ユーザー決定)

プットを買いコールを売る組(現物の保有者の向き。逆の向きはネットの符号を読み替える)。満期にKpとKcの間なら
どちらも行使されない(受渡なし)。原資産・満期・受渡日・先渡・Vol ratioは2本で共通、ボラは脚ごと。

- **Solve(Call/Put)**: どちらの脚のストライクを解くか。もう片方(固定する脚)のストライクは、Optionシートと同じ6つの入力列の
  どれか1つで指定する(`OPT_STRIKE`)。
- **Target net(銭)**: ネットの受け取り C(Kc) − P(Kp)。空欄は0(ゼロコスト)。F14で解いて0.001円で切り捨てるので、
  ネットは目標をわずかに上回る(コールを解けばKcの切り捨てでCが増え、プットを解けばKpの切り捨てでPが減る)。
  - コールを解く: C(Kc) = P(Kp) + 目標。0 < 右辺 < 先渡clean のときだけ解がある。
  - プットを解く: P(Kp) = C(Kc) − 目標。右辺 > 0 のときだけ解がある。
- **ボラ(スキュー)**: 補間値 × Vol ratio(Vol ratioはOptionシートと同じ「override │ 使う値」)を共通の基準にし、
  コール・プットそれぞれにOptionシートと同じ3つのオーバーライド(Normal vol・bp vol・Price vol)を置く。ストライクで
  ボラを動かす関数(スマイル)は作らない。
- プレミアム・グリークスは`PremiumTable`・`GreeksTable`をコール・プットで2回ずつ呼ぶ(種類の列は
  `IF(銘柄="","","Call")`の配列)。ネットのグリークスは「プットの買い − コールの買い」で、換算は`OPT_*_MN`。
- レポの向きはシートのF3(名前`RfRepoSide`、Bid/Offer)、レポの値・ボラのライブ(`Option!$CJ$3#`)・`VolDays`・`HvWindow`は
  Optionシートのものを使う。
- Quote textは今は空欄(列だけ置く)。PositionSheetへの取り込みは未対応。

## ボラ

- 供給元: フィード(`live_feed.toml`の`"vol"`の購読)。TraditionのATMストラドルのプレミアム(`JPY{満期}{原資産}TOATM=TRDT`)から
  フィードがライブのカーブで逆算した満期までの標準偏差 σ√T(`"vol_stdev"`、Tの数え方に依らない)を`LiveQuotes("vol_stdev")`で読み
  (Live/Fixedの切り替えは他のフロントシートと同じ)、`SwaptionVolRows`(`engine/common/swaption_vol_udf.py`)がTime decayの
  数え方の日数で割って営業日ベースのノーマルvol(bp/年 = bp/日×√252)にする(CJ3。行の形はフィードの`"vol"`と同じなので、下流の
  読み方は変わらない)。Continuousならフィードの`"vol"`と同じ値(書いた時刻の差だけ)、DailyならTと同じ日数で割ったvol。格子は満期1M〜20Yの13本
  (2M・6Y・8Y・9Y満期はクオートが無いので使わず、補間で埋める)× 原資産13本(1Y〜10Y・15Y・20Y・30Y。満期+原資産が40年を超える15Yx30Y・20Yx30Yは除く)。
  格子の外(30Y超の原資産。40年債の残り等)は30Yの値で平らに延ばす(2026-11-09、ユーザー了承)。
- 確認用の行列(Optionシート CO6〜DB53、2026-12-06 ユーザー決定): フィードの行[銘柄, RIC, ノーマルvol, プレミアム]を
  満期(行)×原資産(列)に並べて見せる。CP9 プレミアム(bp、`XLOOKUP`で4列目)、CP25 ノーマルvol(bp/年、3列目)、
  CP41 bp vol(bp/日 = ノーマルvol ÷ √`VolDays`)。フィードは縦の行のまま取り、行列にするのは表示だけ(新しいUDFは作らない。
  補間のUDFは今までどおり縦の行を読む)。フィードの行がエラーなら1セルにそのメッセージ、プレミアムの列が無い(古いフィード)なら
  再起動を促すメッセージを出す。40年超の15Yx30Y・20Yx30Yは空欄。
- 補間(`engine/common/option/bond/vol.py`): 満期 = 取引日→オプション満期、テナー = オプション満期→償還日(行使時点の残存)。
  満期は残りの営業日数(Tと同じ数え方。Continuousの今日は今の時刻で数える)で、格子の点はスワップションの満期日(取引日+期間、
  休日なら翌営業日)までの残りの営業日数。テナーはD/365。テナー方向はvolで線形、満期方向は分散(σ²×営業日数)で線形、格子の外は端の値で
  平らに延ばす。値の無い点(#N/A等)は使わない。
- bp/日への換算: ノーマルvol / √252(シートの`VolDays`セル)。volが営業日ベース(bp/日×√252)なので、`VolDays`=252で
  プレミアムから求めた1営業日あたりのvolそのものになる(暦日ベースのvolを/√252すると1Mで最大5%程度ずれる)。T(営業日/252)と価格ボラ(×√252)の252は打ち消し合い、プレミアムには効かない
  (標準偏差 = σy × MD × √営業日数)。
- 補間の方式(満期方向は分散、テナー方向はvolで線形、格子の外は平ら)はユーザー了承。bp/日への換算(/√252)はユーザー指示で、
  あとで変える可能性がある。
- **現物への調整(Vol ratio、ユーザー指示)**: 補間値はスワップのボラなので、現物のボラは
  補間値 × Vol ratio(= 現物のHV ÷ 同じ満期のスワップのHV)にする。比は表UDF`VolRatioTable`(`engine/common/option/bond/hv.py`)が
  行ごとに計算し、「override列 │ 使う値」の組で手で上書きできる(空欄ならUDFの比)。
  - 現物: その行の銘柄のDBの引け値の単利を、単利 → 単価(F1、起点 = その日のT+1)→ 半年複利(切り捨てない)に
    換えた日次変化。価格ボラは複利ベースのMDを掛けるので複利でそろえる。
  - スワップ: 起算日 = その日のスポット(T+2)、満期日 = 銘柄の償還日のOISのパーレートを、その日のDBのカーブで評価した
    日次変化。現物もスワップも同じ満期日に向かって短くなる(ロールダウンは両方に同じように入る)のでそのまま比べる(ユーザー決定)。
  - 窓: 取引日以前でカーブと引け値の両方がある直近の`HvWindow`+1日(`HvWindow`個の日次変化、全行共通)。
    DBは昨日までの引けなので今日の動きは入らない。朝バッチを流していない日は窓が古くなる(明細のHV from・HV toで分かる)。
    日数が足りない銘柄(新発債など)は、日次変化が5個以上あればある分で計算し、5個未満なら比を1にする(どちらもMessage列に
    警告。2026-11-23、ユーザー決定。PositionSheetのBondOptと同じ`hv.vol_ratio_or_one`)。比を手で入れればその値を使う。
  - HV: 日次変化(bp)の2乗平均の平方根(平均を引かない。分析ブックのVolHVと同じ)、bp/日。
  - 回帰のβ(= 相関 × σ現物/σスワップ)は使わない。βはヘッジ比率で、現物だけの動き(ASWの変化)を落とすため
    現物のボラを低めに見積もる。
  - 速さ: 100行×20日で約1.5秒(カーブの読み込みとスワップの評価)。日付×満期日のレートと行ごとの結果をDBの
    更新時刻ごとに覚えるので、入力を変えなければF9で計算し直さない。
- オーバーライド: Price vol(%)> bp vol(bp/日)> ノーマルvol(bp/年)> 補間値 × Vol ratio の順に使う(2つ以上入れたら
  優先の高い方。Vol ratioは補間値にだけ掛け、ボラのoverrideは現物のボラとしてそのまま使う)。
  3つとも「override列 │ 使う値」の組で、上書きした値から残りの2つを逆算して表示する
  (bp vol = 価格ボラ × 100 /(√252 × MD)、ノーマルvol = bp vol × √VolDays)。

## データ(朝のバッチ)

- `python -m engine.common.morning_batch`の④で、LSEG(Python API、`engine/common/jgb_source.py`)から
  現存するJGB全銘柄(2/5/10/20/30/40年)の銘柄情報と、昨日までの引け値(みずほ→大和→JCLの履歴の単利)を
  `data/historical.db`の`jgb_bonds`・`jgb_closes`に保存する。シートはDBを読むだけ(理由は[decisions.md](decisions.md))。
- 銘柄コード: 年限の記号 + 回号(2年 JN、5年 JS、10年 JB、20年 JL、30年 JX、40年 JU。例 JB380)。
  RICは`JP{回号4桁}00{種別}=`(種別 42/45/67/69/68/54)。
- 引け値は評価日以前で直近のもの(日付も表示する)。
- **新発債**(DBにまだ無い銘柄): メインの作業ツリーの`data/new_issues.toml`に銘柄コード・利率・償還日・発行日と、
  引け値(WIの引け等、日付付き)を書く(`engine/common/new_issues.py`の説明に書き方。理由は[decisions.md](decisions.md)の
  「ヒストリカルDBと朝バッチ」)。BondsシートにDBの銘柄と同じ形で出るので、Optionシートは銘柄コードを入れるだけ。
  スポット受渡日(AU、RangeFwdはBD)は max(T+1, 発行日)(BondsのH列。空欄ならT+1)。Vol ratioは過去の引けが足りないので上書きで入れる。
- 引け値の過去分は、`settings.toml`の開始日(`[history]`の`jgb`、書かなければ共通の`start`)から朝バッチが自動で取る
  (DBに足りない分だけ。新しいPCでも普通に流すだけで揃う)。毎朝は直近10日分を取り直す。

## UDF(`engine/bond_option/udf.py`、`BondOption.py`が再エクスポート)

| UDF | 返す値 |
|---|---|
| `ValuationDate(評価日)`・`DbStamp(評価日)`・`DataStatus(評価日, DbStamp)` | Controlシートの評価日・DBの朝バッチの実行時刻・状態(全ブック共通。[udf.md](udf.md)の「評価日」) |
| `JgbMaster(評価日)` | 全銘柄(償還日の順)の [銘柄コード, 利率, 償還日, 引け値の単利, 引けの日付, RIC, ISIN, 発行日]。引けが無い銘柄は空欄。DBに無い新発債と引け値は`data/new_issues.toml`から足す(引け値はDBとファイルの新しいほう、RIC・ISINは空欄)。発行日はファイルに書いた銘柄だけ |
| `JapanHolidays(開始日, 終了日)` | 日本の祝日(土日を除く)を縦に(`engine/common/calendar_udf.py`。FutOption.xlsmと共通) |
| `OptionTermTable(銘柄, 満期, TimeDecay, 取引日)` | 全行の T(年)の縦1列。銘柄が空欄の行は空欄、満期日の当日は0、計算できない行(満期を過ぎた等)は理由の文字列(下流の表UDFのmessageに出る) |
| `OptionMarketTable(銘柄, 利率, 償還日, スポットdirty, スポット受渡日, 先渡dirty, 行使後の受渡日, 満期, ボラの範囲, TimeDecay, 取引日)` | 全行の [先渡複利, スポットDD(F12), 先渡MD, ノーマルvol(補間), message] |
| `SwaptionVolRows(vol_stdevの行, TimeDecay, 取引日)` | フィードの σ√T の行を、Time decay の日数で割った [銘柄, RIC, ノーマルvol(bp/年), プレミアム] に(フィードの`"vol"`と同じ形。volatile。`engine/common/swaption_vol_udf.py`、PositionSheetと共通) |
| `ItmBuyWriteTable(Strike basis, 先渡clean, スポット単価, 価格ボラ, T)` | 全行の [F11のK, message](Strike basisが"ITMBW"の行だけ) |
| `PremiumTable(種類, 先渡clean, K, 価格ボラ, T)` | 全行の [プレミアム(額面100円あたりの円), message] |
| `RangeForwardTable(銘柄, Solve, 固定する脚のK, 先渡clean, コールの価格ボラ, プットの価格ボラ, T, 目標のネット)` | 全行の [解いた脚のK(F14), message]。目標は額面100円あたりの円(空欄は0)。シートは銭/100を渡す |
| `GreeksTable(種類, 先渡clean, K, 価格ボラ, T)` | 全行の [Δ, Γ, ν(価格ボラ1%あたり), θ(1営業日), message](額面100円あたりの円。換算はシートの式、「グリークス」の節) |
| `VolRatioTable(銘柄, 利率, 償還日, 取引日, 窓)` | 全行の [現物のHV, スワップのHV(bp/日), 比, 日次変化の数, 窓の最初の日付, 最後の日付, message] |
| `JgbForwardRisk`・`SwaptionVol`・`BlackPremium`・`ItmBuyWriteStrike` | 上の表UDFの1行用(単独の確認用。Optionシートでは使わない) |

**表UDF(ユーザー指示)**: 1行ごとにUDFを置くと、再計算の時間がUDFのセルの数で決まる(1セルごとに
Excelとの往復がかかる。[decisions.md](decisions.md)の「Excelとの分担」)。全行を1回で計算する表UDF
(本体は`engine/bond_option/table.py`)にする。四則演算程度の計算は
Excelの式のまま残す(手で上書きしたときに対応しやすいため、ユーザー指示)。表UDFは右の計算用の領域(BL〜CG)に
スピルさせ、表示の列(Fwd yield・DD・MD・ボラの補間値・Vol ratio・ITMBWのストライク・プレミアム・グリークス)はそのセルを参照するだけに
する。表示のセルを手で上書きすれば、下流の式とその先の表UDFはその値で計算される(スピルの中を上書きして
#SPILL!になることもない)。1行の入力の誤りで表全体をエラーにせず、計算できなかった値は空欄(表示の列は#N/A)、
理由はmessage列(表示はMessage列にまとめる)。ITMBWのストライクとプレミアムを別の表UDFにしているのは、
ストライクを手で上書きしてもプレミアムに効くようにするため。

UDFは銘柄コードを受けず、利率・償還日のセルの値を受け取る(不具合のときも途中のセルに値を手で入れれば残りが計算される)。
日付の引数は日付だけを受け付ける(スワップ用のIMMコード・テナーの表記は通さない)。計算方法は手動+F9。

**評価日**: 先頭のControlシート(全ブック共通の形、[udf.md](udf.md)の「評価日」)。全UDFは`TradeDate`を参照する。

## ブック(`BondOption.xlsm`)

- **Bonds**シート: A3 `=JgbMaster(TradeDate)`(名前`BondList` = `Bonds!$A$3#`)。
- **Holidays**シート: A3 `=JapanHolidays(DATE(YEAR(TradeDate)−1,1,1), DATE(YEAR(TradeDate)+21,12,31))`
  (名前`Holidays` = `Holidays!$A$3#`)。
- **Option**シート: 上段は C1 取得モード(Live/Fixed)、C4 `=TradeDate`(使っている評価日の表示だけ。入力はControl!B3)、C5 換算の日数(名前`VolDays`、252)、F3・F4 Repo bid・offer(名前`RepoBid`・
  `RepoOffer`)、F5 HVの窓(営業日数、名前`HvWindow`、既定20)、H1:J5 スキームの対応表(名前`SchemeTable` = H2:J5。Scheme │ Type(Call/Put)│ Repo side(Bid/Offer、
  黄色。ユーザーが後日入れる))。6行目がブロック名の帯、7行目が見出し、8〜107行目(100行)が1行1オプション。
  入力は黄色。横線は5行ごと、縦線はブロックの境目(太線)とボラのoverride│使う値の組の間(細線)。
  明細(AP〜BI)と計算用(BL〜CL)は折りたたみ(BJ・BKは2つのグループを分ける隙間)。ずらし幅の入力(ATM slide・Spot +sen・
  Fwd +sen・Fwd +bp・ATM +bp)は+付き・負は赤の表示形式
  (`+General;[Red]-General;0`。日本語版ExcelのCOMは`[Red]`を受け付けないので`NumberFormatLocal`の
  `+G/標準;[赤]-G/標準;0`で設定する)。

| ブロック | 列 |
|---|---|
| Trade | A Client(顧客名など、自由記入), B Bond, C Scheme(対応表から選ぶ), D Expiry, E Settle lag(1/2), F Notional(億円) |
| Market | G ATM slide(bp), H ATM yield, I Spot price(`JGB_PRICE`), J Repo override(%), K Repo(使う値。overrideが空ならSchemeの対応表のBid/Offer。未設定ならメッセージ) |
| Strike input(1つだけ) | L Spot +sen, M Fwd +sen, N Fwd +bp, O Fwd price, P ATM +bp, Q Yield(%) |
| Forward | R Fwd clean(小数3桁で表示), S Fwd yield simple(先渡単利、se起点) |
| Strike | T Strike basis(どの入力を使うか、または入力の誤りのメッセージ), U Strike price, V Strike yield(se起点) |
| Vol | W Swaption vol(補間値), X・Y Vol ratio(override │ 使う値), Z・AA Normal vol(override │ 使う値), AB・AC bp vol, AD・AE Price vol |
| Premium | AF Premium(銭), AG 円, AH Strike + premium(ITMBWの確認), AI Quote text, AJ Message |
| Greeks(AK以外は額面を掛けた百万円) | AK Delta(%), AL Delta(百万円/スポット1bp), AM Gamma(百万円/スポット1bp²), AN Vega(百万円/normal vol bp), AO Theta(百万円/営業日) |
| Details(折りたたみ) | AP〜AS 利率・償還日・引け値・引けの日付(列ごとに`BondList`からXLOOKUP), AT Type(対応表から), AU〜AV スポット受渡日・行使後の受渡日, AW T(`OptionTermTable`のスピル), AX〜BA 経過利子×2・期中の利払・Fwd dirty, BB〜BE Fwd yield comp(複利)・スポットDD・先渡MD・ノーマルvolの補間値, BF〜BI 現物のHV・スワップのHV・HVの窓の最初と最後の日付(計算用のセルを参照) |
| Calc(折りたたみ) | BL `OptionMarketTable`, BR `ItmBuyWriteTable`, BT `PremiumTable`, BV `GreeksTable`, CA `VolRatioTable`(8行目にスピル), CJ3 ライブのボラ(`SwaptionVolRows(LiveQuotes("vol_stdev"), TimeDecay, TradeDate)`、CJ:CMの4列) |
| Live swaption(CO:DB、Calcの右) | 満期×原資産の行列: CO7 プレミアム(bp)、CO23 ノーマルvol(bp/年)、CO39 bp vol(bp/日)(上の「ボラ」の確認用の行列) |

Quote text(客先に返す文面、ユーザーが決定)は「Scheme 銘柄 Expiry ATMのスライド 価格ボラ% プレミアムc」を空白区切りで並べる
(例 `TB JB380 2026-12-15 +0.5 3.3% 45.2c`)。セールスに返す文面なので数値は全部小数1桁に丸める(プライシングの列の
表示桁はそのまま): スライドはATM slide(bp)を符号付き(丸めて0なら`0`)、価格ボラは使う値(AE)+`%`、プレミアムは銭(AF)+
小文字の`c`。
表示の桁は、プレミアム(銭)・ボラ(Vol ratio・Normal vol・bp vol・Price vol)が小数2桁、Fwd cleanが小数3桁(表示形式だけで、値は丸めない)。
どれかがエラーなら空欄(理由はMessage列)。

- **RangeFwd**シート(1行1レンジフォワード、8〜107行目。上段 F3 レポの向き(`RfRepoSide`)、K1:K3 説明。書式・折りたたみはOptionシートに合わせる):

| ブロック | 列 |
|---|---|
| Trade | A Client, B Bond, C Expiry, D Settle lag(1/2), E Notional(億円) |
| Market | F ATM slide(bp), G ATM yield, H Spot price, I Repo override(%), J Repo(使う値) |
| Range forward | K Solve(Call/Put), L Target net(銭、空欄=0) |
| 固定する脚のストライクの入力(1つだけ) | M Spot +sen, N Fwd +sen, O Fwd +bp, P Fwd price, Q ATM +bp, R Yield(%) |
| Forward | S Fwd clean, T Fwd yield simple |
| Strike | U Strike basis(固定する脚), V Call strike, W Call strike yield, X Put strike, Y Put strike yield(解いた脚はCBの値) |
| Vol | Z Swaption vol, AA・AB Vol ratio(override │ 使う値) |
| Call vol・Put vol | AC〜AH・AI〜AN(Normal vol・bp vol・Price vol の override │ 使う値) |
| Premium | AO Call(銭), AP Put(銭), AQ Net received(銭、Call − Put), AR 円, AS Quote text(空欄), AT Message(プットのK ≥ コールのKなら警告) |
| Greeks(プットの買い − コールの買い) | AU Delta(%), AV Delta(百万円/スポット1bp), AW Gamma, AX Vega, AY Theta |
| Details(折りたたみ) | AZ〜BC 利率・償還日・引け値・引けの日付, BD〜BE 受渡日, BF T(`OptionTermTable`), BG〜BJ 経過利子・期中の利払・Fwd dirty, BK〜BN 先渡複利・スポットDD・先渡MD・補間値, BO〜BR HV, BS 固定する脚のK |
| Calc(折りたたみ) | BV `OptionMarketTable`, CB `RangeForwardTable`, CD・CF `PremiumTable`(Call・Put), CH・CM `GreeksTable`(Call・Put), CR `VolRatioTable` |

旧構成(2026-10-19〜21)の`INDEX(配列UDF(…), 行, 列)`のセルはExcelが旧式の数式(`cm`属性なし)として保存していた
(`tools/template.py`の検査はこの形を除いている。今のシートでは使っていない)。

## 未確認・未決定

- 2/29を含む期間の経過利子(F3)・レポの日数(F6)でうるう日を数えるか(今は暦日で数える。サンプルでは確かめられていない)。
- 償還日・利払日が休日の銘柄の扱い。
- 負の利回り・単価の切り捨ての向き(今は0に近い側。[roadmap.md](roadmap.md)の14 #4)。
- 単価の切り捨ての一次資料(日本証券業協会の資料は式が画像で、二次情報のみ)。
- プレミアムの受渡日を選んで割り引くか(後回し。今は割り引かない)。
- 銘柄コードの記号(JS・JL・JX・JU)はユーザー未確認。
