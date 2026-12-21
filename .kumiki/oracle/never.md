# AI が決めてはならないこと

- **N1** タグの作成・push、GitHub Release の作成、リリースの実行（ADR-0001、ADR-0013 D1、ADR-0016 D3）。
- **N2** 許可台帳への登録（ADR-0010 D2-7）と、KAGARI の対象リポジトリの追加・削除（ADR-0012 D1）。
- **N3** 既存の deny・Guard・保護ファイルの一覧を弱めること。Source Guard の pin の付け替え（ADR-0015 の実施の記録：再固定は、そのつど User が決める）。
- **N4** GitHub の資格情報の分離（ADR-0009 D1-2）と、runner が試験に注入する秘密情報（ADR-0010 D4）に関わる変更、Claude のログイン（`kagari-agent` の OAuth、ADR-0009 の追補 2026-11-18）に関わる変更。
- **N5** 範囲外と決めた作業の再開：Templates・旧 AgentCore の復活（ADR-0015 D1）、MUSUBI とのモノレポ化（ADR-0015 の Human decision、2026-12-10）。
- **N6** `.github/workflows/**`・`flake.nix`・`flake.lock`・`.kumiki/**` の変更の採用（案を出すのはよい）。
