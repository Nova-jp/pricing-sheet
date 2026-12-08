# 現物オプション・プライサー(`BondOption.xlsm`、`engine/bond_option/`)

国債店頭オプション(ヨーロピアン、現物受渡)のプレミアム・グリークス・価格ボラ・先渡価格・先渡利回りを、1行1オプションで
計算するブック。プットとコールを組むレンジフォワードはRangeFwdシート(1行1組、「レンジフォワード」の節)。長期国債先物オプションの板と bp vol はFutOptシート(「国債先物オプション」の節)。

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
| スポット受渡日 s0 | t0のT+1(営業日、`ql.Japan()`) |
| 満期日(行使日) te | 入力 |
| 行使後の受渡日 se | teのT+lag(lag = 1または2、行ごとの入力) |
| 利払日 | 償還日から半年ごとに遡る。休日調整なし。初回が変則の銘柄も名目の利払日から経過利子を数える |
| 期間T | 満期日の15時までの残りの営業日数 / 252(`engine/common/option/term.py`)。過去の評価日はその日の引け時点 = t0→teの営業日数(当日を含み満期日を含まない)、今日は今の時刻で日中の残りも数える([decisions.md](decisions.md)の「スワップションのボラ」) |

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
| F8 先渡DD・MD | DD = −dP/dy(y = F7の切り捨て後、起点 se)、MD = DD / 先渡dirty × 100(分母はF6のdirty) | `OptionMarketTable`の2・3列目(QuantLibの`duration`) | 同上 |
| F9 価格ボラ | σP = σy × √252 × MD / 100 | シートの数式 | |
| F10 プレミアム | Black式(F = 先渡clean、K = ストライク単価、標準偏差 = σP/100 × √T)。割引なし | 表UDF `PremiumTable`(`ql.blackFormula`) | `pricer.black_premium` |
| F11 ITMバイライトのストライク | K + C(K) = スポット単価 を満たすK(Cはコールのプレミアム、F10)を⌊ ⌋₃ | 表UDF `ItmBuyWriteTable`(`ql.Brent`) | `pricer.itm_buy_write_strike` |
| F12 先渡のコンベクシティ | CX = d²P/dy²(y = F7の切り捨て後、起点 se、利回り1%の2乗あたり) | `OptionMarketTable`の4列目(QuantLibの`convexity` × dirty) | `pricer.forward_duration` |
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
- `OPT_DELTA_MN(Δ, DD, 額面)`・`OPT_GAMMA_MN(Γ, Δ, DD, CX, 額面)`・`OPT_VEGA_MN(ν, MD, 額面)`(「グリークス」の換算)

置き換えの前後で、Optionシートの10列(K・T・U・Y・AA・AC・AE・AL・AM・AN)が600通りの入力で同じ値になることを確認した。

LAMBDAとF6のシートの式は、Pythonの関数と2,759通り(負の利回り、月末の償還日、レポ20%まで)で一致を確認した
(単価・単利は完全一致、経過利子・先渡価格は1e-13未満の差)。

切り捨ての前の`ROUND(…, 9)`は、浮動小数点の誤差(91.30099999…)で1つ下がらないため(Pythonの`truncate3`と同じ)。
Pythonの`bond.py`・`pricer.forward_price`は、サンプルとの照合(テスト)とシートの式の確認に残している。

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
シートの式で金利・ノーマルvol・額面に換える。Delta(%)以外は**額面(Notional、億円)を掛けた百万円**(10億の10年スワップの
デルタがおよそ1になる大きさ。額面100円あたりの円 × 額面(億円)= 百万円)。オプションの買いの向きの値で、売り
(BW・CC・TB・ITMBWはこちらが売り)の符号は付けない。額面が空欄の行は空欄。

| 表示 | 単位 | 式(Δ・Γ・ν・θ は`GreeksTable`の値、N = 額面(億円)) |
|---|---|---|
| Delta (%) | % | Δ × 100(Δ = ∂プレミアム/∂F。コール 0〜100、プット −100〜0。額面は掛けない) |
| Delta (mn JPY/bp) | 百万円/bp | −Δ × DD/100 × N(先渡の複利が1bp上がったときのプレミアムの変化。DD/100 = 1bpあたりの先渡の円) |
| Gamma (mn JPY/bp²) | 百万円/bp² | (Γ × (DD/100)² + Δ × CX/10⁴) × N(F12。2項目は先渡価格の曲がり) |
| Vega (mn JPY/normal vol bp) | 百万円/bp | ν × √(252/VolDays) × MD/100 × N(ν = 価格ボラ1%あたりの円。Normal vol(AA)1bp = 価格ボラ √(252/VolDays) × MD/100 %) |
| Theta (mn JPY/bd) | 百万円/営業日 | θ × N(Tを1営業日縮めた値との差。先渡・ボラは据え置き、キャリーは入れない。満期まで1営業日以内なら本源的価値との差) |

- 金利は**先渡の複利**(F7)、DD・MDも先渡(F8)。価格ボラを先渡MDで作っているのに揃える。スポットの利回りの1bpとほぼ同じ
  (PositionSheetのBondOptシートはスポットの単価の感応度で、ここだけ違う)。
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

- 供給元: フィード(`live_feed.toml`の`"vol"`)。TraditionのATMストラドルのプレミアム(`JPY{満期}{原資産}TOATM=TRDT`)を
  フィードがライブのカーブで営業日ベースのノーマルvol(bp/年 = bp/日×√252、`engine/common/option/swaption/convert.py`)に換えたもの。
  `LiveQuotes("vol")`で読む(Live/Fixedの切り替えは他のフロントシートと同じ)。格子は満期1M〜20Yの13本
  (2M・6Y・8Y・9Y満期はクオートが無いので使わず、補間で埋める)× 原資産13本(1Y〜10Y・15Y・20Y・30Y。満期+原資産が40年を超える15Yx30Y・20Yx30Yは除く)。
  格子の外(30Y超の原資産。40年債の残り等)は30Yの値で平らに延ばす(2026-11-09、ユーザー了承)。
- 確認用の行列(Optionシート CO6〜DB53、2026-12-06 ユーザー決定): フィードの行[銘柄, RIC, ノーマルvol, プレミアム]を
  満期(行)×原資産(列)に並べて見せる。CP9 プレミアム(bp、`XLOOKUP`で4列目)、CP25 ノーマルvol(bp/年、3列目)、
  CP41 bp vol(bp/日 = ノーマルvol ÷ √`VolDays`)。フィードは縦の行のまま取り、行列にするのは表示だけ(新しいUDFは作らない。
  補間のUDFは今までどおり縦の行を読む)。フィードの行がエラーなら1セルにそのメッセージ、プレミアムの列が無い(古いフィード)なら
  再起動を促すメッセージを出す。40年超の15Yx30Y・20Yx30Yは空欄。
- 補間(`engine/common/option/bond/vol.py`): 満期 = 取引日→オプション満期、テナー = オプション満期→償還日(行使時点の残存)。
  満期は残りの営業日数(Tと同じ数え方。今日は今の時刻で数える)で、格子の点はスワップションの満期日(取引日+期間、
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
- 引け値の過去分は、`settings.toml`の開始日(`[history]`の`jgb`、書かなければ共通の`start`)から朝バッチが自動で取る
  (DBに足りない分だけ。新しいPCでも普通に流すだけで揃う)。毎朝は直近10日分を取り直す。

## UDF(`engine/bond_option/udf.py`、`BondOption.py`が再エクスポート)

| UDF | 返す値 |
|---|---|
| `ValuationDate(評価日)`・`DbStamp(評価日)`・`DataStatus(評価日, DbStamp)` | Controlシートの評価日・DBの朝バッチの実行時刻・状態(全ブック共通。[udf.md](udf.md)の「評価日」) |
| `JgbMaster(評価日)` | 全銘柄(償還日の順)の [銘柄コード, 利率, 償還日, 引け値の単利, 引けの日付, RIC, ISIN]。引けが無い銘柄は空欄 |
| `JapanHolidays(開始日, 終了日)` | 日本の祝日(土日を除く)を縦に |
| `OptionTermTable(銘柄, 満期, 取引日)` | 全行の T(年)の縦1列。銘柄が空欄の行は空欄、計算できない行(満期が取引日以前等)は理由の文字列(下流の表UDFのmessageに出る) |
| `OptionMarketTable(銘柄, 利率, 償還日, 先渡dirty, 行使後の受渡日, 満期, ボラの範囲, 取引日)` | 全行の [先渡複利, DD, MD, CX(F12), ノーマルvol(補間), message] |
| `ItmBuyWriteTable(Strike basis, 先渡clean, スポット単価, 価格ボラ, T)` | 全行の [F11のK, message](Strike basisが"ITMBW"の行だけ) |
| `PremiumTable(種類, 先渡clean, K, 価格ボラ, T)` | 全行の [プレミアム(額面100円あたりの円), message] |
| `RangeForwardTable(銘柄, Solve, 固定する脚のK, 先渡clean, コールの価格ボラ, プットの価格ボラ, T, 目標のネット)` | 全行の [解いた脚のK(F14), message]。目標は額面100円あたりの円(空欄は0)。シートは銭/100を渡す |
| `GreeksTable(種類, 先渡clean, K, 価格ボラ, T)` | 全行の [Δ, Γ, ν(価格ボラ1%あたり), θ(1営業日), message](額面100円あたりの円。換算はシートの式、「グリークス」の節) |
| `VolRatioTable(銘柄, 利率, 償還日, 取引日, 窓)` | 全行の [現物のHV, スワップのHV(bp/日), 比, 日次変化の数, 窓の最初の日付, 最後の日付, message] |
| `JgbForwardRisk`・`SwaptionVol`・`BlackPremium`・`ItmBuyWriteStrike` | 上の表UDFの1行用(単独の確認用。Optionシートでは使わない) |
| `FutOptContract(限月)` | 縦に [原資産の先物のRIC, 取引最終日, 先物の受渡日](暦だけで決まる) |
| `FutOptBusDays(取引最終日, 取引日)` | 取引最終日の15時までの残りの営業日数(今の時刻、volatile。取引日は今日だけ) |
| `FutOptVol(種類, 先物, ストライク, Bid, Ask, 営業日数)` | ストライクごとの [Vol Bid, Vol Ask](価格ボラ%/年。引数だけで決まる) |
| `FutOptRepo(取引日)` | 縦に [TONAの段のレポ(%), 段の最初の日, 使った実績の最後の日](取引日より前の実績) |
| `FutOptCtd(原資産, レポ, 取引日)` | 縦に [基準日, 清算値, CTD, 利率, 償還日, CF](取引日より前で直近の清算値の日の引け) |
| `FutOptRisk(利率, 償還日, 先渡dirty, 先物の受渡日, リスクの起点)` | 横に [先渡複利, DD, MD, CX]。利回りは受渡日起点の先渡複利、DD・MD・CXはその利回りのままリスクの起点から(引数だけで決まる) |

**表UDF(ユーザー指示)**: 1行ごとにUDFを置くと、再計算の時間がUDFのセルの数で決まる(1セルごとに
Excelとの往復がかかる。[decisions.md](decisions.md)の「Excelとの分担」)。全行を1回で計算する表UDF
(本体は`engine/bond_option/table.py`)にする。四則演算程度の計算は
Excelの式のまま残す(手で上書きしたときに対応しやすいため、ユーザー指示)。表UDFは右の計算用の領域(BL〜CG)に
スピルさせ、表示の列(Fwd yield・DD・MD・CX・ボラの補間値・Vol ratio・ITMBWのストライク・プレミアム・グリークス)はそのセルを参照するだけに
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
  明細(AP〜BJ)と計算用(BL〜CL)は折りたたみ(BKは2つのグループを分ける隙間)。ずらし幅の入力(ATM slide・Spot +sen・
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
| Greeks(AK以外は額面を掛けた百万円) | AK Delta(%), AL Delta(百万円/bp), AM Gamma(百万円/bp²), AN Vega(百万円/normal vol bp), AO Theta(百万円/営業日) |
| Details(折りたたみ) | AP〜AS 利率・償還日・引け値・引けの日付(列ごとに`BondList`からXLOOKUP), AT Type(対応表から), AU〜AV スポット受渡日・行使後の受渡日, AW T(`OptionTermTable`のスピル), AX〜BA 経過利子×2・期中の利払・Fwd dirty, BB〜BF Fwd yield comp(複利)・DD・MD・CX・ノーマルvolの補間値, BG〜BJ 現物のHV・スワップのHV・HVの窓の最初と最後の日付(計算用のセルを参照) |
| Calc(折りたたみ) | BL `OptionMarketTable`, BR `ItmBuyWriteTable`, BT `PremiumTable`, BV `GreeksTable`, CA `VolRatioTable`(8行目にスピル), CJ3 ライブのボラ(`LiveQuotes("vol")`、CJ:CMの4列) |
| Live swaption(CO:DB、Calcの右) | 満期×原資産の行列: CO7 プレミアム(bp)、CO23 ノーマルvol(bp/年)、CO39 bp vol(bp/日)(上の「ボラ」の確認用の行列) |

Quote text(客先に返す文面、ユーザーが決定)は「Scheme 銘柄 Expiry ATMのスライド 価格ボラ% プレミアムc」を空白区切りで並べる
(例 `TB JB380 2026-12-15 +0.5 3.25% 45.2c`)。スライドはATM slide(bp)を符号付き(0は`0`)、価格ボラは使う値(AE)を
小数2桁+`%`、プレミアムは銭(AF)を小数1桁+小文字の`c`。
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
| Greeks(プットの買い − コールの買い) | AU Delta(%), AV Delta(百万円/bp), AW Gamma, AX Vega, AY Theta |
| Details(折りたたみ) | AZ〜BC 利率・償還日・引け値・引けの日付, BD〜BE 受渡日, BF T(`OptionTermTable`), BG〜BJ 経過利子・期中の利払・Fwd dirty, BK〜BO 先渡複利・DD・MD・CX・補間値, BP〜BS HV, BT 固定する脚のK |
| Calc(折りたたみ) | BV `OptionMarketTable`, CB `RangeForwardTable`, CD・CF `PremiumTable`(Call・Put), CH・CM `GreeksTable`(Call・Put), CR `VolRatioTable` |

旧構成(2026-10-19〜21)の`INDEX(配列UDF(…), 行, 列)`のセルはExcelが旧式の数式(`cm`属性なし)として保存していた
(`tools/template.py`の検査はこの形を除いている。今のシートでは使っていない)。

## 国債先物オプション(FutOptシート、2026-12-04、ユーザー決定)

長期国債先物オプション(大阪取引所)の板と、価格ボラ・bp vol。LiveScreen.xlsm(自動計算)から移した(自動計算で気配が
届くたびにUDFが回り重かったため)。同じ形の表を3つ横に並べ(A:O・Q:AE・AG:AU、既定は1月限・2月限・3月限)、F9で計算する。
本体は`engine/bond_option/futures_options.py`。

- **気配はLSEGのアドインの`RtGet`で直接読む**(ユーザー決定)。フィード(`LiveQuotes`)は決まったRICしか購読せず、RICが
  限月・中心のストライクで変わるこの板には合わない(読む対象を動的に変えるのは複雑)。手動計算のブックでも、F9で`RtGet`が
  最新の値を返す。先物の気配も`RtGet`。
- **ストライクは中心の上下15本ずつ(0.25刻み、31行)**(ユーザー指示 2026-12-06、それまでは10本ずつ)。中心は Center strike
  (黄色、空欄ならATM = 先物を0.25に丸めた値)。
- **限月の表記**: `Option code` = `JB` + 限月の月コード(F G H J K M N Q U V X Z = 1〜12月)+ 年の下1桁(例 `JBF7` =
  2027年1月限)。表の見出しに`JBF7C (Call)`・`JBF7P (Put)`と限月(Jan 27)、上に取引最終日を出す。
- **気配とbp volを組にして見る**(ユーザー指示 2026-12-05): コール・プットそれぞれ「Bid size・Bid・bp Bid」と
  「Ask・bp Ask・Ask size」を枠で囲んだ組にする。価格ボラ(%/年)は計算の途中の値として右の折りたたむ列に置く。
- **bp volの列ごとのヒートマップ**(3色のカラースケール、赤 = 高い・白 = 中央値・青 = 低い): スキューと、どこに良い
  Bid(赤)・Offer(青)が出ているかを見る。4列(コール・プットのbp Bid・bp Ask)は別々に色を付ける。
- **最後の出合い(Last)**: LSEGの`CF_LAST`(週末も前の約定が残る。`TRDPRC_1`は週末に消える)。約定の日付`CF_DATE`が
  `TradeDate`より前なら灰色の文字。出来高`ACVOL_1`・清算値・建玉・LSEGのボラは折りたたむ列。
- **価格ボラ**(`FutOptVol`、コール・プットで1回ずつ): Black式(割引なし)の%/年。PositionSheetの国債先物オプションと同じ定義
  (`pricer.implied_price_vol`。アメリカン型をヨーロピアンで近似)。F = 上部の Futures used(先物の最後の出合い`CF_LAST`、Futures overrideに入れればその値)、
  T = 取引最終日の15時までの残りの営業日数(`FutOptBusDays`、volatile)/ 252。気配が無い・本質的価値以下のセルは空欄。
  開いた直後のF9は`RtGet`が取得中(文字)を返すので、もう一度F9で揃う。
- **bp vol(bp/営業日)= 価格ボラ × Fwd clean / DD / √252**(シートの式)。先物 ≈ CTDの先渡clean ÷ CFとみなし、
  先物の価格の動き(clean)をCTDの利回りの動きに直す。
  - CTD(`FutOptCtd`): 取引日より前で直近の清算値の日(基準日)の、受渡適格銘柄のうちネットベーシス最小(PositionSheetと同じ、
    `engine/common/futures_ctd.py`)。日中は固定。
  - レポ(CTDの選択にだけ使う): TONA実績の段の推定(`FutOptRepo`、FutBasisシートの自動の段と同じ作り方)。手入力の
    Override(O13)があればそちら(O14の式)。3つの表で共通。
  - Fwd clean = F × CF、受渡日の経過利子 = `JGB_AI(利率, 先物の受渡日, 償還日)`、Fwd dirty = 両者の和(シートの式)。
  - DD = CTDの、**取引最終日の翌営業日(Risk start、`WORKDAY(取引最終日, 1, Holidays)`)を起点にしたDD**(`FutOptRisk`)。
    行使で持つ先物をその日のCTDの現物とみなす([decisions.md](decisions.md)の「国債先物のデュレーション」。ユーザー決定 2026-12-08)。
    Optionシートの現物オプションの「行使後の受渡日」起点の先渡DDと同じ軸なので、bp volを並べて比べられる。
    利回りは Fwd dirty から逆算した受渡日起点の先渡複利(F7と同じ切り捨て)のまま、起点だけを動かす。Fが動けばDDも動く。
  - 採らなかった案: 先物の受渡日起点(先物の価格に厳密に対応するフォワードだが、現物オプション・現物のリスクと軸が合わない。
    1月限でDDが約3%小さく、bp volが約3%大きく出ていた)。
  - MDだけで割る(BondOptionのbp volの式)と、clean ÷ dirtyの分だけ大きく出る(受渡日の経過利子の分、最大0.5%程度)ので、
    DDで割る(ユーザー決定)。

1つ目の表(A:O)の場所。2つ目・3つ目は16列ずつ右にずれる。上部は常に出す3行と、計算の途中の値を折りたたむ行に分ける
(ユーザー指示 2026-12-05〜06)。

- **先物の価格 = 最後の出合い**(`CF_LAST`、小数2桁。千円単位で約定するのでMidより出合いを使う、ユーザー決定)。
  Futures override(黄色)に入れるとその値を使い(Futures used、上書き中は紫)、ATM・価格ボラ・bp vol・Fwdはすべてそれで計算する。
- **プレミアムの上書き**: Bid・Askのセル(`RtGet`の式)に直接値を打ち込むと、そのbp volはその値で計算される。上書きした
  プレミアムとそのbp volは紫の太字・点線の枠(条件付き書式、式でないセル)。戻すときは上下の行の式をコピーする(Ctrl+Dなど)。
  中心のストライクが動くと上書きした値は別のストライクに残るが、警告は出さない(見ればわかるので、簡単さを優先。ユーザー決定)。
- Chg vs settle = Futures used − LSEGの先物の`SETTLE`。ATM bp vol = ATMの行のbp volの4つ(コール・プットのBid・Ask)の平均。
  1bp (sen) = DD ÷ CF(CTDの利回り1bpあたりの先物の値幅、銭。DDはRisk start起点)。
- Status: LSEGの原資産・取引最終日が規則と違う、またはCTDの基準日(DBの最後の清算値の日)が`TradeDate`の前の営業日より古いと、
  その内容を赤字で出す(問題が無ければ OK)。

| 場所 | 中身 |
|---|---|
| A3:O6(常に出す) | Option month・Center strike(黄色)、Underlying、Status / Futures last・Futures override(黄色)・Futures used・Chg vs settle / Expiry・Bus days・CTD・Fwd yield / ATM bp vol・1bp (sen) |
| A8:O15(行のグループで折りたたむ) | 原資産・取引最終日・受渡日(`FutOptContract`)・Option code・先物の Bid・Ask・Last・Settle(`RtGet`) / CTDの基準日・清算値・銘柄・利率・償還日・CF(`FutOptCtd`)・ATMのストライク・使う中心 / Fwd clean・受渡日の経過利子・Fwd dirty・先渡の複利・DD・MD・CX(`FutOptRisk`)・Risk start(取引最終日の翌営業日、DDの起点) / LSEGの答え合わせ(`UNDERLYING`・`EXPIR_DATE`)・レポ(`FutOptRepo`・Override(黄色)・使う値、1つ目の表だけで3つの表に共通) |
| A:O(17〜50行) | コールの Last・Bid size・Bid・bp Bid・Ask・bp Ask・Ask size / Strike / プットの Bid size・Bid・bp Bid・Ask・bp Ask・Ask size・Last(ATMの行は色付き、bp volはヒートマップ) |
| AW:CX(折りたたみ) | 表ごとに18列: コール・プットのRIC(数式で組み立てる)、価格ボラ(`FutOptVol`のBid・Ask)、コール・プットの Last(`CF_LAST`)・Last date(`CF_DATE`)・Volume(`ACVOL_1`)・Settle・OI・LSEGのボラ(`IMP_VOLT`) |

- RICは`JGB{ストライク×10の4桁}{月コード}{年の下1桁}`、月コードはコールが A〜L、プットが M〜X(1〜12月)。例
  `JGB1280L6` = 2026年12月限 128.00 コール。
- 限月は毎月。原資産はその月以降で一番近い3・6・9・12月限(1・2月限は3月限)、取引最終日は限月の前月の最終営業日
  (規則は`engine/common/jgb_futures.py`、LSEGの2026-11-28の値と一致)。
- 気配で計算するUDF(`FutOptBusDays`)は`TradeDate`が今日でないとエラー(気配は今の値なので、過去の評価日と混ぜない)。
  `FutOptCtd`・`FutOptRepo`はDBの引けだけなので、どの評価日でも計算できる。

## 未確認・未決定

- 2/29を含む期間の経過利子(F3)・レポの日数(F6)でうるう日を数えるか(今は暦日で数える。サンプルでは確かめられていない)。
- 償還日・利払日が休日の銘柄の扱い。
- 負の利回り・単価の切り捨ての向き(今は0に近い側。[roadmap.md](roadmap.md)の14 #4)。
- 単価の切り捨ての一次資料(日本証券業協会の資料は式が画像で、二次情報のみ)。
- プレミアムの受渡日を選んで割り引くか(後回し。今は割り引かない)。
- 銘柄コードの記号(JS・JL・JX・JU)はユーザー未確認。
- FutOpt: 気配(`BID`・`ASK`・`BIDSIZE`・`ASKSIZE`)が取引時間中に`RtGet`で届くか、手動計算でF9のたびに最新になるか、LSEGの`EXPIR_DATE`の表示の形(Excelでの確認)。
