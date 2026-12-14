# ADR-0015: KUMIKI を KAGARI MVI に一本化し、Templates 系と旧 AgentCore のサポートを終える

- **Status:** Accepted（2026-12-10。PR #629 の merge による User の承認。同日、未決の 4 項目を User が決めた〔下の「決定した点」〕。D2 の段階 1 の範囲を、実測に基づいて狭めた〔同日、#630〕）
- **Human decision:** 2026-12-10 に User が次の方針を決めた：Templates 系（GitHub の Template Repository・`templates/`・Nix の雛形）と旧 AgentCore のサポートを、すべて終える。`.automation`・`.opencode` が残るリポジトリからは、削除する（移行しない）。過去の GA は、サポート終了を明記して残す。Source Guard の再固定のレビューは、OpenCode 経由のローカル LLM か、サブエージェントによる確認で代える。MUSUBI は、別リポジトリのままにする。
- **Issue:** #628（Epic）
- **Related:** ADR-0002（着脱可能な KAGARI。K3）、ADR-0006（D7：v3 の廃止手順）、ADR-0007、ADR-0012（ホスト単位の導入）、ADR-0013、ADR-0014、`docs/source-collaboration.md`、[`docs/github-template-distribution.md`](https://github.com/upiscium/KUMIKI/blob/v0.3.0/docs/github-template-distribution.md)、#435
- **Amends:** ADR-0006 D7 の 2〜5（4 件の移行と、その完了後の v3 の削除）を、D4 のとおり、まとめて置き換える（移行せず、削除する）。D7 の 1（v3 の保守凍結）は、D1 の「サポートを終える」に置き換わる。

## Context

- KAGARI MVI（ADR-0007 以降）は、言語にもリポジトリにも依存しない。テストコマンドは Issue に書かれたものを実行し、導入しても対象のリポジトリに何も置かない（ADR-0012、ADR-0002 K3）。雛形を持つ理由は、KAGARI の側には無い。
- 旧 AgentCore（v3・v4、Metadata v2、loopback、v0.1.0 の GA 候補の Nix など）は、KAGARI MVI とは別の系統で、KUMIKI の追跡対象 約 1,020 ファイルの大半を占める（`templates/` 407、`components/` 209〔KAGARI MVI 62、`adapters` 76、`agent-core` 55、`agent-core-v4` 16〕、`tests/` 162〔`test_*.py` は 152、直下の .py は約 78,000 行〕、`tools/` 91〔約 44,000 行〕。2026-12-10 の調査）。
- GitHub の Template Repository 5 件は、KUMIKI から生成される配布物で、正本ではない（[`docs/github-template-distribution.md`](https://github.com/upiscium/KUMIKI/blob/v0.3.0/docs/github-template-distribution.md)）。2026-12-07 に、HIBIKI が `Template-Agent-Python` から生成された。今後は、この運用をしない。
- **公開に使う Source Guard（`templates-source`）は、`tools/render_templates.py` を、固定の store path に内包し、Guard の `commit` のたびに「テンプレートの整合（parity）検査」を実行する**（`tools/source_collaboration.py` の `parity()`〔690〜699 行〕を `commit()`〔713 行〕が呼ぶ）。固定された Guard の変更には、独立したレビューと、新しい承認済みのリビジョンと、新しい store path の固定が要る（`docs/source-collaboration.md`）。このため、`templates/` を先に消すと、Guard が `template parity check failed` で止まり、何も公開できなくなる。
- Guard の再固定に絡むものは、`parity()` のほかにも、次がある：`flake.nix` の `cp ${./tools/render_templates.py}`（37 行。Guard のパッケージのビルドに必須）と `templates` の出力（68〜101 行。`nix flake check` が評価する）、Guard の `SOURCE_AUTHORITY`（`just/template.just`・`tools/render_templates.py` を列挙）、`Justfile` の `mod template`・`mod agent-core`（消すファイルを参照したままだと、`just` 全体が読めなくなる）。これらは、Guard の審査の対象（review-sensitive）で、段階ごとに変えると、そのたびに再固定が要る。
- CI の `.github/workflows/template-ci.yml` は、テンプレートだけの CI ではない。`python-contracts`（8 分割）・`contract-support`・必須の集約ジョブ `contracts` を含み、`contracts` は `generated-template-smoke` に依存する（`needs`、`SMOKE_RESULT`）。`contract-support` は `render_templates.py check` と、旧 AgentCore の `test_source_bootstrap_upgrade_bridge` も走らせる。`tools/ci_contract_runner.py` は `tests/` だけを対象にし、旧 AgentCore のテストを前提にした一覧（`KNOWN_CI_SKIP_IDS` など）を持つ。`tools/kagari_v010_ci_packages.py` と `nix/kagari-v010-*.nix` が、CI の各分割に組み込まれている。
- **KAGARI MVI のテスト（`components/kagari-mvi/test_*.py`）は、現在、どの CI でも走っていない。** KAGARI MVI は旧 AgentCore を import していない（2026-12-10 の調査）ので、旧 AgentCore の削除で MVI が壊れることはないが、旧テストを消すと、CI にほとんど何も残らない。
- `.automation`・`.opencode`（旧 AgentCore の生成物）が、`blog-upiscium-dev`・`KASANE`・`HIBIKI` に残っている。RITSU・MUSUBI・Terreate には無い。

## Decision

### D1 — サポートを終えるもの
次の 3 つの、すべてのサポートを終える。
- (a) GitHub の Template Repository 5 件：`Template-Agent-Python`・`-Rust`・`-Nix`・`-Cpp-CMake`・`-TypeScript-Node`。
- (b) KUMIKI の `templates/` と Nix の雛形（`nix flake init -t github:upiscium/KUMIKI#…`）、`distribution/`、公開のワークフロー、テンプレートの CI。
- (c) 旧 AgentCore：`components/agent-core*`、関連の `tools/`・`tests/`・`nix/`・`just/`。
- 新規リポジトリを雛形から作る運用は、今後しない。生成済みのリポジトリ（HIBIKI など）は、コピーなので、影響を受けない。

### D2 — 順序（この順序を守る）
1. **Source Guard の再固定（先に、1 回で）。** Guard の **store path を変える変更だけ**を、この段階にまとめ、新しい store path で固定し直す（再固定を何度も繰り返さないため。#630）：
   - `tools/source_collaboration.py`：`parity()` と、`commit()` からの呼び出しを外す。`SOURCE_AUTHORITY` から、`just/template.just` と `tools/render_templates.py` を外す。
   - `flake.nix`：Guard のパッケージの `cp ${./tools/render_templates.py}` を外す。
   - **`templates` の flake の出力と、`Justfile` の `mod template`・`mod agent-core` は、この段階では変えない**（2026-12-10 に、`nix eval` の `drvPath` で、これらを変えても Guard の store path が変わらないことを確かめた。CI のスモークテストなどが、まだ使うので、段階 3 で、同時に外す。`flake.nix`・`Justfile` は、審査の対象のパスなので、そのときも、独立した確認は行う）。
   - この段階では、`templates/` などのファイルは、消さない。**この段階が済むまで、`templates/` に触れない。**
2. 公開のワークフロー（`publish-template-repositories.yml`）を止め、`Template-Agent-*` 5 件を archive にする。
3. `flake.nix` の `templates` の出力と、`Justfile` の `mod template`・`mod agent-core` を外す。`templates/`・`distribution/`・`tools/render_templates.py`・`tools/template_distribution.py`・`just/template.just`・関連のテストを削除する。`template-ci.yml` は、**ファイルごとは消さない**：`generated-template-smoke` のジョブと、`contracts` の `needs`・`SMOKE_RESULT` の検査、`contract-support` の `render_templates.py check` を外し、`python-contracts`・`contract-support`・`contracts`（必須の検査）は、残す。`tools/ci_contract_runner.py` の一覧を、削除するテストに合わせて直す。
4. **旧 AgentCore を消す前に、KAGARI MVI のテストを CI で走らせる**（`components/kagari-mvi/test_*.py`）。そのうえで、旧 AgentCore を、残すものと消すものに仕分けて、複数の PR で削除する（D3）。`tools/kagari_v010_ci_packages.py` と `nix/kagari-v010-*.nix` は、CI の各分割に組み込まれているので、同じ PR で、CI の側も直す。
5. `.automation`・`.opencode` を、各リポジトリから削除する（D4）。
6. 前提が変わった Issue・文書を整理し、過去のリリースに、サポート終了を明記する（D5）。
- 各段階は、別の Issue にし、承認ラベルを付けてから進める。Epic は #628。

### D3 — 残すもの
- `components/kagari-mvi/`（KAGARI MVI の runner・API・テスト）、`docs/adr/`、`just/mvi.just`。
- Source Guard とその周辺（`tools/source_collaboration.py`・`source_publication_launcher.sh`・`source_authority_locator.py`、`docs/source-collaboration.md`）。D2-1 で、整合検査だけを外す。
- CI の契約テストの基盤（`tools/ci_contract_runner.py`、`template-ci.yml` の必須の検査 `contracts`）。ただし、`ci_contract_runner.py` は旧 AgentCore のテストを前提にした一覧を持つので、残すテストと、外すテストに合わせて、一覧を直す（段階 3・4）。
- `components/adapters/`（76 ファイル）は、旧 AgentCore と KAGARI MVI のどちらでもない。扱いは、段階 4 の仕分け表で決める（既定は、旧 AgentCore の一部として扱い、依存が見つかれば残す）。
- 段階 4 の最初の Issue で、ファイル単位の仕分け表（残す・消す・判断が要る）を作り、User が確認してから、削除に進む。仕分けの途中で、依存が見つかったものは、消さずに残し、表に理由を書く。

### D4 — `.automation`・`.opencode` が残るリポジトリ
- `blog-upiscium-dev`・`KASANE`・`HIBIKI` の `.automation`・`.opencode` は、**移行せず、各リポジトリから削除する**。リポジトリごとに、そのリポジトリの Issue と PR で行う（承認は、リポジトリごとに User）。
- これにより、ADR-0006 D7 の 2〜5（移行対象 4 件〔RITSU・MUSUBI・Terreate・blog-upiscium-dev〕の移行と、完了後の v3 の削除）は、まとめて置き換わる：v3 は、移行を待たずに削除する。RITSU・MUSUBI・Terreate には、すでに `.automation` が無い。KASANE は、D7 でも移行の対象外（停止中）だった。HIBIKI は、D7 の対象外。D7 の 1（保守凍結）は、D1 の「サポートを終える」に置き換わる。
- ADR-0006 の Status の行に、この置き換えを追記する（この PR で行う）。
- HIBIKI は RITSU 専用の自律システムで、KAGARI・MUSUBI とは関係が無い。

### D5 — 過去のリリース
- v0.1.0（GA）・v0.2.0 などの、過去のタグと Release は、削除せず、残す。
- 各 Release の説明と、README に、**サポートを終えたこと**（旧 AgentCore・Templates 系）を明記する。タグと Release の操作は、ADR-0001 に従って User が行う。
- `docs/adr/README.md` の方針（過去の ADR は、各時点の判断の歴史的記録として保持する）は、変えない。

### D6 — Source Guard の再固定のレビュー
- `docs/source-collaboration.md` は、固定された Guard の変更に、独立したレビューを求める。2026-12-10 の User の判断で、この独立レビューは、**OpenCode 経由のローカル LLM、またはサブエージェントによる確認**で代える。
- 確認の内容と結果は、段階 1 の PR に記録する。確認は、差分だけを渡して行い、実装した側の結論は渡さない。
- 新しい store path の固定と、`merge` は、User が行う。この判断は、Guard の権限を弱めるものではなく、レビューの手段を決めるもの（検査の項目を減らす変更は、D2-1 の `parity` の削除だけ）。

### D7 — 関連する Issue・文書
- #435（OpenCode の対応を終える）：保留の条件「RITSU・blog の移行後」が、D4 で変わる。段階 6 で、扱いを決める。
- [`docs/github-template-distribution.md`](https://github.com/upiscium/KUMIKI/blob/v0.3.0/docs/github-template-distribution.md)・[`docs/kumiki-kagari-identity.md`](https://github.com/upiscium/KUMIKI/blob/v0.3.0/docs/kumiki-kagari-identity.md)・`docs/source-collaboration.md`・`docs/source-authority-locator.md`・[`docs/kumiki-source-authority-cutover.md`](https://github.com/upiscium/KUMIKI/blob/v0.3.0/docs/kumiki-source-authority-cutover.md)・README の記述は、段階 6 で、整理する。

## 決定した点（2026-12-10、User）
未決だった 4 項目を、User が、いずれも**推奨（A）**で決めた。
1. **Guard のコマンド名：** `templates-source` の名前は、そのままにする。名前を変えると、`CLAUDE.local.md`・`docs/source-collaboration.md`・固定の store path・ロケータの更新が要るため。改名は、必要なら、最後の別の段階で行う。
2. **必須の検査の名前：** `template-ci.yml` の `contracts` と、ワークフローの名前は、変えない。中身（`generated-template-smoke` など）だけを減らす。ブランチ保護の設定は、変わらない。名前の整理は、旧 AgentCore の削除が終わってから、まとめて行う。
3. **消せない旧 AgentCore の部品：** 依存が見つかった部品は、最小限だけ残し、仕分け表に理由を書く。依存を先に外す作業は、別の Issue にする。
4. **外部の利用者：** 旧 AgentCore を使う外部の利用者は、いないものとして進める（公開 Release へのサポート終了の明記は、D5 のとおり行う）。

## 実施の記録
- Source Guard の再固定（段階 1）の実施は、固定された Guard の変更なので、通常は User が行う。**2026-12-10 の User の判断で、今回に限って、Claude が、PR #631（#630）の merge の後に、新しい store path のビルド・検証・切り替えを実行する**（この許可は、この 1 回だけ。以後の再固定は、そのつど、User が決める）。
- 独立した確認（D6）：段階 1 の差分は、サブエージェントに、差分だけを渡して確認した（ブロッカーなし）。
- 段階 1（#630）の実施（2026-12-11）：PR #631 の merge 後の revision `123ac72084f31430846e177f81e0b99e51e04982` から、`nix build "github:upiscium/KUMIKI/<revision>#source-collaboration"` で、新しい Guard（`/nix/store/18yg1nm0q1888zgsc6mmiz7fjvx1vwk9-templates-source-collaboration`）をビルドした。内包物は `source_collaboration.py` と launcher だけで（`render_templates.py` は無い）、`parity()` は無く、`TRUSTED_SOURCE_BASE` は上の revision。固定の記録（`~/.config/kumiki/source-guard.pin`）は、この revision と store path に切り替えた。切り替え前の pin は、巻き戻し用に `~/.config/kumiki/source-guard.pin.bak-20261211` に控えてある（前の revision `2f6ac6360677d823aff6668afc8e28a3e6954937`、store path `/nix/store/8362hkdkww35cqz3dqjclbjqyvv2lgj6-templates-source-collaboration`）。この記録の PR は、新しい Guard で公開した（`publication-check`・`commit`・`push`・`pr-create` の通りの確認を兼ねる）。
- 段階 2（2026-12-11〜14）：PR #636 で、公開の workflow（`publish-template-repositories.yml`）を削除し、`Template-Agent-*` の 5 件を archive にした。リポジトリ変数 `TEMPLATE_PUBLISH_ENABLED` は、段階 3 の後の 2026-12-14 に削除し、Issue #634 を close した。
- 段階 3（2026-12-13）：3a（#647）で依存を外したあと、3b（#648）で `templates/`・`distribution/`・`tools/render_templates.py`・`tools/template_distribution.py`・`just/template.just` を削除し、`flake.nix` の `templates` の出力、`Justfile` の `mod template`・`mod agent-core`、`template-ci.yml` の `Generated template drift`・`generated-template-smoke`・`contracts` の `needs`/`SMOKE_RESULT` の該当部分を外した。この一覧の外で、User の決定により、ルートの `python/`・`rust/`（templates/ 以前の旧雛形。参照なし）も削除した。`adopt_repository.py`・`adapter_migration.py` と、その 2 つのテストは、3a で削除済み。PR は、3a が #653、3b が #654。
- 段階 4b（#661）：v3 の AgentCore を削除した。`components/agent-core/`、それだけが使う tools 9 件（`agent_core_*`・`automation_recovery_bridge.py`・`kagari_bootstrap.py` など）、`just/agent-core.just`・`just/runtime.just`・`tests/runtime/`・`tests/fixtures/`、v3 の tests 35 件が対象。あわせて `Justfile` の `mod runtime`、`template-ci.yml` の `contract-support` の launcher smoke、`.gitignore` の 2 行を外し、`tools/ci_contract_runner.py` の `KNOWN_CI_SKIP_IDS` を空にして、消したテストの重みを `ESTIMATED_SECONDS` から除いた。`components/agent-core` の文字列が残るのは、v010 の tests と `tools/kagari_v010_agents_compat.py` の fixture（ファイルへの依存ではない）。PR は #663。
- 段階 4c（#664）：`components/adapters/`（76 ファイル）と、それだけを検査する tests 5 件（`test_cpp_cmake_adapter`・`test_language_adapters`・`test_python_lockfiles`・`test_typescript_node_adapter`・`test_worktree_environment`）を削除した。これらのテストは `ESTIMATED_SECONDS` などの一覧に載っていなかったので、`tools/ci_contract_runner.py` の変更は無い。`tests/test_source_collaboration_e2e.py` の `components/adapters/...` は、一時リポジトリの fixture の文字列で、残す。PR は #667。
- 段階 4d（#668）：v4 の系統のテスト 104 ファイル（`tests/` に残すのは Source Guard の 3 つと CI の基盤の 2 つ）と、`tools/kagari_v010_ci_packages.py` を削除した。`template-ci.yml` から Nix パッケージの 3 つの step を外し、`python-contracts` の matrix を `shard: [0]` にした。`tools/ci_contract_runner.py` は `SHARDS = 1` に縮め、`SPECIAL_*`・`SPLIT_*`・`PINNED`・`ESTIMATED_SECONDS` を外した。`verify`・`run`・`reconcile` の引数は変えていない。[`docs/ci-contract-sharding.md`](https://github.com/upiscium/KUMIKI/blob/v0.3.0/docs/ci-contract-sharding.md) などは段階 6 で直す。PR は #669。
- 段階 4e（#670）：`tools/` の v4 の系統 73 ファイル（`kagari_v010_*`・`kagari_v4_*`・`kagari_vnext_*`・`_kagari_vnext_claude_r6b_*`・`kagari_metadata_v2_*`・`kagari_loopback_*`・`kagari_task_model_*`）、`nix/`（全体）、`components/agent-core-v4/`（全体）を削除し、`flake.nix` の `kagari-rc`・`kagari-candidate`・`kagari`・`kagari-control`・`kagari-metadata-v2-host` の出力（`optionalAttrs … isLinux` の塊）を外した。`packages` は `source-collaboration`・`source-authority-locator` だけで、`devShells`・`nixosModules.kagari-mvi` は残る。[`docs/kagari-v010-ga-bounded-qualification.json`](https://github.com/upiscium/KUMIKI/blob/v0.3.0/docs/kagari-v010-ga-bounded-qualification.json) などは段階 6 で扱う。これで**段階 4 は完了**。PR は #672。
- 段階 5（2026-12-13）：`.automation`・`.opencode`（と `AGENTS.md`・`opencode.json`）を、各リポジトリの Issue と PR で削除した（D4。移行はしない）：HIBIKI#40・KASANE#145・blog-upiscium-dev#38。
- 決定した点 2 の実施（2026-12-14、#683）：ワークフローを `.github/workflows/template-ci.yml`（`Template CI`）から `.github/workflows/kumiki-ci.yml`（`KUMIKI CI`）に改名した。ジョブ名（`python-contracts`・`contract-support`・`contracts`）と ruleset は、変えていない。
- 決定した点 1 の改定（2026-12-14、User の決定、#684）：Guard の名前を改めた。実行ファイルは `kumiki-guard`、derivation は `kumiki-source-guard`、ライブラリは `lib/kumiki-guard/`。flake の出力の属性名と、Locator（`kumiki-source`）は変えない。Locator は古い名前の Guard を受け付けない。固定した Guard の再固定は、merge の後に、User の承認を得て 1 回で行う。

## Consequences
- `docs/adr/README.md` に、この ADR の行を足す。
- Template Repository 5 件は、archive にする（段階 2）。生成済みのリポジトリの履歴は、変わらない。
- KUMIKI の追跡対象は、大幅に減る（見込み：KAGARI MVI と Source Guard、CI の基盤、ADR・docs が中心）。
- 新規リポジトリを開発環境つきで作るための雛形は、KUMIKI からは提供しない。
