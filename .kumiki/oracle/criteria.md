# 判断基準

## merge
- **C1** 次をすべて満たす KAGARI の PR は、自動で merge してよい：独立レビューがすべての受入条件で PASS（DELEGATION は IN。宣言の無い Issue では無し）、runner の試験の再実行が PR の先頭の commit で通る、PR の CI（KUMIKI CI と KAGARI MVI を含む、すべての検査）が通る、revert で戻せる（データの移行・外部への公開・削除など、戻せない効果を含まない）、never.md と asking.md に当たらない（ADR-0016 D5）。独立レビューには、runner が main の oracle を渡す（#693）。
- **C2** 設計セッションが作った PR（文書・小さな修正）は、別のセッションによる独立レビューがすべての受入条件で PASS、PR の CI がすべて通る、revert で戻せる（C1 と同じ意味）、never.md と asking.md に当たらない、のときに自動で merge してよい。runner を通らないので、runner の試験の再実行は、CI で代える。独立レビューには oracle の公開の部分を渡し、違反を確かめさせる（ADR-0016 D5）。ADR の PR は除く（asking.md#A1）。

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
