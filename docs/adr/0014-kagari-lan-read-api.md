# ADR-0014: KAGARI が、別の systemd service として、読み取りの API を LAN に提供する（MUSUBI の直接接続）

- **Status:** Proposed（2026-12-07。PR の merge による User の承認で Accepted にする）
- **Human decision:** 2026-12-07 に User が次の方針を決めた：MUSUBI は、GitHub を経由せず、KAGARI の API に LAN で直接つなぐ（#566 の書き直し）。
- **Issue:** #610（この ADR）
- **Related:** ADR-0001（人間の判断）、ADR-0006（D4・Follow-up「MUSUBI からの承認」）、ADR-0007（D2）、ADR-0009（D1・D4）、ADR-0010（D2・許可台帳 #430）、ADR-0012（ホスト単位の導入）、#477（要件 7：2026-11-10 の決定）、#566、#565、#584、#292、#339、MUSUBI#69
- **Amends:** #477 の要件 7（2026-11-10 の決定「インターネットに面した Gateway は KAGARI に入れない」）を、D2 のとおり改める。ADR-0007 D2・ADR-0006 の Follow-up・ADR-0009 D4 は、改めない（D4・D3・D8 で関係を書く）。

## Context

- **2026-11-10 の決定（#477 の要件 7）：** インターネットに面した Gateway（読み取り専用の MCP など）は、KAGARI に入れない。KAGARI は、KUMIKI を通じて各 Project に配布されるため。Gateway は別のリポジトリで扱い、スナップショットだけを読む。
- **ADR-0007 D2：** 状態は GitHub Issue のラベルだけで持つ。データベース、ref、ローカルの状態ファイルは使わない。worker は、外から接続を受けずに、systemd timer で GitHub を見に行く。
- **ADR-0006 の Follow-up（2026-11-09 追記）：** MUSUBI からの承認 API は、(a) agent から届かない資格情報、(b) Task セッションからの到達の拒否、(c) 承認経路の Evidence への記録、(d) Issue の 4 欄が揃わなければ承認不可、の 4 条件で守り、別の ADR で決める。関係する部品の #292（Ask の窓口）・#339（Control Server）は凍結中。
- **MUSUBI#69** は、KAGARI の状態を GitHub のラベルから読む前提で書かれている。2026-12-07 の判断で、KAGARI に直接つなぐ方針に変わる。
- **実行中の観測は、OS から読める**（#566 に確認した事実を書いた）：プロセスの環境の `KAGARI_RUN`（#584）、フックの記録 `<worktree>.audit.jsonl` の更新時刻、ロックとスロット、systemd の状態。
- MUSUBI は dockge 上で動き、KAGARI のホストと LAN で接続する。
- ADR-0012 で、KAGARI の導入の単位はホストになり、`install` が systemd の unit を生成する。

## Decision

### D1 — 提供の形：`install` が生成する、別の systemd service
- KAGARI の `install`（ADR-0012）が、worker の timer とは**別の systemd service（常駐）**を生成する。この service が、読み取りの API を LAN に出す。
- worker（timer）は変えない。worker は、これまでどおり外から接続を受けない（ADR-0007 D2 の worker の方式は、そのまま）。
- bind するアドレスは、セットアップで設定する。**既定はループバック**（`127.0.0.1`）。LAN に出すのは、User がセットアップで、LAN のアドレスを明示したときだけ。
- `uninstall` は、この service も外す（ADR-0012：導入したものだけを外す）。

### D2 — 2026-11-10 の決定（#477 の要件 7）を改める
- 「KAGARI に Gateway を入れない」を、「**読み取りから始める。書き込みは、別の決定で、認証つきで足す**」に改める。
- 改める範囲は、KAGARI が持つ事実を、信頼できる LAN に、KAGARI 自身の service として出すことに限る。インターネットに面した公開（読み取り専用の MCP など）を KAGARI に入れないことは、変えない。

### D3 — 認証：読み取りはなし、書き込みはトークン必須
- **読み取りの API は、認証なし**とする。前提は、信頼できる LAN であること。応答は、**許可リストで射影した**、秘密情報を含まないものに限る（資格情報、トークン、環境変数の全体、プロンプトや Issue 本文の全文、ファイルの中身は返さない）。許可リストに無い項目は、既定で返さない。
- **書き込み（承認ラベルの付与・台帳の登録・Ask の回答）は、トークン必須**とする。**トークンなしで、書き込み系の API を作ってはならない**（実装の Issue でも、試験的な形でも、認証なしの書き込みの入口は作らない）。
- トークンは、`install` が自動で作り、**一度だけ表示する**。MUSUBI への設定は、セットアップの 1 回だけとする。
- トークンは、API の service と MUSUBI だけが持ち、**`kagari-agent` から読めない場所**に置く（API の service のユーザーだけが読めるファイル。パスと権限は、書き込みの実装の Issue で決める）。
- 書き込みの API は、ADR-0006 の Follow-up の 4 条件を引き継ぐ：(a) agent から届かない資格情報（上記のトークンの置き場所）、(b) Task セッションからの到達の拒否、(c) 承認経路の Evidence への記録、(d) Issue の 4 欄が揃わなければ承認不可。承認ラベル `kagari:approved` を付けるのは User だけ（ADR-0007 D2・ADR-0009 D1）という原則は変えず、MUSUBI からの付与は、User の操作の経路の 1 つとして扱う。

### D4 — 観測は OS から読み、状態の正本はラベルのまま（ADR-0007 D2 との関係）
- API は、実行中の観測を、OS から読む（`KAGARI_RUN`〔#584〕、`<worktree>.audit.jsonl` の更新時刻、ロックとスロット、systemd の状態）。
- 状態の正本は、GitHub Issue のラベルのまま。観測は読み取りだけで、**ローカルの状態ファイルを新しく作らない**。データベースや ref も使わない。
- このため、ADR-0007 D2 に反しない。**ADR-0007 への追補は要らない**。

### D5 — 向き：MUSUBI が pull する
- MUSUBI が、API を定期的に取得する（pull）。KAGARI から MUSUBI へ送る（push・webhook）ことはしない。

### D6 — 範囲の分割
- KAGARI の API は、**KAGARI が持つ事実**（実行中の状態・現在地・台帳・承認・Ask）に限る。
- Issue の一覧、PR のコメントの確認、Claude Code の設計セッションの管理は、KAGARI の API に入れない。別の Project で扱う。

### D7 — 段階
1. **読み取りの API**：実行中の状態・heartbeat・Orientation（現在地）。認証なし（D3）。
2. **書き込みと認証**：承認ラベルの付与・台帳の登録。トークン（D3）と、ADR-0006 の Follow-up の 4 条件。別の決定（ADR）で詳細を決める。
3. **Ask の回答**：#430 の段階 2（待機と Ask の公開）が先に入ってから。ADR-0013 D3 のとおり、v0.3.0 には含めない。

各段階は、前の段階が入ってから始める。段階 1 の実装の Issue は、この ADR が Accepted になってから承認する。

### D8 — 凍結中の部品（#292・#339）との関係
- この API は、#292（Ask の窓口）・#339（Control Server）を**再開するものではなく、新しく作る**。凍結中の部品のコードには依存しない。
- 再開の条件（ADR-0009 D4）には、触れない。

## 関係する Issue
- **#566：** 実行中の観測を OS から読めることを確かめた Issue。MUSUBI が GitHub を経由して状態を読む案だったものを、この ADR の方針（LAN での直接接続）に書き直す。確認した事実は、D4 の観測の根拠として使う。
- **#565：** Issue 完了の引き継ぎ。ADR-0011 の追補（#565）で、既存の承認依頼を使い、スレッドを閉じてよい条件（PR が merge 済み、Issue が closed、その PR に最新の承認依頼がある）を決めた。この条件の判定には、**PR のコメントの確認**が要る。これは、D6 により、**KAGARI の API には入れず**、MUSUBI が GitHub から読む（または、別の Project で扱う）。KAGARI の API は、この条件の判定を代行しない。MUSUBI#70 が、条件を読む側を作る。
- **MUSUBI#69：** KAGARI の状態を GitHub のラベルから読む前提で書かれている。この ADR が Accepted になったら、MUSUBI 側で、取得元を KAGARI の API（D5：pull）に改める。ラベルが正本であることは変わらない（D4）ため、API は、ラベルから読める事実と矛盾しない値を返す。
- **#584：** `KAGARI_RUN` をプロセスの環境に置く。D4 の観測の手段の 1 つ。

## Consequences
- `docs/adr/README.md` に、この ADR の行を足す。
- 読み取りの API の実装（service、`install` の変更、bind の設定）は、別の Issue で行う。書き込みの API と Ask の回答の設計は、別の ADR で決める。
- 書き込み系の API は、D3 のトークンと、ADR-0006 の Follow-up の 4 条件が揃うまで作らない。
- 既定のループバックの bind のままなら、LAN からは届かない。LAN に出すかは、User がセットアップで決める。
- 本 ADR は、Merge、Release、本番適用を承認するものではない（ADR-0001）。
