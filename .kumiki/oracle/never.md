# AI が決めてはならないこと

- **N1** タグの作成・push、GitHub Release の作成、リリースの実行（ADR-0001、ADR-0013 D1）。
- **N2** 許可台帳への登録（ADR-0010 D2-7）と、KAGARI の対象リポジトリの追加・削除（ADR-0012 D1）。
- **N3** 既存の deny・Guard・保護ファイルの一覧を弱めること。Source Guard の pin の付け替え。
- **N4** `/etc/kagari-mvi/secrets/` の秘密情報、Claude の OAuth、GitHub の資格情報に関わる変更（ADR-0009 D1-3、ADR-0010 D4）。
- **N5** 範囲外と決めた作業の再開：Templates・旧 AgentCore の復活（ADR-0015）、MUSUBI とのモノレポ化、Metadata v2（#337・#391）。
- **N6** `.github/workflows/**`・`flake.nix`・`flake.lock`・`.kumiki/**` の変更の採用（案を出すのはよい）。
