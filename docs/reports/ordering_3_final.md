# Ordering-3 R1の結果と研究上の判断

## 1. 研究目的と位置づけ

Ordering-2で選んだ `adap-int-ekh-m1` と `adap-d3-ekh-m1` を、`manual_mt_v1` を基準とする開発用の実対局で比較した。比較対象は `static`、`killer`、`killer-history`、2つの適応方式である。目的は、探索ベンチマーク上の効率差が固定した開発序盤での実戦結果にも現れるかを調べ、Candidate-Cの独立評価に進める候補を絞ることであった。

本報告はOrdering-3 R1（production ID `20261216-04`）の証拠・集計・研究上の判断を確定する。R1は開発スクリーニングであり、正式独立評価、Candidate-Cの正式採用、提出版の変更を意味しない。実験はソフトウェア上60ペアすべて適格として完了したが、事前登録のAC電源条件に合わないペア開始が確認されたため、結果の解釈にはその制約を含める。

## 2. 事前登録と実行条件

設定ファイルは [`20261216-04.json`](../../configs/ordering_3/20261216-04.json)、開発序盤集合は [`20261216-01.json`](../../benchmark_sets/ordering_3/20261216-01.json) である。登録した比較は各12ペア・24局、合計60ペア・120局であり、各ペアは同じ局面から先後を交換した2局で構成する。対局順は局面間で比較系列をローテーションした。独立評価用データは使用していない。

固定条件は `manual-mobility`、W0の重み、Bitboard、Alpha-Beta、TT無効、時間優先型反復深化、内部探索上限6.5秒、応答目標7秒、外部 `genmove` 上限10秒である。実行環境はWindows 11、CPython 3.13.5、1ワーカーであった。結果判定の主指標は適格ペアごとのfocus側平均勝点（勝ち1、引き分け0.5、負け0）である。登録済みの判定は95%区間の下限が0.5を超える場合に優位、上限が0.5未満の場合に劣位、下限が0.45を超える場合に非劣位を支持し、それ以外を不確定とする。

## 3. 完了確認と原証拠の監査

[`run-state.json`](../../evaluation_results/ordering-3/20261216-04/run-state.json) は `status=completed`、60件すべての `completed_pairs`、`current_pair=null`、`stop_reason=null` を記録し、最終更新時刻は2026-12-16 14:02:14 UTCである。登録時PID 20580は終了しており、実行中を示すプロセスは確認されなかった。停止要求、停止応答、エラー状態の記録もない。

登録スケジュールと[60ペアの保存先](../../evaluation_results/ordering-3/20261216-04/pairs/)を照合し、すべてを[`_verify_pair()`](../../tools/ordering_3.py)で再検証した。60ペアが適格、診断ペア0、局数120、実エラー記録0、faultラベル0であった。欠損、重複、登録外ペア、未完了の局・ペアはなかった。各ペアについて、登録局面、先後交換、対局ログ、合法手列、探索trace、終局盤面、勝敗・石差・スコアを照合した。外部応答7秒超過と内部探索6.5秒超過はともに0件である。

### 登録ソースと品質証拠

設定SHA-256は `0ff179441bcfbe53160f9335a8eb218a6eae921921cbad2ea4f02eed6b41ce05`、登録済み31ファイルのcanonical source manifest SHA-256は `b7c60d39a28d77397a27187d1ed031eb641274175659a42d397967aaf2e370fb` である。実験時コードcommitは `2ebf577eb293b35c0fb30e730250184429914f81`、設定登録時HEADは `d1dbc645e6c48c851d572ac0a46370c70857bb29`、今回の監査開始時のmain HEADは `fa06c69be3c113ee2bd2166c7452104158d818bd` であった。登録済み31ファイルのworktree bytesはmanifestと一致し、実験時コードcommitと監査時HEADのGit blobも31件すべて一致した。

Quality Fullの保存証拠はrun `quality-76e0b249f5f949a6921f1f4b9355500e`、[`quality.json`](../../evaluation_results/quality-76e0b249f5f949a6921f1f4b9355500e/quality.json) SHA-256 `607848ee9e6402ad1bc19957ec72f71f2d59bf8a11a9d22950c4efef244e9600` である。全11工程がexit 0で、pytest 2,500件と独立Smoke 1件が成功している。公開整合性検査のエラーはなかった。Quality証拠のsource 131件と登録manifestの重複29件はすべて一致した。登録manifestにある `baselines/manual_mt_v1/manifest.json` と `response_config.json` はQualityのsource scope外だが、登録manifestと現在のworktree bytesでは照合済みである。

Windowsの `core.autocrlf=true` により、Git blobのLF bytesと一部worktreeのCRLF bytesは異なる。これは実験時source manifestをworktree bytesで照合した際の前提であり、対象31ファイルのGit blob IDは実験時commitから監査時HEADまで変わっていない。Quality Fullは実験開始前に記録された検証証拠であり、今回の完了処理後のQuality Fullとは区別する。

### 電源条件の逸脱

登録には「AC connected; battery >= 20%」が記録されている。一方、ペア開始前に受理された環境snapshotでは、34〜38番の5ペアがバッテリー駆動であった。該当する受理記録は[0054](../../evaluation_results/ordering-3/20261216-04/environment/production-c965e51ce6-0054.json)、[0055](../../evaluation_results/ordering-3/20261216-04/environment/production-c965e51ce6-0055.json)、[0057](../../evaluation_results/ordering-3/20261216-04/environment/production-c965e51ce6-0057.json)、[0059](../../evaluation_results/ordering-3/20261216-04/environment/production-c965e51ce6-0059.json)、[0060](../../evaluation_results/ordering-3/20261216-04/environment/production-c965e51ce6-0060.json)で、開始時の残量は順に74%、66%、55%、46%、36%であった。全snapshotの最低残量は29%だった。各ペア中の電源状態を示す連続記録はなく、局全体がバッテリー駆動だったとは断定できない。確認できるのは5ペアの開始時点でAC条件を満たしていなかったことである。

[`stop_reason()`](../../tools/experiment_environment.py)は電源状態の取得失敗と残量20%以下を停止条件とするが、AC未接続だけでは停止しない。この実装は登録されたAC条件を強制していなかった。したがって、60件のソフトウェア上の適格判定は維持し、5ペアを事後除外しない一方、全ペアが登録環境条件を満たした正式な比較とは扱わない。電源状態が対局結果に与えた影響の大きさは、この証拠からは推定できない。

## 4. 集計の再現と統計的評価

既存の集計関数を使ってanalysisをメモリ上で再生成し、保存済み[`analysis.json`](../../evaluation_results/ordering-3/20261216-04/analysis.json)と[`analysis.md`](../../evaluation_results/ordering-3/20261216-04/analysis.md)に一致することを確認した。さらに、終局盤面から勝敗・勝点・石差を別実装で再計算し、20,000反復のペア単位percentile bootstrapを独立に再現した。5比較すべてで保存済み点推定と区間に一致した。

bootstrapは12個の開局ペアを復元抽出単位とし、ペア内の先後2局を平均して勝点と石差を求める。勝ち・引き分け・負けはそれぞれ1・0.5・0点である。乱数seedは登録seed `202612160533` に比較indexを加え、石差用seedはさらに100を加える。95%区間はpercentile区間で、区間値は線形補間される。これはペア単位bootstrap区間であり、有限母集団に対する分布自由保証ではない。

| 比較（focus側） | W-D-L | 勝点率 [95%区間] | 平均石差 [95%区間] | 登録ルールによる判定 |
|---|---:|---:|---:|---|
| static 対 killer | 12-0-12 | 0.500 [0.333, 0.667] | -1.50 [-8.00, 4.67] | 不確定 |
| static 対 killer-history | 11-0-13 | 0.458 [0.292, 0.625] | -3.79 [-11.25, 4.12] | 不確定 |
| static 対 adap-int-ekh-m1 | 8-0-16 | 0.333 [0.208, 0.458] | -8.17 [-14.71, -1.33] | static側の劣位を支持 |
| static 対 adap-d3-ekh-m1 | 9-0-15 | 0.375 [0.208, 0.542] | -5.79 [-13.75, 2.42] | 不確定 |
| adap-int-ekh-m1 対 adap-d3-ekh-m1 | 7-1-16 | 0.3125 [0.146, 0.500] | -5.08 [-10.84, 1.58] | 不確定 |

最後の比較をadap-d3側から表すと勝点率0.6875 [0.500, 0.854]、平均石差+5.08 [-1.58, 10.84]である。下限はちょうど0.500であり、登録された優位判定（下限が0.5を超える）を満たさない。focus側を事後に反転して登録判定ラベルを付け替えていない。

## 5. Ordering-2との統合的な考察

Ordering-2の固定深度D1〜D6では、比較可能な70局面で方式間の探索値・最善手に不一致がなかった。6.5秒評価では、`adap-int-ekh-m1` は平均深度差+0.625、深度改善38局面・悪化0局面、`adap-d3-ekh-m1` は+0.569、改善37局面・悪化1局面であった。D8参照36局面との一致率はそれぞれ94.44%と97.22%、平均Regretは0.000433と0.000117、NPS中央値は39,501と41,041、Ordering費用は探索時間の27.33%と5.65%であった。

D8は固定深度の参照値であり、真の最善手ではない。とくに両方式の一致率差には、D9探索の選択とD8参照が異なった1局面が含まれる。Ordering-2の8・10・12空き各2局面は全構成で完全読みを完了したが、独立oracleとの照合は行われていない。

Ordering-2の終盤測定は8・10・12空き各2局面であった。下表は各2局面の平均であり、母集団全体の性能推定ではない。

| 空き数 | adap-int: 時間 / ノード / Ordering費用 | adap-d3: 時間 / ノード / Ordering費用 |
|---:|---:|---:|
| 8 | 0.083秒 / 3,866 / 28.77ms | 0.079秒 / 3,797 / 12.03ms |
| 10 | 0.669秒 / 28,878 / 218.82ms | 0.495秒 / 23,043 / 68.30ms |
| 12 | 4.505秒 / 222,002 / 1,450.62ms | 5.791秒 / 288,894 / 938.15ms |

両方式は6局面すべてで完全読みを完了した。adap-d3は8・10空きの測定で速く、adap-intは12空きで速かった。独立oracleには照合していないため、これらの値を終盤一般の優劣へ広げない。

R1の保存済み[`analysis.json`](../../evaluation_results/ordering-3/20261216-04/analysis.json)では、対局traceの完了深度と平均探索時間が比較系列単位で集計されている。これは各比較に属する両方式の着手を合わせた値である。

| R1比較 | 集計した着手数 | 平均完了深度 | 平均探索時間 |
|---|---:|---:|---:|
| static 対 killer | 1,152 | 7.292 | 4.685秒 |
| static 対 killer-history | 1,151 | 7.283 | 4.703秒 |
| static 対 adap-int-ekh-m1 | 1,150 | 7.429 | 4.678秒 |
| static 対 adap-d3-ekh-m1 | 1,151 | 7.388 | 4.682秒 |
| adap-int-ekh-m1 対 adap-d3-ekh-m1 | 1,152 | 7.773 | 4.664秒 |

比較方式ごとに到達局面と相手が異なるため、このR1集計値やNPSから方式間の探索効率を因果的に比較しない。さらにtraceにOrdering処理時間の独立計測値がない。Ordering処理コストはOrdering-2の同一局面測定値を参照し、R1の役割は開発序盤での勝点・石差を対戦単位で比較することに置く。

対staticでは `adap-int-ekh-m1` の劣位を支持する結果が得られ、`adap-d3-ekh-m1` はより良い点推定を示したものの区間は0.5をまたぐ。直接対決の点推定もadap-d3側に傾くが、統計的な優劣は確定していない。低いOrdering費用と高いD8参照一致率はCandidate-Cでadap-d3を先に検討する理由になる一方、これは候補の優先順位であり、正式採用を裏付ける結論ではない。TT・PVSとの相乗効果は未検証である。`adap-int-ekh-m1` もstaticに対する登録判定を支持する候補として残す。

## 6. 研究上の結論

### 実験によって支持された結論

観測された開発序盤では、static対adap-int-ekh-m1の比較でstatic側の勝点率95%区間上限が0.5未満となり、登録済み規則はstatic側の劣位を支持した。平均石差の区間もstatic側に不利であった。この結論は本R1の開発用序盤と実行条件の記録に限られる。AC条件の逸脱があるため、正式独立評価や一般的な棋力向上の確定とは扱わない。

### 記述的には有望だが不確定な結果

adap-d3-ekh-m1はstaticに対して0.375のfocus勝点率を示し、intとの直接対決ではadap-d3側の勝点率点推定が0.6875であった。両比較の区間は登録基準上の優位を確定せず、intとd3の優劣は未確定である。

### 今後検証すべき仮説

Ordering-2で測ったadap-d3の低いOrdering費用と高いD8参照一致率が、同一の実機条件・独立した対局局面でも棋力または時間安全性に結び付くかを確認する必要がある。TTやPVSとの組み合わせが追加効果を生むかも未検証である。

### Candidate-Cへの示唆

Candidate-Cの候補比較では、adap-d3-ekh-m1を第一候補として検討し、adap-int-ekh-m1を有力な対照として残すことを推奨する。これは次の実験の比較順に関する推奨であり、Candidate-Cの設定確定・正式採用・独立評価・提出・既定設定変更ではない。独立評価は別の事前登録、未使用序盤とseed、品質・互換性条件の下で行う。

## 7. 実行基盤の評価とOrdering-3初回試行

| 項目 | 初回 `20261216-03` | R1 `20261216-04` |
|---|---|---|
| ペア結果 | 60ペア中34適格、26診断 | 60適格、診断0 |
| 実エラー | 45件（name timeout 43、result timeout 1、異常終了1） | 0件 |
| 時間条件 | name起動が遅延し、7秒超の通信エラーを記録 | 外部7秒超0、内部6.5秒超0 |
| 品質・資産 | Quality Fullで外部絶対パスに依存するテストが失敗 | 登録資産解決と起動前Quality Fullゲートを使用 |
| 事前canary | 今回のR1再実施で導入したゲートは未使用 | 基準3件と各ペア前60件、fault 0 |

初回試行の最終的な性能劣化トリガーは特定されていない。初回 `20261216-03` の[原証拠](../../evaluation_results/ordering-3/20261216-03/)はR1と分離して保管した。R1で正常完走したことは、品質ゲート・登録資産解決・canary・環境監視を備えた実行基盤が異常のない対局を完了できた証拠であり、初回試行の根本原因を修正した証拠ではない。

R1の[canary記録](../../evaluation_results/ordering-3/20261216-04/canary.jsonl)は基準3件とペア前60件の計63件で、faultは0件だった。起動時間の最大値は1.1753秒、5サンプル中央値で判定するCPU校正値の最大は37.644msであった。個別サンプル最大75.203msは中央値閾値50msを超えた値ではないため、canary faultには数えられない。電源・CPU環境snapshotにはCPU比1.20超の観測が40回、回復確認sampleが3回記録された。これらはペア境界の再サンプルであり、run全体のpause回数ではない。60境界すべてで受理snapshotが得られた。

事前のStage D trial `20261216-06` ではpause要求とacknowledgementの経路が確認されたが、監視間隔の間に3ペア目が開始され、完了後に境界停止した。これはR1とは別実験であり、R1はpause/resumeを使わず完了した。初回の失敗を引き起こした要因が不明な点と、AC条件をコードが強制していなかった点は残存課題である。後者を直す場合は別Goalで停止契約・単体回帰・実環境条件を検証し、今回の原証拠や正式判定を書き換えない。

## 8. 限界

- 各比較は12開局ペアであり、信頼区間は小規模なペアbootstrapの名目区間である。
- 5ペアの開始時点でAC接続条件を満たしていない。ペア中の電源状態は連続記録されていない。
- R1のソフトウェア適格性と、登録電源条件の遵守は別の軸である。適格ペア数を保ったまま、この環境逸脱を結論上の制約として扱った。
- Ordering-2のD8参照は真の最善手を示さず、追加終盤6局面も独立oracle未照合である。
- R1ではOrdering費用を独立計測していない。対局traceのNPS・深度は局面分布の異なる方式間の直接比較に使わない。
- 初回 `20261216-03` の最終トリガーは未特定であり、R1の完走を根本原因の解決とみなさない。
- R1は開発スクリーニングであり、Candidate-Cの正式独立評価や提出環境の互換性検証を代替しない。

## 9. 再現方法

アーカイブを展開する前に、設定登録時HEAD `d1dbc645e6c48c851d572ac0a46370c70857bb29` を基点とする使い捨てのclean checkoutを用意する。アーカイブには登録設定・開発benchmark・R1出力・実験開始前のQuality Full証拠が含まれる。展開先はmainの作業ツリーではなく、検証専用checkoutとする。

```powershell
# 検証専用checkoutのリポジトリルートで実行する
tar -xzf docs/reports/ordering_3/ordering_3_r1_evidence.tar.gz -C .

# 設定、登録、ソースmanifest、benchmark、品質証拠の確認
python -B -m tools.ordering_3 check --config configs/ordering_3/20261216-04.json --mode production

# 60ペアを再検証する場合は、tools/ordering_3.py の _schedule() と
# _verify_pair() を登録config・benchmark・各attemptに適用する。
# check コマンド単体は全ペアの意味検証を行わない。

# analysisを再生成する。analysis.json と analysis.md を上書きするため、
# 原証拠を保持した使い捨てcheckout内でのみ実行する。
python -B -m tools.ordering_3 analyze --config configs/ordering_3/20261216-04.json --mode production
```

統計は登録seed `202612160533`、20,000反復、12ペア単位で再計算する。アーカイブの全1203ファイルについて、インベントリに記録したサイズ・SHA-256と展開後のbytesを照合済みである。実験時Quality Fullの保存証拠はR1の登録条件を示すものであり、完了処理後の品質検証とは区別する。

## 10. 原証拠アーカイブ

アーカイブにはR1の全原証拠、実験開始前のQuality Full一式、登録設定、登録済み開発benchmarkを収録した。各メンバーの相対パス・bytes・SHA-256は[インベントリ](ordering_3/ordering_3_r1_evidence_inventory.json)に記録する。

- [R1原証拠アーカイブ](ordering_3/ordering_3_r1_evidence.tar.gz)：11,428,195 bytes、SHA-256 `d02b834bc1e5edd98bb00f72a903d1e2af27b2ad5d4dfce50930dfa4eda98b55`
- [R1原証拠インベントリ](ordering_3/ordering_3_r1_evidence_inventory.json)：1203ファイル、元データ総量183,985,153 bytes。展開後1203件すべてを元ファイルとSHA-256照合した。
- `20261216-03`、Smoke `20261216-05`、Trial `20261216-06`、独立評価用データ、教師データはアーカイブに含めない。初回試行・Smoke・Trialは本報告の主集計に混入させず、個別の原証拠を各保存先に残す。
- 原証拠、Quality Full保存証拠、設定、benchmarkは変更・削除していない。

関連記録：[R1再実施報告](ordering_3_r1_relaunch.md)、[Ordering-2最終報告](ordering_2_final.md)、[開発計画](../開発計画.md)、[Phase 8以降の技術研究計画](../phase8_plus_research.md)。
