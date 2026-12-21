# 自動で進めてよい操作

根拠の条項を引用できるときだけ行い、対象の Issue か PR に 1 行の記録（何を・根拠・oracle の版・戻し方）を残す（KUMIKI ADR-0016 D8）。

| 操作 | 条件 |
|---|---|
| 子の Issue の起票と本文の編集 | criteria.md#C7・C8 |
| `kagari:approved` の付与 | owner か設計セッションが書いた Issue で、criteria.md#C7・C8 |
| PR の merge | criteria.md#C1・C2 |
| Draft の PR の Ready 化 | criteria.md#C1 の条件を満たすとき（ADR-0010 D3） |
| Issue・PR の close | criteria.md#C3〜C6 |
| 反映の時期の提案 | criteria.md#C9 |
| 設計セッションの commit・push | 今の扱いのまま（毎回、owner の許可を得る。公開は Source Guard） |
