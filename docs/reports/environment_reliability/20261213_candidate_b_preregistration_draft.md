# Candidate-B 独立評価の事前登録案（未登録）

## 状態

この文書は将来の審査用案であり、実験登録、評価許可、実行指示ではない。Candidate-A2は環境条件を満たさず、記述的な開発比較として終了したため、現在のMTをCandidate-Bの独立評価対象として登録しない。Candidate-A3、Candidate-B、独立100局は本件では実行しない。

## 開始前に満たす条件

1. 別Goalで候補を再検証し、全ペアのCPU比が既存の1.20以下であること、電源状態・スタンバイ条件を満たすことを確認する。閾値を緩和しない。
2. 候補のsource、config、実行資産、Fの凍結ZIPのSHA-256を記録し、MTのW0・探索設定・評価関数を変更しない。
3. `docs/harness_contracts.md` の正式confirmatory単独評価/source schema 5を使い、quality/statistics/decisionを区別する。資格は母集合、選択、coverage、独立referee、棋譜・プロトコル、予算・測定source、環境、安全条件のANDで判定する。
4. held-out purposeの未使用序盤50ペアを選定し、A1/A2、Smoke、過去の開発・独立評価で使ったcaseとD4 orbit重複がないことを対局前に監査する。母集団hash、選択seed、ペア・先後・role seed、順序を登録後に変更しない。
5. 50ペア・100局、MT vs 凍結F、先後交換、直列実行、独立refereeを用いる。対局外部制限は既存正式契約と凍結登録に従い、登録JSONに秒数とsourceを明記する。
6. 全予定局を完了し、適格性・統計・数値基準を満たした場合だけ結論を出す。勝ち点率55%以上、平均石差正を研究上の候補基準として登録する。confirmatory正式資格と正式区間は契約の固定規則を別に満たすこと。結果を見て再試行、設定、閾値、序盤集合を変えない。

## 事前登録前に未確定の項目

対象MT候補の進出資格、F/MTの確定hash、held-out母集団・50序盤の選択seed、独立評価の実行環境、既存正式budget profile、登録JSONのsource commitは未確定である。これらが埋まり、品質契約でschema・資格・予定coverageを検証してから、実行用の新規registrationを作成する。上の条件案のみでは対局を開始できない。
