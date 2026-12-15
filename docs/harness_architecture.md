# リバーシ評価ハーネスの現行アーキテクチャ

更新日: 2026-10-14。schema5 / trace4 / validation3、評価経路のコード基準は8712843＋品質導入時の非意味的なlint整理・型注釈。第2〜6節は現行評価モデルで、状態はPython enumの追加を意味しない。第11節は品質ゲートの実装前に確定した設計で、実装状況はQUALITY_PROGRESS.mdで区別する。AI・GUI・評価契約は変更しない。

[操作手順](ハーネス.md)、[データ契約](harness_contracts.md)、[最新実行報告](reports/ハーネス正常化完了報告.md)を参照する。整理前の図・監査・旧版説明は[修正モデルの履歴](archive/ハーネス整合性修正モデル.md)に保管し、現行の指示には使わない。AI分離は別の[未実装設計案](リバーシAI分離設計.md)である。

## 1. 責務と境界

2026-10-20更新: Phase 1Aの選択器分離とPhase 1Bの位置評価selectorは実装済み。現行import図・正式評価図はハーネス側の責務を表し、AI内部の現行呼出は第14節、Phase 1時点の履歴は第13節を参照する。位置評価の実装・検証結果は[Phase 1B実装報告](phase1_handoff.md)を参照する。

| モジュール | 現行責務・主な呼出 |
|---|---|
| evaluate | preflight、独立A/B取得、序盤再生/双方盤面同期、probe、checkpoint、報告保存。compare_reportsはanalysisへ委譲 |
| protocol | PlayerのPopen/通信/回収と親証拠、command_id、clock descriptor/登録判定、純粋host形式/時間検査 |
| seeded_player | 環境seed/contextを対象scriptへ引き継いでrunpy実行。取得fingerprintにも含まれる |
| referee | 本体をimportしない独立ルール・合法手・盤面更新・終局/勝敗判定 |
| openings | 合法な固定序盤母集合、D4重複排除、case/orbit/hash、非復元抽出manifest |
| search_budget | 設定正規化/予算互換、raw trace4の型別dispatch、子lifecycle/全CC・CR、探索/load/要求対応検査 |
| contracts | decode、必要role/検証軸、母集合/全予定coverage/棋譜/両通信、原rawとcache/summaryのfresh照合、共通writer |
| analysis | 公開原report wrapper、private共通Assessment、正式AND、単独/対応推定、再解析/比較serializer |
| statistics | 得点・ペア・有限母集合区間の算術。computed/arithmetic_onlyであり正式資格の発行元ではない |
| reversi_player | 対戦プログラムとGUI。通常提出mainは時間対応の反復深化を使い、明示depth/time設定では原trace4を生成する。Board直接構築とunknown空searchは固定深度2を保つ。web.Processはharness.Playerとは別経路。明示指定時はPhase 6の子プロセスを使う。[実験用プロセスの依存図](phase6_design.md#実験用の選択とプロセス)を参照 |
| tests/fixtures | budget_playerは計測契約の模擬producer、fault_playerは異常注入。実AIの強さ・counter真正性を証明しない |

protocolからcontracts/analysis/evaluateへ逆importしない。contractsからstatisticsへ直接依存せず、検証と算術を分離する。現在のimport DAGに循環はない。canonical JSON等の小さな表現処理は複数箇所に残るが、正式判定・比較条件・集計を別々に再定義しない。

Phase 6の型境界（先行設計を実装反映済み）: search_budgetの型付けでは既存の数値/端点検査を型ガードへ接続し、検査済みの局所値を再束縛する。原traceやsearch metadataを正常値へ再構築せず、未知値はobjectとして残す。型だけでrawを検証済みにしない。既存述語の値域・短絡順序・例外・unknown/failed/exempt、別々の探索/load/外部応答の区間と正式入口への伝播は維持する。依存図・データフロー図・sequence・状態図の新しい経路は不要であり、変更するのは同じ検査内部の型境界だけである。検証の到達状態はQUALITY_PROGRESS.mdのPhase 6を参照する。


## 2. モジュール依存と主要呼出

実線はharness内のimport、点線はPopen・runpy・標準入出力という別プロセスの経路。contractsの関数内importも含む。図の外部scriptは引数で選択する対象であり、新しいPythonモジュールではない。webはPlayerをimportしない。

```mermaid
flowchart LR
  E["evaluate"] --> A["analysis"]
  E --> C["contracts"]
  E --> P["protocol"]
  E --> B["search_budget"]
  E --> O["openings"]
  E --> R["referee"]
  E -->|"予備pair_scoresのみ"| S["statistics"]
  A --> C
  A --> S
  C --> P
  C --> B
  C --> O
  C --> R
  B --> P
  O --> R
  P -.->|"seed指定 / Popen"| SP["seeded_player"]
  SP -.->|"runpy.run_path"| AI["外部script<br/>reversi.py・fault_player等"]
  SP -.->|"runpy.run_path"| F["budget_player<br/>試験専用producer"]
  P -.->|"seedなし / 直接Popen"| AI
  P -.->|"seedなし / 直接Popen"| F
  F --> R
  F --> B
  F --> P
  W["web.Process<br/>GUI専用経路"] -.->|"既定reversi.py / Popen / stdin・stdout"| AI
```

evaluateのstatistics呼出は取得記録の予備ペア分類であり、正式資格の発行ではない。通常のevaluateはseedを渡すが、Player自体はseedなしの直接起動も持つ。fixture内のimportは試験用で、実AIがrefereeを利用するという図ではない。主要な関数呼出とデータの契約は以下の各図に分ける。


## 3. 取得・保存・再解析・統計のデータフロー

Phase 9の型境界（個別承認・先行設計を実装反映済み）: evaluateの取得途中辞書・正常な親証拠・失敗診断・保存用報告を区別し、既存のACQ→fresh Inspection→Assessmentの向きを維持する。通常形状を検証済み証明とせず、序盤positionと統計fieldの未知値は局所の反復/添字/既存比較演算だけへ接続する。部分gameのscore/pairのNone、trace不在artifact、probe失敗時の部分親証拠を型でも保持する。直接依存の共有型はこの実際の生成形状と読取専用境界だけ精緻化し、正常値へ補修しない。

_callは位置引数列と返却型を保つ汎用ラッパーとし、起動closureは必要なら同じ既定値捕捉を持つ注釈可能な局所関数へ表現する。_evaluateのoperation=Noneは元のupdate属性例外を維持する局所境界で扱う。Pathの局所束縛・親commandへの既存phase追記を静的に表し、採時・通信・回収・checkpointの順序を変えない。新しいimport辺・取得経路・資格入口・状態遷移は不要なので既存Mermaidの辺/状態を追加しない。型成功、API return、complete checkpoint、final保存、正式資格を混同しない。実装・検証の到達状態はQUALITY_PROGRESS.mdのPhase 9を参照する。

評価APIが返す辞書、run checkpoint、CLIが保存する最終JSONは別物である。新規評価は**最終JSONを保存する前**にsummary生成と正式判定を行う。保存済み評価の再解析だけが最終source JSONを入口にする。

```mermaid
flowchart TD
  INPUT["script・設定・固定母集合<br/>games・seed・profile"] --> PRE["evaluate._evaluate<br/>preflight / 母集合検証・抽出"]
  PRE --> PREP["prepare<br/>report骨格・run領域・母集合archive・一時設定"]
  PREP --> COL["confirmatory / confirmatory-timeでprobe<br/>各pairのleg0/1を独立A/Bで取得"]
  COL --> RAW["raw traceファイル<br/>親lifecycle・commands・棋譜はメモリ"]
  COL --> CP["各legの_write_progress<br/>summarizeによる参考snapshot"]
  RAW --> ACQ["contracts._acquisition_summary<br/>private core / 保存summary照合だけ省略"]
  PREP -->|"条件・母集合archive"| ACQ
  ACQ --> REPORT["summaryを設定した<br/>evaluation schema5辞書"]
  REPORT --> EST["analysis.estimate<br/>fresh inspection・Assessment・適格なら数式"]
  RAW --> EST
  PREP -->|"母集合archive"| EST
  EST --> READY["statistics・数値基準・decisionを付与<br/>complete checkpoint / API return"]
  READY --> CP
  READY --> EA["evaluate CLI<br/>fresh assess_evaluation / request_success"]
  RAW --> EA
  EA --> FW["write_report_exclusive<br/>最終evaluation JSON"]
  SOURCE["保存済みsource JSON<br/>旧版を含む原評価"] --> REA["analysis.reanalysis_report / compare<br/>fresh inspection・Assessment"]
  ART["原母集合・raw証跡<br/>同一呼出内bytes cache"] --> REA
  REA --> NEW["新しいanalysis / comparison辞書<br/>source hash・検証版・解析ID"]
  NEW --> AW["CLIのexclusive writer<br/>原評価とは別JSON"]
```

- ACQと公開inspectionは同じ_private coreで、母集合/coverage・棋譜/通信・raw予算・4時間軸・派生集計を検査する。ACQはsummary未生成のため照合を省くが、時間検証を省略しない。
- 公開inspectionは保存された状態・measurements・summaryとfresh派生値を照合する。別API呼出へ保存Inspectionを資格として渡さず、各呼出でsnapshot/原bytesを読み直す。
- 進行中checkpointのsummarizeは参考cacheで、ACQのcanonical summaryや最終publicationと同じではない。complete checkpointの書込、API return、final JSONの保存成功も別の段階。
- 判定・数値基準・decisionはwriterより前に組み立てる。writerは採用を決めない。evaluationのstatus.decisionとcomparisonのdecisionはundeterminedで、analysis JSONには同じdecisionフィールドを追加していない。
- 新規評価のformal gateも保存後再解析と同じinspection/Assessmentへ合流する。ただし原reportがメモリ辞書か保存JSONか、source/解析IDの作り方は区別する。


### 研究ランナーの環境監視

研究ランナーは `tools.experiment_environment` の電源・CPU・スタンバイ観測を使う。ランナーが明示して渡した場合、`tools.development_pairs` はワーカーごとに新規試行を監視し、`evaluate` は開局と着手の境界で監視側へ制御を返す。安全停止は既存の対局中断経路で子プロセスを回収し、取得済みの記録を保存する。attemptの完了・原証拠封印、環境適格性、採点資格、再試行状態、ペアの最終確定は別々に扱う。環境不適格attemptの証拠は変更せず、ペア直下の `pair_resolution.json` で再試行理由・回数・選択attemptを記録する。再開時は台帳と各attemptを検証し、最初の環境適格attemptだけを選ぶ。既存の実験結果を自動で再選択しない。[研究ランナーの環境条件](harness_contracts.md#研究ランナーの環境条件)

~~~mermaid
flowchart LR
    Campaign["研究ランナー"] --> Pair["development_pairs"]
    Campaign --> Guard["experiment_environment"]
    Pair --> Guard
    Guard -->|開局・着手前の確認| Game["evaluate.play_game"]
    Game -->|安全停止・回収| Partial["既存の部分checkpoint"]
    Guard -->|電源・CPU・スタンバイ| Log["environmentの観測と試行内の証拠"]
    Pair -->|attempt原証拠を封印| Receipt["complete.json"]
    Pair -->|環境・採点・再試行・確定状態| Resolution["pair_resolution.json"]
~~~

### 固定深度の開発用ペア取得

`tools.phase11_compare` の `--workers` はD1・D3の先後ペアを `tools.development_pairs` に渡す。各ワーカーはペア内の2局を直列に取得し、既存の `evaluate.evaluate` が局ごとにAIを起動して通信と盤面を検証する。

~~~mermaid
flowchart LR
    P["予定順・設定・入力SHA-256"] --> C["開発用のペア取得"]
    C --> W["ワーカーごとに独立したペア"]
    W --> H["evaluate.evaluateで先後2局"]
    H --> V["完了判定と原証拠のSHA-256"]
    V --> R["予定順に集計"]
    V --> S["再開時に原証拠を再検証"]
    S --> R
    S --> W
~~~

取得、完了記録、再開時の再検証は同じペアのロック内で行う。通常の再解析では従来どおり各ペアの評価レポートと原証拠を検証する。

## 4. プロセス起動・初期化・通信・探索・終了

これは**現行budget_playerの正常系**に着目した図。reversi.pyがtrace4を出すという図ではない。親子時刻は対応clock/domain/session/threadを照合してから比較し、正常fixtureの計測範囲と将来の実AI選択器の範囲を同一視しない。
以下のpipe境界注記はPhase 5の承認後に設計を先行更新し、現在のprotocol.pyへ反映したものである。検証の到達状態はQUALITY_PROGRESS.mdのPhase 5を参照し、図の存在だけで完了としない。

```mermaid
sequenceDiagram
    participant E as evaluate / play_game
    participant H as 親Player
    participant C as budget_player
    participant I as contracts共通検証

    E->>H: Playerにrun/domain・case/role contextを渡す
    H->>H: sessionを採番 / generation=0 / SP
    H->>C: Popen（seed指定時はadapter経由）
    par 親の起動経路
        H->>H: PR / stdout・stderr reader起動
        H->>H: HE0_name / HS_name
        H->>H: stdin境界確認（write/flushごと、採時なし）
        H->>C: name送信（ready前でもよい）
    and 子の初期化経路
        C->>C: CE（最初の計測hook）
        C->>C: config/context・盤面を初期化
        opt model_id指定
            C->>C: startup load_start / read_bytes / load_end
        end
        C->>C: IR / config headerを追記・flush
    end
    Note over H,C: CEとPR、IRとHS_nameの相対順は固定しない
    C->>C: CC_name / response決定 / CR_name
    C->>C: command traceを追記・flush
    C-->>H: name応答
    H->>H: HR_name / 形式検査 / HE1_name = startup_end
    loop quit以外の各要求
        H->>H: HE0 / HS
        H->>H: stdin境界確認（write/flushごと、採時なし）
        H->>C: stdin要求
        C->>C: CC / 要求を解釈
        alt genmove
            C->>C: SS / 合法手列挙・盤面適用 / SE
            opt none通常除外以外、またはprobe
                C->>C: genmoveイベントへ探索端点・模擬counterを設定
            end
        else name / ask / play / showboard / result
            C->>C: 要求処理（playなら盤面更新）
        end
        C->>C: CR / commandまたはgenmove traceを追記・flush
        C-->>H: stdout応答
        H->>H: HR / 形式検査 / HE1
    end
    H->>H: HE0_quit / HS_quit
    H->>H: stdin境界確認（write/flushごと、採時なし）
    H->>C: quit（stdout応答なし）
    C->>C: CC_quit / command traceを追記
    C->>C: CSを採時 / process_exit_ready追記 / trace close
    C-->>H: プロセス終了（実終了点は計測しない）
    H->>H: wait後EO / quit external=EO-HE0_quit
    H->>H: reader回収 / 各pipeのclose境界確認 / cleanup_end
    E->>H: evidenceを取得
    H-->>E: 親lifecycle・全commands
    E->>I: report context・親証拠・原rawを共通coreへ
    I->>I: host/child lifecycle・要求区間・A/B因果辺を検証
    Note over E,I: 全runの他品質軸・profileと合わせて正式資格を判定
```

通常要求の外部応答はHE1−HE0、wireはHR−HS。quitにはHR/HE1/wireを補造せず、外部経過はEO−HE0。SP/PRはPopen前/戻り、CEはOS最初の命令ではなくfixtureの計測hook、IRはheader出力前のready採時である。

fixtureのSS〜SEは合法手列挙・盤面適用も含む。startup load・trace書込・stdoutはこの探索区間の外である。現行fixtureはcommand loadを行わない。検証器にはcommand loadの区間検査があるが、headerの初期loadも別に満たす必要があり、lazy loadをそのまま正式対応済みとしない。

起動失敗/timeout/異常終了ではこの正常列を完遂せず、abortや診断へ進む。正常quit/子CSを補造しない。CSは終了準備、EOは親の最初の終了観測で、cleanup全体とも異なる。正確な時計条件・不変条件は[契約第5節](harness_contracts.md#temporal-invariants)、要求と保存の分岐は第6節を参照する。

Phase 5の境界設計: readerは各readline直前、送信はwrite/flushごと、回収は各close直前にpipeの非Noneを確認する。pipeをcacheせず、公開process属性を読む順序を維持する。Noneなら既存と同じ操作名のAttributeErrorを送出し、skipや正常値への置換、新しい正常終了状態を追加しない。close失敗後に_closedやcleanup_endを補造しない。例外の型・メッセージ・name/obj・伝播は維持するが、helper導入によるtracebackの位置/フレームは同一とはしない。
SP/PR/HE0/HS/HR/HE1/EOと既存のperf_counter呼出位置・回数は維持し、境界helper自身は採時しない。送信側確認の処理コストは既存の外部/wire区間内に含まれる。値の完全一致や無コストを保証せず、期限・単位・区間の定義は変えない。
OS条件は実CPythonのWindowsをsys.platform=='win32'、その他を既存POSIX経路とする。未対応OSの正式資格を増やさず、OSを偽装した不整合なos.name/sys.platformの組合せを互換性の保証対象にしない。
生のlifecycleは自由拡張dict[str, object]のまま保持・複写する。終了観測後にcommandへ転記する時刻だけの局所castは値の検査・修復・正式資格を意味せず、保存値は共通検証が再確認する。時計/整数/期限の型ガードは既存の述語と同じ値域を表し、unknown/failedの条件・データフロー・状態図は維持する。


## 5. 正式公開入口と信頼境界

Phase 7の型境界（先行設計後に実装）: contractsの入力形状・生成途中のInspection・通常の返却形状を静的に区別する。通常形状の注釈は入力の検証成功や正式資格を意味しない。原値は従来どおりdecodeからfresh検証へ渡し、欠損・不正な形状も既存の経路で拒否する。型ガード化/局所束縛は既存述語の意味・拒否順・例外・detailを維持し、raw全体を有効reportへcastしない。母集合N/coverage、保存traceとsummary、4時間軸、旧schema、取得前summaryのprivate経路と公開入口の差を変えない。依存・データフロー・sequence・状態図に新しい到達経路はなく、検証省略入口を追加しない。検証結果はQUALITY_PROGRESS.mdのPhase 7を参照する。

既存のcontracts→search_budget→protocolの向きは維持する。command列は読み取り専用Sequenceとして型を受け渡し、生成reason列は基礎時間型のまま拡張metadataを保持する。構造全体のcastやデータの複製で型差を隠さず、時間結果の既知4軸を元の順で構築する。None get境界にも採時や正常値への修復を追加しない。

Phase 8の型境界（先行設計後に実装）: analysisの型付けは同じfresh Inspectionと正式ANDを使い、型ガード/局所束縛と既存属性・添字・update操作の限定境界で表現する。snapshotを有効reportへcastしない。contractsの比較関数は未知値を持つMappingを受け取り、decode済みgame配列という生成根拠だけをSequence[Mapping[str, object]]として共有する。statisticsはこの読取専用の未検証入力を受け、得点・case/ペアIDの原値を保持する。算術結果の辞書をコピー/全体castせず、同じ辞書への既存updateを行う。これらは相互運用に必要な直接依存の型境界で、探索・通信・資格条件の変更や次フェーズの実装ではない。依存DAG・データフロー・sequence・状態の経路は変わらないため、Mermaidへ新しい状態/辺を追加しない。検証状況はQUALITY_PROGRESS.mdのPhase 8を参照する。

次は正式資格を発行する経路の図で、すべての関数がCLIの保存まで行うという意味ではない。図のInspection/Assessmentは辞書の説明名であり、追加クラスではない。

```mermaid
flowchart LR
    SRC["原evaluation report(s)<br/>confidence・要求・evidence_root"] --> ONE["単独公開wrapper<br/>assess / eligibility / estimate / reanalysis"]
    SRC --> PAIR["比較公開wrapper<br/>assess_comparison / paired / compare"]
    ONE --> INS["contracts.inspect_evaluation<br/>source snapshot + 原artifact bytes cache"]
    PAIR -->|"各sourceを独立にfresh検証"| INS
    INS --> AE["_assess_inspection<br/>_formal_eligibility・参考可否・要求成否"]
    INS --> AC["_assess_pair_inspections<br/>両側AE + comparison_mismatches"]
    AE -->|"正式eligibleの場合だけ"| NUM["statisticsの数式<br/>computed / arithmetic_only"]
    AC -->|"pair eligibleの場合だけ"| NUM
    NUM --> PROMOTE["_estimate_inspection / _paired_inspections<br/>computedなら正式available、他は不可結果"]
    AE -->|"判定のみ・CI未要求・不適格"| OUT["公開APIの返却値<br/>reanalysis_report / compare等のdict組立"]
    AC -->|"判定のみ・不一致・不適格"| OUT
    PROMOTE --> OUT
    OUT --> CLI["CLIのみexclusive writer<br/>保存と終了0/1/2は別契約"]
    FACADE["evaluate.compare_reports<br/>comparison_report"] -->|"fresh compareへ委譲"| PAIR
    RESULT["comparison_reportのcaller result"] -.->|"fresh値との一致確認だけ<br/>資格入力ではない"| FACADE
    SPOOF["保存Inspection/Assessment<br/>caller製CI・eligible bool"] -.->|"正式資格の証明として利用しない"| ONE
    SPOOF -.->|"正式資格の証明として利用しない"| PAIR
    DIRECT["数式APIの直接呼出"] --> ARITH["算術結果のみ<br/>母集合/raw検証も正式昇格もなし"]
```

単独と比較は同じfresh検証を利用するが、比較は両側の単独条件に加え相互条件を要求する。比較呼出内では同じInspection対をprivate核で再利用できるが、別呼出の保存Inspection/Assessmentを認可しない。

comparison_reportのresultは、fresh結果と一致するsubsetなら確認用として受け入れ、不一致ならValueErrorとなる。caller値を使って資格や予約フィールドを上書きする機能ではない。単独の数式APIのeligible引数は算術条件にすぎず、正式availableの証明にならない。

同値性は同じsource/artifact bytes・検証器・要求/specについて確認する。単独資格とpair資格、別confidence、改変された原証拠を同一要求と呼ばない。time/deploymentの別runに棋譜完全一致を要求しない。


## 6. 正常完了・検証不能・失敗・保存の状態

これはCLI経路の説明で、Pythonの保存enumではない。純粋な解析APIはdictを返し、終了コードや最終ファイル保存を行わない。qualityのverified/unknown/failed、formal_eligibility、statistics.status、request_successを別に扱う。

```mermaid
stateDiagram-v2
  [*] --> Preflight
  Preflight --> InputRejected: 入力不正・未対応root・既存出力
  state "開始前拒否 / CLI2 / 新出力なし" as InputRejected
  InputRejected --> [*]
  Preflight --> Started: 入力確認後のprepareまたは解析開始
  Started --> Inspection: fresh原証跡検証
  Inspection --> QualityVerified: 必須検証の確認完了
  Inspection --> QualityUnknown: 証拠不足・未知時計・順序曖昧
  Inspection --> QualityFailed: 通信/予算/raw/時間等の既知矛盾
  state "quality verified" as QualityVerified
  state "quality unknown / 理由保持" as QualityUnknown
  state "quality failed / 理由保持" as QualityFailed
  QualityVerified --> Assessment
  QualityUnknown --> Assessment
  QualityFailed --> Assessment
  note right of Assessment
    qualityはverified / unknown / failed
    理由と参考可否を保持
    qualityとformal資格は別
  end note
  Assessment --> Formal: quality verified等の全AND / pair eligible
  Assessment --> NoFormal: ineligible または not_requested
  state "正式数式へ進めない / 理由保持" as NoFormal
  Formal --> Arithmetic: 検証済みN・派生gameを数式へ
  Arithmetic --> Available: computedから正式availableへ
  Arithmetic --> StatsUnavailable: computed以外はCIなし
  NoFormal --> Assemble: 未要求はdescriptive_only、その他は不可理由
  Available --> Assemble: 正式CIと数値基準
  StatsUnavailable --> Assemble: 不可理由・CIなし
  state "結果組立 / 自動採用なし" as Assemble
  Assemble --> Saved: exclusive writer成功
  Saved --> Success: Assessmentのrequest_successがtrue / 0
  Saved --> Unavailable: 必須要求不成立 / 1
  Success --> [*]
  Unavailable --> [*]
  Started --> OperationFailed: prepare I/O
  Inspection --> OperationFailed: CLIが扱う運用例外
  Assemble --> OperationFailed: checkpoint / final書込・flush/fsync失敗
  state "保存/運用障害 / CLI1・phase/cause" as OperationFailed
  OperationFailed --> [*]
```

- 正常descriptiveや互換旧参考評価は、正式資格なしでも要求を満たせば0。任意の内部証拠unknownを、一律に実行失敗へ変換しない。
- 正式/strict要求の証拠不足・矛盾や、比較条件不一致は要求不成立として1。参考可否は別に保存する。descriptive_onlyという統計ラベルだけでは参考集計や要求成功を保証しない。
- 数値基準met/not_metと最終採用は別。基準未達だけで終了1にせず、decisionは自動採用しない。
- input/root不正・未対応root・開始前既存出力は2。旧schemaのoptional予算設定も[共通入力契約](harness_contracts.md#legacy-optional-budget)で存在値を検査する。正常な欠落と不正型を区別する。
- 取得のrun prepareはPopen前でも開始後の運用段階。独立checkpointのcomplete、API return、final保存成功は別で、書込途中のファイルが存在してもpublication成功にはしない。
- 元の失敗・原traceを派生値で修復しない。異常取得の診断は正常quit/全数/verifiedの証拠として利用しない。

## 7. モジュール間データの受け渡し

| 生成元 | データ・加工 | 利用先・不変条件 |
|---|---|---|
| openings | Population v1 / OpeningEntry / SelectionManifest | evaluateは両AIへ同じ序盤を再生。contractsは実archiveからNと全ケース/抽出を再照合 |
| Player / producer | 親ProcessEvidenceと全CommandRecord / raw trace4 | contracts/search_budgetはrun/slot/session/command/clockと同じ要求へjoin |
| contracts共通core | 観測・派生game・canonical summary | sourceの状態/集計と照合。role→game→report階層を黙って更正しない |
| contracts公開inspection | 品質各軸、4時間軸、reasons、verified N、coverage | analysisの共通AND。Nだけ、時間だけ、n=Nだけ、保存verifiedだけでは正式不可 |
| analysis private核 | Assessment / formal資格 / source lineage | 正式適格な派生gameだけをstatisticsへ。pairは両単独と相互条件を要求 |
| analysis / evaluate | 新reportと独立した解析spec | 共通writerで別出力へ保存。元報告/証拠は不変 |

メモリのtupleとJSON配列は保存時に表現が変わる。全値のJSON照合と、入力に対する厳密なint/bool・container検査を混同しない。GUI座標/score、色B/Wと役割A/B、caseとorbit、取得条件と解析条件は別の概念である。

## 8. 現在の保証と残る課題

- 母集合N/manifest/coverage・盤面/両通信・予算/raw意味・起動/要求間/終了・cache/summary・公開入口の回帰はある。実行範囲は[検証記録](reports/ハーネス検証記録.md)と[正常化報告](reports/ハーネス正常化完了報告.md)で確認する。
- Phase 4の実AIはdepth1〜4の計測に対応する。実AI取得の資格は個別に判定し、fixtureの正式成功を実AIの正式予算対応や強さとしない。
- 新規clock descriptorのlifecycle_v2登録はlocal CPython3.13.5/Windows/QPCと有効周波数を要求する。低水準clock_statusには旧enclosed_v1の互換判定もある。実際の識別条件は契約第5節で確認し、未知clock・lazy/background/GPU scope・全case決定性・counter/ログ真正性・全AI依存自動固定を保証しない。
- GUIのdepth/temperature接続、通常応答timeout、ブラウザ描画/操作はharnessの機能で補完済みとしない。
- 旧schemaの予算設定に関する監査F02は共通decode_inputと専用回帰で対応。旧rawの完全検証を保証したわけではない。scopeの実AI/fixture差、独立baseline、学習/評価集合リーク、多重主張等は必要段階で再確認する。

## 9. 新しいモジュール・評価方式を追加する際の確認

1. 関係する課題仕様、[契約](harness_contracts.md)、対象実装を読む。
2. 必要role/phase、case/pair/seed、session/command、時計と計測scope、予算/counter定義を確定する。
3. source/cache/rawの生成元と消費先を表で確認し、共通inspection/Assessmentへ合流させる。
4. 正常schema5、欠損unknown、既知矛盾failed、旧schema、保存障害、全公開入口/CLIの回帰を確認する。
5. 意味・構造・依存・契約を変えるときは図・契約を先に更新して照合し、その後実装する。注釈/formatだけならモデル変更不要の理由を記録する。予定設計と実装状況を区別し、過去の成功を新保証へ流用しない。

履歴はarchive、実行証拠はreports、日常の操作はハーネス.md、現行データ契約はharness_contracts.mdに分ける。追加ファイルや大規模な責務分割は必要性を測ってから行う。

## 10. 今回の照合で修正したずれと根拠

| 修正点 | コード/契約の根拠 |
|---|---|
| seedなしPlayerの直接Popen、実線importと点線プロセスの区別 | protocol.Player.__init__、seeded_player.main。harnessのimport辺はASTで照合 |
| final保存をinspectionの前提にしていた取得図、checkpointとfinalの混同 | evaluate._evaluateの_acquisition_summary→analysis.estimate→complete checkpoint→return、evaluate.mainのassess→writer |
| fixtureの探索・header/load・quitの端点 | budget_player.main、Player._exchange/finish、validate_command_record。quitはEO−HE0、通常要求だけHE1−HE0 |
| 数式computedから正式availableへの昇格と公開builderの実責務 | analysis._estimate_inspection/_paired_inspections、compare/reanalysis_report/comparison_report。serializerを架空のprivateモジュールとしない |
| 正常参考評価・未要求・unknownと終了成功の分岐 | analysis._assess_inspection/_assess_pair_inspections、両CLI。quality/formal/statistics/requestを分離 |
| kind=unknown、pair_id_for、解析IDの取得/再解析差、時計patch条件、数値基準 | search_budget.KINDS、contracts.pair_id_for、evaluate._evaluate、analysis._analysis_lineage、protocol.clock_status。契約表も更新 |

コードの不変条件と回帰テストを根拠とし、図だけで整合性を保証しない。今回の更新範囲は本書とharness_contracts.mdのみ。AI本体の分離やハーネスの新機能を実装したものではない。

今回実行した関連回帰は62成功・0失敗・226除外（31.73秒）。コマンドは `python -B -m pytest -q tests/test_harness.py -k 'legacy_optional_budget or schema5_reference_generation_roundtrip or schema5_cli_saves_reloads_and_reanalyses or temporal_public_apis_and_saved_clis_agree or consistency_formal_entry_closure_and_arithmetic_boundary or temporal_real_startup_model_load_is_separate_from_search or consistency_prepare_failure_is_after_preflight' -p no:cacheprovider`。全341件の再実行ではなく、上記の入口・時間・保存・互換性に関係する既存テストを選択した。Mermaidの実レンダリングは今回未確認で、図の構造・リンク・コード対応を照合する。

## 11. 開発用品質ゲート（現行実装）

資料配置の整理（2026-10-16、参照変更に先行して確定）: ルートのAGENTS.mdとREADME.mdを入口とし、現行資料・品質進捗・授業メモをdocs/へ集約する。課題仕様の実ファイルと品質snapshotのキーはdocs/プログラム開発方法.mdへ移す。下図のsnapshotとmanifestはその新パスを使い、検査の順序・必須10検査・正式評価の経路・schemaは変更しない。model_contract_hashesは既存のdocs/接頭辞による抽出を維持するため、移動後は課題仕様も含む。既存のimport図・状態遷移の変更は不要で、過去の証拠のパス/hashを書き換えない。Phase 10のscope検査はこの整理では実装しない。反映状況と新旧の実行結果は[品質進捗](QUALITY_PROGRESS.md)を参照する。

本節の図と契約はGoal 5のコード追加に先行して確定・照合した。対応するtools.qualityと27ゲート回帰は実装済みで、統合ゲートもローカル成功を確認した。最新の実行結果・未確認範囲はQUALITY_PROGRESS.mdに記録する。品質runnerを評価器や正式資格発行元へ組み込まず、第2〜6節の経路・schema・fresh検証を変えない。stdlibだけの`tools/quality.py`を入口とし、harnessからtoolsへのimportは禁止。CIも同じrunnerを呼び、独自の成功基準を持たない。

```mermaid
flowchart TD
    DEV["開発者 / Windows CI"] --> Q["tools/quality.py<br/>直接CPython3.13.5・固定dev依存を確認"]
    CFG["pyproject.toml / requirements-dev.txt"] --> Q
    Q --> M["validate_model<br/>AST import辺・主要fresh呼出辺を照合"]
    DOC["docs/harness_architecture.md / docs/harness_contracts.md"] --> M
    CODE["harness / fixture / 公開wrapperコード"] --> M
    Q --> SC["typing_scope 必須検査<br/>本番inventory・明示strict・唯一のGUI例外"]
    SC --> OUT
    Q --> L["Ruff lint / 限定format / strict mypy / pip check"]
    Q --> T["全pytest / tools.evidence_plugin<br/>既存回帰・明示観測・段階別journal"]
    T --> B9["B1: module共有fixture / fresh mypy 1起動<br/>9独立shadow・元の9 node IDを保持"]
    B9 --> BD["パス・追加関数の行・codeの全9診断を照合<br/>欠落/重複/余剰/異常終了は失敗"]
    BD --> BR["step内typing-probes原出力・shadow・hash<br/>case別の期待/観測をjournalへ記録"]
    T --> S["独立smoke<br/>既存の軽量参考対局"]
    M --> OUT["必須結果の集約<br/>全成功のみpassed"]
    L --> OUT
    S --> OUT
    Q --> SNAP["開始時の対象source hash<br/>課題仕様: docs/プログラム開発方法.md"]
    S --> SAME["終了時hashと照合<br/>観測した変更はgate失敗"]
    SNAP --> SAME
    SAME --> OUT
    T --> XML["step別JUnit XML<br/>pytestが判定・生成"]
    S --> XML
    T --> JOURNAL["step別events.jsonl<br/>開始/段階/終了・限定期待/観測"]
    S --> JOURNAL
    Q --> MAN["実行manifest<br/>run/step ID・Git・環境・source/model hash"]
    XML --> EC["tools.evidence.collect<br/>JUnit/journal/終了値・原成果物対応を照合"]
    JOURNAL --> JL["tools.evidence._journal_errors<br/>v1・session/選択の単一性・直列test開始/終了・区間内イベント"]
    JL -->|"原journalと検査理由・補修なし"| EC
    Q -->|"stepログの収集障害marker"| EC
    MAN --> EC
    ORIGINAL["既存checkpoint・raw trace・母集合<br/>変更/無条件複製しない"] -->|"明示登録した参照とhashのみ"| EC
    EC --> EV["evidence.json / evidence.md<br/>テスト結果と収集完全性を別に保持"]
    EV --> OUT
    OUT --> LOG["最後にquality.jsonを排他公開<br/>pending fsync後のlink・予定hash一致"]
    LOG --> EXIT["旧必須検査＋必須証拠＋保存成功: exit0<br/>それ以外: exit1"]
```

各コマンドは直列で実行し、失敗を握り潰さない。環境が不適合なら後続を未実行として明記し成功にしない。時間上限による回収ではrunner所有の子プロセスだけを停止し、Windowsではそのtreeをtaskkillする。taskkill不在/失敗でも直接の子は回収し、tree未確認の失敗を報告する（完全回収済みとは扱わない）。既存評価結果を上書きせず、品質JSONは評価schema5入力ではない。

設計照合時に、終了時hashだけでは途中で変更されたsourceを全検査済みとしてしまう穴を見つけた。実装に先行して開始/終了snapshotの一致を必須条件へ追加した。観測間の一時変更・復元まで検出するファイルロックや改ざん認証ではない。実行中は対象コード/設定/モデルを編集しない。

```mermaid
stateDiagram-v2
    [*] --> PrepareQuality
    PrepareQuality --> Checks: owned出力・対応環境
    PrepareQuality --> GateFailed: 設定/環境/準備不適合
    Checks --> GatePassed: 旧必須終了0・モデル照合成功・snapshot一致
    Checks --> GateFailed: nonzero・不在・timeout・モデル不一致・snapshot不一致
    GateFailed --> SaveEvidence: 未実行/失敗の理由を保持
    GatePassed --> SaveEvidence
    SaveEvidence --> JournalValidation: 原journalを順序どおり検査
    JournalValidation --> EvidenceComplete: 状態遷移・JUnit対応・原参照・保存が正常
    JournalValidation --> EvidenceIncomplete: 重複・早期終了・区間外・未知形式・欠損・不一致
    SaveEvidence --> EvidenceIncomplete: 読取不能・保存不能
    EvidenceComplete --> PublishQuality: evidence検査結果を追加
    EvidenceIncomplete --> PublishQuality: evidence失敗を保持（テスト結果は不変）
    PublishQuality --> QualitySuccess: 全必須成功・最後のquality保存成功 / exit0
    PublishQuality --> QualityFailure: 検査/証拠失敗 / exit1
    PublishQuality --> QualityFailure: 保存失敗・部分ファイル / exit1
    QualitySuccess --> [*]
    QualityFailure --> [*]
```

`validate_model`は第2節の全harness importとfixture3辺の過不足・循環、新moduleの図漏れを検査する。第5節の単独wrapper→fresh inspection、比較wrapper→_inspect_pair→fresh inspection、facade委譲をASTで検査する。図のレンダリングや全関数の制御フロー/意味の証明ではない。T-ID〜T-GATEや品質/統計の状態は全pytestと[品質導入対応表](QUALITY_PROGRESS.md)で照合する。

Windows venvのredirectorではPopen PIDとproducer PIDが異なる事象を確認した。正式identity照合を緩めず、このゲートはvenvランチャーではない直接CPythonを使う。別起動機構の正式対応は未実装であり、この制約を時刻の猶予やhash更新で回避しない。

### 11.A 補助フィードバックとscope検査（2026-10-20先行設計）

監査第12節A1〜A3の実装契約。Fullの既定CLI・従来10工程は保持し、過去のPhase 10案どおり独立した必須typing_scopeを追加して11工程とする。新規本番モジュールとinitializerは明示strictへ登録する。本番ルートはharness/reversi_player/tools、例外は配布GUIのweb.pyだけ。利用者の確認によりreversi_01.pyと102400-games/data.pyは保管用・参考資料として分類し、将来実利用時に再分類する。固定baseline・tests/fixture・生成物・依存環境は本番例外ではなく別用途。未知のPython配置、stub、別名パス、抑制設定はscope失敗へ進む。開始/終了のinventoryと設定も照合する。

```mermaid
flowchart TD
    USER["開発者"] --> F["tools.feedback CLI / pytest selection hook"]
    F --> ROUTE["Git base・差分・未追跡の保守的分類"]
    ROUTE -->|"共有契約・設定・未知・削除等"| FULL["tools.quality.run_gate<br/>独立quality.json / Full 11工程"]
    ROUTE -->|"限定AI・既知テスト・資料"| STATIC["対応環境・モデル・scope・pip・Ruff・strict"]
    ROUTE -->|"明示measure-profile / Full未実行を固定"| STATIC
    STATIC --> PLAN["collect-only / 選択計画<br/>全nodeid・選択・未選択・policy hash"]
    REVIEW["レビュー済みテスト名<br/>Quick / Standard追加 / Full専用"] --> PLAN
    PLAN --> EXEC["同一collectionの選択pytest<br/>Quick / Standard_AI"]
    EXEC --> RAW["JUnit・直列journal / collect_step<br/>原参照はrun内へ同一bytesを保管"]
    RAW --> VERIFY["選択一致・skip・source一致・原参照照合"]
    VERIFY --> FE["feedback.json / 別kind quality_feedback<br/>全工程成功でもFull成功ではない"]
    FE --> RECHECK["verify_feedback<br/>保存summaryを信頼せず再収集・再選択"]
    FULL --> FULLLOG["独立Fullのquality.json<br/>補助報告として再公開しない"]
```

feedback→quality/evidence、pytest→feedback/evidence_pluginの依存のみ追加する。qualityからfeedbackへの逆依存やharness→toolsは作らない。Fullのevidence collector/publication規則をfeedbackへ偽装流用しない。補助経路のpassedはscope内の完走・選択/証拠整合のみで、正式AI資格にもFull成功にも接続しない。未知変更のfallbackは別のFull証拠を発行する。測定専用指定はそのfallbackを抑止できるが、Full未実行と理由を必ず保持する。

状態は planned → collected → executed → evidence_verified → feedback_passed。空選択・誤選択・欠損・skip・実行失敗・snapshot不一致はfeedback_failed、原参照の後日消失は再検証不能として扱う。Full未実行は常に別軸であり成功へ昇格しない。新規テストファイル・共有fixture/品質設定の変更はFullへ戻す。従来の既知AIテスト5ファイルは全件選択、契約テストは明示基底名で選択する。2026-11-06のPhase 2/3分類では、追加のレビュー済み基底名をQuick・Standard追加・Full専用の3群へ登録する。StandardはQuickを包含し、Fullは従来どおり全pytestを実行する。登録済み基底名の欠損・群の重複は拒否し、未登録名は短時間profileへ自動追加しない。レビュー済みテストのファイルを編集した場合も、差分routingは従来どおりFullへ戻す。

### 11.C CI頻度と自動選択（2026-10-20先行設計）

```mermaid
flowchart TD
    EVENTS["main push / PR合成merge / merge_group / manual"] --> CI["Quality / quality<br/>無条件のFull・同じWindows/CPython"]
    CI --> FULLC["tools.quality.run_gate<br/>11必須工程・全pytest・独立smoke"]
    FULLC --> CHECK["GitHub Actionsのquality check<br/>失敗・未実行を成功へ置換しない"]
    CHECK --> RULE["外部main保護: PR必須・strict required quality<br/>設定と最新SHA成功を別途照合"]
    FEATURE["feature push単独"] --> LOCAL["ローカルauto / 必要時manual Full<br/>CI成功を発行しない"]
    LOCAL --> DIFF["base/HEAD/index/worktree/untrackedを和集合化"]
    DIFF -->|"未知・追加/削除・rename・共有・Git不明"| FULLC
    DIFF -->|"selector既存Mのみ"| QUICKC["Quick / 別kind補助証拠"]
    DIFF -->|"他の既知AI境界の既存M"| STANDARDC["Standard_AI / 別kind補助証拠"]
```

11.Aのroutingをautoへ拡張し、相殺したindex/worktree変更を消さない。明示的quick/standardでも未知変更はFullへ戻す。YAMLのpaths/job条件でrequired checkをskipしない。PRのcheckout refをheadへ上書きせず、mainや別イベントの実行をconcurrencyで消さない。workerは追加せず既存直列journalの状態機械を維持する。新しいproduction module/正式資格入口は追加しない。GitHubの外部保護はworkflowと別の責務であり、ローカルFullだけで適用済みとしない。設計・適用証拠は[C記録](reports/20261020_quality_ci_implementation.md)。

### 11.1 検証証拠拡張（先行設計後に実装、2026-10-14）

B1/B2の変更前設計（2026-10-20）: 上図のB9/BD/BRは品質自己テスト内部だけの起動共有を表す。通常のtyping工程は従来のfresh argvを維持し、正式評価のinspection・時計・予算・統計は変更しない。共有fixtureは本番moduleをimportして判定するのではなく、既存typing argvへ9個のshadowを渡す。各testは全9診断集合と自分のパス/行/codeを確認する。共有setup失敗はsetup errorであり、他の診断のnonzeroで成功へ置き換えない。新しい本番module・依存辺・正式入口は増やさない。

原出力・argv・shadow bytes・元source/config hash・case別診断はFullのowned step領域へ保存する。journalには各caseの期待/観測を保存し、通常のJUnit/journal集計へ接続する。余分な保存ファイルの真正性をpublication hashだけで証明する設計ではない。B2の計測は別の新規領域・試験用hook/cProfileで行い、helperの呼出し間cacheやfresh inspectionの共有は導入しない。詳細・実行状態は[Bの実装記録](reports/20261020_quality_probe_optimization.md)を参照する。

上記品質2図を実装に先行して拡張した。導入状態・実行証拠はQUALITY_PROGRESS.mdの「検証証拠自動生成」を参照する。第2〜6節の評価モデル・schema5/trace4/validation3・正式ANDは変更しない。

依存方向はquality→evidence、pytest→evidence_plugin、選定テスト→pluginの明示記録APIである。pluginはpytest既存依存とstdlibを使い、collectorはstdlibだけで成果物を読む。harness→tools、collector→harnessの検証呼出、新しい正式資格入口を追加しない。新しい2moduleもstrict対象へ追加する。

toolsは__init__.pyで明示packageにする。collectorをstrictの直接filesとtools.evidenceのimportから二重のmodule名で検査しないための最小package標識であり、新しい責務・判定・依存辺を持たない。

| 要素 | 実装・責務 | 必須照合 |
|---|---|---|
| MAN | tools.evidence.manifest / quality.run_gate | UUID run/step、Git commit/dirty（読取のみ）、設定/環境/source/model hash、argv/timeout |
| XML | quality.required_steps / run_step | 新規owned stepディレクトリのJUnit。既存XMLを拒否してから起動 |
| JOURNAL | evidence_pluginのpytest hookと明示API | run/step/nodeid/sequence、setup/call/teardown、collection/session終了。flush逐次保存、保存障害はpytestの判定を変更せず収集エラー |
| JL | evidence._journal_errors / collect_step | 順序どおりのsession/selected/active test/phase/終了を検査し、重複・区間外・未対応形式をincompleteへ伝播。正常なfixture内metadataやsetup失敗/skipを許可 |
| EC | evidence.collect | JUnit集計とjournalの段階・nodeid/終了値を照合。call成功・teardown失敗、負例成功、skip、collection失敗、中断を混同しない |
| ORIGINAL | pluginの明示原成果物登録→collector | 実行に関係するcheckpoint/runとraw/population hashだけを関連付ける。登録時hashと終了後bytesの差は不一致、意味検証済みという証明にはしない |
| EV | evidence.render_markdown / quality保存 | JSONとMarkdownは同じ観測辞書から生成。期待値推測、任意local抽出、原証跡修復をしない |
| LOG/EXIT | quality.run_gate / main | quality.json v1のfield構造を維持し必須evidence StepResultを追加。各派生ファイルはowned pendingへfsync/close後に排他hardlinkで公開し、最後のquality bytesが予定hashと一致して完成。保存不能ならstderr/終了1 |

XMLだけでは開始したまま未完のテストや正確なnodeid/段階を保証できないため、軽量journalを併用する。成功した重要テストの明示記録欠落も証拠不足とする。通常のpytestをpluginなしで実行した場合は明示APIをno-opにし、既存合否を維持する。

証拠完全性は取得範囲の完了であり、全local変数・全Hypothesis例・全AI stderr・原証拠真正性を意味しない。未実行と中断には理由を残す。JUnitはsession終了時の出力で、強制停止では欠損し得る。run領域の準備以前や書込不能、OS障害、停電で完全な証拠を保証しない。参照先の後日の消失は再確認失敗として扱い、原traceを無条件にコピーしない。

初回証拠導入時の品質回帰は旧27＋証拠39の66件。重要48ケースは実plugin/JUnitで期待先行・観測・原12参照を確認した。11.2節の後続修正・回帰を含む最新結果はQUALITY_PROGRESS.mdで確認する。正式評価の既存18import/10fresh呼出は不変。追加品質依存はquality→evidence、選定test/pytest→pluginで、collectorのharness逆依存はない。

### 11.2 journal状態遷移の修正モデル（先行確定後に実装）

11節の品質2図を先に更新し、ECの前提にJLを追加した。修正前collectorがphaseだけを抽出しfinishedをboolに潰していたため、終了重複・早期終了・終了後イベント・test間の交差を見落としていた問題への修正モデルである。実装・回帰の完了状況はQUALITY_PROGRESS.mdの追記に記録し、過去66件の成功を今回の検査の証拠には使わない。

JLは同じevidenceモジュール内のprivate関数_journal_errorsとして実装し、collect_stepが集約前に呼ぶ。元journalを変更せずエラーをECへ返す。開始session→collection→selected→直列test区間→終了sessionを検査する。各testは開始→必要phase報告→終了の順序を守り、期待/観測/原参照は同じtestの開始から終了までに限る。phase報告は段階の実行後なので、fixture内metadataはsetup報告前やteardown報告前にも正常に発生する。setup失敗/skipはcallなしのsetup→teardown→終了を許可する。複数観測や失敗の整合した証拠は拒否しない。

session/selected/testの重複、実行区間の交差、終了後イベント、未知kind/format_versionはincompleteへ伝播し、gateを失敗にする。途中停止は不足を記録し、終了イベントを補造しない。元pytest結果、評価schema5/trace4/validation3、正式資格入口、公開hash確認の責務は変更しない。verify_publicationは保存bytes対応だけを確認し、この状態検査の代用にも記録真正性の証明にもしない。

最終監査で、完成名へ直接書き込むとfsync失敗後にも全bytesが残り得ることを確認し、先に公開モデルを修正した。pendingからos.linkによる排他公開を使い、同名winnerを置換しない。hardlink未対応の保存先は失敗にし、危険なreplaceへfallbackしない。own pendingの回収失敗は警告で保持し、公開済みの保存成功を巻き戻さない。停電/OS障害・directoryの永続性まで保証するものではない。

## 12. AI開発Phase 0の資産・評価フロー

この図は現行ハーネスの新しい正式評価経路ではなく、Phase 0で固定するAI資産と既存CLIの接続を示す。`reversi.py`は変更せず、baselineの独立コピーをA/Bの実行対象にする。序盤母集団は既存`openings`で生成・検証する。Phase 0の2局smokeは初期盤面で行い、最終評価用母集団を対局や調整に使用しない。

```mermaid
flowchart LR
    SRC["reversi_player/reversi.py<br/>変更前のランダム実装"] -->|byte一致・SHA-256照合| BASE["baselines/random_v0/<br/>固定実行資産 + manifest"]
    GEN["harness.openings<br/>seed・Python・generator版"] --> DEV["開発用Population v1<br/>purpose=development"]
    GEN --> HOLD["最終評価用Population v1<br/>purpose=held_out<br/>developmentを対称除外"]
    DEV --> VAL["load_population / validate_population"]
    HOLD --> VAL
    BASE -->|同一固定対象をA/Bへ指定| EV["harness.evaluate<br/>2局・先後交換・smoke<br/>初期盤面"]
    EV --> REP["評価JSON + runs/<br/>trace・checkpoint等"]
    DEV -.->|Phase 0では未使用| EV
    HOLD -.->|隔離して保存・未使用| EV
    REP --> REPORT["docs/reports/Phase 0報告<br/>quality証拠とhash参照"]
```

baselineの複製・序盤母集団のhashは資産同一性を照合するための値であり、署名や秘密保持を意味しない。母集団の`purpose`と除外hashは用途の記録であり、最終評価用データが人から秘匿されている、または未閲覧であることの保証ではない。図は品質ゲート・対局の正式資格を変更せず、random AIのtrace4/探索予算対応を示さない。

## 13. Phase 1Aの選択器分離（Phase 1時点の実装記録・2026-10-19確認）

> 以下の第13節はPhase 1時点の記録。現在の既定は第14節の1手selectorであり、ランダムと位置selectorは明示注入で利用できる。Phase 1B位置評価は[事前登録設計](phase1_handoff.md)に従って実装済み。当時の`Board()`は`ai_engine.select_positional_move`を既定selectorとして使い、`reversi.py → ai_engine.py`の依存方向を維持する。評価表はengine内にあり、新規本番moduleやハーネスschema変更はない。実装・検証証拠は[Phase 1B実装報告](phase1_handoff.md)を参照する。

> 実装確認: `reversi_player/reversi.py`から`reversi_player/ai_engine.py`へ設計済みの依存方向で接続済み。実装・回帰・品質ゲートの実行証拠は[Phase 1A実装報告](phase1_handoff.md)を参照。以下の図は設計時の予定図を実装後に照合したもので、ハーネスの正式評価schemaやtrace契約を変更するものではない。

設計日: 2026-10-19。対象HEADは`eb2e860`、作業ブランチは`feat/ai-phase1`。型・失敗条件・回帰の詳細は[AI分離設計第13節](リバーシAI分離設計.md#phase1a-design)に記載する。ハーネスとの境界は[契約第14節](harness_contracts.md#phase1a-boundary)に記載する。この追補ではPython・設定・テストを変更しない。

### 13.1 実装した依存と責務

```mermaid
flowchart LR
    WEB["web.Process<br/>既存GUI経路"] -.->|"直接起動・既存stdin/stdout"| REV["reversi.py<br/>Pos・Board・ルール・応答"]
    PLAYER["harness.protocol.Player"] -.->|"直接またはseeded_player経由"| REV
    REV -->|"import・3引数で1回委譲"| ENGINE["ai_engine.py<br/>予定: 座標の選択だけ"]
    REV -->|"従来の公開属性を保持"| RNG["stdlib random<br/>同一プロセスの共有状態"]
    ENGINE -->|"非空候補だけshuffleを1回"| RNG
    REV -->|"候補生成・検査・1回の確定着手"| CELL["Board.cell<br/>実盤面の唯一の所有者"]
    REF["harness.referee<br/>独立ルール"] -.->|"外部応答と盤面の検証"| PLAYER
```

この図の`REV→ENGINE`は実装予定の依存。engineからreversi／Board／Pos／web／harnessへのimportは設けない。root合法手はBoardが従来どおりy外側・x内側で生成し、engineに渡す前にtuple座標へ変換する。engineは新しいローカルlistだけをshuffleし、実盤面の適用・出力を行わない。seeded_playerのseedとsys.path設定は変更しない。

### 13.2 実装したデータと呼出順

```mermaid
sequenceDiagram
    participant C as 既存コマンド入口
    participant B as Board
    participant E as ai_engine.select_move
    participant R as module random
    participant O as stdout
    C->>B: genmove(color)
    alt 不正色
        B->>O: NG（従来どおり）
    else B/W
        B->>B: _genmove: 既存順でPos候補を列挙
        alt 候補0件
            B->>B: _genmoveはNoneへ戻る
            B->>O: NG（選択器非呼出・乱数不変）
        else 候補1件以上
            B->>B: rows=8行tuple・legal_moves=座標tuple
            B->>E: rows, color, legal_moves
            E->>E: legal_movesをローカルlistへコピー
            E->>R: shuffleを1回（候補1件でも呼ぶ）
            E-->>B: 座標tuple
            B->>B: 厳密な型・範囲・候補所属を検査
            alt 不正な戻り値
                B-->>C: RuntimeError（適用前・NGへ変換しない）
            else 有効な候補
                B->>B: 対応する元のPosで_playを1回
                alt _playがTrue
                    B->>O: x y
                else _playがTrue以外
                    B-->>C: RuntimeError（成功座標を出さない）
                end
            end
        end
    end
```

入力rows・legal_movesは不変値、戻り値は座標だけ。engineの例外はそのまま伝播し、Board側の不正戻り値／適用失敗は標準RuntimeErrorとする。通常のCLIでは未捕捉例外がstderr・非0終了となり、harnessの既存異常終了検出へ到達する。新しい応答形式・trace・検証状態は追加しない。不正callableが外部参照から盤面を書き換えることを防ぐsandboxではない。

### 13.3 検査の境界と実装確認

実装後の照合: `tests/test_ai_engine.py`には逆import禁止、selector境界、不正戻り値の非適用、CLI起動の回帰があり、`tests/test_ai_compatibility.py`には固定`random_v0`との棋譜/RNG比較がある。上記の「実装時に更新する」という設計時の指示は完了済み。詳細は[実装報告](phase1_handoff.md)。品質モデル検査はハーネス側の図と公開入口を対象とし、AI内部依存はこの回帰テストで確認する。

`tools/quality.py:validate_model`はharness import図と共通正式入口を検査し、reversi／engine内部のAI依存は対象外である。したがって、AI内部の依存は`tests/test_ai_engine.py`の構造・起動回帰で別途確認する。これらのテストは実装済みだが、Mermaid図だけで依存の正しさを保証するものではない。

状態の遷移は「不正色→既存NG」「空候補→既存NG」「正常選択→1回適用→座標」「新しい内部境界の故障→例外」である。予算／時計／統計のunknown・failed・verifiedをこの内部状態へ流用しない。将来のルールcallback・探索・計測は別の先行設計で追加する。

<a id="phase2-design"></a>

## 14. Phase 2のコピー接続と盤面評価（実装済み・2026-10-30）

以下は[Phase 2設計・実装契約](phase2_design.md)に従って実装した、Phase 2時点のAI内部の呼出図。Phase 3のMinimaxへの接続は[第15節](#phase3-design)を参照する。`Board()`は`make_one_ply_selector(legal_moves_for, apply_move)`を既定とし、第13節の選択器を明示注入する機能も保持する。検証・候補採否の結果は[実装記録](reports/20261030_phase2_implementation.md)を参照する。ハーネスの現行import DAG・正式入口・状態遷移・schemaは変更しない。

```mermaid
flowchart LR
    ENTRY["GUI / harness.Player"] -.->|"既存stdin/stdout"| BOARD["reversi.py / 実Board"]
    BOARD -->|"snapshot・色・root候補"| SELECT["ai_engine / 1手selector"]
    BOARD -->|"構築時にstateless関数を注入"| FACTORY["ai_engine / selector factory"]
    FACTORY --> SELECT
    SELECT -->|"各候補の仮着手"| COPY["reversi.py / module関数のコピーcallback"]
    COPY -->|"独立cell・selector明示"| RULES["作業用Board / 既存_ask・_play"]
    RULES -->|"新snapshot・合法手tuple"| COPY
    SELECT -->|"root着手色の視点で採点"| EVAL["ai_engine / 特徴・盤面評価"]
    EVAL -->|"両色の合法手を問い合わせ"| COPY
    SELECT -->|"座標のみ返す"| BOARD
    BOARD -->|"検証後1回だけ確定"| REAL["実Board.cell"]
```

callbackは実Boardへのbound methodを持たず、作業用Boardを作る際は明示selectorで再帰構築を避ける。engineからreversi/Board/Pos/harnessへの逆importは追加しない。独立refereeは実AIのルールに共用せず、テストと外部対局の照合を担当する。

呼出・値域・視点・終局・故障・比較条件は上記準備資料に記載する。境界は[契約第15節](harness_contracts.md#phase2-boundary)に記載する。品質モデル検査はAI内部callbackの意味・cellの非共有まで証明しないため、P2-01〜09に対応する専用テストの動作・構造回帰で別に確認する。

2026-10-30実装着手時の追補: 第14節の図を実装前に照合した。入力検証の集約、module関数名、凍結特徴、整数分子での計算、空候補と同点規則、独立診断の具体化は[実装準備第8節](phase2_design.md#8-実装着手時の具体化2026-10-30)に確定した。実装・検証の完了は別途記録する。

Phase 2時点のAI内部詳細: `validate_position` が通常tuple/strの値域を共有検査し、`_board_from_rows` が明示位置selectorで独立コピーを作る。`_extract_features` は凍結された整数特徴を返し、`_score_features` は終局優先または共通整数分子で採点する。factoryはmodule関数2個だけを保持する。新規本番moduleはなく、ハーネスの責務・import DAG・状態・正式入口は変わらない。

<a id="phase3-design"></a>

## 15. Phase 3のMinimax構造

[Phase 3設計・実装契約](phase3_design.md)の図とAPIを実装前に確定した。第14節はPhase 2時点の構造を示す。Phase 3ではBoard既定を固定深度2の `make_minimax_selector` へ切り替え、既存の1手selectorは明示注入と比較のために保持する。

```mermaid
flowchart LR
    B["実Board / root snapshot・色・完全合法手"] --> S["Minimax selector / depth2"]
    S --> M["root固定視点の再帰 / 最大化・最小化"]
    M -->|"仮着手・合法手"| C["statelessなコピーcallback"]
    C --> W["独立Board / 既存ルール"]
    M -->|"深度0または終局"| E["Phase 2評価"]
    E --> C
    S -->|"座標だけ"| B
    B --> U["戻り値検証 / 実着手1回"]
    D["独立テスト・診断"] --> A["search_minimax / 不変SearchResult"]
    A --> M
```

パスは残深度を減らさず手番だけを交代し、双方合法手なしで終了する。root色の手番は最大化、相手は最小化する。探索は仮snapshotだけを変更し、実盤面・乱数・stdout/stderrを変更しない。root空候補のselectorはcallbackなしNoneであり、診断APIのrootパス探索とは区別する。

`minimax-call-v1` のnodes/leaves/passesは探索呼出し内の参考値として返す。正式trace4・内部予算・時計のverifiedを追加しない。engineから本体やharnessへの逆import、新規本番module、ハーネスDAG・状態・正式入口・schemaの変更はない。意味と計数は[契約第16節](harness_contracts.md#phase3-boundary)を参照する。

## Phase 4の実AI接続

実装前に実AI側の責務・依存・状態と計測区間を[Phase 4設計](phase4_design.md)に定義した。reversi.py→search_trace.py→ai_engine.pyの順に依存し、ルールはstateless callbackで渡す。harnessへの逆importは追加しない。ハーネス側のschema5・trace4・validation3と正式資格の状態遷移は変更しない。


## Phase 5のAI内部構造

[Phase 5設計](phase5_design.md)で責務・時刻・計数・失敗を先に確定した。この図を新規timed_search.pyとmain・trace接続へ反映した。専用201テストとdepth/time取得は成功したが、Full・実時間負荷・参考対局・固定資産は引き続き別に検証する。harness内部の依存・正式入口は変えない。

```mermaid
flowchart LR
 H[外部harness / GUI] --> R[reversi.py CC / root合法手 / snapshot]
 R --> T[search_trace.py 明示設定 / 原trace4]
 R --> S[timed_search.py 通常提出]
 T --> S
 T --> A[ai_engine.py 固定探索]
 S --> A
 S -->|stateless callback| C[コピー盤面ルール]
 S -->|完了結果 / 深度0合法候補| R
 R -->|1回確定 / trace / stdout flush| O[応答]
```

反復間で共有するのはコマンド期限と最後の完全な結果である。未完了rootの値は返却しない。再帰入口・合法手生成・仮着手・評価の前後で停止を確認し、専用中断以外の例外は伝播する。原traceは取得時に記録し、後から補修しない。固定深度とtimeの探索仕事量は区別する。


Phase 5のtime予約分を実測後に再設計した。search_traceからtimed_searchへ渡す要求上限と、内部の停止予約分を分け、SS基準のtime_stopとCC基準のコマンド停止の早い方で中断する。実測2回を受けた120msを含む予約分の式は[現行境界](harness_contracts.md#phase-5の時間対応境界)を参照する。上の依存図・状態遷移・時計端点・実着手の責務を照合し、変更が数値判定だけであることを確認した。



### Phase 8の明示的な葉評価

[Phase 8の接続設計](phase8_search_integration.md)では、既存の探索に凍結モデルの葉評価を渡す。盤面更新、期限管理、予算・通信の検証の責務は上図のままとする。設定でモデルを指定した場合、`search_trace.py` が `ntuple_io.py` で起動時に照合し、固定探索と時間探索へ黒視点の評価を渡す。終局と根視点への変換は `ai_engine.py` が扱う。ハーネスはモデルIDとファイルSHA-256が記録・取得した資産に結び付くことを既存のtrace4とschema 5で検証する。

### Phase 9-Aの明示的な置換表

設定の `search.tt_capacity` から、固定探索と時間探索が使用する表の容量を指定できる。表は1回の着手の探索が所有する。上図の `ai_engine.py` が表を実装し、時間探索では `timed_search.py` が反復間で共有する。置換表を有効にした探索の `tt_diagnostics` は任意の診断情報である。予算検証、探索量の定義、通信は従来のtrace4とschema 5に従う。[Phase 9-Aの設計と操作](phase9a_tt_design.md)

### Phase 9-Bの最大深度

時間探索の `search.max_depth` に明示した深度上限を `SearchTrace` から `ResponsePolicy` へ渡す。上限5・6の実験でも従来の時刻と盤面更新の規則を使う。開始した反復の深度・時間・作業量はtrace4の補助記録に保持する。公開する手は完了した最深反復から選ぶ。固定深度設定の受付範囲と、ハーネスの正式資格判定は従来どおりである。[Phase 9-Bの設計](phase9b_depth_design.md)

### Phase 9-Dの盤面バックエンド

時間探索の `search.board_backend` は既定の `array` と実験用の `bitboard` を選ぶ。BitboardはTT無効と静的な着手順を条件とする。通常起動では `REVERSI_BOARD_BACKEND` で指定する。外部プロトコルを処理するBoardは行表現を持ち、時間探索は選択した盤面形式で子局面を作る。Bitboardの葉は既存評価用の行に変換する。探索時刻・カウンター・trace4・schema5は従来の契約に従う。盤面のデータフローとperftの規約は[Phase 9-Dの設計](phase9d_bitboard_design.md)を参照。

### Phase 9-Eの直接n-tuple評価

`search.ntuple_backend` は既定の `rows` と実験用の `bitboard` を選ぶ。直接評価は凍結したn-tupleモデルとBitboard盤面を使い、座標を行に変換せずLUTの参照列を求める。従来のモデル形式、葉の評価規約、探索時刻、trace4とschema5を使う。[Phase 9-Eの設計](phase9e_ntuple_bitboard_design.md)を参照。

### 手作業評価の比較設定

時間探索の `search.manual_evaluation` または通常起動時の `REVERSI_MANUAL_EVALUATION` で、手作業の葉評価を選べる。省略時は従来の評価を使う。`manual-v1` は従来の行形式の手作業評価を明示する。`manual-cornell`、`manual-mobility`、`manual-staged` はBitboardから黒視点の非終局値を直接計算する。これらの指定は、n-tupleモデルの指定と併用できない。パス、終局の確定値、期限と完了反復、要求設定と実効設定を照合するtraceの契約は、既存の時間探索に従う。[Phase 10-Aの事前登録](reports/20261129_phase10a_preregistration.md)

### NN-Aの研究モデル

NNとRidgeは、絶対モデルパスとSHA-256を添えて明示した場合に読み込む。標準ライブラリでモデルの形式、長さ、有限性、ハッシュを検査し、Bitboardの葉評価で手番相対値を黒視点に変換する。既存の時間探索、パスと終局の処理、およびコマンド応答を使う。

研究用の探索診断は従来の標準入出力と分けたJSONLに保存する。取得は既存ハーネスの参考評価を使い、独立レフェリーで合法性を照合する。研究用モデルの指定と正式trace4の設定が同時に渡された場合は起動時にエラーを返す。[Phase 11 NN-A 事前登録と構成図](reports/20261202_phase11_nn_a_preregistration.md#参考測定の入出力)

## Phase 5最終レビュー：品質runnerの終了判定

既存の所有子process待機・tree回収の後に、同じperf_counterの実経過を指定上限へ照合する。終了コード0とerrorなしだけではPASSにせず、実測上限超過をtimeout_elapsedとして失敗記録へ渡す。原ログ・実終了値を保存し、新しい常駐監視・独立process・品質上限の変更は導入しない。外部AIと正式評価の依存・通信は変えない。[品質step上限](harness_contracts.md#phase-5最終レビュー品質stepの経過上限)を参照する。

```mermaid
flowchart LR
 S[step開始とperf_counter] --> W[既存process待機と回収]
 W --> T[実経過と上限を終了後照合]
 T -->|上限超過| F[timeout_elapsed / FAIL / 原ログ保持]
 T -->|上限内かつexit0かつerrorなし| P[PASS候補 / 既存証拠検査へ]
 T -->|終了値や回収に失敗| F
```
## Game Qualityの依存と保存

`harness.evaluate` の取得終了後に、保存済み `run-state.json` を渡して `tools.game_quality` を別プロセスで呼ぶ。補助評価は `referee` と `tools.search_quality` の参照探索を使う。取得中の局面には介入せず、正式評価の戻り値は補助処理の成否と独立する。解析済み対局は入力・profileハッシュとともに局単位で保存し、再開時に照合する。

