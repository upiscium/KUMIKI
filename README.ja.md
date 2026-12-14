日本語 | [English](README.md)

# KUMIKI

## What KUMIKI is（KUMIKI とは）

KUMIKI は、KAGARI MVI（承認済みの GitHub Issue を実装するワーカー）と Source Guard（ソース協調の検査）を置くリポジトリです。KAGARI はフレームワークとワーカーの名前で、KUMIKI は、組木が部材を組み合わせて支えるように、それを収めるリポジトリの名前です。

## Ended support（サポートの終了）

次のサポートは ADR-0015 で終了しました。過去のタグと Release は残しています。

- `Template-Agent-*` の 5 リポジトリ（archive 済み）と `nix flake init -t`。
- 旧 AgentCore：v3・v4、vNext、Metadata v2、loopback、v0.1.0 GA の Nix 出力。

旧い文書は、タグ `v0.3.0` の `docs/` を見てください：<https://github.com/upiscium/KUMIKI/tree/v0.3.0/docs>。

## Layout（構成）

- `components/kagari-mvi/`：KAGARI MVI（コード、テスト、NixOS module）。
- `just/mvi.just`：KAGARI MVI 用の `just` レシピ。
- `tools/source_*` と `just/source.just`：Source Guard のツールとレシピ。
- `tools/ci_contract_runner.py`：CI 契約ランナー。
- `tests/`：Source Guard と CI 契約のテスト。
- `flake.nix` の出力：`source-collaboration`、`source-authority-locator`、`nixosModules.kagari-mvi`、`devShells`。

## Develop KUMIKI（開発環境）

リポジトリ直下の `flake.nix` が開発環境の正です。既定の devShell は、`just`、`python3`、`git`、`gh` など、KUMIKI の開発に必要なツールを提供します。

ホストに `direnv` と `nix-direnv` があれば、リポジトリを一度だけ承認します：

```sh
direnv allow
```

以後、チェックアウトに入ると `.envrc` を通じて flake の devShell が自動で読み込まれ、`just --list` などを `nix develop` を付けずに使えます。

direnv が使えないときは、同じ環境を明示的に開きます：

```sh
nix develop
```

リポジトリ専用の `just` を別に入れたり固定したりしないでください。必要な開発ツールはルートの flake に置き、direnv と手動の `nix develop` が同じ環境を使うようにします。

## KAGARI MVI

[components/kagari-mvi/README.md](components/kagari-mvi/README.md) を見てください。NixOS のホストでは module `nixosModules.kagari-mvi` を、それ以外のホストでは命令的な `install` を使います（その README を参照）。

## Source Guard

[docs/source-collaboration.md](docs/source-collaboration.md) と [docs/source-authority-locator.md](docs/source-authority-locator.md) を見てください。

名前 `templates-source` は、ADR-0015 の決定で意図して残しています。

## Tests and CI（テストと CI）

```sh
python3 components/kagari-mvi/test_kagari_mvi.py
python3 tools/ci_contract_runner.py verify
python3 tools/ci_contract_runner.py run --shard 0
nix flake check --all-systems --no-build
```

ワークフローは `KUMIKI CI`（`.github/workflows/kumiki-ci.yml`）です。必須の検査は `contracts` です。

## ADRs

設計の決定は [docs/adr/README.md](docs/adr/README.md) に記録しています。
