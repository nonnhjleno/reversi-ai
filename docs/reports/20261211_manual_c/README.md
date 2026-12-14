# Ranger Manual-C 本番結果

実験IDは `20261211-01`。先後を入れ替えた計684ペア、1,368局を完了した。C2で勝ち点率55%以上かつ平均石差が正という進行条件を満たした候補はなかった。C3（固定D5）とC4（時間予算MT）は実施せず、後続研究には従来の固定係数W0を引き継ぐ。開発用序盤による記述評価である。[事前登録](https://github.com/nonnhjleno/reversi-ai/blob/dacfd94fa68dcc0535c3642830aa269e6c1570e1/docs/reports/20261211_manual_c_preregistration.md)

| 段階 | 条件 | 適格局 | 結果 |
| --- | --- | ---: | --- |
| C1 | 固定D3・係数探索 | 1,296 | 54候補を比較 |
| C2 | 固定D3・別の通常序盤 | 72 | 最高11勝13敗、勝ち点率45.83%、平均石差−1.25石 |
| C3 | 固定D5 | 0 | C2の通過候補なし |
| C4 | 時間予算MT | 0 | C3の通過候補なし |

実行時の集計と受け渡しは [実験報告](report.md)、[集計JSON](summary.json)、[候補別成績](candidate-results.csv)、[係数の引き継ぎ](handoff.json) に保存した。登録した実装で57評価・684ペアの対局証拠を独立審判と再照合し、6種類の集計出力をバイト単位で再現した。実験時のソースはFullの11工程、pytest 2,200件、独立smoke 1件を通過した。[照合記録](verification.json)・[本番登録](registration.json)

## 原証拠の復元

[マニフェスト](manifest.json) にアーカイブごとのSHA-256、ファイル数、展開サイズ、元のディレクトリを記載した。各 `raw-*.tar.gz` には、本番の棋譜、通信・探索ログ、実行条件・環境記録、序盤監査、事前の診断とスモークを、元のファイルの内容で収録した。`evidence/files.jsonl.gz` は全ファイルの相対パス・バイト数・SHA-256の一覧である。

この報告のディレクトリから、PowerShellで全アーカイブを空のディレクトリへ展開できる。Windowsでパス長が問題になる場合は、展開先に短いパスを指定する。

```powershell
$dest = New-Item -ItemType Directory -Path 'manual-c-restored'
$manifest = Get-Content -Raw -Encoding UTF8 .\manifest.json | ConvertFrom-Json
foreach ($archive in $manifest.archives) {
    if ((Get-FileHash -LiteralPath $archive.path -Algorithm SHA256).Hash -ne $archive.sha256) {
        throw "SHA-256 mismatch for $($archive.path)"
    }
    tar -xzf $archive.path -C $dest.FullName
    if ($LASTEXITCODE -ne 0) { throw "Extraction failed for $($archive.path)" }
}
```

展開先の `production/` が本番の証拠ルートになる。元のランナーによる再検証には、登録時点のソースと事前登録に記載された凍結ランタイム・参照資産も必要になる。[登録時の設定](https://github.com/nonnhjleno/reversi-ai/blob/dacfd94fa68dcc0535c3642830aa269e6c1570e1/benchmark_sets/manual_c/20261211-01.json)
