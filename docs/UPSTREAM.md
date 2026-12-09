# 既存研究・技術の導入台帳

調査日 2026-12-08。リンクは候補であり、コードの取り込み・動作確認済みを意味しない。採用時にはコミットSHA、LICENSEと著作権表示、依存物、実機/エミュ互換性を確認し、必要な通知を維持する。公開されているだけでは複製許可とはみなさない。

| 上流 | 活用対象 | 方針 |
|---|---|---|
| [Smash Amiibo Editor](https://github.com/jozz024/smash-amiibo-editor) | regions JSON、性格計算、ダンプ読取、テンプレート | 最優先。MIT表記確認。読取専用アダプタを作り原本には書かない。鍵は利用者がローカルで管理。編集watermarkを解除しない |
| [amiibo_research](https://github.com/fudgepop01/amiibo_research) / [amiibox](https://github.com/fudgepop01/amiibox) | バイト・ビット配置、旧研究 | 研究史・相互検証。amiibox自身はSAEへの移行を案内 |
| [Amiichives](https://mide-s.github.io/amiibo/) | 研究資料・ツール一覧 | 公開資料のみ参照。第三者のダンプの無断収集はしない |
| [amiibo_transplant](https://github.com/MiDe-S/amiibo_transplant) | 個性の継承範囲 | 版/キャラ差を検証。Mii特殊ケースとクラッシュに注意 |
| [TagMo](https://github.com/HiddenRamblings/TagMo) / [公式ドキュメント](https://tagmo.gitlab.io/) | NFC読取・保存 | 外部ツールとして利用。書き込みは禁止（原本） |
| [SmashAI](https://github.com/guiagge/SmashAI) | attack_list_param.prc / attack_data_param.prc の意味 | CPU技候補・基礎行動の研究。FPの挙動を自動的に同一とみなさない |
| [prc-rs](https://github.com/ultimate-research/prc-rs) / [param-labels](https://github.com/ultimate-research/param-labels) / [paracobNET](https://github.com/benhall-7/paracobNET) | PRC形式解析・ラベル | 版固定、読み取りから着手 |
| [ssbu-decomp](https://github.com/sbergeron42/ssbu-decomp) | AI関数・構造体の逆解析 | 未解明関数を断定しない。ゲーム本体を配布しない |
| [Skyline](https://github.com/skyline-dev/skyline) / [skyline-smash](https://github.com/ultimate-research/skyline-smash) / [UltimateTrainingModpack](https://github.com/jugeeya/UltimateTrainingModpack) | 実行時観測・入力・再現実験 | 最初は観測のみ。クラッシュ時は安全に解除 |
| [ssbu-adaptive-ai](https://github.com/rosacry/ssbu-adaptive-ai) | 対戦相手習慣・減衰記憶・反応窓・行動介入・テレメトリ | READMEはMIT表記だがLICENSE本文と依存条件を確認してから取り込む。build7-stableのREADMEではBuild 20実戦確認待ち。純正学習の証明ではない |
| [ssbu-recomp](https://github.com/OpenSmash-Ultimate/ssbu-recomp) | PC上での計測環境候補 | FP対応・安定性・ライセンス・所有ゲーム使用条件は未検証 |

## 統合順
1. TagMoで所有者が取得したダンプを archive.py に入力。
2. SAEの実装・regions・personality_dataを同一コミットで確認。真正性/復号に成功したダンプからのみ正規化プロファイルを生成し、比較CLIに渡す。対応形式・bit order・implicit sum・初期化判定・性格の計算をテスト。手入力プロファイルと自動抽出は区別する。
3. PRCの比較とdecomp/実行時観測でCPUとFPの分岐を確認。
4. Training Modpack等の計測手法を検証。対戦ログのスキーマを決め、純正の行動から記録する。
5. Adaptive AIの学習・反応窓の実装を検証し、安定した観測環境ができてから独立設定として適用。元の純正FP学習を置き換えない。

未取得の外部コードを取り込んだとは報告しない。採用時は出典・版・ライセンス・改変箇所・試験結果をこの台帳に追記する。

## 採用・検証ログ

### Smash Amiibo Editor (`v1.8.0`) — 確認・データ版固定済み (2026-12-08)
- 出典: https://github.com/jozz024/smash-amiibo-editor (ローカル確認ソース `smash-amiibo-editor-1.8.0`)
- ライセンス: MIT License (`Copyright (c) 2021 jozz024`)。`third_party/sae_1_8_0/LICENSE` に原文保持。
- 取り込み範囲: データ定義5ファイルのみ無改変配置 (`resources/regions.json`, `resources/personality_data.json`, `resources/characters.json`, `resources/abilities.txt`, `templates/default.json`)。SHA-256は `third_party/sae_1_8_0/NOTICE.md` に記録。
- 確認した重要挙動と対策:
  - `utils/virtual_amiibo_file.py` (`VirtualAmiiboFile.__open_bin`) は532〜572バイト（540バイト以外）の `.bin` を開くだけで元ファイルを540バイトで直接上書き (`open(bin_location, 'wb')`) する。原本保護のためSAE本体で原本を直接開かないこと。
  - `utils/ssbu_amiibo.py` (`SsbuAmiiboDump.unlock`) はSSBUゲームID (`34f80200`) 不一致時にメモリ内でサイレント初期化を行う。
  - 上記を回避し、完全読み取り専用アダプタ `kneekura/sae_adapter.py` を独自実装した（ファイル書込禁止・サイレント初期化禁止・watermark解除なし・UID非出力・行動特性66項目の `regions.json` vs `dump[0x1BC:0x1F6]` ビットストリーム二重クロスチェック付き）。
- 試験結果: 合成データにて `tests/test_sae_adapter.py` 全6テスト合格。実ダンプ復号はローカル鍵配置後に実施予定。

### pyamiibo (`v0.2`) — オプショナル外部依存として確認 (2026-12-08)
- 出典: https://github.com/tobywf/pyamiibo (PyPI `pyamiibo==0.2`, 依存 `cryptography`)
- ライセンス: **GPLv3**。ソースコードのコピー・同梱は行わず、ローカル `.venv` での暗号化ダンプ復号時のみ外部パッケージとしてオプショナル利用する。
- 試験結果: `.venv` にて `dump_to_amiitools` / `amiitools_to_dump` レイアウト変換のバイト単位パリティを確認。鍵を用いた実ダンプ復号は `key_retail.bin` および分離鍵2ファイルでカービィ・パックンフラワーの2個体を検証済み。

### Ryubing (`v1.4.0`, Windows x64 Stable) — ローカル導入・初期設定済み (2026-12-09)
- 出典: https://git.ryujinx.app/projects/Ryubing/releases/tag/1.4.0 (`ryujinx-1.4.0-win_x64.zip`, 37,830,677 bytes, SHA-256 `e0af45d3aa00ca05efba2fed9cab5016fa2e303c9f20c5aff8028b5a10823a61`)
- ライセンス: **MIT License** (`Copyright (c) Ryujinx Team and Contributors`, 同梱 `LICENSE.txt` で確認)
- 導入形態: 公開リポ外のローカルポータブル構成（`portable/`）で配置。研究用初期設定（Vulkan / 解像度1倍 / AA OFF / PPTC ON / シェーダーキャッシュ ON / VSync ON / オフライン）および `portable/system/key_retail.bin` 配置済み。
- 試験結果: バイナリ展開・ポータブル設定確認済み。`prod.keys`・Switchファームウェア・所有するSSBUゲームデータ配置後に D0（純正FP2体対戦）を実施予定。


