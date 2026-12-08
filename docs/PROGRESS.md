# Kneekura-Amiiboes 開発ログ (PROGRESS)

最終更新日: 2026-12-08 (JST)  
基準仕様コミット: `4fcb7b4096a9e135208851534e2cd4b44e86e9fc`

> 本ファイルは公開リポジトリ用の進捗記録である。実物ダンプ、秘密鍵、UID、Mii、個人名、ローカル固有パス、ゲーム資産は記載しない。

---

## 1. 実装・検証ステータス一覧（状態の厳密区分）

| 領域 | 設計済み | コード実装済み | 合成データテスト済み | 実データ/実ゲーム動作確認済み | 複数実験再現済み | 備考 |
|---|---|---|---|---|---|---|
| 原本保存・SHA256・生差分 (`archive.py`) | Yes | Yes | Yes | 一部 (2個体保全・カービィ2回一致確認済み) | No | カービィは独立2回読取のSHA-256完全一致を確認済み（別媒体バックアップのみ残課題）。代表2体目（Piranha Plant）も1回目読取をローカル保管庫へ保全・検証済み |
| SAE 1.8.0 読取専用アダプタ (`kneekura/sae_adapter.py`) | Yes | Yes | Yes | Yes (実ダンプ2個体復号・全検証合格) | No | 行動特性66項目の二重クロスチェック・HMAC・SSBU CRC32・Mii CRC16・SAE編集watermarkなし・結合鍵/分離鍵一致を実個体2体（Kirby / Piranha Plant）で実証完了 |
| テレメトリ契約・Collector (`kneekura/telemetry.py`) | Yes | Yes | Yes | No | No | JSONL記録・SQLiteサマリー・シーケンス/フレーム欠損分離・クラッシュ時未確定判定・UID拒否を合成テスト合格 |
| ASCII観戦レンダラー (`kneekura/ascii_viewer.py`) | Yes | Yes | Yes | No | No | ステージ/足場/崖/判定投影・表示Hz間引き・`[SYNTHETIC]`/`[LIVE]`明示を合成テスト合格 |
| リーグ管理基盤 (`kneekura/league.py`) | Yes | Yes | Yes | No | No | 同キャラ複数個体・初期スナップショット・純正/超次元分離・合成データ公式拒否・二重計上防止・昇降格巻戻し・League比較統計 (全体/同キャラ別/Hedges' g) を合成テスト合格 |
| Ryujinx系(Ryubing)での純正FP対戦 (D0/L2) | Yes | ローカル環境構築済み | No | 起動確認のみ (ゲーム未投入) | No | Ryubing 1.4.0 (MIT) をポータブル構成・推奨初期設定・`key_retail.bin`配置済み。実対戦は所有者取得の `prod.keys`・Switch FW・SSBU本体配置後に検証 |
| Skyline観測専用Probe (D1/D2) | Yes | No | No | No | No | D0成立および所有ゲーム版/Build ID確定後に着手 |
| 軽量化検証 (S0〜S5) / AI Brain Map / カービィ超次元化 | Yes | No | No | No | No | 合格点A/B/C成立後に着手 |

---

## 2. 最初の合格点（A / B / C）の現在地

- **合格点 A（保護されたカービィ実ダンプから正しい育成プロファイルを抽出）**: **達成 (2026-12-08)**
  - カービィ原本（532 bytes）の2回独立読取が完全一致（`changed_offsets: []`）することを確認し、公開リポ外のローカル保管庫へ非破壊保全済み。原本のSHA-256不変を確認。
  - ローカル配置鍵を用い、保管庫のカービィおよび代表2体目（League One 所属 Piranha Plant）を完全読み取り専用で復号。両個体とも HMAC認証OK・SSBUゲームID (`34f80200`) 一致・SSBU CRC32一致・Mii CRC16一致・SAE編集watermarkビット=False・行動特性66項目の二重クロスチェック完全一致を確認（処理前後で保管庫ファイルのSHA-256不変）。
  - 結合鍵 (`key_retail.bin`) と分離鍵 (`unfixed-info.bin` + `locked-secret.bin`) で抽出結果が完全一致することを確認。
  - 研究上の確認事項: SSBUアプリ領域内の未マッピング未知領域のうち、`dump[0x1A8..0x1BB]` (20B) および `dump[0x1F8..0x207]` (16B) に実データ上の非ゼロバイトが存在することを確認（将来の H2 / OBS-001 差分追跡対象）。
  - 原本保全の重要発見: SAE 1.8.0 の `VirtualAmiiboFile.__open_bin` は 532 バイト `.bin` を開くだけで元ファイルを 540 バイトに上書きするため、原本は絶対に SAE 本体で直接開かないこと。
- **合格点 B（本物の育成済みFP 2体以上を純正物理・ルールでPC上対戦）**: **未完了（Switch側データ配置待ち）**
  - Ryubing `1.4.0`（Windows x64 Stable / MIT）をローカル環境へポータブル構成で導入・起動確認し、推奨研究初期設定（Vulkan / 解像度1倍 / AA OFF / PPTC ON / シェーダーキャッシュ ON / VSync ON）と `key_retail.bin` 配置、エミュ専用FP作業複製2体まで準備済み。
  - 所有者取得の `prod.keys`・Switchファームウェア・SSBUゲームデータ配置後にD0実対戦テストへ進む。
- **合格点 C（実試合フレーム状態と正しい勝敗の外部取得・簡易観戦・リーグ接続）**: **未完了（合成データ検証まで完了）**
  - Host側 Collector / ASCII観戦 / League SQLite基盤は合成データでテスト済み。実ゲームProbe未接続。

---

## 3. 保持すべき研究資産（OBS-001）

過去の観察記録（`docs/OBSERVATION-001.md`、所有者本人の約1年前の回顧報告。元ログ・ダンプ未確認、再現試験未実施）を上書きせず保持する：
- **OBS-001 観察（回顧報告）**:
  - 同一CPUと3ストック戦で 1勝4敗（20%）→ 99ストック連続対戦 → 同条件3ストック戦10戦で 9勝1敗（90%、+70ポイント）。**学習設定はOFFと所有者明言。**
  - amiibo同士の長期対戦で一方のみ保存したところ保存側が当初優勢、非保存側は約3試合敗戦後に4試合目以降均衡。
  - 所有者の通常育成方針は人間教師との対戦のみ学習ON。FP同士の純正学習ONは悪癖の相互学習・劣化が起こるという経験則（H6）。

### 実データ観察メモ (2026-12-08)
- **OBS-DATA-001 (`fighter_01`〜`fighter_05` の未割当スロット初期値固定)**:
  - **確認済み事実**: 実ダンプ復号済み2個体（Kirby / Piranha Plant、いずれも Lv50・育成済み）で、`fighter_01`〜`fighter_05`（各7bit、0〜127）の全5項目がすべて生値 `63 / 127`（換算 `49.6063%`）で完全一致しており、SAE 1.8.0 `templates/default.json` の中立初期値と一致した。
  - **所有者観察・仮説**: 当該スロットに対応するキャラ固有行動を持たないファイターでは育成中も更新されず、初期値 `63 / 127` のまま保持される可能性が高い。
  - **今後の検証と分析への反映**: 固有行動スロットを持つファイター（シュルク、ガオガエン、リュウ／ケン、テリー、ロゼッタ、カズヤ等）の実ダンプ取得時に該当スロットの変動を確認する。また、50体規模の League One vs 2/3 比較分析では、`fighter_01`〜`fighter_05` を全キャラ合算せず、該当固有行動を持つファイター層に限定して評価する（定数項目による多重比較ノイズの回避）。

---

## 4. 変更ファイルと試験結果 (2026-12-08)

### 追加・変更ファイル
- `third_party/sae_1_8_0/` — SAE 1.8.0 (MIT) データ定義5ファイル、`LICENSE`、`NOTICE.md`
- `kneekura/__init__.py` — パッケージ初期化
- `kneekura/sae_adapter.py` — SAE 1.8.0準拠の完全読み取り専用デコーダアダプタ・プロファイル比較CLI
- `kneekura/telemetry.py` — Amiibo Debug Lab準拠テレメトリ契約検証・JSONL/SQLite Collector・合成試合生成器
- `kneekura/ascii_viewer.py` — 観測座標投影ASCII観戦レンダラー・表示Hz間引き
- `kneekura/league.py` — SQLiteリーグ管理基盤・昇降格巻戻し・リーグ間統計比較
- `tests/test_sae_adapter.py`, `tests/test_telemetry_and_ascii.py`, `tests/test_league.py` — 単体テスト14件追加
- `docs/UPSTREAM.md` — SAE 1.8.0 (MIT) と pyamiibo 0.2 (GPLv3) の検証ログ追記
- `.gitignore` — `*.sqlite`, `*.sqlite3`, `*.db`, `*.jsonl` を追加しローカルDB/ログの誤混入を防止

### 実行した試験コマンドと結果
- 環境: Windows 11 / Intel Core i9-13900HX / NVIDIA GeForce RTX 4060 Laptop GPU / 32GB RAM / Python 3.10.11 / `.venv` (`pyamiibo==0.2`, `cryptography==51.0.1`)
- `python -m unittest discover -s tests -v`: **Ran 16 tests — OK**（外部依存なし）
- `.\.venv\Scripts\python.exe -m unittest discover -s tests -v`: **Ran 16 tests — OK**（`pyamiibo` レイアウト変換パリティ検証込み）

---

## 5. 不足物一覧（名前・用途・必要時期）

> 鍵や実物ダンプ・ゲーム本体をチャットや公開リポへ送信・配置しないこと。すべて所有者のローカル専用ディレクトリで管理する。

| 不足物 | 用途 | 必要時期 |
|---|---|---|
| 別媒体バックアップ + パックンフラワー2回目別読取ダンプ | P0完全完了（物理障害対策・2体目の2回一致確認） | **直近（P0完了）** |
| Ryubing（Ryujinx系）実行環境 + 所有者自身が取得したSSBU本体/更新データ/Switch FW/Switch鍵 | PC上での純正FP対戦（`Scan An Amiibo (From Bin)`）およびゲームBuild ID確定 | **最優先（Step C / D0・合格点B）** |
| 既存約50体の所属一覧（League One / 2 / 3）および公式リーグルール希望 | 初期スナップショット登録・League One vs 2/3分析（L0〜L1） | **並行作業（L0〜L1）** |

---

## 6. 次の最小作業（D0 / 合格点A・Bへの確認手順）

1. **合格点A完了**: ローカルに `key_retail.bin` を配置後、保管庫の複製（原本ではない）に対して `.\.venv\Scripts\python.exe -m kneekura.sae_adapter decode <vault_original.bin> --key <key_retail.bin>` を実行し、カービィ実データの復号・HMAC/CRC32検証・全行動特性・性格・未知領域を出力して所有者と照合する。
2. **P0完了**: TagMo等でカービィを別にもう1回読み取り、`python archive.py diff read1.bin read2.bin` で完全一致を確認し、別媒体（例: 外付けストレージ等）へ保管庫を複製・`archive.py verify` する。
3. **D0（純正FP 2体対戦）チェックリスト**:
   - Ryubingを導入し、所有するSSBUのバージョンと Build ID を記録する（既存環境があれば破壊的更新をしない）。
   - 原本ではなく**エミュ実行専用の作業複製**2体を用意し、`Scan An Amiibo (From Bin)` で読み込む。
   - ゲーム内表示のレベル・性格・スピリット・技傾向が実機およびSAE抽出結果と一致するか確認する（キャラだけ読めた状態と育成復元を区別）。
   - 2体のFP同士を通常GUI（描画あり・高速化なし・MODなし・学習OFF）で対戦させ、保存先が作業複製であり原本無変更であることを確認する。
   - D0成立後、確定したSSBUバージョン/Build IDに合わせて単一・観測専用のSkyline Probe (D1) に着手する。
