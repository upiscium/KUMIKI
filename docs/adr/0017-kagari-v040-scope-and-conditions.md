# ADR-0017: KAGARI v0.4.0 の範囲と、RC から GA までの条件

- **Status:** Accepted（2026-12-22、PR #708 の merge による User の承認）
- **Human decision:** 2026-12-22 に User が次の方針を決めた：次の GA は v0.4.0 とし、今 main にある機能で固める。GA の運用の条件は、48 時間・Issue 5 件以上・手作業の復旧 0 回とする。競合した PR の手での解消は、復旧に数えない。失敗した Draft PR が残る Issue は、再承認されたら runner が自動でやり直す。
- **Issue:** #706
- **Related:** ADR-0001（タグとリリースは User）、ADR-0012、ADR-0013（v0.3.0 の条件。変えない）、ADR-0014、ADR-0015、ADR-0016

## Context

- v0.3.0（GA）は 2026-11-28。それ以降、main には 74 の PR（#563〜#705。`v0.3.0` から `6b6f109` までの first-parent の merge commit 73 と、squash merge の #689）が入った。
- 本番のホストは、2026-12-13 に LXC 30003（Ubuntu）から caspar（NixOS）へ移した。caspar の版は `3164feb` で、main（`6b6f109`）との差は文書と oracle だけである（2026-12-22 に確認）。
- `3164feb` を反映した 2026-12-19 23:18 JST から 2026-12-22 07:37 JST までに、770 周期が正常に終わり（利用上限で Issue を戻した周期を含む）、10 周期が失敗で終わった（caspar の journal の集計）。同じ期間の Issue の `blocked` も 10 件で、件数が一致する。
- その 10 件のうち 9 件は、Terreate の 3 つの Issue（#601〜#603）で起きた。内訳は、Draft PR を作った後の失敗 5、前の Draft PR が残っていたための再度の `blocked` 2、PR の競合 2 である。テストの失敗で止まった Issue は、直して再承認しても、Draft PR が残っているために必ずもう一度 `blocked` になる。2026-12-21 には、設計セッションが User の承認を得て、5 つの PR を手で閉じた。

## Decision

### D1 — 次のリリースは v0.4.0（rc.1 → GA）
- まず v0.4.0-rc.1 を出し、コードを直したら rc.2 以降を出して、GA（v0.4.0）に進む。GA は、最後の rc と同じ commit に付ける。
- タグとリリースは、ADR-0001 に従って User が決める。リリースノートの形は v0.3.0 と同じにし、確認したことと、未確認のことを分ける。

### D2 — 入るもの
1. v0.3.0 以降に main に入ったもの（主なもの）：
   - Issue の宣言による追加の許可（#431、#567）
   - 並列の実行（スロット・`WORKERS`、#436）と、base が進んだ PR の更新（`update-once`、#604）
   - 承認依頼（#476）と現在地の報告（Orientation、#477）
   - 読み取りの API（ADR-0014、#611）
   - NixOS の module（#504）
   - Pi の実行役（試行、#433）
   - 秘密情報を要するテスト（#437）
   - oracle の読み込みと、oracle による自動の merge（ADR-0016 b-1・b-2）
   - Templates 系と旧 AgentCore の削除（ADR-0015）
2. rc.1 までに足すもの：再承認での自動のやり直し（#707）、README と ADR の現状への更新。

### D3 — v0.4.0 に含めないもの
- ADR-0016 の b-3（非公開の条項を runner に届ける）と b-4（承認ラベル・close・方針の選択の自動化）。Tracking は #696 のまま続ける。
- agent の試行の上限（#475。保留のまま）。
- PR の競合の自動の解消。

### D4 — rc.1 の条件
1. #707 が merge され、caspar に反映され、sandbox で次の 2 つを確かめている：失敗した Draft PR が残る Issue を再承認すると、PR が閉じられてやり直され、Ready まで進む。人間の commit が足された PR は、閉じられずに `blocked` になる。
2. `components/kagari-mvi/README.md` の「未確認」の記述と「既知の限界」の節が、実機の記録と合っていることを、独立レビューで確かめている。
3. rc.1 のタグを付ける commit で、main の CI がすべて通っている。

### D5 — GA の条件
1. 最後の rc を caspar に反映してから 48 時間、timer での運用が続いている。ホストの再起動や `nixos-rebuild switch` による中断では数え直さないが、timer が止まっていた時間は 48 時間に含めない。
2. その間に、承認済みの Issue を 5 件以上、`reviewed` まで処理している。確認用の sandbox の Issue も数える。
3. その間の、手作業の復旧が 0 回である。復旧とみなす作業は、KAGARI を動かし続けるために、KAGARI の service・timer・設定・`/srv/kagari`・`kagari/issue-N` のブランチを手で変える操作とする。KAGARI と無関係な `nixos-rebuild switch` やホストの再起動、承認、Issue の本文の修正、merge、計画した再ログイン、競合した PR の解消（D3 で範囲外）は数えない。D2-2 の自動のやり直しが入るので、失敗した PR を手で閉じてブランチを消す作業も、復旧に数える（競合した PR は除く）。
4. その間の `blocked` がすべて分類され、`blocked` と service の失敗のそれぞれの原因を、#706 のコメントに記録している。
5. rc の後にコードを直したら、新しい rc を出し、1〜4 を数え直す。文書だけの変更では数え直さない。

## Consequences
- 満たせない条件があれば、既知の限界として書いて外すかを、User が決める。
- D2-1 の Pi は「試行」のまま入れる。本番では、正解がテストで決まる小さなコードの Issue に限る（2026-12-14 の User の決定、#433）。
- ADR-0013 の Status を、実際の経過に合わせて Accepted に直す。
