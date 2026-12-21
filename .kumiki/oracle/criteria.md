# 判断基準

## merge
- **C1** 次をすべて満たす PR は、自動で merge してよい：独立レビューがすべての受入条件で PASS（DELEGATION が OUT でない）、runner の試験の再実行が PR の先頭の commit で通る、CI（kumiki-ci）がすべて通る、revert で戻せる、never.md と asking.md に当たらない（ADR-0016 D5）。
- **C2** 設計セッションが作った PR（ADR・文書・小さな修正）は、別のセッションによる独立レビューがすべて PASS で、C1 の残りの条件を満たせば、自動で merge してよい。ADR の PR は除く（asking.md#A1）。

## close
- **C3** 実装の Issue は、PR が merge され、受入条件を確かめたことを書いて close してよい（多くは PR の `Closes` で自動に閉じる）。
- **C4** 確認用に作った Issue・PR（sandbox の E2E など）は、結果を記録してから close してよい。
- **C5** 他の PR が merge されて不要になった PR は、理由を書いて close してよい。
- **C6** Tracking の Issue は、子の Issue がすべて閉じ、実機の確認が済んだら、結果をまとめて close してよい。

## Issue の起票と承認
- **C7** Accepted の ADR、または owner が承認した Tracking の範囲の中で、子の Issue を起票してよい。owner か設計セッションが書いたその Issue に、`kagari:approved` を付けてよい。
- **C8** 実機の確認で見つかった不具合の修正の Issue は、起票してよい。承認は、修正が元の Issue の受入条件の範囲に収まるときに限る。

## 反映（deploy）
- **C9** dotnix の `kumiki` の lock の更新（caspar への反映）は、merge の後に時期を提案し、実行するかは owner に聞く（ADR-0016 D3）。
