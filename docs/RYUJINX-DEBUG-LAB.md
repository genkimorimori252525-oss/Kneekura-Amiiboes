# Ryujinx系軽量実行・Amiibo Debug Lab 設計

調査・承認日: 2026-12-08。所有者承認済みの正式開発方針（Amiibo Debug Lab）。実機/エミュ試験、外部コード統合は未実施。既存のKIRBY-DEVELOPMENT.mdとLEAGUE-MANAGER.mdの要件を維持する。

## 正式採用決定
Ryujinx系（Ryubingを初期候補）の純正FP実行、Skylineによる観測専用Probe、libultimateを参考にした初期疎通、smush_infoを参考にしたTCP通信、Python Host Collector、独立したASCII/Minimal 2D表示、段階的な軽量化を開発の基準経路とする。上流の個別実装・版・ライセンス・FP互換性は検証後に確定する。D0→D1→D2を最初の実装目標とし、D3以降の高速化やAI介入は基準対戦の再現性を確保した後に進める。

所有者が実物のamiiboを抽出・保全する間も、開発担当は上流調査、プロトコル/テスト設計、合成データでのCollector・表示器の開発を進められる。実ダンプ・ゲーム本体・鍵を必要とする試験は提供後にローカルで行う。既存のCPU・育成個性・戦闘物理を変更しない観測を先行し、結果の捏造や未検証の成功報告を禁止する。

## 目的
約50体の育成済みFPを純正戦闘処理で対戦させ、カービィ先行研究（上Bメテオ・コンボ・反応・集団戦・道連れ）、慣れの検証、リーグ自動開催に共通のデバッグ基盤を構築する。GPU描画をできるだけ軽量化し、Headless/ASCII/Minimal 2D/Full 3D観戦に同一の計測データを供給する。

## 1. 参照リポ・導入判断
| 参照 | 確認できた内容 | 利用方針/留保 |
|---|---|---|
| [Ryubing](https://git.ryujinx.app/) / [公式セットアップ資料](https://github.com/Ryubing/docs/blob/main/docs/guides/setup-guide.md) | Scan An Amiibo (From Bin)、バックアップの読み書き、解像度設定、PPTC | 最初の候補。自分で取得した鍵・ゲーム・FW、試験用複製で実施。対象ビルドのNFP処理と読み戻しを検証 |
| [Kenji-NX](https://github.com/Kenji-NX) | Ryujinx系の別フォーク | Ryubingに問題がある場合の比較対象。同じゲーム・ルールで計測 |
| [libultimate](https://github.com/DeepSmashProject/libultimate) | Python API＋Skyline、SD上のgame_state.json、位置/速度/状態/ダメージ/is_cpu等、入力操作。READMEの導入例は13.0.1用 | 最初の状態取得の参考。FP識別、ストック、AI判断、正確なフレーム番号、版互換は追加検証/実装。入力はメニュー操作・専用試験のみ |
| [smush_info](https://github.com/jam1garner/smush_info) | Skylineプラグインによる試合情報TCP配信 | 常時ファイルポーリングの代替候補。Ryujinx内のゲストTCP到達性・バージョン・FP対応・スキーマを確認 |
| [UltimateTrainingModpack](https://github.com/jugeeya/UltimateTrainingModpack) | トレモの入力、フレーム有利不利、状態保存、ヒットボックス可視化 | 観測関数・入力制御・コンボ検証を参照。本番FPの対戦にトレモ専用処理やCPU行動変更を持ち込まない |
| [Skyline](https://github.com/skyline-dev/skyline) / [skyline-smash](https://github.com/ultimate-research/skyline-smash) / [smashline](https://github.com/HDR-Development/smashline) | ゲーム内フック/型/ステータス等 | 読取専用の単一プラグインを先行。版を固定、同一アドレスの重複フック禁止 |
| [ssbu-adaptive-ai](https://github.com/rosacry/ssbu-adaptive-ai) | AI関数フック候補、Yuzu向けテレメトリCLI、プロファイル、反応窓。公開READMEではBuild20は実戦確認待ち | 観測・ロジックテストの設計参照。Yuzu固有のホストメモリ探索や入力フックをそのままRyujinx対応とみなさない |
| [Direct_Visionary](https://github.com/DirectalArrowYT/Direct_Visionary) | 技の編集・ゲーム内プレビュー | 技状態・ACMD・判定データの研究参考。純正リーグでは技の変更禁止 |
| [SmashAI](https://github.com/guiagge/SmashAI) | PRC技選択設定 | 静的設定と実測選択を照合 |
| [GDB Quickstart](https://git.aocro.com/mirrors/Ryubing/wiki/GDB-Quickstart) | ゲストのデバッグ、モジュール情報。資料上watchpoint未対応 | AI判断・NFP呼出しの探索用。常時計測では使わない |
| [libmelee](https://libmelee.readthedocs.io/en/latest/console.html) / [Slippi](https://github.com/project-slippi/slippi-js) | 別作品Meleeでの外部API、フレーム状態、対戦記録、早送り等 | 試合ランナー・再現ログの設計参考のみ。SPでは互換性なし |
| [OpenSmash-Ultimate](https://github.com/OpenSmash-Ultimate/OpenSmash-Ultimate) | 静的再コンパイル候補、版13.0.5の資料、headless試験等 | 後から同じホスト側プロトコルへ接続。FP互換性未確認 |

採用前に実際のコミット/ライセンス/依存物を確認する。公開のみで再配布許可とはみなさない。研究対象のゲームデータ・鍵は公開しない。

## 2. 構成案（Windowsローカル優先）
- Ryujinx Adapter（C#側、必要時だけフォーク）: 起動/終了、ゲームプロファイル、実行モード、NFPスキャン・取外し、実行用ダンプ、CPU/GPU負荷、クラッシュログ。実物原本を書き換えない。手動スキャンで成立してから自動化。
- Guest Probe（Rust/Skyline、観測専用）: ゲームフレーム、試合状態、FP/CPU/人間の識別、個体とスロットの対応、ステージ、座標、技、入力、ヒット、撃墜、AI判断候補、学習設定・更新の観測。未解明のフィールドはnull。
- Transport: 最初はlibultimate式のファイル取得で疎通。次にsmush_info式TCPを試す。ゲスト接続制約があればエミュ側ブリッジやローカルファイルのバッチ書込を比較。専用共有メモリは後期の候補であり実装済み機能ではない。
- Host Collector（初期Python）: スキーマ検証、試合ID、順序/欠損監視、ログ、試合結果、メトリクス。SQLiteで個体・試合・所属を管理し、フレーム記録は別ファイル（初期JSONL、必要なら圧縮バイナリ）。
- Debug UI: ASCII/2D、タイムライン、個体と技の分析、再生/コマ送り。観測表示と介入操作を分離。リーグランナーは同一APIを使い、将来は静的再コンパイル側も同じプロトコルに接続する。

## 3. デバッグモードと計測
(1) League: 試合開始/終了、ストック、勝者、ダメージ、集計値。最小ログで高速運用。
(2) Research: 60ゲームフレーム相当の状態（ゲーム内部のtick基準。表示FPSと区別）、移動・入力、ヒット/KO、状態遷移。フレーム欠損を検出。
(3) AI Trace: 対象個体限定。選択前後、候補と評価値/除外理由（実際に観測できる場合のみ）、対象、判断/入力時刻、反応待ち、学習設定・更新、保存/再読込。純正理由が取れない場合は不明と表示。推論と実測を区別。
(4) Breakpoint: 任意の局面で停止・GDBなどによる逆解析。フレーム停止/ステップは選定ビルドで実装可否を確認。本番リーグでは使用しない。

イベント共通ヘッダ: schema_version, match_id, sequence, game_frame, host_monotonic_ns, engine_build, game_build_id, probe_build, mode.
状態: slot, fighter_kind, control_kind(FP/CPU/HUMAN/UNKNOWN), local_instance_id, position/velocity, facing, situation/status/motion_frame, percent, stocks, jumps_remaining, target_slot, input, hitbox/hurtbox, stage geometry（各値の取得可否を保持）。
イベント: match_start/end, state_change, input, hit, stock_loss, target_change, ai_decision, learning_update, nfp_scan/remove/read/write/flush（観測可能なもの）, capture_gap, crash.
原本のUIDや名前を公開ログに出さず内部のランダムなIDを使う。生アドレスはビルド限定。保存状態やAI候補が取得できなければ捏造しない。
リングバッファ＋非同期送信/バッチ化を候補とし、ゲームスレッドで同期ネットワークや毎フレームのディスク書込を避ける。UIの更新は5〜30Hz等に制限できるが戦闘計算は間引かない。詳細ログが飽和した場合は欠損マークを出し、その試行の精密分析を無効にする。勝敗等は確実に取得できなければ未確定。

## 4. 軽量化を段階検証
S0: 通常GUI・純正FP対戦を基準化。Vulkan/OpenGLを比較し、PPTC/シェーダキャッシュ温存。低解像度、AAなし、音声軽量化候補を計測。GPU/CPU/RAM/VRAM、ゲーム時間/実時間、試合/時、1%低速時、クラッシュ率を記録。機器は所有者のPCで実測。
S1: VSync/速度制限変更を個別試験。FPS表示が上がるだけか、実際にゲームtickが高速化するかを区別。ゲーム速度に影響する設定を盲目的に使用しない。
S2: Headless SDL等の提供有無とCLI引数を選定コミットで確認。旧RyujinxのHeadless SDL2もOpenGL/Vulkanを選択して描画するため、GUI省略とGPU省略は同義ではない。NFC/メニュー操作がCLIからできるかも未確認。
S3: エミュの表示/Present処理と音声出力を省略できるか調べる。GPUコマンド、フェンス、ゲストの待ち、読み戻し、シェーダ依存を維持。単純に全GPU命令を捨てるNull Rendererは採用前に動作検証。ASCII/2Dは観測した座標から別プロセスで表示。
S4: 必要なら描画コマンドの選択的省略、描画なし戦闘ループを研究。3Dと同じゲームロジック・AI・ルール・時系列を保てないなら公式リーグでは使わない。
S5: PC上で独立データrootの複数インスタンスを計測。キャッシュ・書込み先・ポート分離、初期FPのコピー、リソース上限とクラッシュ回復。1本の高速化と複数並列のどちらが試合/時に有利か測る。

比較条件: 同じFPダンプ、設定、版、ルール、ステージ、初期状態と可能なら乱数を固定。結果・ヒット・KO・フレーム系列を比較。決定性が得られない場合は複数独立反復と分布比較を行い、原因調査。seed固定やsave-stateをRyujinx標準機能と仮定しない。ゲーム速度と観測オーバーヘッドを別に測る。純正学習OFFを標準とし、元の個体を保護。

## 5. 実験用の画面
- ASCII/2D: ステージの線、足場、FPの点/枠、向き、攻撃判定、ターゲット、残ストック、%。
- Frame Inspector: フレーム番号、技の進行、入力、速度、ヒットストップ、命中。カービィ上Bの強い判定が実際に出たフレームと敵位置を重ねる。フレームデータは版ごとに実測。
- AI Inspector: 選択された行動、観測できた候補・理由、予測軌道。未取得はUnknown。独自AIの理由と純正AIの理由を区別。
- Learning Diff: 既知パラメータ差、未知領域、NFP保存/再読込時点、実行時状態、試合系列。暗号化生バイトと復号フィールド差を混同しない。
- League Batch: キュー、試合/時、CPU/GPU負荷、エラー、再実行、結果検証。

## 6. 着手順序とGo/No-Go
D0: 代表の育成済みFPを2体バックアップし、エミュで実物のレベル・個性・スピリット等が一致することを確認。FP同士の対戦、学習OFF、再読込、書込先が複製であることを確認。対応しなければNFPの修正を優先。
D1: 選定版でSkyline起動、単一の読取専用Probe。位置・ダメージ・技・ストックの取得を実際の画面と照合。libultimateの13.0.1向け構成を無条件で現行版に導入しない。
D2: 試合開始/終了・結果の自動取得とASCII観戦。既知の数試合で一致を確認。クラッシュ・欠損・重複に対応。
D3: S0〜S3の負荷測定、同じ戦闘処理を保つ高速化。描画なし未達でも軽量表示で研究を進める。
D4: AI Traceで反応遅延・技候補・上B・集団戦・道連れ、NFPと慣れを解析。観測のみの基準と介入後を分離。
D5: リーグ自動化・並列・S4以降、超次元機能を個別統合。

最初の合格点は「本物の育成済みFP同士が純正ルールで戦い、フレーム情報と正しい勝敗を外部から取得できる」。高速倍率、FP互換性、真のGPUなし動作、AI候補の全取得は未確定。ゲーム本体や鍵の提供・原本の書込みを必要としない研究資料・テストを先行する。
