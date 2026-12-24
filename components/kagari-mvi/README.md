# kagari-mvi — Issue 起点の最小 E2E worker（ADR-0007）

ADR-0007 の MVI 経路で動く worker です。承認された Issue を 1 件取り、Claude Code に実装させます。その後、テストを実行し直し、Draft PR を作ります（`run-once`）。Draft PR ができた Issue は、別の Claude セッションが受入条件ごとにレビューします（`review-once`）。

- **構成**：1 ファイルあたり、本体は 500 行以内、テスト（`test_*.py`）は 800 行以内に保ちます。`just mvi::test` の `LineLimitTest` がこの上限を確かめます。超える場合は責任の単位でファイルを分け、理由を PR に書きます（ADR-0010 追補 2026-11-16。それまでの、本体 2 ファイルの合計に対する上限から変更）。本体は責任の単位で分けています（#490。動作は変えていません）：`kagari_mvi.py` が `Worker`（GitHub の呼び出し）と CLI、`kagari_mvi_state.py` がラベル・承認・Ready の判定、`kagari_mvi_issue.py` が Issue 本文の読み取り、`kagari_mvi_exec.py` が Claude・テスト・commit の処理、`kagari_mvi_parse.py` が Claude とレビュアーの出力の読み取り、`kagari_mvi_report.py` がコメントの文面、`kagari_mvi_cleanup.py` が merge 後の片付け（`cleanup-once`）、`kagari_mvi_update_pr.py` が base が進んだ PR の更新（`update-once`、#604）、`kagari_mvi_merge.py` が oracle にもとづく merge の判断（`merge-once`、#697）、`kagari_mvi_ratchet.py` がその中の既存のテストの変更の検出、`kagari_mvi_basis.py` がその変更の根拠を承認された Issue に探す所（ADR-0018）、`kagari_mvi_mutation.py` と `kagari_mvi_mutants.py` がミューテーションテストの報告（`mutation-once`、ADR-0019）、`kagari_mvi_host.py` がホストの導入・状態・削除（ADR-0012）、`kagari_mvi_limit.py` が利用上限、`kagari_mvi_tsumgi.py` が TSUMGI の呼び出しを受け持ちます。import の向きは上から下だけです：`kagari_mvi.py` が `exec`・`state`・`issue`・`parse`・`report`・`cleanup`・`limit`・`host` を使い、`kagari_mvi_exec.py` が `issue`・`parse`・`report` を、`kagari_mvi_host.py` が `exec` を、`cleanup` と `limit` が `exec` を、`report` が `parse` を使います。`state`・`issue`・`parse` は何も import しません。`kagari_mvi.py` と `kagari_mvi_exec.py` は、移した名前を再公開するので、元のモジュールからも import できます。テストは、`test_kagari_mvi.py`（Issue の選択・承認・本文と申告の読み取り・TSUMGI・行数の上限）、`test_kagari_mvi_run.py`（`run-once`）、`test_kagari_mvi_review.py`（`review-once`）、`test_kagari_mvi_cleanup.py`（Ready 化と `cleanup-once`）、`test_kagari_mvi_update_pr.py`（`update-once`）に分け、共通の偽の runner と Issue の見本は `kagari_mvi_testkit.py` に置きます。`just mvi::test` と `python3 components/kagari-mvi/test_kagari_mvi.py` は、どちらもすべてのテストのファイルを実行します。使うのは、Python の標準ライブラリと、subprocess から呼ぶ `gh api`（REST）・`git`・`sudo`・`claude` だけです。GraphQL は、Issue 本文を最後に編集した時刻を取る所（User 判断 2026-11-14）と、PR を Draft から Ready にする所（#432）の 2 か所だけで使います。どちらも REST に同じ機能が無いためです。
- **TSUMGI の直接呼び出し**（#434、ADR-0010 D1）：編集を伴わない Leaf（今はレビュー）が使う TSUMGI の呼び出しは、`kagari_mvi_tsumgi.py` に分けています。分けたときは、本体 2 ファイルが当時の合計の上限に達していました（ADR-0010 Consequences）。
- **状態の持ち方**：状態は GitHub Issue のラベルだけで持ちます（ADR-0007 D2）。DB、ref、ローカルの状態ファイルは使いません。既存の dispatch 経路と metadata にも依存しません。
- **実行の単位**：1 回の実行で処理する Issue は最大 1 件です。systemd timer などから定期的に呼ぶ前提です。
- **ユーザーの分担**（D3）：
  - `kagari-runner`（GitHub の資格情報を持つ）が worker を動かします。
  - `kagari-agent`（Claude の資格情報だけを持つ）が、Claude とテストコマンドを動かします。
  - git の commit と push は `kagari-runner` が行います。
- **1 つのホストに 1 つの KAGARI**：複数のリポジトリを、同じホストの 1 つの KAGARI で扱います。worktree・レビュー用の checkout・記録は `<workdir>/wt/<owner>__<repo>/`・`<workdir>/logs/<owner>__<repo>/` のようにリポジトリごとに分けるので、別のリポジトリに同じ番号の Issue があってもぶつかりません。同時に処理する数は 1 のままです（#584 は数を変えません）。`run-once`・`review-once`・`cleanup-once` は、これまでどおり 1 つの timer から順に動かしてください（リポジトリを順に回す）。止める範囲は、その Issue の実行のプロセスに絞りました（下の「実行ごとの目印」）。
  - **古い置き場所からの移行**：この変更より前に作った `<workdir>/wt/issue-N` の worktree は、clone に登録されたまま残ります。残っていると、同じ番号の Issue を処理するときに新しい場所で worktree を作れず、止まります。移行するときに、リポジトリごとに一度だけ消してください（`kagari-runner` として、`for w in /srv/kagari/wt/issue-*; do git -C /srv/kagari/repos/O__R worktree remove --force "$w"; done; git -C /srv/kagari/repos/O__R worktree prune`。消えずに残ったディレクトリは `rm -rf` してから `prune` する）。
- **実行環境の前提**：同じホスト上の OS のユーザー分離（上の 2 ユーザー）だけです。2 つのユーザーは KAGARI 専用にしてください。LXC は MVI の実機確認に使った環境で、必須ではありません（ADR-0009 D2）。

## KAGARI が責任を持つこと（ADR-0009 D1）

KAGARI の目的は、簡単かつ安全に Agent 開発をすることです。攻撃への防御は目的にしません。

- **責任を持つこと**：
  - 人間の判断の関門。承認ラベルを付けるのも、merge するのも人間です。
  - GitHub の資格情報の分離。Claude は GitHub の資格情報を持たず、commit・push・PR・ラベルは runner が扱います。
  - 誤操作の防止。指示ファイル（`CLAUDE.md`、`CLAUDE.local.md`、`AGENTS.md`）、`.claude/`、`.github/workflows/`、`.kumiki/`（oracle。下の「oracle（`.kumiki/oracle/`）」）の変更は、Issue で許していなければ push せずに止めます。
  - 検証。runner がテストを実行し直し、別のセッションがレビューします。
- **責任を持たないこと**：
  - 記録やレビューを欺く行為、Claude の資格情報の流出、root やホストの侵害への対策。
  - 対象リポジトリの設定による危険（GitHub Actions の secrets など）。下の「既知の限界」に注意を書きます。
  - プロンプトインジェクションや、悪意ある入力・agent への防御。**Issue の中身が安全かどうかは、承認する人が判断してください。** 外部の人が書いた Issue は、本文を読んでから承認してください。下の「既知の限界」も、この前提で書いています。

## ラベル

| ラベル | 付ける人 | 意味 |
| --- | --- | --- |
| `kagari:approved` | **User だけ** | 実装してよい |
| `kagari:running` | worker | 実装中。二重に取得しないためのロック |
| `kagari:implemented` | worker | Draft PR を作り、テストが通った |
| `kagari:reviewed` | worker | レビューコメントを投稿した（I-3 で使う） |
| `kagari:blocked` | worker | 失敗した、または判断を待っている。理由を Issue にコメントする |

## Issue の書き方

worker は、Issue 本文の `### テストコマンド` 見出し（`### Test command` でも可）のすぐ下にあるコードブロックを探し、その 1 行目をテストコマンドとして使います。この見出しが無い Issue は、Claude を起動する前に `blocked` にします。

````markdown
### テストコマンド
```sh
python3 -m unittest -v
```
````

Issue 本文には、置き場所を判断するための次の 3 つの見出しも書きます（ADR-0011 の追補）。どれかの見出しが無いか、中身が空（箇条書きの記号だけの場合も含む）の Issue は、Claude を起動する前に `blocked` にし、欠けている見出しをコメントします。英語の見出しでも同じに扱います。中身の良し悪しは runner は判定しません。User が承認ラベルを付けるときに判断します。
- `### 全体ロジック`（`### Overall logic`）：変更が入る処理の流れ全体。入口から出口まで、どのコンポーネントを通るか。
- `### 置く理由`（`### Why here`）：このロジックをこの場所に入れる理由。
- `### 却下した置き場所`（`### Rejected placements`）：検討した他の候補と、却下した理由を 1 行ずつ。候補が無い場合は「無し」と、その理由を 1 行書きます。

````markdown
### 全体ロジック
`run-once`：Issue を選ぶ → 本文を読む → worktree → Claude → commit → テスト → PR。今回は「本文を読む」段を変える。

### 置く理由
Claude を起動する前に止められる。

### 却下した置き場所
- `review-once` で確かめる：実装の後なので間に合わない。
````

人間の意味の選択（要件・設計・トレードオフ）をエージェントが黙って決めないよう、Issue 本文で「決定済み事項」と「委任する判断」を宣言できます（HDC R1、設計は #474）。どちらの見出しも英語（`### Decided`、`### Delegated decisions`）で書けます。2 つの見出しの下は、箇条書き 1 行 1 件で書きます。箇条書きでない行・空の箇条書き・複数行にまたがる項目がある Issue は、Claude を起動する前に `blocked` にします。どちらの見出しも無い Issue の動きは変わりません。

````markdown
### 決定済み事項
- 委任は Issue 本文だけから読む

### 委任する判断
- アルゴリズムの選択
- 範囲内の欠陥の修正
````

- 委任は Issue 本文だけから読みます。エージェントの文・コメント・別の Issue からは広がりません。範囲は Issue 1 件です。
- 宣言がある Issue では、独立レビューが 1 行 `DELEGATION: IN|OUT|UNKNOWN — <根拠>` を出します（`TESTS` と同じ形）。IN は、PR の判断が委任した種類の中にあり、不変条件を破らず、決定済み事項を変えていないことです。OUT は、人間に残した選択を決めた、または決定済み事項を変えたことです。分からなければ UNKNOWN です。
- 宣言がある Issue は、`DELEGATION` が IN でなければ Ready にしません。OUT・UNKNOWN（行が無い場合も UNKNOWN）のときは、受入条件と `TESTS` がすべて PASS でも PR を Draft のまま残し、`blocked` にはしません。人間が見て決めます。宣言が無い Issue は、この行を求めません。

| 例 | 判定 |
| --- | --- |
| 委任した種類の中でアルゴリズムを選ぶ | 範囲内 |
| 範囲内の欠陥を直す | 範囲内 |
| 意味の範囲（何を対象にするか）を変える | 範囲外 |
| 決定済み事項に書いた選択を変える | 範囲外 |

再確認が要る場面は次のとおりです。

| 変わったもの | 動き |
| --- | --- |
| PR の head | 古い head の `DELEGATION` は新しい head の根拠にならない。`tested commit` と `reviewed head` が今の head と一致する判定だけが Ready の根拠になる |
| 承認の後の Issue 本文 | worker が止まる（#422）。本文を確認し、承認ラベルを付け直す |
| 承認ラベルの付け直し | 付け直した時点の本文が、新しい委任の範囲になる |

保護するファイル（下の「`run-once` の動作」の 6）を変える必要がある Issue では、`### 変更する保護ファイル`（`### Protected files to change` でも可）の見出しの下に、変えてよいパスを箇条書きで書きます。1 行に 1 つのパスを、リポジトリの直下から書きます（backtick で囲んでもよく、後ろに説明を添えてもかまいません）。末尾が `/` ならその下すべてを指します。承認することで、この変更も許したことになります。

宣言した保護するファイルは、Claude の `permissions.deny` を外すだけでなく、PreToolUse hook（台帳）も `Edit`・`Write` を拒否せず、Claude の通常の判定に任せます（#638）。runner が、許可のスナップショット（`<worktree>.grants.json`）の `protected` に、宣言した項目の worktree の絶対パスを書き、hook がそれを読みます（末尾が `/` の項目は、その下すべて。`..` を含むパスは当たりません。一覧の無い古いスナップショットは空として読みます）。宣言していない保護するファイルは、ほかに宣言があっても、hook が拒否します。

````markdown
### 変更する保護ファイル
- .github/workflows/ci.yml
- .claude/
````

ワークフローのファイルを push するには、`kagari-runner` の GitHub トークンに、ワークフローを書き換える権限（classic token の `workflow`、fine-grained token の Workflows: Read and write）が要ります。権限が無いと、push の段階で `blocked` になります。

Claude に渡すのは、Issue のタイトルと本文だけです。コメントは取得しません（D4）。

**追加で許可する操作**（#431、ADR-0010 D2）：必要とわかっている操作は、`### 追加で許可する操作`（`### Additional permissions` でも可）の見出しの下に、箇条書き 1 行 1 件で宣言できます。書式は `- bash: <command>`（`ledger add --kind bash --match` と同じ。末尾の `*` は任意の引数）と、`- edit: <絶対パス>`（#567。worktree の外のファイルの編集を許可する。`ledger add --kind edit` と同じ検査）です。

````markdown
### 追加で許可する操作
- bash: ls -l
- bash: make build *
- edit: /tmp/kagari-check/marker.txt
````

- **効力の範囲は、その Issue の実行だけ**（`scope=issue`）です。宣言は台帳に書きません。`run-once` が、その実行の `issue-N.grants.json` に、台帳から選んだ許可に加えて宣言の許可を入れます。実行が終われば効力は残らず、別の Issue・次の実行・台帳には影響しません。リポジトリ・ホスト全体の許可は Issue から作れません。`ledger add` か MUSUBI から、人間が登録します。
- **`bash` の宣言に、実行上の効果はありません**：runner が Claude に渡す `permissions.allow` に `Bash` 全体が入っており、禁止コマンド以外は Claude の規則が許可するためです。宣言は監査の記録（許可の使用の記録）だけを残します。効果があるのは `edit` の宣言で、Claude の規則が許可しない worktree の外の編集（宣言したパスだけ）を、hook が許可します。ただし `--restricted` は、hook の allow に関係なく、ファイルツールを作業ディレクトリに閉じ込めるため、runner は、検査を通った宣言した `edit` のパスの親ディレクトリだけを、その Issue の実行の Claude の起動に `--add-dir` で渡します（`--` で区切る。`permissions.allow` には足さない。宣言のない Issue とレビューの起動には渡さない）。ディレクトリ単位で開くのは Claude 側の閉じ込めの解除だけで、許可は hook が宣言したファイルに限ります（同じディレクトリの宣言していないファイルは拒否）。`..` を含むパス・保護ファイル（`CLAUDE.md`・`.claude/` など）は、宣言があっても許可しません。
- **`edit` の宣言の場所と読み取りの拡大（#574）**：宣言できる `edit` のパスは `/tmp/<名前>/` 以下に限ります（`/tmp/x/marker.txt` は可。`/tmp/marker.txt` は親が `/tmp` 自体なので不可。`/etc`・ホーム・`/srv/kagari/` 配下も不可）。runner は、宣言した `edit` の親ディレクトリを `--add-dir` に渡すため、その親ディレクトリ配下の読み取り（`Read`・`Glob`・`Grep`）は、hook を通らずに開きます（この 3 つは `permissions.allow` に無条件で入っており、hook の matcher は `Bash|Edit|Write` です）。書き込みは、hook が、宣言したファイルだけに絞ります。
- **親ディレクトリの作成（#576）**：`--add-dir` は存在しないディレクトリを無視する（閉じ込めが解除されない）ため、runner は Claude の起動前に、宣言した `edit` の親ディレクトリのうち無い階層を、`kagari-agent` の権限・モード 0700 で作ります（`/tmp/<名前>/` 以下の、宣言した親までの階層だけ。ファイル自体は作らない）。すでに存在する階層は作り直さず、モードも変えません。`/tmp/<名前>/` 以降のいずれかの階層が、シンボリックリンク・ディレクトリでない・所有者が `kagari-agent` でないのいずれかなら、Claude を起動せずに `blocked [HUMAN_DECISION]`（`Next:` つき）にします。作成に失敗したら、Claude を起動せずに `blocked [OPERATIONAL]` にします。宣言のない Issue、`edit` の宣言がない Issue、レビューの起動では何も作りません。**作ったディレクトリは、実行後も残ります（後始末はしません。別の判断）。**
- 承認（`kagari:approved`）が、宣言への同意を兼ねます。承認の後に本文が変わると、#422 の仕組みで止まります（承認し直しが要ります）。
- 次の場合は、Claude を起動する前に `blocked [HUMAN_DECISION]` にし、`Next:` に本文を直して承認し直すよう書きます：`bash`・`edit` 以外の `kind`・相対パス・広すぎる一致（`broad_edit_match`）・保護ファイル・`..` を含むパスの `edit`・`/tmp/<名前>/` 以下でない `edit`・読めない行（箇条書きでない行を含む）・空の項目・`DENIED_COMMANDS`（`curl`・`gh`・`git push`・`ssh` など。台帳の許可と同じく通りません）・`scope` を広げようとする書き方（`scope=repo`、`リポジトリ全体` など）・複合コマンド（`&&`・`;`・`|` など）・`*` だけの指定。
- Claude に渡すのも、許可を読むのも本文だけです。コメントに書いた宣言は読みません。
- Draft PR のコメントと `blocked` のコメントに、「この Issue の宣言から許可した操作」と、実際に使われた操作（audit）を書きます。
- 宣言が無い Issue の動きは変わりません。

### 秘密情報

**テストが使う秘密情報**（#437、ADR-0010）：runner によるテストの再実行（`run-once` の手順 7 と、`update-once` のテスト）が API のトークンなどを要するときは、Issue 本文に**名前だけ**を宣言し、値は、ホストに人間が置くファイルから、runner がテストのプロセスにだけ渡します。値を対象リポジトリに commit することも、Issue・PR・コメントに書くこともありません。

````markdown
### 秘密情報
- API_TOKEN
- DATABASE_URL
````

- **宣言**：`### 秘密情報`（`### Secrets` でも可）の見出しの下に、1 行に 1 つ、`- NAME` の形で書きます。値は書きません。名前は `^[A-Z][A-Z0-9_]*$` に合うものに限ります。runner・sudo・テストのシェルが設定する名前（`HOME`・`PATH`・`KAGARI_RUN`・`CLAUDE_CONFIG_DIR`・`USER`・`IFS`・`TMPDIR` など）と、`LD_`・`GIT_`・`SUDO_` で始まる名前は使えません。合わない行が 1 つでもあれば、Claude を起動する前に `blocked [HUMAN_DECISION]` にします（コメントには、名前か行の番号だけを書きます。行の中身は、値が書かれているおそれがあるので、書き写しません）。見出しの無い Issue と、見出しの下に項目の無い Issue は、これまでと同じに動きます（ファイルも読みません）。
- **置き場所と権限**：`/etc/kagari-mvi/secrets/<owner>__<repo>.env`（例：`upiscium/SAYORI` なら `upiscium__SAYORI.env`）。ディレクトリは `kagari-runner` 所有の 0700、ファイルは `kagari-runner` 所有の 0600 または 0400 にします。NixOS module は、ディレクトリだけを作ります（`systemd.tmpfiles`）。ファイルは User が手で置き、nix store には入れません（store は誰でも読めます）。命令的な `install` は、このディレクトリを作りません（手で作ります）。

  ```sh
  sudo install -d -o kagari-runner -g kagari-runner -m 700 /etc/kagari-mvi/secrets   # NixOS では module が作る
  sudo -u kagari-runner sh -c 'umask 077 && ${EDITOR:-vi} /etc/kagari-mvi/secrets/upiscium__SAYORI.env'
  ```

- **ファイルの中身**：`NAME=value` の行です。空行と `#` で始まる行は無視します。引用符・空白・`$` などは解釈せず、`=` の後ろから行末までが、そのまま値になります（`export NAME=value` の形は読みません）。同じ名前が複数あれば、最後の行を使います。宣言していない名前は、テストに渡しません。
- **検査**：runner は、処理を始める前（Claude の起動の前）と、テストを動かす直前に、ファイルが通常のファイル（シンボリックリンクでない）であること、所有者が runner の利用者であること、グループ・その他に権限が無いこと、宣言した名前がすべてあること、値が 4 文字以上であることを確かめます。満たさなければ、テストを動かさず、`blocked [OPERATIONAL]` にします。コメントには、足りない名前と、パス・所有者・モードの期待を書きます。値は書きません。4 文字未満の値を断るのは、伏字が当てにならないためです。
- **渡す範囲**：宣言した名前の値だけを、テストの再実行のプロセスの環境変数として渡します。`sudo … env NAME=value` のようなコマンドライン引数には載せず（`/proc/*/cmdline` は、ほかの利用者からも読めます）、標準入力で渡して、テストのシェルが `export` します。実装役（Claude・Pi）とレビュー役（Claude・TSUMGI）のプロセスの環境と入力には、渡しません。commit は、値を渡す前に終わっています。
- **伏字**：テストの出力に含まれる値を、`[secret:NAME]` に置き換えてから、PR・Issue のコメント、ログ（`/srv/kagari/logs` と journal）、レビュー役への入力に使います。置き換えるのは、値そのものと一致する文字列だけです。
- **片付け**：秘密情報を渡したテストが終わったら（成功・失敗・時間切れのどれでも）、そのテストの目印を持つプロセスを止め、`<worktree>.verify` を、すぐに消します（テストが値をファイルに書いたかもしれないため）。消せなければ、ログに残し、次の実行か `cleanup-once` に任せます。秘密情報を宣言していない Issue の `.verify` は、これまでどおり残ります。
- **既知の限界**（ADR-0009 D1-3：悪意のある agent は範囲外）：
  - テストのコードは agent が書いたもので、値を読めます。値を外に送る、worktree の外（`/tmp` など）に書く、といったコードを書かれたら、防げません。秘密情報は、漏れても影響の小さい、テスト専用のものにしてください（本番の鍵は置かない）。
  - 伏字は、値がそのまま出力されたときだけ効きます。base64・URL エンコード・1 文字ずつの出力・`echo` によるエスケープの解釈など、形を変えた値は伏せられません。
  - テストのプロセスは `kagari-agent` として動くので、同じ時刻に `kagari-agent` として動いている別の Issue の agent は、`/proc/<pid>/environ` を読めます。
  - 値を書き換えた後も、過去のコメントやログは、古い値のままです（伏字は、その実行のときの値で行います）。
- **GitHub Actions の secrets との関係**：KAGARI が push したブランチや PR で、対象リポジトリの GitHub Actions が動く設定なら、agent が書いたコード（テスト・ビルドの手順。`.github/workflows/` を Issue で許した場合は、ワークフロー自体）が、Actions の secrets 付きで動きます。これは GitHub 側の経路で、ここに書いたファイルの仕組みとは別です。KAGARI は防ぎません。Actions に本番の secrets を置くリポジトリでは、`pull_request` で secrets を渡さない、Environments の承認を使う、など、リポジトリの側で守ってください。

`review-once` は、`### 受入条件`（`### Acceptance criteria` でも可）の見出しの下にある箇条書きを、受入条件として 1 つずつ判定します。次の見出しまでが対象です。この見出しが無い Issue は、レビューせずに `blocked` にします。受入条件は、次の決まりで書いてください。
- `- [ ] ...` または `- ...` で始まる 1 行を、1 つの受入条件として読みます。
- 続きの行は読みません。入れ子の箇条書きは、別の受入条件として数えます。
- 番号付きの一覧（`1.`）は読みません。

## ホストのセットアップ（ホストごとに 1 回）

この作業はホストごとに 1 回だけです。リポジトリを追加しても、追加の作業はありません。`kagari-runner` と `kagari-agent` の 2 ユーザーは、I-0（#403）で作成済みとします。

| パス | 所有者 | モード | 用途 |
| --- | --- | --- | --- |
| `/srv/kagari` | `kagari-runner:kagari` | `0750` | 作業ディレクトリの親 |
| `/srv/kagari/wt` | `kagari-runner:kagari` | `3770` | 2 ユーザーが共有する worktree。setgid と sticky を付けます |
| `/srv/kagari/repos` | `kagari-runner:kagari` | `0700` | runner だけが使う clone と git の管理ディレクトリ |
| `/srv/kagari/logs` | `kagari-runner:kagari` | `0700` | runner だけが使う Claude の stream-json の記録 |

- `kagari-agent` は git の管理ディレクトリに書き込めません。そのため、git の設定やフックを仕込んで runner の権限でコードを動かすことはできません。
- `wt` に sticky を付けるのは、`kagari-agent` が worktree のディレクトリそのものを差し替えられないようにするためです。

```sh
sudo groupadd kagari
sudo usermod -aG kagari kagari-runner
sudo usermod -aG kagari kagari-agent
sudo install -d -o kagari-runner -g kagari -m 0750 /srv/kagari
sudo install -d -o kagari-runner -g kagari -m 3770 /srv/kagari/wt
sudo install -d -o kagari-runner -g kagari -m 0700 /srv/kagari/repos /srv/kagari/logs
t=$(mktemp) && echo 'kagari-runner ALL=(kagari-agent) NOPASSWD: ALL' > "$t"
sudo visudo -cf "$t" && sudo install -m 0440 "$t" /etc/sudoers.d/kagari-mvi; rm -f "$t"
```

セットアップの後、`kagari-runner` で次のコマンドを実行して確かめます。`claude` のパスとバージョンが表示されれば完了です。

```sh
sudo -n -u kagari-agent -H -- sh -lc 'command -v claude && claude --version'
```

- `sudo` の権限は、`kagari-agent` として実行することに限ります。`kagari-agent` は `kagari-runner` より弱いユーザーです。
- **実行ごとの目印（#584）**：worker が `kagari-agent` として起動するプロセス（Claude の実装・レビュー・テスト）には、環境変数 `KAGARI_RUN=<リポジトリの slug>:<Issue 番号>:<段階>:<乱数>` が付きます（段階は `agent`・`review`・`test`。乱数は起動ごとに新しく作ります）。テストの前、レビューの前、失敗した実行の後、`cleanup-once` の worktree 削除の前に、worker は、その Issue の目印（`<slug>:<Issue 番号>:` で始まるもの）を持つプロセスだけを止めます。前回の実行で残ったプロセスが、結果を書き換えないようにするためです。止める処理は `sudo -n -u kagari-agent -H -- sh -c <固定のスクリプト>` で、`kagari-agent` 自身のプロセスの `/proc/<pid>/environ` を調べ、目印が一致するものだけを `kill -9` します（`setsid` で抜けた孫も止まります。目印はスクリプトの引数で渡すので、シェルには展開されません）。目印の無いプロセス（`kagari-agent` で対話的に動かしている `/login` など）、別の Issue・別のリポジトリのプロセスは止めません。「すべて止める」呼び出しはありません。弱点：agent が環境を消す、または `env -i` で起動すると、目印が外れて止められません（悪意のある agent は脅威の範囲外：ADR-0009 D1）。cgroup（`systemd-run --scope`）は、このホストでは `kagari-agent` から使えないので使いません。
- テストは、ログインシェルを使わずに、sudo の `secure_path` で実行します。テストで使うコマンドは、`secure_path`（たとえば `/usr/bin`）に置くか、絶対パスで書いてください。
- `claude` が見つからない場合は、`kagari-agent` の `~/.profile` で PATH を通すか、`run-once` に `--claude /絶対パス` を渡してください。
- I-1 のときに作った `/srv/kagari` が残っている場合は、`sudo rm -rf /srv/kagari` で消してから作り直してください。中にあるのはテストの状態だけです。

### 対象リポジトリの道具

対象リポジトリのテストに必要な道具（Node、Rust、Nix など）は、テストから見える場所に、User が入れます。防ぎたい誤りは、承認済みの Issue が実装まで進んでからテストで失敗し、`blocked` になることです。

- 道具は、システム全体のパス（`/usr/local/bin` など）に User が入れます。KAGARI の `install` は、対象リポジトリの言語の道具を入れません（ADR-0012 D2）。入れ方は対象リポジトリごとに違うので、ここには共通の原則と確かめ方だけを書きます。
- テストは、ログインシェルなしの `sh -c` で、`HOME` は実行ごとの一時ディレクトリ（テストのあとに削除）、`PATH` は sudo の `secure_path` で実行されます。そのため、`kagari-agent` の `~/.profile`、nvm、`kagari-agent` の home に入れた道具は、テストから見えません。一方、Claude の実装は、ログインシェル（`sh -lc`）で動くので、それらの道具が見えます。この食い違いに気づきにくいので、注意してください。
- **テストが作る、所有者だけが触れるディレクトリ（#688）**：テストは `kagari-agent` として動くので、テストが作るものは `kagari-agent` の所有になります。道具によっては、所有者だけが触れるモード（0700 など）でディレクトリを作ります（pytest の `.pytest_cache` など）。runner（`kagari-runner`）はその中を消せないので、片付け（前回の作業ディレクトリの削除と `cleanup-once`）は、先に `kagari-agent` として、その作業ディレクトリの下の `kagari-agent` が所有するファイルとディレクトリを消し（`sudo -n -u kagari-agent … find <作業ディレクトリ> -user kagari-agent -depth -delete`）、残りを runner が消します。`kagari-agent` の削除が一部失敗しても、runner の削除は試します。そのため、対象リポジトリの側で、キャッシュを作らない設定（pytest の `-p no:cacheprovider` など）を入れる必要はありません。`kagari-agent` でも runner でもない利用者が所有するものは、どちらも消せず、片付けの失敗になります（`cleanup-once` の動作の手順 4）。
- 入れた後の確かめ方：次のコマンド（ログインシェルなし）が、期待する版を返すことを確かめます。

  ```sh
  sudo -n -u kagari-agent -H -- sh -c 'node --version'
  ```

- 例：MUSUBI は Node 24 以上が要ります（`apps/web/package.json` の `engines`）。`kagari-host-test` の Node は v20.20.2 だったので、User が `/usr/local/bin` などに Node 24 を入れました。その後、MUSUBI の最初の Issue（MUSUBI#44）が、実装・テスト・レビューまで通りました（2026-11-25 の実例）。
- `just` の版が古いと、`minimum-version` の設定を使う Justfile を読めません（`Unknown setting minimum-version`。`kagari-mvi` の LXC で `just mvi::test` が、この理由で失敗しました）。Issue のテストコマンドには、`just` を使わず、直接のコマンドを書いてください。

#### Nix を使う対象リポジトリ

対象リポジトリが Nix を使う（`flake.nix` または `shell.nix` がある）ときは、道具をホストに直接入れず、Nix で用意します。ホストごとの版のずれ（例：MUSUBI が Node 24 を要求するのに、ホストが Node 20）で `blocked` になるのを防ぐためです。

- テストコマンドは、次のどれかにします。
  - `nix develop -c <コマンド>`（`flake.nix` の `devShells`）
  - `nix-shell --run '<コマンド>'`（`shell.nix`）
  - 単一のプログラムなら `nix run .#<名前> -- <引数>`
- リポジトリ側の用意：`flake.nix` に `devShells.default`（または `shell.nix`）を定義し、`flake.lock` を commit します。
- ホスト側の前提（User が用意します。KAGARI の `install` は Nix を入れません。ADR-0012 D2）：
  - Nix がマルチユーザーで入っていること。
  - `kagari-agent` の `PATH`（ログインシェルなしの `sh -c`）から `nix` が呼べること（`/nix/var/nix/profiles/default/bin` が `secure_path` に入る、または `/usr/local/bin` からの symlink）。
  - `experimental-features = nix-command flakes` が有効なこと。
  - `kagari-agent` が Nix の daemon を使えること（通常のユーザーは、daemon のソケットを使えます）。`kagari-agent` を `trusted-users` に入れないでください。信頼されたユーザーは、任意の substituter や署名のないパスを使えて、ほぼ root と同じ権限になるためです。
  - ネットワーク（substituter とソースの取得）。
- 確かめ方（ログインシェルなし）が通ること。

  ```sh
  sudo -n -u kagari-agent -H -- sh -c 'nix --version && nix develop --help >/dev/null'
  ```

- Claude の実装の中で `nix develop` が使えない場合に備えて、Issue のテストコマンドは `nix develop path:. -c <コマンド>` と書きます。実装の worktree の `.git` は、`/srv/kagari/repos/…`（モード 0700。agent はたどれない）の中を指します。`.` が git の作業ツリーだと Nix は git で読むので、agent からは読めず、`error: opening Git repository … Permission denied` で失敗します（MUSUBI#50 の実例）。`path:.` は git の情報を使いません。ただし `.gitignore` の対象を含めてディレクトリ全体を store に写すので、`node_modules` などがあると遅くなります（最初の呼び出しの前なら影響は小さい）。`path:` は Claude の実装の中でだけ必要です。ホストの再実行は `.git` の無い `<worktree>.verify` で動くので、Nix が自動で path として扱い、`path:` は要りません。
- 注意：テストの `HOME` は実行ごとの一時ディレクトリなので、Nix の評価のキャッシュ（`~/.cache/nix`）が効かず、初回の評価に時間がかかります（`TEST_TIMEOUT` は約 30 分）。
- 確かめた範囲：`kagari-host-test`（Nix 2.36.0）で、上の確かめ方の 3 つのコマンド（`nix --version`、`nix run nixpkgs#hello`、`nix shell nixpkgs#nodejs_24 -c node --version`）が通りました（2026-11-25）。さらに、MUSUBI#50 で、ホストのテストの再実行が `nix develop -c …` で通りました（2026-11-25）。次は未確認です。
  - LXC のサンドボックス（`nesting` の要否）
  - 他のホスト

### 標準の操作（ADR-0012 D3）

`kagari_mvi.py install [--dry-run]` / `status` / `uninstall [--purge]` が、上の手作業と同じものを作り、外します（実行は root で行います）。導入したものと内容の指紋（ファイルは sha256、`/srv/kagari` の下はモード、checkout は HEAD のリビジョンと `git status --porcelain` が空であること〔clean〕、ユーザーは uid・gid、グループは gid）は、受領書 `/var/lib/kagari-mvi/receipt.json` に記録します。置き場所を `/srv/kagari` の外にしたのは、既定の `uninstall` が `/srv/kagari` を残しても、受領書の管理が作業ディレクトリと混ざらないようにするためです。`uninstall` は、受領書にあり変更されていないものだけを外し、ユーザー・グループ・`/srv/kagari` の下は `--purge` まで残します（`--purge` は home の Claude のログインも消します）。`install` は、所有物を 1 つ作るたびに受領書へ記録します。途中で失敗しても、同じ `install` をもう一度実行すれば、続きから終わります（`uninstall` を先にする必要はありません）。例外：checkout の場所（`/opt/kagari/kumiki`）に空でないディレクトリやファイルがあると、`install` はそこで止まります（`--dry-run` が `conflict` と表示します）。手で片づけるか、取り込んでから再実行します。checkout が失敗したとき、元から空だったディレクトリは、中身だけを消して残します。シンボリックリンクの `/srv/kagari` の下と checkout は、`create` が拒否し、`uninstall` が外さず診断します。未コミットの編集がある checkout、別の uid・gid で作り直されたユーザー・グループも、外さず診断します。`status` は、`gh` が無いこと、`kagari-agent` の Claude Code が `--restricted` を使えない版であることも診断します（導入や更新はしません）。timer が有効になっていなければ、`install` が有効にし直します。生成する service は、「timer で動かす」の例と同じ `TimeoutStartSec=3h`、`OnBootSec=5min`、`OnUnitInactiveSec=10min`（既定。`install --interval MINUTES` で変えられます。「timer の間隔（#645）」）を使います。例との違いは、失敗の扱いです：例（`ExecStart=` を並べる）は、失敗（1 と 2）で残りを飛ばしますが、生成する service は、終了コード 3 を失敗にせず、1 つの呼び出しが失敗しても残りの呼び出しと残りのリポジトリを続け、最後に service を失敗にします（失敗は見える形で残る）。一覧の最終行が改行で終わらなくても読み、空行と `#` で始まる行は飛ばします。ホストのルートを変える `--root` は、コマンドラインには出していません（実ホストのユーザーや systemd に作用するため、テストの中だけで使います）。対象リポジトリの一覧は `/etc/kagari-mvi/targets`（1 行に `OWNER/REPO ACTOR`）で、`register` / `unregister` で編集します（「timer で動かす」）。#500 が書いた受領書（ユーザーとグループを `present` と記録している）も、存在すれば変更なしと見なします（uid・gid の記録は、新しく作ったものから）。`git` が失敗して checkout の状態を読めないとき（`dubious ownership` など）は、変更なしとは見なさず、外しません。`status` は、Claude Code の `--restricted` の有無を、`kagari-agent` のログインシェル（`sh -lc`、1 分の制限つき）で `claude --help` を実行して確かめます。実機（`useradd`・`systemctl`・`visudo`・`install -d -m 3770` の setgid と sticky）での動作は、#500 の実機確認（新しい LXC）で確かめました。未確認なのは、この `claude --help` による確認、旧い形式の受領書の実機での扱い、`git` が失敗するときの実機での動きです。


**repair / reinstall / 既存ホストの取り込み（#502）**：
- `repair` は、受領書と実際を突き合わせ、欠けたもの（`missing`）と、受領書にも無く実体も無いもの（`absent`）だけを、`uninstall` を先にせずに作り直します。変更されたもの（`modified`）、受領書に無いが存在するもの（`unrecorded`）、読めないもの（`unreadable`）は戻さず、診断して確認を求め、終了コード 1 を返します。人が変えたものを黙って戻すことはありません。`repair` は、受領書に記録した固定した版（`kumiki_ref`）で checkout を作り直し、`main` には戻しません。止められた timer（人が止めたもの）は、unit を作り直したときだけ有効にし、そうでなければ触りません。受領書の無い既存のホストでは、受領書に無いものが `unrecorded` として診断されるので、取り込む（`install --adopt`）まで、`repair` は終了コード 1 を返します。
- `reinstall` は、`uninstall`（既定、`--purge` なし）のあと `install` を行います。ユーザー・グループ・`/srv/kagari` の下（ログ、作業ディレクトリ、`kagari-agent` のログイン）は残ります。KUMIKI の checkout の固定した版は、`reinstall --kumiki-ref REV` で変えます（checkout は外されて、指定の版で取り直されます。`--kumiki-ref` を省くと、受領書の版のままです。未コミットの編集があれば外されず、診断され、終了コード 1 になり、受領書の版も変わりません）。`reinstall`・`uninstall`（と `install`・`repair`）は、checkout の外（例：`/`）から実行してください。checkout の中で実行すると、何も変えずに終了コード 1 で止まります（checkout が消えると、続く `git clone` が作業ディレクトリを読めずに失敗するため。すでに作業ディレクトリが読めないときは、`/` に移って続けます）。別の操作は設けません。`kagari-mvi.service` が実行中のときは、実行中のジョブを壊さないよう、何もせずに断ります（確認から削除までの間に timer が service を起動する競合は、完全には防げません）。存在しない版を渡すと、`uninstall` の後に `install` が失敗し、ホストは「アンインストール済み」の状態で止まります（受領書の版は変わりません。もう一度 `install` か `reinstall` を、正しい版で実行してください）。`uninstall --purge` は、取り込んでいない子（所有者やモードが違う `/srv/kagari` の下のディレクトリなど）が中にある親のディレクトリを、消さずに診断します。
- **`reinstall` は、新しい版のコードで残りを実行します（#598）**：`reinstall` は、`uninstall` のあと、新しい版の checkout だけを自分（更新前の古いコード）で取り、残り（unit・設定・受領書）は、その checkout のコードで、別プロセス（`python3 <checkout>/components/kagari-mvi/kagari_mvi.py install …`）として実行します。そのため、版の更新と `--slots` のような新しい引数を、1 回の `reinstall --kumiki-ref REV --slots 3` で指定できます。古いコードが読むのは `--kumiki-ref` だけで、ほかの引数は解釈せず、そのまま新しいコードに渡します。新しい checkout が取れない、または新しいコードの `install` が失敗したときは、`uninstall` 済みの状態で止まり、理由を表示します（checkout は外し、受領書の版は変わりません）。`status` は、unit の中身が受領書の指紋と一致して `ok` でも、導入した版のテンプレートと違えば、診断を出します（`reinstall` で作り直します）。
- **`register` は、登録済みの行の `WORKERS` を変えられません**：変えるには、`unregister OWNER/REPO` してから、`register OWNER/REPO --workers N` で登録し直します。`--plan-issue` を付けた再実行は、行の `plan=` だけを置き換えます（`ACTOR`・`WORKERS` はそのまま。`--plan-issue` なしの再実行は `plan=` を変えません）。
- 受領書が無い既存のホスト（LXC `kagari-mvi` など）：`status` は、`unrecorded` の各項目が KAGARI の作るものと一致するか（`install --adopt` で記録できるか）を診断します。`install --adopt` は、一致するものだけ（ファイルは内容、`/srv/kagari` の下はモードと所有者 `kagari-runner:kagari`、checkout は clean で `origin` が KUMIKI の URL の git）を受領書に記録し、一致しないものは触らず診断します（`--dry-run` と併用できます）。取り込んだ checkout の固定した版は、その checkout の実際のリビジョンを受領書に記録します（`main` とは記録しません。`repair` はそのリビジョンで作り直します）。**ユーザーとグループは、取り込みません**：名前だけでは、誰が作ったか分からず、記録すると `uninstall --purge` が、その home ごと消すためです（`status`・`repair` は、存在する旨を注記するだけです。不要なら手で消してください）。資格情報も取り込みません。
- **確認済み**：`repair`・`reinstall`・`install --adopt` は、`kagari-host-test` で確かめました（2026-11-23〜24：版の指定なし／固定／未コミットの編集あり、取り込み、旧い受領書）。**未確認**なのは、service の実行中の `reinstall` の拒否です（判定 `service_busy` までを確認）。
- 受領書を紛失したときも同じです：`status` で差を見て、`install --adopt` で一致するものを記録し直し、足りないものは `install`（または `repair`）が作ります。

### 削除

```sh
sudo rm -f /etc/sudoers.d/kagari-mvi
sudo rm -rf /srv/kagari
sudo groupdel kagari
# ユーザーも消す場合（I-0 で作ったもの）
sudo userdel -r kagari-agent; sudo userdel -r kagari-runner
```

### NixOS：module で入れる（#504、ADR-0012 追補）

NixOS では、命令的な `install` は使いません（`/etc` と systemd を宣言的な設定が管理するため）。KUMIKI の flake の `nixosModules.kagari-mvi` を使います。所有物の一覧（ユーザー `kagari-runner`・`kagari-agent`、グループ `kagari`、`/srv/kagari` の下のディレクトリとモード、sudoers、service・timer・api の unit、`/etc/kagari-mvi/{targets,slots,api}`）は、命令的な `install` と同じ元（`kagari_mvi_owned.py`）から作った `owned.json` を、module が読みます（一致は単体テストで確かめています）。

```nix
{
  inputs.kumiki.url = "github:upiscium/KUMIKI";
  # outputs の modules に: kumiki.nixosModules.kagari-mvi
}
```

```nix
{
  services.kagari-mvi = {
    enable = true;
    slots = 1;          # 1〜16。省略時 1
    interval = 10;      # 分（1〜60）。省略時 10
    apiBind = "127.0.0.1:8787";  # 省略時は命令的な `install` と同じ
    targets = [ "upiscium/kagari-mvi-sandbox upiscium" ];  # `OWNER/REPO ACTOR [WORKERS] [plan=…]`
  };
}
```

- 命令的な `install` との違いは、パスだけです。checkout（`/opt/kagari/kumiki`）の代わりに flake の store path の KUMIKI、`/usr/bin/python3` の代わりに nixpkgs の python3 を使います。`gh` は `environment.systemPackages` にも入れます（`services.kagari-mvi.ghPackage`、既定 `pkgs.gh`。unit の `PATH` と同じパッケージで、別の `gh` に差し替えられます。手でのログインに要ります）。unit の `PATH` に `git`・`gh`・`python3` と `/run/wrappers/bin`（`sudo`）・`/run/current-system/sw/bin`（`claude`）を足します。
- `nixos-rebuild switch` は、実行中の周期（`kagari-mvi.service`）を止めません。この unit の `[Unit]` に `X-RestartIfChanged=false` を足してあるためです（`kagari-mvi.timer` と `kagari-mvi-api.service` は、これまでどおり switch で起動し直します）。新しい KUMIKI は、次の周期から使われます。命令的な `install` の unit は変わりません。
- `kagari-agent` の Claude は、ログインシェル（`sh -lc`）で動くので、unit の `PATH` の `python3` が見えません。そのため module は `services.kagari-mvi.agentPackages`（既定 `[ pkgs.python3 ]`）を `environment.systemPackages` に入れます。
- 受領書（`/var/lib/kagari-mvi/receipt.json`）・`reinstall`・`uninstall` は使いません。宣言的な設定が正本です。`/etc/kagari-mvi/nixos-module` が目印で、あるとき `status` は、その旨を表示し、受領書が無いことを失敗にしません（対象・N・API・資格情報は、これまでどおり表示します）。
- 更新は、flake の input を更新して `nixos-rebuild switch` です。module を外して `switch` すれば、導入したものは無くなります（`/srv/kagari` の中身とユーザーの home は、手で消してください）。
- **module は作らない**もの（手で行います。`nixos-rebuild` の後。`gh` のコマンドは module が入れますが、ログインは作りません。`claude` は入れません）：
  - GitHub のログイン：`sudo -iu kagari-runner gh auth login`（`sudo -iu kagari-runner gh auth status` で確認）
  - Claude：`sudo -iu kagari-agent claude` でログイン（`claude` は、`environment.systemPackages` などで入れておきます）
  - テストが使う秘密情報のファイル（#437）：module は `/etc/kagari-mvi/secrets`（`kagari-runner` 所有、0700）だけを作ります。`<owner>__<repo>.env` は手で置きます（「Issue の書き方」の「秘密情報」）。

#### LXC 30003（Ubuntu）から caspar（NixOS）へ移す

同じ対象を 2 つのホストで同時に動かしてはいけません（ラベルの取り合いになります）。

1. 30003 で timer を止めます：`sudo systemctl disable --now kagari-mvi.timer`（実行中の service が終わるのを待ちます）。
2. caspar で `services.kagari-mvi.enable = true` と `targets` を足して `nixos-rebuild switch`、上の手順で `gh` と Claude にログインします。まず sandbox だけで `run-once`・`review-once` を確かめてから、残りの対象を移します。
3. 30003 で `sudo python3 /opt/kagari/kumiki/components/kagari-mvi/kagari_mvi.py uninstall`（ユーザー・`/srv/kagari` を消すなら `--purge`）。

**確認済み**（2026-12-13、caspar、#504）：module を有効にした `nixos-rebuild switch`、sandbox の Issue の実装とレビューの一周、3 つの対象の `work-once` と Orientation。**未確認**：module を外したときに、導入したものが無くなること。

## 使い方

```sh
just mvi::ensure-labels OWNER/REPO   # 5 つのラベルを作る（既にあれば何もしない）
just mvi::run-once OWNER/REPO        # 承認された Issue を最大 1 件処理する
just mvi::run-once OWNER/REPO --agent-config-dir DIR   # 追加の引数は kagari_mvi.py に渡る
just mvi::review-once OWNER/REPO     # implemented の Issue の PR を最大 1 件レビューする
just mvi::review-once OWNER/REPO --reviewer tsumgi   # レビューを TSUMGI（別系統のモデル）で行う
python3 components/kagari-mvi/kagari_mvi.py work-once --repo OWNER/REPO --workdir /srv/kagari --allow-actor LOGIN [--max-issues 3]
                                     # run-once → review-once を、承認済みの Issue が残る限り最大 3 件まで繰り返す（#535）
just mvi::update-once OWNER/REPO     # base が進んだ runner の PR を、競合が無ければ更新して再テスト・再レビューする
just mvi::merge-once OWNER/REPO      # oracle があるとき、Ready の runner の PR を、条項にもとづいて merge するか、人間に聞く（#697）
just mvi::mutation-once OWNER/REPO --pr N   # runner の PR 1 件の、テストの甘さを数えて PR にコメントする（報告だけ、ADR-0019）
just mvi::cleanup-once OWNER/REPO    # merge 済みの PR のブランチと作業ディレクトリを消す
just mvi::test                       # 単体テスト（gh・git・sudo は偽物に差し替える）
```

このテストは CI でも走ります（`.github/workflows/kagari-mvi.yml`、ジョブ `kagari-mvi`）。`pull_request` と `main` への `push` で、`ubuntu-latest` 上で `python3 components/kagari-mvi/test_kagari_mvi.py` を実行します。実行の前に、テストが使う `git` と `flock` がランナーにあることを確かめ、無ければ失敗にします。必須の検査（ブランチ保護）には、まだ入れていません（User の設定）。

`just mvi::run-once` の既定値は、次の環境変数で上書きできます。

| 環境変数 | 既定値 | 意味 |
| --- | --- | --- |
| `KAGARI_MVI_WORKDIR` | `/srv/kagari` | 作業ディレクトリ |
| `KAGARI_MVI_ALLOW_ACTOR` | `upiscium` | 承認ラベルを付けてよいユーザー |

`kagari_mvi.py run-once` は、次の引数も受け付けます。

| 引数 | 既定値 | 意味 |
| --- | --- | --- |
| `--agent-user` | `kagari-agent` | Claude とテストを実行するユーザー |
| `--claude` | `claude` | `claude` コマンドの名前またはパス |
| `--agent-config-dir` | なし | `CLAUDE_CONFIG_DIR`。テスト専用 |

終了コードの意味は次のとおりです。

| 終了コード | 意味 |
| --- | --- |
| 0 | 対象が無かった、処理が完了した、または処理を始める前に blocked にした |
| 1 | 処理を始めた後に blocked にした、または gh / git が失敗した |
| 2 | 引数が不正だった |
| 3 | Claude の利用上限に当たったので、Issue を `blocked` にせず元に戻した（`run-once`・`review-once`、#481。`review-once` は既定の Claude のレビュアーだけで、`--reviewer tsumgi` は Claude を使わないので対象外） |

終了コード 3 は失敗ではありません。上限が戻れば次の実行が進みます。`run-once`・`review-once`・`cleanup-once` を 1 つの timer から順に呼ぶときは、3 で後ろの呼び出しを止めないでください（systemd なら `SuccessExitStatus=3`、シェルなら `|| [ $? -eq 3 ]`）。特に `cleanup-once` は、利用上限と関係なく動かせます。`work-once` は、失敗（1）があれば 1、無くて利用上限に当たれば 3、それ以外は 0 で終わります。

## timer で動かす（#489、#501）

**標準の方式：対象一覧（#501、ADR-0012 D1・D5）。** 対象リポジトリは、ホストの 1 つのファイル `/etc/kagari-mvi/targets`（1 行に `OWNER/REPO ACTOR [WORKERS] [plan=N[,N…]]`。`plan=` は #646）に置きます。`install` が作る timer の service は、1 つのコマンドでこの一覧を読み、各行の `WORKERS` 個（省略は 1、1〜8）の `work-once`（`run-once` → `review-once` を、承認済みの Issue が残る限り最大 3 件まで繰り返す）を**すべて並行して**起動し、すべての終了を待ってから、各リポジトリの `update-once`、続けて `merge-once`（#697。失敗しても service の失敗にせず、ログに出すだけです。下の「`merge-once` の動作」）、続けて `orientation-once --repo OWNER/REPO --out-dir /srv/kagari/orientation`（#612）、続けて `cleanup-once` を順に呼びます（#436 3c、#604）。不正な `WORKERS`（0・9 以上・整数でない・項目が多すぎる）の行は、起動前にログ（`invalid WORKERS, row not run`）に出して飛ばし（ほかの行は動かします）、service は失敗として残ります。終了コード 3（利用上限）は成功、それ以外の失敗は、ログ（`work-once failed (exit N): OWNER/REPO`）に出て service の失敗として残り、ほかのワーカーは止まりません。実際に同時に動く agent の数は、スロット（`/etc/kagari-mvi/slots` の N）が絞ります。スロットが取れないワーカーは、「処理できる Issue なし」と同じく終了コード 0 で終わり、残りは次の周期に回ります。同時に動く Issue のファイルが重なるかは、実装の前には分かりません。PR を作った直後（#682）に、`run-once` が、その PR の変更ファイルと、ほかの open な `kagari/issue-*` の PR の変更ファイルを、runner の clone の `git diff --name-only base...head` で比べ、重なれば新しい PR に 1 つのコメント（重なる PR の番号と、重なるファイル。PR ごとに最大 20 件、超えた分は件数。「先に作られた PR から merge してください」の案内）を書きます。重なりが無ければ何も書きません。何も待たせず、止めません。比べる処理が失敗しても、PR の作成とその後の段階は続き、理由をログに 1 行出します。timer の間隔は、既定では `OnUnitInactiveSec=10min` のままです（ホストごとに `--interval` で変えられます）。`register OWNER/REPO --allow-actor LOGIN --workers N` が行を書き、`status` が各行のワーカーの数（不正は `invalid`）を表示します。登録済みの行と違う `--workers` での `register` は、`unregister` を先に求めて止まります。既存の 2 項目の行は、そのまま読めます（1 ワーカー）。`WORKERS` を省いた `OWNER/REPO ACTOR plan=628` も読めます（1 ワーカー）。リポジトリごとの `ExecStart=` を手で書き足す必要はありません。対象リポジトリには何も置きません。

- **Orientation（#612、原則 8）**：周期ごとに、各リポジトリのスナップショット（`/srv/kagari/orientation/orientation-<owner>__<repo>.{json,md}`）を作り直します。`orientation-once` が失敗しても、service の失敗にはせず、ログ（`orientation-once failed (exit N, service not failed): OWNER/REPO`）に出すだけで、後ろの処理（ほかのリポジトリの `orientation-once`・`cleanup-once`）は止まりません。`work-once`・`update-once`・`cleanup-once` の失敗の扱いは、上のとおり変わりません。計画の Issue は、対象一覧の行の省略できる最後の項目 `plan=N[,N…]`（正の整数をカンマで区切る、1〜5 個。例：`upiscium/KUMIKI upiscium 1 plan=628`）で、対象ごとに渡します。service は、その番号を順に `orientation-once --plan-issue N` として渡します。`plan=` が無い行は、`--plan-issue` を渡さないので、目的・フェーズ・残りは `UNKNOWN` のままです。計画の Issue の本文には、`### 子 Issue` の見出しの下にチェックリストが要ります（無いと、フェーズは `UNKNOWN` です）。形式が違う `plan=`（`plan=`・`plan=0`・`plan=a`・6 個以上・数字とカンマ以外を含む値）の行は、その行の `orientation-once` に `--plan-issue` を渡さず、ログ（`invalid plan=, orientation-once runs without --plan-issue: OWNER/REPO …`）に 1 行出します。`work-once`・`update-once`・`cleanup-once` は、`plan=` の誤りでは止まりません（値はシェルに展開しません）。`register OWNER/REPO --plan-issue 628 --plan-issue 630` が `plan=628,630` を書きます。
- **GitHub の呼び出し回数の測定（#612）**：service の実行の最初と最後に、`gh api rate_limit` の `resources.core.used` を読み、差をログに 1 行で出します（`kagari-mvi: github core used: <前> -> <後> (+N)`）。`rate_limit` の呼び出しは、上限に数えられません。読めないとき（`gh` の失敗・数でない応答）は、理由（`github core used unreadable (...)`）と `github core used: not measured` をログに出し、そのまま続けます（service の結果は変えません）。`core.used` は、`kagari-runner` の資格情報の 1 時間の窓での数なので、同じ資格情報のほかの呼び出しや、窓の切り替わり（差が負になる）も混ざります。timer の間隔は、この測定の結果を見て、ホストごとに `--interval` で決めます（#645。コードの既定は `OnUnitInactiveSec=10min` のまま）。

```sh
sudo python3 kagari_mvi.py register OWNER/REPO [--allow-actor LOGIN]   # 一覧へ追記し、kagari:* ラベルを作る
sudo python3 kagari_mvi.py unregister OWNER/REPO                       # 一覧から外すだけ
sudo python3 kagari_mvi.py status                                      # 一覧（target 行）も表示する
```

- `register` は冪等です。2 回目は一覧を変えません（ラベルが足りなければ作り直します）。`--allow-actor` を省くと、`OWNER` を承認できる人にします（繰り返しか、コンマ区切りで複数）。登録済みで承認者が違うときは、変えずに止まります（先に `unregister`）。root で実行すると、`gh` は timer と同じ `kagari-runner` の資格情報で呼びます。
- `unregister` は一覧からだけ外します。ラベル・Issue・PR には触れません（実行中の Issue も、そのままです）。
- **一覧の扱い**：`register`・`unregister` は root で実行します（一覧 `/etc/kagari-mvi/targets` を書くため。root でなければ、ラベルを作る前に止まります）。`OWNER/REPO` と `LOGIN` は、英数字・`.`・`_`・`-` だけで、先頭は英数字です（空白・改行・`$`・引用符は受け付けません）。GitHub の名前は大文字小文字を区別しないので、`O/R` と `o/r` は同じリポジトリです（一覧には最初に書いた綴りが残ります）。一覧を書き換えても、コメントの行と空行は残ります。一覧の行は `\n` だけで分け（`\x0b`・U+2028 などでは分けません。コメントの中のそれらはそのまま残ります）、行末の `\r` は取り除き、書き換えた一覧の改行は `\n` にします（CRLF の一覧は LF になります）。同時に実行しても、更新が失われないように、書く直前に一覧を読み直し、ロック（`/etc/kagari-mvi/targets.lock`）を使います。`/etc/kagari-mvi` は、ない場合に 0755 で作ります。一覧は、KAGARI が所有するもの（受領書に載るもの）ではないので、`uninstall` は一覧を残します（`--purge` でも消しません）。
- **確認済み**：`register`・`unregister` は、`kagari-host-test` で確かめました（2026-11-24：冪等、承認者違いの拒否、コメント・空行の保持、ロック、非 root の拒否、systemd が一覧を読むこと。2026-11-25：新しいリポジトリ〔MUSUBI〕の登録で、`kagari:*` ラベルが作られました）。
- **前提の診断**：`register` は、既定ブランチに `.claude/settings.local.json` が commit されていないことを確かめ、あれば登録しません（あとで `blocked` になるため）。この確認は `register` のときだけで、`status` はしません（`status` はネットワークを使わず、ホストの状態だけを診断します）。ADR-0008 D4 のその他の前提条件と、対象リポジトリの Actions の secrets は、`kagari-runner` の資格情報では確かめられない（secrets は読めない）ので、診断しません。手で確かめてください。
- 一覧の読み方：空行と `#` で始まる行は飛ばし、最終行が改行で終わらなくても読みます。欄の区切りは空白とタブだけです（service の `read -r r a` と同じで、`\x0b`・U+2028 などでは分けません）。

以降は、一覧を使わず `just` で `ExecStart=` を手で並べる、#489 の方式です（`install` を使わない場合の参考。標準ではありません）。

1 つの timer から、`run-once` → `review-once` → `cleanup-once` を順に呼びます（base が進んだ PR の更新が要るなら、`review-once` の後、`cleanup-once` の前に `just mvi::update-once OWNER/REPO` の `ExecStart=` を足します。標準の方式の service は、`update-once` を自動で呼びます）。3 つを同時に動かさないためです（「1 つのホストに 1 つの KAGARI」）。次の例は、`systemd-analyze verify` で構文を確かめました（2026-11-19）。verify は、`User=` のユーザーと `WorkingDirectory=` のディレクトリが存在すること、`just` が見つかることを確かめません。ホストに設定して動かすことは、まだ確かめていません。timer の初回の発火の時刻（`OnBootSec`・`OnUnitInactiveSec`）と、実行中の service に timer の時刻が重なったときの動きも、**未確認**です。`OWNER/REPO` と `PATH` は、環境に合わせて書き換えてください。

`/etc/systemd/system/kagari-mvi.service`：

```ini
[Unit]
Description=KAGARI MVI: run-once, review-once and cleanup-once for one repository
After=network-online.target
Wants=network-online.target

[Service]
Type=oneshot
User=kagari-runner
WorkingDirectory=/opt/kagari/kumiki
Environment=PATH=/nix/var/nix/profiles/default/bin:/usr/local/bin:/usr/bin:/bin
Environment=KAGARI_MVI_WORKDIR=/srv/kagari
Environment=KAGARI_MVI_ALLOW_ACTOR=upiscium
ExecStart=/usr/bin/env just mvi::run-once OWNER/REPO
ExecStart=/usr/bin/env just mvi::review-once OWNER/REPO
ExecStart=/usr/bin/env just mvi::cleanup-once OWNER/REPO
SuccessExitStatus=3
TimeoutStartSec=3h
```

`/etc/systemd/system/kagari-mvi.timer`：

```ini
[Unit]
Description=KAGARI MVI: poll for approved Issues

[Timer]
OnBootSec=5min
OnUnitInactiveSec=10min   # 既定。install / reinstall の --interval で変える
Unit=kagari-mvi.service

[Install]
WantedBy=timers.target
```

- **`PATH`**：system service の既定の `PATH` には、nix の profile が入りません。`just` と、`just` が呼ぶ `python3`・`gh`・`git`・`sudo` を探せる `PATH` が要ります。例は、LXC（Ubuntu）の `kagari-runner` で `command -v just` が `/nix/var/nix/profiles/default/bin/just` だったための書き方です。`sudo -u kagari-runner -H sh -lc 'command -v just python3 gh git sudo'` で確かめて、ホストに合わせてください。
- **`SuccessExitStatus=3`**：終了コード 3 は、Claude の利用上限に当たって Issue を元に戻したことを表し、失敗ではありません（#481）。これを成功として扱わないと、systemd が `ExecStart` の残りを飛ばし、利用上限と関係の無い `cleanup-once` まで止まります。それ以外の終了コード（1 と 2）は失敗として、残りを飛ばします。人間が見る必要があるためです。失敗しても timer は止まらず、間隔（既定は 10 分。`--interval` で変えた分）の後にもう一度起動します（`failed` の後の再起動は、caspar で確認済み、2026-12-21）。手順 4〜9 の失敗では Issue に `kagari:blocked` が付き、そのラベルを外すまで再処理されません。繰り返し起動されるのは、`blocked` が付かない失敗（Issue の選択時の API の失敗、`cleanup-once` の失敗、ラベル操作そのものの失敗）です。`journalctl -u kagari-mvi.service` と、Issue の `blocked` のコメントを見てください。
- **`TimeoutStartSec=3h`**：1 つのリポジトリの最悪は、`run-once` が約 1 時間（`AGENT_TIMEOUT`）とテストが約 30 分（`TEST_TIMEOUT`）、`review-once` が約 1 時間、`cleanup-once` が数分です。この値が、全部の `ExecStart=` の合計に掛かるのか、それぞれに掛かるのかは、**未確認**です。合計に掛かる場合に備えて、1 つのリポジトリで 3 時間にしています。リポジトリを増やすときは、増やした数に合わせて延ばしてください。`work-once` は 1 回の service で最大 3 件（`--max-issues`）を処理するので、最悪の実行時間は、件数に比例して伸びます（1 件が最悪で約 2.5 時間なら、3 件で約 7.5 時間）。ただし、実測では 1 件が数分で終わるので、通常は 3 時間に収まります。最悪まで備えるなら、`TimeoutStartSec` を件数に合わせて延ばすか、`--max-issues` を減らしてください（この Issue では 3h のままにしました。実機の最悪値は**未確認**です）。`Type=oneshot` の既定は無制限なので、この値を超えると systemd が service を止めます。worker が止められたときにラベルを戻す処理が無ければ、処理中の Issue に `kagari:running` が残り、自動では復旧しません（「既知の限界」の「止まった Issue」と同じ状態です。この挙動は未確認）。
- **順に呼ぶこと**：1 つの `Type=oneshot` の service に `ExecStart=` を並べると、前のものが終わってから次が始まります。`OnUnitInactiveSec` は、service が終わってから次の起動までの間隔なので、systemd の仕様上は実行は重なりません（caspar の 2026-12-19〜22 の記録で、重なり 0 件）。`run-once` は、最も古い承認の Issue を 1 件だけ処理します。生成する service は、`work-once` が `run-once` → `review-once` を、承認済みの Issue が残る限り最大 3 件まで繰り返します（#535。1 件が `blocked` や終了コード 3 で止まったら、そこで終わり、残りは次の周期に回ります。同じ Issue は、1 回の実行の中で 2 度処理しません）。間隔は既定で 10 分（ホストごとに `--interval` で変えられます）で、利用上限に当たる間は、その間隔で再試行されます。
- **Issue ごとのロック（#436 段階 2）**：同じホストの `run-once`・`review-once`・`cleanup-once` が、同じ Issue を同時に処理しないよう、Issue ごとに `flock` のロック `<workdir>/locks/<owner>__<repo>/issue-<番号>.lock` を取ります（`kagari-runner` 所有の 0700。`kagari-agent` からは見えません。ファイルは無ければ作ります）。待たずに取り（`LOCK_EX | LOCK_NB`）、取れなければその Issue を飛ばします。`run-once` と `review-once` は、候補を古い順に見て、ロックが取れた最初の 1 件を処理し、`kagari:running` を外すところまで（例外のときも）ロックを持ちます。すべての候補が取れなければ「処理できる Issue なし」で、終了コードは 0 です。`cleanup-once` も Issue ごとにロックを取り、取れない Issue（処理中）は片付けません。取得と解放は、Issue 番号とロックのパスをログに出します。プロセスが異常終了（`kill -9` を含む）すると OS がロックを解放するので、ロックが残って Issue が取れなくなることはありません（`kagari:running` のラベルが残る場合の扱いは変わりません）。ロックはこのホストの中だけの排他で、状態の正本はラベルです。ロックの名前は、`OWNER__REPO`（英数字・`.`・`_`・`-` だけ、先頭は英数字）と Issue 番号だけで、それ以外は拒否します。`ExecStart=` を並べる構成の動きも変わりません。
- **clone のロック（#436 段階 3b）**：同じリポジトリの実行が、共有の clone（`<workdir>/repos/<owner>__<repo>`）に同時に `git fetch --prune` と `git worktree add` を行って、git の内部ロックで失敗しないよう、リポジトリごとに `flock(LOCK_EX)` のロック `<workdir>/locks/<owner>__<repo>/clone.lock`（Issue のロックと同じ 0700 のディレクトリ）を取ります。取れるまで待ちますが（実装は `LOCK_NB` を 0.05 秒ごとに試す）、待つのは 120 秒までで、超えたら Claude を起動せずに `blocked [OPERATIONAL]` にします。持つ範囲は `prepare_worktree` の `git fetch`（または `clone`）から `git worktree add` が終わるまでで、agent の実行・テスト・レビューの間は持ちません。例外や異常終了（`kill -9` を含む）でも OS が解放します。待ちが 1 秒を超えたら、Issue 番号とロックのパスをログに出します。別のリポジトリは待たされません。ロックの名前は `OWNER__REPO` だけで、それ以外は拒否します。1 件ずつの処理の動きは変わりません。
- **push の確認つき再試行とロック（#596）**：stage `push` の `git push`（`kagari_mvi_push.py`）は、リポジトリごとのロック `<workdir>/locks/<owner>__<repo>/push.lock`（clone のロックと同じ作り：0700、`flock`、待ちは 120 秒まで、超えたら `blocked [OPERATIONAL]`）を、`git push` の間だけ持ちます。ロックは、自分たちの 2 つの push が重ならないための予防で、GitHub 側の一時的な拒否は防げません。`git push` が失敗したら、再試行の前に `git ls-remote --heads origin refs/heads/<branch>` でリモートの状態を確かめます。ブランチが無ければ、2 秒待って**1 回だけ**再試行します（再試行も失敗したら、元の失敗を含めて `blocked [OPERATIONAL]`、`remote rejected` は一時的な失敗の語にも入っています）。ブランチがあり、先端がローカルと同じなら、push は届いていたとして成功扱いにします。先端が違えば、再試行も強制 push もせず `blocked [HUMAN_DECISION]` にします。`ls-remote` 自体が失敗したら、再試行せず `blocked [OPERATIONAL]` にします。再試行・成功扱い・ロックの待ち（1 秒超）は、Issue 番号とブランチ名だけをログに出します。待ち・再試行の回数・ロックの待ちは、名前のある定数（`PUSH_RETRY_WAIT`・`PUSH_RETRIES`・`PUSH_WAIT`）です。孤立したブランチの削除の push（`--delete`、clone のロックの中）は変えていません。
- **スロット（#436 段階 3a）**：同時に agent を動かす数を、ホスト全体で N 個に絞ります。N は、ホストの設定ファイル `/etc/kagari-mvi/slots`（1 行に 1 以上 16 以下の整数）で決めます。ファイルが無い、空、整数でない、範囲外のときは N=1 として扱い、理由をログに出します（失敗にはしません）。スロットは `<workdir>/locks/slots/slot-1` 〜 `slot-N` の `flock`（`LOCK_EX | LOCK_NB`）で、ディレクトリは `kagari-runner` 所有の 0700 です。`run-once` と `review-once` は、Issue のロックを取ったあとに、空いている最初のスロットを待たずに取り、`kagari:running` を外すところまで（例外のときも）持ちます。取れなければ、Issue のロックを解放し、ラベルに触れず、`no free slot` をログに出して、終了コード 0 で終わります（処理できる Issue なしと同じ扱い）。`cleanup-once` はスロットを取りません。取得と解放は、スロットの番号と Issue 番号だけをログに出します。プロセスが異常終了（`kill -9` を含む）すると OS がスロットを解放します。N=1（既定）では、同時に 1 件で、これまでと動きは変わりません。この段階では、ワーカーの並行起動はしません（手で起動した複数の `run-once`・`review-once` には、この上限が効きます）。`install --slots N`（既定 1）が `/etc/kagari-mvi/slots` を作り、受領書に N と指紋を記録します（ファイルが既にあれば変えません。変えるのは `reinstall --slots N`）。`status` は、現在の N を `slots      N=<N>` と表示し、ファイルが受領書の N と違うときは診断します。`reinstall` は受領書の N を保ち、`uninstall` は、`--purge` によらず、このファイルを導入した項目として外します。
- **timer の間隔（#645）**：`install --interval MINUTES`（整数、1〜60。コードの既定は 10 で、`OnUnitInactiveSec=<MINUTES>min` になります）は、スロットの N と同じ扱いです。値は受領書（`interval`）に記録し、`reinstall` は、指定がなければ受領書の値を保ち、`reinstall --interval N` が変えます（timer を作り直すときだけ値が変わります。作ってある timer に `install --interval` をしても、timer と受領書は変わりません）。範囲外・整数でない値（`0`・`61`・`3.5`・`abc`）は、何も変えずにエラーで終わります（`reinstall` は、`uninstall` の前に確かめます）。`status` は `interval   N min` を表示します。`OnBootSec=5min` は変えません。timer を手で書き換えると `status` が「変更された」と判定し、`reinstall` で戻るので、間隔は `--interval` で変えます。
- **名前のある定数と、安全弁（#593。値も動作も変えていません）**：複数のモジュールで使う数（終了コード 3・124・127、待ちの猶予、`MAX_SLOTS`・`MAX_WORKERS` など）は、`kagari_mvi_consts.py` にまとめ、1 つのモジュールだけで使う数は、そのモジュールの先頭に置きます。`MAX_SLOTS`（16）と `MAX_WORKERS`（8）は、打ち間違い（`1600` など）を防ぐ安全弁であり、機体の容量ではありません（容量ではありません）。マシンごとの調整は、設定ファイル（`/etc/kagari-mvi/slots` と `/etc/kagari-mvi/targets` の `WORKERS`）の値で行い、この定数を変えることではありません。`MAX_WORKERS` は 9 以下（`WORKERS` の検査が 1 桁の文字クラス `[1-N]` のため）で、超えると `kagari_mvi_service.py` が読み込み時に `ValueError` で止まります。値は `test_kagari_mvi_consts.py` が固定し、同じ意味のリテラルが戻っていないかも、そこで走査します。
- **複数のリポジトリ**：同じ service に、リポジトリごとに 3 行の `ExecStart=` を並べます。service と timer を分けて同時に動かすことは、この段階では避けてください（同時に処理する数は 1 のままです。「1 つのホストに 1 つの KAGARI」）。途中で失敗（1 と 2）すると、後ろのリポジトリは飛ばされます。失敗を無視して先へ進めたいときは `ExecStart=-…` と書けますが、失敗が見えなくなるので、おすすめしません。
- **ログインの期限**：`sudo -u kagari-agent -H claude auth status` の `loginExpiresAt` が、`kagari-agent` の Claude のログインの期限です。期限の前に再ログインしてください（ADR-0009 追補 2026-11-18）。`claudeAiOauth` の期限は 2 つあります。`expiresAt` はアクセストークンの期限で、短命（数時間）ですが、使うたびに更新用トークンで自動的に更新されます。`refreshTokenExpiresAt` が更新用トークンの期限で、ログイン自体の期限（約 3 週間）です。`status` は `refreshTokenExpiresAt` で判定し、有効なら期限の日付を表示し、7 日以内なら警告し、過ぎていれば expired と表示します。`refreshTokenExpiresAt` が無い資格情報では、ログインの期限は不明です。`status` は期限切れや「あと N 日」の警告を出さず、「expiry unknown」と表示します（`expiresAt` の日付はアクセストークンの期限として添えるだけで、ログインの期限ではありません）。日付の値だけを読み、トークンの中身は読みません。
- **導入**：先に、`WorkingDirectory=` の KUMIKI の checkout（`git clone` して `main` に合わせたもの）を `/opt/kagari/kumiki`（`kagari-runner` の home ではない）に用意します。次に、2 つのファイルを置いたら、`systemctl daemon-reload` の後に、`systemctl enable --now kagari-mvi.timer` で、初回の有効化と開始を行います。
- **再ログインの手順**：(1) `systemctl stop kagari-mvi.timer`（先に timer を止めて、新しい実行が始まらないようにする。実行中の service は止まりません）。(2) `systemctl is-active kagari-mvi.service` を、`inactive` か `failed` になるまで繰り返し確かめる（この 1 回のコマンドは待ってくれず、その時点の状態を返すだけです。実行中は `activating`）。(3) `kagari-agent` で再ログインする（コマンドは**未確認**です。対話の `claude` で `/login`、または `claude auth login` のどちらかです。実際に再ログインして確かめたら、ここを書き直します）。(4) `sudo -u kagari-agent -H claude auth status` で、期限が延びたことを確かめる。(5) `systemctl start kagari-mvi.timer`（初回の `enable` は済んでいるので、`start` だけで戻ります）。実行の途中で `systemctl stop kagari-mvi.service` をしたり、ホストを再起動したりすると、`kagari:running` が残り、自動では復旧しません（「既知の限界」）。

## 読み取りの API（#611、ADR-0014 段階 1）

`install` は、worker の timer とは別の常駐の service `kagari-mvi-api.service`（`Type=simple`、`User=kagari-runner`、`Restart=on-failure`、`ExecStart=… kagari_mvi.py api-serve`）を作り、enable します。標準ライブラリの HTTP サーバーで、新しい依存はありません。MUSUBI（と人間）が、実行中の Issue が止まっていないかを、GitHub を経由せずに読むためのものです（MUSUBI が定期的に取得します。KAGARI からは送りません）。

- **bind**：`/etc/kagari-mvi/api`（1 行に `HOST:PORT`。`HOST` は IPv4 のアドレスか `[IPv6]`）から読みます。ファイルが無い・不正のときは、ループバックの `127.0.0.1:30003` に bind し、理由をログ（journal）に出します。`install --api-bind HOST:PORT`（既定 `127.0.0.1:30003`。LAN に出すときだけ、LAN のアドレスか `0.0.0.0:30003` を明示します）がこのファイルを作り、受領書に `api_bind` と指紋を記録します（ファイルが既にあれば変えません。変えるのは `reinstall --api-bind HOST:PORT`）。`status` は `api        bind HOST:PORT (kagari-mvi-api.service <状態>)` を表示します。`reinstall` は受領書の bind を保ち、`uninstall` は、`--purge` によらず、service を `systemctl disable --now` してから、unit と設定のファイルを外します。
- **method**：GET と HEAD だけを受け付けます。ほかの method（POST・PUT・DELETE など）は、すべて 405（`Allow: GET, HEAD`）で、何もしません。応答は JSON（`Content-Type: application/json`）で、大きさは `MAX_RESPONSE_BYTES`（512 KiB）までです（超えると 500 `too_large`）。パスは、次の固定のものだけです（ほかは 404。任意のファイルは返しません）。
  - `/healthz`：`{"status": "ok"}`。
  - `/v1/status`：`{"schema": "kagari.mvi.status/v1", "produced_at", "service": {"state", "since"}, "timer": {"state", "next"}, "slots": {"n", "used"}, "runs": [{"repo", "issue", "stage", "started_at", "last_activity_at", "suspected_stuck"}], "observation": {"status", "error_code"}}`。時刻は UTC（`service.since` は systemd の表示の形）。`timer.next` は、次に timer が service を起動する時刻（`YYYY-MM-DDTHH:MM:SSZ`）です（#619）。timer は `OnBootSec`・`OnUnitInactiveSec`（単調な時刻）で動くので、`systemctl show` の `NextElapseUSecRealtime` は空で、`NextElapseUSecMonotonic` に値が入ります。API は、この単調な値と、現在の単調な時刻（`CLOCK_MONOTONIC`）の差を、現在の時刻に足して求めます（UTC で表示された `NextElapseUSecRealtime` があれば、早い方）。値が空・`0`・不正で計算できないときは `null` です（ほかの項目は変わりません）。timer の設定は変えていません。
  - `/v1/orientation`：登録された対象（`/etc/kagari-mvi/targets`）の一覧（`repo`・`name`〔`<owner>__<repo>`〕・スナップショットの `produced_at`〔無ければ `null`〕）。
  - `/v1/orientation/<owner>__<repo>`：その対象の `orientation-once` のスナップショット（`/srv/kagari/orientation/orientation-<owner>__<repo>.json`、#477）。登録されていない名前・不正な名前（`..`・`/`・空・パーセントの符号化）・スナップショットが無い・形式が違うときは 404。
- **観測（読み取りだけ）**：実行中の Issue は、`sudo -n -u kagari-agent -H -- sh -c <固定のスクリプト>` で、`kagari-agent` のプロセスの環境の `KAGARI_RUN`（#584）を `/proc` から読みます（引数でマークを渡さず、出力は `pid`・マーク・開始時刻・CPU 時間（`/proc/<pid>/stat` の `utime`+`stime`、jiffies）・I/O の累計（`/proc/<pid>/io` の `rchar`+`wchar`、バイト）の行だけ。読めない CPU 時間・I/O は `0` で、行は落としません。何も止めません）。同じ実行の複数のプロセスは 1 件にまとめ、開始時刻は最も早いものです。マークの乱数の部分（実行の識別子）は返しません。最後に動いた時刻（`last_activity_at`）は、どの段階でも、実行のプロセス全体の CPU 時間の合計・I/O の累計の合計・プロセスの集合（増えた・終わった）のどれかが、前回の観測から変わった観測の時刻です（#621）。実行を初めて観測したときは、その観測の時刻です（開始時刻ではありません。API の再起動の直後に、長い実行を「止まった疑い」にしないため）。この追跡は、実行のマークごとに API のメモリの中だけに持ち、ファイルには書きません（ADR-0007 D2。API を再起動すると、最初からになります）。マークが観測から消えた実行の追跡は捨てます。観測が失敗したときは、追跡を変えません。台帳の audit（`issue-<番号>.audit.jsonl`）は、台帳の許可・拒否の判定が出た操作しか記録しないため、使いません（ファイルの有無・更新時刻は結果に影響しません）。観測は、要求が来たときだけ行う（背景の定期の観測はしない）ので、変化は、その観測の時刻の粒度で記録されます。`suspected_stuck` は、プロセスがあり、最後に動いた時刻が段階ごとのしきい値（`STUCK_AGENT_SECONDS` 20 分、`STUCK_TEST_SECONDS` = `TEST_TIMEOUT` 30 分、`STUCK_REVIEW_SECONDS` 10 分）より古いときに `true` です。「止まっている」と断定するものではありません。プロセスが無ければ `runs` に載りません。スロットの使用数は、`<workdir>/locks/slots/slot-<i>` を非ブロックで `flock` して数え、すぐ解放します（ファイルは作りません）。**スロットの確認の限界（#619）**：`flock` には、ロックを取らずに調べる方法がないため、使用数の確認は、各スロットのロックを一瞬（`LOCK_EX | LOCK_NB` で取って、すぐ解放）取ります。そのため、まれに、ちょうどその瞬間の runner のスロットの取得の試行と重なり、その試行が「空きなし」になることがあります（数マイクロ秒の窓）。重なっても、その周期の `no free slot`（終了コード 0）になり、次の周期に再試行されるだけで、害はありません。観測が失敗したとき（`sudo` の失敗、出力が不正、スロットが読めない）は、`observation.status` が `"error"`、`error_code` が `process_scan_failed`・`invalid_scan_output`・`slots_unreadable` のどれかで、`runs` と `slots.used` は `null` です（空の一覧にして「何も動いていない」とは読ませません）。
- **観測の使い回しと接続のタイムアウト**（#618）：観測（`sudo` のスクリプトと 2 回の `systemctl show`）は重いため、成功した結果を `STATUS_CACHE_SECONDS`（3 秒）の間、すべてのリクエストで共有します（その間の観測は 1 回だけです。`produced_at` は毎回、応答した時刻です）。観測が失敗した結果は固定せず、次のリクエストですぐに観測し直します。観測の最中に来たリクエストは、その観測の結果（失敗も含む）を待って共有し、`sudo` を同時に何本も起動しません。各接続には、読み取りのタイムアウト `CONNECTION_TIMEOUT_SECONDS`（10 秒）があり、その間に何も届かない接続は閉じます（ほかのリクエストの応答は妨げません）。
- **書き込みなし**：API のプロセスは、ファイルを書かず、GitHub に何も書かず（`gh` を呼びません）、`kagari-agent` としては観測のスクリプトだけを実行します。状態の正本はラベルのままで、runner に状態ファイルは足していません（ADR-0007 D2）。応答は許可リストで射影し、トークン・コメントの本文・絶対パス・セッションの識別子を含めません。認証はありません（信頼できる LAN が前提。ADR-0014 D3）。書き込み系の API、トークン、TLS はありません（別の Issue）。
- **確認済み**（2026-12-09、LXC 30003、#566）：実行中の Issue が `/v1/status` に出て、段階が進み、`last_activity_at` が動くこと。止まったプロセスが `suspected_stuck: true` になること。**未確認**：LAN の別のホストからの `curl`、実機での観測の失敗（`observation.status: "error"`。単体テストでは確認済み）。

## 許可台帳（#430、ADR-0010 D2、段階 1）

人間が一度許した操作を、以後は自動で許可する。台帳は `kagari-runner` のホームの `~/.local/state/kagari-mvi/ledger.json`（0600、ディレクトリ 0700）。`install` の所有物ではなく、`uninstall` は残し、`uninstall --purge` はホームごと消す。

- `kagari-mvi ledger add --kind bash|ssh|edit --match … [--scope issue|repo|host] [--repo O/R] [--issue N] [--days 30] --reason …`、`ledger revoke ID`、`ledger list [--all]`。root から実行すると `kagari-runner` として動く。
- 判定は PreToolUse hook（`--settings`）。`kagari-agent` は台帳を読めないので、run-once が起動前に、その実行に効く許可（リポジトリ・Issue・期限・取り消しで絞ったもの）だけを `issue-N.grants.json` に写す。`--permission-prompts none` はそのまま。
- 一致すれば許可し、`logs/<repo>/issue-N-claude-ledger.jsonl` と PR のテスト結果コメントに、どの許可で通したかを残す。
- `DENIED_COMMANDS`（`curl`・`wget`・`gh`・`git push`・`ssh` など）は、Claude の `permissions.deny` に入れ、hook も拒否する。環境変数の接頭辞（`FOO=1 curl`）・`env`/`time`/`xargs` などのラッパー・`bash -c`・`$(...)`・バッククォート・`git -C . push` の中も見る。解析できないものは拒否側に倒す。hook の allow が deny ルールに勝つかは、実機で未確認のため、当面は deny を優先し、`DENIED_COMMANDS` の許可（`ssh` の `--kind ssh` を含む）は `ledger add` が受け付けない。`--match '*'` も、広すぎる edit の `--match`（`/*` など）も受け付けない。保護ファイルへの edit は、許可があっても hook が拒否する。ただし、その Issue が `### 変更する保護ファイル` で宣言したパスは、スナップショットの `protected` に当たるので拒否せず、判定を保留する（#638）。台帳の `ledger add --kind edit` では、保護ファイルを通せない。
- Bash は構文として照合する。`&&` `;` `|` `&`・リダイレクト・`$(...)`・解析できないコマンドは、台帳に一致しても自動では許可しない。語の途中の `#` はコメントにしない（`ls a#b && curl x` は複合コマンド）。`ssh` の判定は、`-o ProxyCommand` / `LocalCommand` / `PermitLocalCommand` / `KnownHostsCommand` / `ProxyJump` と `-J`・`-F`・`-S`・`-W` を自動許可しない。
- `grants.json` と audit は、symlink を辿らず、既存のものを消してから作る（`O_NOFOLLOW`）。`ledger` は root か `kagari-runner` 以外では止まる。blocked コメントに書くコマンドは、`@` の後ろにゼロ幅スペースを入れ、通知が飛ばないようにする。台帳が壊れている（JSON として読めない）と、run-once はその Issue を `blocked` にして止まる。
- 一致しない操作は今までどおり拒否され、`blocked` のコメント 1 件に、拒否した操作を出どころごとの見出しで書く（#578）。hook の deny（見出し `Operations denied in this run (no matching permission ledger grant):`）には、登録できる許可の候補（有効範囲ごと）を付ける。Claude 本体の denial（見出し `Operations Claude itself refused in this run …`。`--restricted` の閉じ込めや権限の既定など）には、台帳の許可では通らない可能性があるので候補を付けず、hook が `allow` を記録した操作なら「the hook allowed this one」と書く。同じ操作が両方にあるときは hook の deny だけを 1 回載せる。`blocked` にならない実行でも、拒否された操作（出どころ・ツール・対象）を、ランナーのコメントの `denied operations:` に載せる。人間の回答を待つ仕組みは段階 2。
- 台帳の処理は `kagari_mvi_ledger.py`（台帳・判定・CLI）と `kagari_mvi_shell.py`（Bash の解析）に分けた。`kagari_mvi_exec.py` と `kagari_mvi.py` は上限（500 行）に収まるため、分けた理由は責務の分離だけである。

## Pi で実装する（#433、ADR-0010、試行）

Issue 本文に `### 実行役：pi`（`### Executor: pi`）の見出しがある Issue だけ、Claude の代わりに Pi（ローカルモデル TSUMGI `qwen3.8-flash-next-coder`）で実装する。見出しの無い Issue は、これまでどおり Claude で実装する。承認ラベル・変更範囲の確認・テストの再実行・Draft PR は、Claude の経路と同じ。まだ試行で、本番のリポジトリでは、正解がテストで決まる小さなコードの Issue に限る（2026-12-14 の User の決定、#433）。文章を書く Issue には使わない。

- **Pi の版は固定する。** NixOS の module の `services.kagari-mvi.piPackage`（既定 `null` で無効。例：`pkgs.pi-coding-agent`）を指定すると、`/etc/kagari-mvi/pi` に 1 行目 = Pi の絶対パス、2 行目 = 版が書かれる。runner は起動の前に `pi --version` を実行し、出力が 2 行目と違えば起動せず、Issue を `blocked` にする。ファイルが無い場合も `blocked`。
- **起動の引数。** `env PI_CODING_AGENT_DIR=<dir> pi --mode json --no-session -ne -e <guard>/kagari-guard.mjs -na -nc -ns -np --no-mcp --offline --tools read,bash,edit,write --system-prompt <guard>/SYSTEM.md --provider tsumgi --model qwen3.8-flash-next-coder <Issue の文>`（nixpkgs の Pi 1.6.0 には `--agent-dir` が無いので、環境変数で渡す）。`-ne -na -nc -ns -np --no-mcp --offline --no-session` は必ず入る（Pi 自身の拡張・プロジェクトの `.pi/`・AGENTS.md・skills・MCP・ネットワークを使わせない）。拡張（`kagari-guard.mjs`）と `SYSTEM.md`（Claude の経路と同じ規則）は、run ごとに `<worktree>.pi-guard`（読み取り専用、0555/0444、所有は runner）に置き、`-e` と `--system-prompt` にそのパスを渡す。`PI_CODING_AGENT_DIR` の `<dir>` は別の `<worktree>.pi-agent`（所有は runner、グループは `/srv/kagari/wt` から引き継ぎ、グループが書ける 0770/0660）で、`models.json`（`contextWindow` 131072・`maxTokens` 8192）と `settings.json`（compaction の `reserveTokens` 16384・`keepRecentTokens` 8192）を置く。Pi は起動時に agent dir へ `settings.json.lock`・`auth.json`・`models-store.json` を書くので、読み取り専用だと `EACCES` で落ちる。終わると両方を消す。
- **許可台帳での判定。** 読み込む拡張は `kagari_mvi_pi_ext.mjs`（run ごとに設定を埋めたものを `<worktree>.pi-guard/kagari-guard.mjs` に置く）だけ。`tool_call` のたびに `kagari_mvi_pi_hook.py` を、`kagari-agent` として呼ぶ。判定は Claude の hook と同じ `ledger.decide`（`DENIED_COMMANDS`・保護ファイル・宣言した保護ファイル・その run の許可台帳のスナップショット `<worktree>.grants.json`）と、worktree の外への `write`・`edit` の拒否（`..`・symlink・`~` も拒否）。未知のツールも拒否する。応答が `{"block": false}` でなければ、拡張の例外も含め、`{ block: true, reason }` を返して止める。拒否と台帳による許可は、Claude の経路と同じ監査ファイルに残り、blocked のコメントに載る。
- **結果の判定。** `--mode json` は失敗でも終了コード 0 なので、イベントで判定する。`agent_settled` が来ない・JSON として読めない行がある・最後の assistant のメッセージに `status: COMPLETED` が無い、のどれでも `blocked`（PR は作られても `implemented` にならない）。`tests:`・`untested:` の宣言は Claude の経路と同じに読む。ログは `logs/<repo>/issue-N-pi.jsonl`。
- **入力の上限。** TSUMGI の入力は 131,072 トークンまで（出力は 8,192）。指示文（`SYSTEM.md`）は、runner の見積り（1 トークン 2.5 バイト）で約 1,200 トークン、4 つの tool 定義は概算で約 1,500 トークン（未測定）で、起動時に約 2,700 トークン。Issue 本文と会話に使えるのは約 128,000 トークンで、小さな Issue なら上限に当たる可能性は低い。長い run では compaction（`reserveTokens` 16,384）が働く。実際の推移は実機で測る。
- **実機での確認。** Pi 1.6.0 で、実装からレビューまでの一周を確かめた（2026-12-14、sandbox #133）。本番の KUMIKI #678 では、受入条件は 5/5 PASS、TESTS は FAIL で、日本語の文を手で直してから merge した。次は、項目ごとには記録していない：Pi の `tool_call` のイベントの形（`toolName`・`input`）、`--mode json` のイベントの形（assistant のメッセージの取り出し方）、`models.json`・`settings.json` の項目名、`--version` の出力が版だけであること、Issue の文を引数で渡せること。別の版で合わなければ直す。Pi を上げるときは、CHANGELOG の `Breaking Changes` を確かめてから `piPackage` を変える。
- 非目標：RPC モード、Pi の自動更新、TSUMGI の入力上限の変更。

## `run-once` の動作

1. **Issue を選ぶ**：対象は、open で、`kagari:approved` が付いていて、running / implemented / reviewed / blocked のどれも付いていない Issue です（PR は除きます）。その中で作成日時が最も古い 1 件を選びます。
2. **処理を始める前に確かめる**：次のどれかに当たる場合は、`blocked` を付けて理由をコメントし、そこで終わります。
   - timeline の最後の `labeled` イベントで `kagari:approved` を付けた actor が、許可リストに含まれない。
   - Issue 本文を最後に編集した時刻（GraphQL の `lastEditedAt`）が、その `labeled` イベントより後である。承認した内容と違う本文で動かないためです（#422）。本文を確かめたうえで、`kagari:approved` を外して付け直すと、新しい時刻で比べるので処理が進みます。Web の画面で付け直すときは、ラベルを外したらメニューをいったん閉じてから、もう一度付けてください。メニューを開いたまま外して付け直すと変更が記録されず、承認の時刻が新しくなりません（sandbox で確認）。
   - テストコマンドが見つからない。
   - `### 全体ロジック`・`### 置く理由`・`### 却下した置き場所` のどれかが無いか、中身が空である。コメントに、欠けている見出しを書きます（ADR-0011 の追補、#452）。
   - `### 秘密情報` の名前が使えない形である（`blocked [HUMAN_DECISION]`）か、ホストの秘密情報のファイルが使えない（`blocked [OPERATIONAL]`）。「Issue の書き方」の「秘密情報」を見てください（#437）。
3. **ロックを取る**：`kagari:running` を付けます。
4. **worktree を用意する**：`kagari/issue-N` の open な PR が既にあるときは、次のとおりです（#707）。
   - 次をすべて満たすと、失敗した runner の Draft PR とみなし、閉じてやり直します。(a) Draft で、head が対象のリポジトリ自身で、作者が runner のログインである。(b) commit がちょうど 1 つで、題が `kagari-mvi: implement #N` で、その SHA が PR の head と同じである。(c) Issue の最後の `kagari:approved` の付与が、PR の作成より後である。人間が直して承認し直したときの動きです。
   - 閉じる前に、PR に 1 件コメントします（再承認によりやり直すこと、閉じる head の SHA、元に戻す方法＝PR を reopen する前に、その SHA からブランチを作り直す）。コメントか close に失敗したら、やり直さず、次の条件を満たさないときと同じく `blocked` にします。
   - 閉じた後は、PR が無い場合と同じです。リモートのブランチは、下の `orphan_branch` の処理（runner の commit 1 つだけなら削除）に任せ、新しい削除はしません。強制 push はしません。close の後に利用上限や API の失敗で止まっても、次の実行は、PR が無い Issue として続けます。
   - 1 つでも満たさない（Ready の PR、人間の commit がある PR など）ときは、PR もブランチも変えず `blocked` にし、理由に満たさなかった条件を書きます。その PR のテストを確かめ直していないので、`implemented` にはしません。この場合は、PR を確かめるか、PR を close してブランチを削除してください。
   - Draft PR を作った後の失敗（テストの失敗、エージェントの `BLOCKED`）の `Next:` は、Issue かコードを直し、`kagari:blocked` を外して `kagari:approved` を付け直す手順です。PR を作る前の失敗の `Next:` は変わりません。

   PR が無い場合は、次のように準備します。
   - `<workdir>/repos/O__R` を clone します。既にあれば fetch します。
   - `<workdir>/wt/<owner>__<repo>/issue-N` に、`origin/<既定ブランチ>` からブランチ `kagari/issue-N` の worktree を作ります。グループで書き込めるように umask は 002 にします。
5. **Claude に実装させる**（段階 `claude`）：`kagari-agent` として `claude -p` を起動します。
   - 起動のしかた：sudo で環境変数をリセットし、ログインシェルから起動します。
   - 出力：`--output-format stream-json` で受け取り、`<workdir>/logs/<owner>__<repo>/issue-N-claude.jsonl` に保存します。
   - 設定（D3 と #405 による）：
     - `--strict-mcp-config` を付け、MCP サーバーは空にします。
     - `--tools Bash,Read,Edit,Write,Glob,Grep` で、セッションで使えるツールをこの 6 つに限ります。Cron、RemoteTrigger、Skill などのツールは存在しません（LXC の記録で、指定しないと 20 個ほどのツールが使えることを確かめました）。
     - `--restricted` を付けます。ユーザー・project・local の設定ファイル（`.claude/settings*.json`）を読み込まず、ファイルを扱うツールを worktree の中に限り、設定・git・ツール設定のファイルへの書き込みを承認なしでは許しません。そのため、target リポジトリで有効にしたプラグイン・hooks・許可ルールは効きません（CLI の help による。実機では未確認）。
     - 念のため、target リポジトリが `.claude/settings.local.json` を commit している場合は、Claude を起動せずに `blocked` にします。
     - `--permission-prompts none` を付け、承認が必要な操作は自動で拒否します。
     - `--bare` は付けません。将来、`CLAUDE_CODE_OAUTH_TOKEN` に切り替えられるようにするためです。
     - 環境変数 `CLAUDE_CODE_MAX_SUBAGENT_SPAWN_DEPTH=1` を設定します。
     - 規則は `--append-system-prompt` で渡します。内容は「Issue の範囲だけを実装する」「commit はしない」「`status:` の行の直前に、テストごとの目的を申告する」「最後に `status: COMPLETED` または `status: BLOCKED: 理由` を出力する」です。`HUMAN_DECISION` で止まるときは、理由の後に、選択肢を 1 行 1 件の `- A: <内容>`・`- B: <内容>`（2 つ以上。1 つなら書かない）で、推奨を別の行の `Recommend: <A または B と理由>` で書くよう指定します（#581。承認依頼はこの行を選択肢・推奨として取ります。守らなければ、これまでどおり選択肢は「作らない」、推奨は「無し」です。`Recommend:` は強制しません）。申告の形は、`tests:` の下に 1 テスト 1 行で `- <テストの名前>: <何を保証する目的か> (AC<n>)`、続けて `untested: <テストで確かめていないこと、無ければ none>` です（#453）。字下げした文章の後に続く箇条書きは、申告と関係が無くても `untested:` の項目として取ります（見分けられないため）。`tests:` の一覧では、番号が 3 桁以上の行（`100. ...`）を、項目としても、前の項目の続きとしても取りません。`untested:` の一覧で、略語の点（`e.g.`・`i.e.`・`etc.`・`vs.`・`cf.`）で終わる項目は、文の途中とみなし、次の字下げした行をつなげます（実際に文末でも、つながります）。テストで確かめられない受入条件（変わったファイルの範囲など）は、`untested:` に `AC<n>: <テストでは確かめようがない理由>` と書き（複数なら箇条書き）、レビュアーが差分で確かめます。テストで確かめられる受入条件には、テストが要ります（#478）。
     - Bash は原則として許可します（User 判断 2026-11-11）。ビルド、lint、テストなどを自由に実行できます。Bash は `kagari-agent` として動き、GitHub の資格情報を持たないので、安全の境界は OS のユーザー分離に置きます。
     - 拒否する操作：ネットワークや資格情報に関わるコマンド（`curl` `wget` `gh` `git push` `git remote` `ssh` `scp` `sudo` `su` `nc` `ncat` `socat` `telnet`）と、`Agent` `WebFetch` `WebSearch` `NotebookEdit` です。これは誤操作を防ぐためのもので、境界ではありません。
     - `Edit` と `Write` は worktree の中に限ります。headless なので、許可されていない操作は確認を待たずに拒否されます。
     - 保護するファイル（指示ファイル、`.claude/`、`.github/workflows/`、`.kumiki/`）への `Edit` と `Write` は拒否します。うっかりの書き換えを減らすためのもので、Bash で書いた場合は次の commit の段階で止めます。Issue の `### 変更する保護ファイル` に項目が 1 つ以上ある場合は、この拒否ルールを付けず、commit の段階の確認だけで判定します。
   - 認証エラーの扱い：`Not logged in`、`Login expired`、`401` などで終わった場合は、`blocked` を付けて「kagari-agent の再ログインが必要」とコメントします。リトライはしません。
   - 利用上限の扱い（#481）：Claude が利用上限のエラー（`usage_limit_reached`、HTTP 429）で終わった場合は、`blocked` にしません。実装の失敗ではなく、時間がたてば直るためです。`kagari:running` を外して Issue を元の状態に戻し、上限が戻る時刻を Issue にコメントして（同じ時刻のコメントは重ねません）、終了コード 3 で終わります。上限が戻った後の次の実行が、その Issue をもう一度取ります。認証エラーの判定より先に見分けます。
6. **commit する**（段階 `commit`、`kagari-runner` が実行）
   - worktree の中にある `.git` ファイルは `kagari-agent` が書き換えられるので、使いません。git の管理ディレクトリを `--git-dir` で明示して指定します。
   - `core.hooksPath=/dev/null` と `core.fsmonitor=false` を指定し、`--no-verify` を付けて、すべての変更を commit します。ただし、テストやビルドで生成されるファイルと、パッケージのキャッシュ（`__pycache__`、`*.pyc`、`.pytest_cache`、`node_modules`、`.mypy_cache`、`.npm-cache`、`.npm`、`.cache`、`.yarn/cache`、`.pnpm-store`。どの階層にあっても）は commit しません。これらの場所にある変更は、リポジトリで管理しているファイルでも commit しません。npm のキャッシュが worktree の中に作られ、PR に入ったことがあるため（upiscium/MUSUBI#40）です。外した変更は通知しません。リポジトリで管理している `.cache/` などの中身を変える Issue では、その変更が commit に入らず、runner によるテストの再実行で失敗として表れることがあります。
   - 変更が無い場合は、PR を作らずに `blocked` にします。
   - 保護するファイルが変わっていて、Issue の `### 変更する保護ファイル` に書かれていない場合は、commit を worktree に残したまま、push も PR の作成もせずに `blocked` にします。コメントには、そのファイルを列挙します。保護するのは、どの階層にある `CLAUDE.md`・`CLAUDE.local.md`・`AGENTS.md`・`.claude/` と、リポジトリ直下の `.github/workflows/` と、リポジトリ直下の `.kumiki/` の下すべて（#693）です。
   - Issue で許した保護ファイルが変わった場合は、push し、PR のテスト結果のコメントにそのファイルを列挙します。merge するときに確かめてください。
7. **テストを実行し直す**（段階 `test`）：合否を決めるのは、この結果だけです。Claude の自己申告では決めません。
   - まず、その Issue の目印を持つ `kagari-agent` のプロセスを止めます。
   - 次に、commit した内容だけを `<workdir>/wt/<owner>__<repo>/issue-N.verify` に checkout します。
   - そのうえで、runner が `kagari-agent` としてテストコマンドを実行し、終了コードと出力を受け取ります。実行するときは、ログインシェルを使わず、HOME を使い捨てのディレクトリにします。
   - 使い捨ての HOME は、`mktemp -d` で実行ごとに作り、テストが終わったら（成功・失敗・タイムアウトのどれでも）、中身ごと削除します。削除するのは、その実行が作った HOME だけです（#626）。テストの終了コードと出力（標準出力と標準エラーの合流）、`timeout -k` の TERM → KILL の動きは、削除の前と同じです。テストがシグナルで終わったときは、同じシグナルで終わります。ただし、テストが自分で 129〜143 の終了コードで終わった場合は、シグナルと区別できず、そのシグナルで終わったものとして返ります。
   - テストを待つシェルも、目印（`KAGARI_RUN`）を持ちます。そのため、目印による停止（#584）で、シェルとテストの両方が止まります。この停止（KILL）のときは、HOME の削除は行われず、`/tmp` に残ります。
   - こうすることで、commit に含まれないファイルや、Claude が `~/.profile` などに残した変更は、結果に影響しません。
   - Issue が `### 秘密情報` を宣言しているときは、ホストのファイルをもう一度確かめ、宣言した値を、このテストのプロセスにだけ標準入力で渡します。出力の中の値は `[secret:NAME]` に置き換え、テストが終わったら `issue-N.verify` をすぐに消します（#437。「Issue の書き方」の「秘密情報」）。
8. **PR を作る**：push して Draft PR を作ります。
   - PR の本文には、Issue 本文の全文と `Closes #N` を入れます。
   - runner が実行したテストの結果を、PR にコメントします。コメントに入れるのは、テストコマンド、終了コード、Claude の status、権限の拒否の件数、出力の末尾です。
   - 同じコメントの末尾に、「テストの目的（Claude の申告。合否には使わない）」として、Claude の最後のメッセージから取り出した `tests:` と `untested:` を載せます。取り出せなかった場合は「申告なし」と書きます。`untested:` が無い場合は一覧だけを載せ、`untested: (not declared)` と書きます。申告は信頼できない入力なので、上限を超えるときは、`tests:` の項目を末尾から切り、`(N tests items omitted by the runner)` と件数を書き足します。上限は独立レビューの種類で分かれ、Claude（既定）は 80 行・12,000 バイト、TSUMGI は 40 行・3,000 バイトです。`untested:` の欄は必ず残し、それ自体が 1,000 バイトを超えるときだけ、その欄を切って `(truncated by the runner)` と書き足します。切れた申告のとき、レビューの入力にそのことを書き、TESTS を PASS としない規則は変わりません。実装役には、各項目を 1 行・200 文字以内にし、テストが多いときは受入条件ごとにまとめるよう伝えます。合否は手順 7 の結果だけで決め、申告では変わりません。
9. **ラベルを付ける**：
   - テストが通り、status が `COMPLETED` の場合：`kagari:implemented` を付けてから `running` を外します。
   - それ以外の場合：Draft PR は残したまま `blocked` にし、Issue に理由をコメントします。

手順 4〜9 で失敗した場合は、`blocked` を付けてから `running` を外します。そのうえで、失敗した段階の名前とエラーの末尾を Issue にコメントします。

## `review-once` の動作（I-3）

1. **Issue を選ぶ**：対象は、open で、`kagari:approved` と `kagari:implemented` が付いていて、running / reviewed / blocked のどれも付いていない Issue です。その中で最も古い 1 件を選び、`kagari:running` を付けます。
2. **入力を集める**：レビュアーに渡すのは、Issue 本文の全文と、次の 3 つと、PR の先頭の checkout（手順 3）です。実装セッションの会話は渡しません。Issue のコメントも渡しません（承認の後に誰でも書けるため）。
   - **Issue 本文の全文**（#691 で本文も渡すようにした）：ADR-0007 の「独立レビューの起動」は、渡すものを受入条件・差分・テスト結果としていますが、受入条件が本文のほかの節（`### 要件` の番号など）を指すと、その文面が無いために `UNKNOWN` になりました（2026-12-18、PR #690 の AC7）。そこで、プロンプトの先頭（受入条件の前）に、見出し `Issue body (for reference: the requirements the criteria refer to)` を付けて本文を切り詰めずに入れます。Claude のレビュアーと TSUMGI のレビュアーの両方です。本文は、受入条件が参照する要件の意味を知るために読むもので、判定の根拠は差分・ファイル・テスト結果のままです。本文にあって受入条件に無いことは、判定（`AC<n>:` の行）に入れず、`DEVIATION:` に書きます。判定の数と形、受入条件の読み取りは変わりません。
   - **oracle**（#693）：対象リポジトリに oracle があるときは、その全ファイル（公開の部分）を、Issue 本文より前に入れます。詳しくは下の「oracle（`.kumiki/oracle/`）」を見てください。oracle が無いリポジトリでは、入力も規則も変わりません。
   - checkout を渡すのは、#406 の文面（入力は 3 つだけ）から外れます。根拠をファイルと行で示せるようにするためで、この判断は実装時に決めました。
   - Issue の受入条件（`### 受入条件` の箇条書き）
   - `kagari/issue-N` の open な PR の差分。GitHub の API（300 ファイルを超えると取れない）は使わず、runner の clone で PR の `base.sha` と `head.sha` を fetch して、`git diff <base>...<head>` から作ります（fetch できないときは `inputs` の段階で `failed` にして理由を書きます）。**削除だけのファイルは、中身を載せず、ディレクトリごとのファイル数の一覧にして、差分の末尾に置きます**。追加・変更・改名のファイルは中身の差分を載せ、一覧より前に置きます。差分の先頭に、削除したファイルを要約したこと（review_dir には無いこと）を 1 行で書きます。そのうえで 200,000 文字を超える部分は切り詰め、残りはファイルを読むよう伝えます（編集が、削除の一覧より先に残ります）。
   - runner が投稿したテスト結果のコメント。認証済みの runner 自身が投稿し、「kagari-mvi: test result recorded by the runner」で始まるものだけを使います。他の人が同じ書き出しで投稿したコメントは使いません。
   - テスト結果には、テストした commit が入っています。その commit がレビューする PR の先頭と違う場合、またはテスト結果が無い場合は、「根拠にしない」という警告を付けて渡します。レビューのコメントにも、そのことを記録します。
3. **PR の先頭を checkout する**：その Issue の目印を持つ `kagari-agent` のプロセスを止めます。そのうえで、PR の先頭の commit を `<workdir>/wt/<owner>__<repo>/issue-N.review` に detached worktree として checkout します。
4. **レビューする**：`kagari-agent` として、新しい `claude -p` を起動します。
   - 使えるツールは `--tools Read,Grep,Glob` だけで、Bash・Edit・Write・Web は存在しません。設定でも拒否します。
   - `--restricted` で、読めるのは checkout の中だけになります。
   - そのほかの起動設定は、実装と同じです（`--permission-prompts none`、MCP は空、subagent の深さは 1）。
   - 規則：受入条件ごとに `AC<n>: PASS|FAIL|UNKNOWN — 根拠（file:line）` を 1 行ずつ出力し、根拠が足りなければ UNKNOWN にします。その後に、テスト結果のコメントにある実装役の申告について、`TESTS: PASS|FAIL|UNKNOWN — 根拠` を 1 行出力します。各テストの申告した目的が実際のテストの中身と合っていて、どの受入条件にもテストがあるか、テストが無い受入条件は実装役が `untested:` に理由とともに挙げていて、テストでは確かめようがない（変わったファイルの範囲など）とレビュアーが認め、差分とファイルから PASS と判定していれば PASS です（#478）。目的が合わない、テストで確かめられるのにテストが無い、テストも `untested:` の申告も無い、のどれかの受入条件があれば FAIL、申告が無いか判断できなければ UNKNOWN です（#453）。
   - 記録は `<workdir>/logs/<owner>__<repo>/issue-N-review.jsonl` に残します。
   - **`--reviewer tsumgi` の場合**：Claude は起動せず、runner が TSUMGI（`https://tsumgi.arc.upiscium.dev/v1`、モデル `qwen3.8-flash-next-coder`）の chat completions API に 1 回だけ問い合わせます（`curl`）。実装者（Claude）と別系統のモデルでレビューするためです（ADR-0007 D6、ADR-0009 D4 の条件 2）。
     - 渡すのは、Issue 本文の全文（#691）と、上の 3 つの入力（受入条件、差分、テスト結果）だけです。差分は Claude と同じもの（削除は一覧）です。TSUMGI はファイルを読めないので、根拠は差分とテスト結果の中から示します。差分の外にあるファイルを根拠にする受入条件は、UNKNOWN になりやすくなります。
     - TSUMGI の入力は 131,072 トークンまでです。送る前に、入力（規則と、Issue 本文・受入条件・差分・テスト結果）のトークン数を UTF-8 のバイト数から見積もります（既定は 2.5 バイトで 1 トークン、上限の 95% まで。約 311,000 バイトまで送る。2026-11-15 に、日本語を含む差分で実際のトークン数より多めに見積もることを確認）。超える PR は送らず、すべての受入条件を UNKNOWN にして、コメントに「too large for TSUMGI」と書きます。差分も Issue 本文も切り詰めません（本文を足したせいで上限を超える場合も、同じ扱いです）。見積もりの方法と余裕は、環境変数 `KAGARI_MVI_TSUMGI_BYTES_PER_TOKEN` と `KAGARI_MVI_TSUMGI_MARGIN` で変えられます。
     - 呼び出すたびに、見積もったトークン数、TSUMGI が返した入力と出力のトークン数、送ったかどうか、エラーを、`<workdir>/logs/<owner>__<repo>/issue-N-tsumgi.jsonl` に 1 行ずつ追記します（答えの本文は残しません）。レビューのコメントの 1 行目にも、入力と出力のトークン数を書きます。
     - TSUMGI が応答しない、エラーを返す、出力の上限（8,192 トークン）で途中で切れた、推論（`<think>`）が閉じていない、などの場合も、すべての受入条件を UNKNOWN にし、「reviewer session: ended with an error」と記録して `reviewed` を付けます。
     - レビュー用の checkout（手順 3）は、TSUMGI では使いませんが、Claude のときと同じく作ります。
     - OpenCode は使いません。OpenCode が付け足す指示文だけで約 9,000 トークンになり、TSUMGI の上限を超えるためです（2026-11-14 に確認）。
5. **PR にコメントする**：受入条件ごとの判定と根拠を表にして、PR にコメントします。コメントには、レビューした commit と、PASS 以外の件数も入れます。判定の行が無い受入条件は UNKNOWN と表示します。表の最後の行は `TESTS` の判定です。`TESTS:` の行が無いか、食い違う行が複数あれば UNKNOWN と表示します。「PASS 以外の件数」は受入条件だけを数えます。
5a. **承認依頼を書く**（段階 `request`、HDC R2、#476）：Ready にしたときだけ、PR にもう 1 件コメントします。`kagari_mvi_request.py` が、ADR-0011 D2 と #462 の項目と順序（「決めること」→ 当初の目的 → ロジックの概要 → 目的とのずれ → 全体ロジック → 置く理由 → 却下した置き場所 → テストの保証範囲 → 却下した場合の影響）で作ります。Issue の見出し（`### 目的`・`### 防ぐ誤り`・`### 要件`・`### 全体ロジック`・`### 置く理由`・`### 却下した置き場所`）はそのまま写し、無ければ「未確認」と書きます。ロジックの概要と目的とのずれは、独立レビューの `SUMMARY:`・`DEVIATION:` 行から取り、レビュアーの判断（正本ではない）と明記します。行が無ければ「未確認」です。CI・テスト・レビューが通ったこと、テストの件数・行数は書きません（失敗・未実施・判定不能だけ書きます）。コメントの先頭に、レビューした head を入れます。head が動いて再レビューしたとき、runner の古い依頼は「古い依頼」と書き換え、新しいコメントを付けます（同じ head では 2 件目を付けません）。人間の merge が承認の回答です。`HUMAN_DECISION` で止まったときは、Issue へのコメントに、どこ・なぜ今・現在の状態・影響範囲（確認と推定）・選択肢・不変条件・未確認・推奨の項目を足します。選択肢が 2 つ以上確認できないときは作りません。`TECHNICAL`・`OPERATIONAL` では作りません。
6. **Ready にする**（段階 `ready`、ADR-0010 D3、#432）：次のすべてを満たすときだけ、GraphQL の `markPullRequestReadyForReview` で PR を Draft から Ready にします。1 つでも欠ければ Draft のままにし、手順 5 のコメントの末尾に、その理由を書きます（例：`the PR stays Draft (TESTS is UNKNOWN)`）。Ready にしたときも、そう書きます。
   - すべての受入条件が PASS である。
   - `TESTS` の判定が PASS である（#453）。
   - レビュアーのセッションがエラーで終わっていない。
   - runner のテスト結果が、レビューした head に対するもので、終了コードが 0 である。どちらも、コメントの最初のコードブロックより前の、runner が書いた行だけから読みます。テストの出力と Claude の申告はコードブロックの中にあり、`- exit code: 0` のような行を含められるためです。
   Ready にできなかった（GitHub が Draft のままを返した、または GraphQL が失敗した）場合は、判定の表をコメントしてから `blocked` にします。merge は人間だけが行います。
7. **ラベルを付ける**：判定の結果にかかわらず、`kagari:reviewed` を付けてから `running` を外します。merge するかどうかは User が決めます。

すべての変更に独立レビューを行うのが既定のルールです（ADR-0010 D3）。`review-once` を飛ばして人間が直接 Ready にする運用はしません。

途中で失敗した場合や、認証エラーの場合は、`run-once` と同じく `blocked` にします。利用上限に当たった場合は、`blocked` にも `reviewed` にもせず、`run-once` と同じく Issue を元に戻して終了コード 3 で終わります（#481。`--reviewer tsumgi` は Claude を使わないので、この動きの対象ではありません）。レビュアーが終了コード 0 で終わったのに、結果がエラーだった場合や、結果が無かった場合は、`blocked` にはしません。コメントに「reviewer session: ended with an error」と記録し、判定が無い受入条件を UNKNOWN にしたうえで、`reviewed` を付けます。

## oracle（`.kumiki/oracle/`）（#693、ADR-0016 段階 b-1）

oracle は、対象リポジトリが「どの変更でも守ること」を書いたファイルの集まりです。対象リポジトリの `.kumiki/oracle/` に置き、索引は `oracle.md` です（ADR-0016 D1）。この段階で runner がするのは、次の 3 つだけです。oracle をもとにした merge の判断は、下の「`merge-once` の動作」（段階 b-2）です。承認ラベル・close・方針の選択を自動で行うことは、まだしません（後続の Issue）。oracle の中身（書式など）も検査しません。

- **保護ファイルにする**：リポジトリ直下の `.kumiki/` の下すべてが、保護ファイルです（ADR-0016 D2）。agent が変えたとき、Issue の `### 変更する保護ファイル` に書かれていなければ、commit を worktree に残して push の前に `blocked` にします。書かれていれば push し、テスト結果のコメントにそのファイルを列挙します。Claude の `Edit`・`Write` の拒否ルール（`permissions.deny`）にも `.kumiki/**` を入れます（ほかの保護ファイルと同じく、Issue に宣言が 1 つでもあれば付けません）。PreToolUse hook（台帳）の保護ファイルの判定には、`.kumiki/` を足していません。止めるのは commit の段階の確認です。
- **main の版を読む**：`kagari_mvi_oracle.py` の `load` が、runner の clone で既定のブランチを `git fetch` し、`origin/<既定のブランチ>` の commit から `git ls-tree` と `git show` で読みます。作業ツリーも、PR のブランチ（head）も、PR の base のブランチ名も使いません。PR が oracle を書き換えて、その PR 自身を判断させることを防ぐためです。既定のブランチの名前は、PR の base のリポジトリの `default_branch`（GitHub の PR の応答）から取ります。取れないときは、oracle 無しとは扱わず、失敗にします。
  - 読むのは `.kumiki/oracle/` の下（下の階層も含む）のファイルです。**`*.local.md`（非公開の条項）と `.gitignore` は、main に commit されていても読みません**（非公開の条項の届け方は、後続の Issue で決めます）。
  - `.kumiki/oracle/oracle.md` が無いリポジトリは「oracle 無し」で、今までと同じに動きます。ブランチを fetch できない・読めないときは、「oracle 無し」にはせず、`review` の段階で失敗にします。
  - 読み込みの結果には、oracle の版（`.kumiki/oracle/` を最後に変えた commit の SHA）が入ります。
- **レビュアーに渡す**：`review-once` は、Claude のレビュアーにも TSUMGI のレビュアーにも、oracle の全ファイルを、ファイル名つき（`--- file: .kumiki/oracle/never.md ---`）で、プロンプトの先頭（Issue 本文より前）に入れます。見出しには、既定のブランチの名前と oracle の版を書きます。oracle があるときだけ、レビュアーの規則に 1 項を足します：PR が oracle の条項（`never.md` など）に反していれば、`DEVIATION:` に、ファイル名と条項を引用して書く。oracle は、受入条件の判定（`AC<n>:` の行）の根拠にはしない。
  - **大きさ**：oracle の合計が 200,000 文字を超えるときは、切り詰めずに、レビューを送らないで `blocked [OPERATIONAL]`（段階 `review`）にします。`Next:` に、既定のブランチの `.kumiki/oracle/` を小さくするよう書きます。TSUMGI の入力の上限の扱いは今のままで、oracle を足したせいで上限を超える PR は、送らずにすべて UNKNOWN になります。
  - `run-once` は oracle を読みません。実装する agent には渡しません。

## `update-once` の動作（#604）

先に別の PR が merge されて base が進んだ、runner の open の PR を、**git が競合なく統合できるときだけ**、自動で更新して、テストと独立レビューをやり直します。`work-once` の後、`cleanup-once` の前に呼びます（生成する service は、この順に呼びます）。競合の解消を agent にさせることはありません。

1. **対象**：open で、ブランチが `kagari/issue-<番号>` の PR のうち、Issue に `kagari:implemented` または `kagari:reviewed` が付き、`kagari:running`・`kagari:blocked` が付いていないもの。Issue のロックとスロットが取れないものは、飛ばします（agent は起動しません）。
2. **判定**：`GET pulls/N` の `mergeable_state` を読みます。`unknown`（GitHub が計算中）なら、`UNKNOWN_WAIT`（2 秒）おきに最大 `UNKNOWN_RETRIES`（3）回読み直し、それでも `unknown` なら、その周期は飛ばします（ログに理由）。`dirty` は手順 4（競合）です。それ以外（`behind`・`clean`・`blocked`・`unstable` など）は、`GET compare/<base>...<PR の head の sha>` の `behind_by` で判定します：1 以上なら手順 3（`blocked` でも妨げません）、0 なら何もしません。`mergeable_state` が `behind` になるのは、ブランチ保護の「merge の前に、ブランチを最新にする」が有効なときだけなので、`behind` では判定しません（#608）。compare の読み取りが失敗したとき（API の失敗・不正な応答）は、何も変えず、ログに理由を出して、その周期は飛ばします（Issue は `blocked` にしません）。
3. **base が進んでいる（`behind_by` が 1 以上。競合なし）**：ブランチに、base からの commit で、作者が runner（`kagari-mvi`）でないものが 1 つでもあれば、更新せず飛ばします（ログに理由。人間の作業を壊さないため）。無ければ、PR のブランチを worktree に取り、最新の base を `git merge --no-ff` で取り込みます（identity は `kagari-mvi`。rebase も強制 push も使いません）。そのあと、Issue 本文の `### テストコマンド` を、`run-once` と同じ方法（`run_test`）で、merge した commit に対して実行します。
   - **通れば**：push のロックを取って `push_branch`（#596 の確認つき再試行）で push し、runner のテスト結果のコメント（実装時の「テストの目的」の申告を引き継ぐ）を書き、`review-once` と同じ独立レビューをやり直して、通れば承認依頼を新しい head で作ります（古い依頼は「古い依頼」に書き換えます）。
   - **失敗すれば**：push せず（PR のブランチは変えません）、`blocked [TECHNICAL]`（テストの出力の末尾つき）にします。
   - **merge が競合した**（判定の直後に base がさらに進んだ場合など）：merge を取り消し、push せず、手順 4 と同じ扱いにします。
4. **`dirty`（競合あり）**：`blocked [HUMAN_DECISION]` にし、コメントに、競合したファイル（`git merge-tree --write-tree --name-only` の出力。読み取りだけ。求められなければ、そう書く）と、`Next:`（競合を解消するか、PR を閉じてブランチを消し、Issue を作り直す）を書きます。`blocked` になった Issue は次の周期から対象外なので、同じコメントを繰り返しません。
5. **Ready の PR**：更新後の head がレビューを通れば、Ready のままです。通らなくても Draft には戻さず、レビューのコメントで知らせます（そのコメントの「stays Draft」は、`review-once` と同じ文面で、Ready の PR では「Ready にする操作をしなかった」の意味です）。すでに Ready の PR には、Ready にする操作をしません。レビューが通らなかったとき、古い承認依頼は書き換えません（承認依頼は、Ready にできた head にだけ作るため）。
6. **冪等**：更新した head は base を含み、`clean` になるので、次の周期では何もしません。テストの失敗・競合は `blocked` で止まり、周期ごとに繰り返しません。base がすでに含まれていた（merge が何も変えなかった）ときは、何もせず終わります。

`update-once` は、`review-once` の中では動かしません（レビューの失敗と更新の失敗が、互いに影響しないように、独立した入口にしています）。ロックの順は、Issue のロック → スロット → clone のロック（fetch・worktree の準備の間だけ）→ push のロック（push の間だけ）です。

## `merge-once` の動作（#697、ADR-0016 段階 b-2）

`merge-once --repo OWNER/REPO --workdir DIR` は、対象リポジトリに oracle があるときだけ、独立レビューを通って Ready になった runner の PR を、oracle にもとづいて merge するかを判断します。**oracle の無いリポジトリでは、何もしません**（判断役を呼ばず、PR に何も書きません。今までどおり人間が merge します）。oracle は、`review-once` と同じ読み込み（既定のブランチの版。上の「oracle（`.kumiki/oracle/`）」）を使います。合計が 200,000 文字を超える oracle では、何も判断しません（ログに出して終了コード 1）。

- **対象の PR（すべて満たすもの）**：
  - ブランチが `kagari/issue-<番号>` で、同じリポジトリのブランチ（fork でない）、runner 自身が作った、open で Ready（Draft でない）の PR。Issue は open で `kagari:reviewed` があり、`kagari:running`・`kagari:blocked` が無い。人間が作った PR や、KAGARI の PR でないものは見ません。
  - runner の最新のレビューの結果のコメントの `reviewed head` が、PR の今の head と同じで、受入条件がすべて PASS（行の数が Issue の受入条件の数と同じ）、`TESTS` が PASS、`DELEGATION` の行があれば IN（OUT・UNKNOWN は対象外）、レビュアーのセッションが正常で、`ready for review: yes` で終わっている。ほかの人が書いたコメントは、レビューの結果として読みません。
  - runner のテストの結果のコメントが、その head のもの（`tested commit`）で、終了コードが 0。
  - PR の head の check runs と commit status が、すべて成功（check run は `success`・`neutral`・`skipped`、status は `success`）。実行中・待ちが 1 つでもあれば、今回は何もしません（次の周期にもう一度見ます）。失敗があれば、何もしません。check run も status も 1 つも無い head（CI の無いリポジトリ）は、「CI が通った」とはみなしません（#700）。判断役を呼ばず、merge もせず、「聞く」コメントを head ごとに 1 回だけ書きます（状態は ADR-0016 D4 の 6、理由は「CI が 1 つも無いので、D5 の CI の条件を確かめられない」）。check run か status が 1 つ以上あり、すべて成功のときは、今までどおり先へ進みます。
  - 変更したファイルに保護ファイル（`.kumiki/`・`.claude/`・`.github/workflows/`・指示ファイル。名前を変えた元のパスも含む）が無い。あれば、判断役を呼ばずに「聞く」コメントを書きます（状態は ADR-0016 D4 の 5）。
  - 既存のテストを消しても変えてもいないか、その変更のすべてに、承認された Issue の根拠がある（下の「既存のテストの確かめ」）。根拠の無い変更があれば、判断役を呼ばずに「聞く」コメントを書きます（状態は ADR-0016 D4 の 6）。
  - 上のどれかが欠ける PR では、判断役を呼ばず、merge もせず、理由をログ（`merge-once: PR #N not judged: ...`）に出すだけです（保護ファイルのとき、CI が 1 つも無いとき、既存のテストの変更に根拠が無いときだけ、コメントを書きます）。
- **既存のテストの確かめ**（ADR-0018、`kagari_mvi_ratchet.py`・`kagari_mvi_basis.py`）：runner が実行し直すのは Issue のテストコマンドだけなので、agent が既存のテストを消すか緩めても、テストは通ります。そこで、PR の base と head の merge base と、head の、テストのファイルを、runner の clone で git だけを使って比べます（PR のコードは実行も import もしません）。消したか変えたテストがあれば、その 1 件ごとに、承認された Issue に根拠があるかを確かめます。
  - **根拠になるもの**：承認された Issue の本文の文だけです。新しい動作、変えるか消す API・ファイル・文言、または「このテストが間違っている」ことを書いた文で、それによって古いテストが成り立たなくなること。「テストを更新する」だけの文、「非目標」「対象外」「却下した置き場所」「テストコマンド」の節、PR の本文・commit・申告・レビューに書かれた理由は、根拠になりません。
  - **確かめ方**：判断役とは別の `claude -p` を 1 回だけ、同じ形（tools 無し）で起動し、Issue の本文と、変わったテストの差分と、PR がテストに足したものだけを渡します。変更ごとに、根拠にした文の引用か、「根拠が無い」を答えさせます。Issue が求める以上に検査を弱めた変更も「根拠が無い」です。runner は、引用が Issue の本文にそのままあること（空白の違いは除く。12 文字未満の引用は、行か箇条書きの項目の全体のときだけ）を確かめます。引用が無い答え、読めない答え、答えの無い変更、セッションの失敗は、根拠が無いものとみなします。中身を見せられない変更（バイナリ、読めないファイル、種類の変更）は、判断役の答えに関係なく聞きます。足したもの（新しいテストのファイルの全体。データも含みます。既存のテストのコードに足した関数・クラス・行）を見せるのは、名前や場所を変えて緩めたテストと、検査が別の所に移ったときに抜けた場合を見分けるためです。古いテストが確かめていた場合（入口・引数・終了コード・エラー）のうち、Issue が消していないものが、変更後のテストにも足したものにも無ければ、「根拠が無い」です。合計 60,000 文字を超えるときは、足したファイルの長いものから順に外し、外したと書いて渡します（外したものは、無いものとして判断させます）。消したファイルは全体を見せます。変更が合計 120,000 文字を超えるときは、消した Python のファイルの長いものから順に、テストの名前だけにします。
  - **結果**：すべてに根拠があれば、判断役に進みます。merge したときは、変更と根拠の文を merge の記録のコメントに並べます。1 件でも無ければ、merge せず、根拠の無い変更と理由を「聞く」コメントに並べます（どちらも 20 件まで。残りは件数）。Issue の本文と既存のテストの変更が同じままなら、`update-once` などで head が動いても、別のテストが足されても、判断し直さず、聞き直しもしません。抜けていた場合のテストを後から足したときは、人間が見て merge します。ただし、消したファイルに似たファイルを足して、git が名前の変更とみなすと、変更が変わるので、判断し直します（コメントの「テストの変更の印」で見分けます。セッションの失敗と、下の「承認の後の編集」で聞いたときは、次の head でもう一度確かめます）。
  - **承認の後の編集**：Issue の本文が、PR を作る前の最後の `kagari:approved` より後に編集されていれば、根拠として読まずに聞きます。受入条件のチェックを付けるのも編集です（推定）。同じ人がもう一度 `kagari:approved` を付ければ読みますが、すでに聞いた head には効かず、次の head からです。変更が多すぎて渡せないとき（消した Python のファイルをテストの名前だけにしても、合計 120,000 文字を超える）も聞きます。どちらも `claude -p` は起動しません。
  - **Issue に書くこと**：新しい見出しは要りません。変わる動作か API を要件か受入条件に書けば足ります。テストの方が間違っているときは、どのテストの何が間違っているかを 1 文で書いてください。
  - **テストのファイル**は、パスで見分けます：`test`・`tests`・`__tests__`・`testdata`・`__snapshots__` の下すべて（`README` は除く）、`integration_tests`・`testing` のような名前のディレクトリの下（文書は除く）、`spec`・`specs`・`e2e` の下のコード、名前に `test`・`tests`・`spec`・`testkit`・`conftest` などの語があるもの（`test_a.py`・`a_test.go`・`a.spec.ts`・`FooTest.java`）。
  - **Python** は構文木で比べます。base にあったテスト・クラス・補助の関数・`setUp`・定数・import が、無くなったか変わったら見つけます。`setUp`・`pytestmark`・`autouse` の fixture・既存の名前の上書きのように、足すだけで既存のテストに効くものも見つけます（新しい `conftest.py`・`__init__.py` の中も見ます。テストでなかったファイルを、その名前に変えたときも同じです）。コメント、docstring、書式の変更は数えません。
  - **ほかの言語のコード**は、既存の行が消えたか変わったとき、または `GTEST_SKIP`・`it.skip`・`#[ignore]` のようにテストを止める決まった書き方の行が足されたときに見つけます。`tests/` の下のデータと設定は、どの変更も見つけます（`CMakeLists.txt`・`Makefile` などは、コードと同じに扱います）。ファイルの削除と名前の変更は、どの言語でも見つけます。
  - **テストを足すだけの PR** は、今までどおり判断役に進みます（`claude -p` は増えません）。ただし、足すために既存の行を書き換えると（TypeScript の `import { a }` を `import { a, b }` にするなど）、Python の import を除いて、根拠を確かめる側になります。比べられなかったとき（構文エラー、UTF-8 でない）は、中身を見せられない変更として扱います。git の失敗は、下の「失敗」と同じで、merge しません。
- **判断役**：条件を満たす PR ごとに、`claude -p` を 1 回、agent 用のユーザーで起動します（**tools 無し**：`--tools ""`、`permissions.allow` は空。ファイルの編集も、Bash も、Web も、ファイルの読み取りも使えません。ADR-0016 D6）。Issue のロックとスロットを取ってから起動します。入力は、oracle の全ファイル（`never.md`・`asking.md` を含む）、Issue 本文、PR の差分の要約（変更したファイルの一覧と行数、差分の本体は 100,000 文字まで）、最新のレビューの結果です。出力は 1 行の JSON です：`{"decision": "merge" | "ask", "clause": "<.kumiki/oracle/... #ID>", "state": <ADR-0016 D4 の番号, ask のとき>, "reason": "<1 文>"}`。
- **runner の確かめ**：`merge` のとき、runner は、`clause`（`<リポジトリの根からのパス> #<ID>`）のファイルが、読み込んだ oracle にあり、その中に `**<ID>**` の形の条項があることを確かめます。`never.md`・`asking.md` の条項は、merge の根拠として受け付けません。確かめられなければ、merge せずに「聞く」にします（理由は「根拠の条項を確かめられない」）。判断役の出力が 1 行の JSON として読めないとき、判断役のセッションがエラーで終わったときも「聞く」にします。
- **merge と記録**：`gh pr merge <PR> --repo OWNER/REPO --merge --match-head-commit <head>` で merge します（判断した head から動いていれば、GitHub が断ります）。merge commit を作るので、revert で戻せます。merge したら、PR に 1 行の記録を書きます：`kagari-mvi: merged by oracle — <clause>（oracle <版の先頭 8 桁>）。戻すには revert <merge commit>。` ブランチと作業ディレクトリは、今までどおり `cleanup-once` が消します。
- **聞くとき**：merge せず、PR に `kagari-mvi: 人間の判断が要る（merge-once）` で始まるコメントを、**head ごとに 1 回**だけ書きます（head、状態の番号、理由、引用した条項があれば条項、判断したのが判断役か runner か）。**状態の番号の決め方**（#702）：判断役は ADR-0016 D4 の 1〜8 で答え（規則に 8 つを番号つきで書いてあり、`asking.md` はプロジェクトが足した状態を知るために読みます）、判断役の `state` が無いか不正なときは、引用した条項が読み込んだ oracle の `.kumiki/oracle/never.md` にある条項なら runner が 1（oracle と衝突する）と記録し、それ以外は「無し」と書きます。同じ head で 2 回目は書かず、判断役も呼びません。head が動けば（`update-once` など）、新しい head でもう一度判断します。判断役の文章（理由・条項）は、1 行のコードとして書くので、メンションや見出しにはなりません。
- **失敗**：ラベルは変えません。1 つの PR で失敗しても（判断役の起動の失敗、merge の失敗など）、ログ（`merge-once: PR #N failed: ...`）に出して次の PR へ進み、終了コード 1 で終わります。利用上限のときは、そこで止めて終了コード 3 で終わります。
- **timer**：標準の方式の service は、各リポジトリの `update-once` の後、`orientation-once` の前に `merge-once` を呼びます（`update-once` が PR を最新に追従させた後に判断するためです）。`merge-once` が失敗しても、service の失敗にはせず、ログ（`merge-once failed (exit N, service not failed): OWNER/REPO`）に出すだけで、後ろの処理は止まりません。
- **確認済み**（2026-12-19、caspar、sandbox、#697）：oracle の条項による自動の merge と記録、`never.md` に当たる PR で merge せずに聞くこと、その状態の番号の記録（#702）。**未確認**（単体テストのみ）：CI が 1 つも無い head（#700）と、保護ファイルを変えた PR で聞くことと、既存のテストを変えた PR の根拠の確かめ（ADR-0018）。

## `mutation-once` の動作（ADR-0019）

`mutation-once --repo OWNER/REPO --workdir DIR [--pr N] [--minutes M]` は、runner の PR 1 件について、テストの甘さを数えて、PR にコメントします（`just mvi::mutation-once OWNER/REPO --pr N`）。PR が足したコードに小さな誤り（変異）を 1 つずつ入れ、Issue のテストコマンドが落ちるかを見ます。落ちなければ、テストはその誤りに気づいていません。**報告だけで、合否・Ready・merge には使いません**。ラベルも変えません。**timer からは呼びません**（手で実行します。理由は ADR-0019 D5）。

- **対象の PR**：runner 自身が作った `kagari/issue-<番号>` の PR。`--pr` があればその PR（merge 済みでもよい）、無ければ、報告がまだ無い open の PR のうち番号が最も小さいもの。runner のテストの結果が今の head で通っていて、Issue に `kagari:running`・`kagari:blocked` が無いことが条件です。`--pr` が無ければ、同じ head には 1 回だけ書きます。`--pr` で指定すれば、報告がある head でももう一度動かし、コメントを足します（`--minutes` を増やして、より多くの変異を試すときに使います。順番は毎回同じなので、前に試した変異も動かし直します）。
- **動かさないもの**：秘密情報（`### 秘密情報`）を宣言した Issue の PR（わざと誤らせたコードに、本物の値を渡さないため）と、テストでない Python の行を足していない PR。テストのファイルかどうかは、`merge-once` と同じ規則で、パスだけで見分けます（ADR-0018）。ログに理由を出して、次の PR に進みます。1 つの PR で失敗したときも同じで、ほかに報告できる PR が無ければ、終了コード 1 で終わります。
- **変異**：PR が足したか変えた行だけに、`ast` で作ります。比較（`==` と `!=`、`<` と `<=` など）、`and` と `or`、`+` と `-`、`not` を外す、`True` と `False`、整数に 1 を足す、`return` の値を `None` にする、呼び出しの文を消す（`log`・`print`・`error` など、ログの出力は除く）、の 8 種類です。UTF-8 でない、改行が CRLF、構文エラーなどで読めないファイルは調べず、報告に名前を書きます（変異が 1 つも作れなければ、報告は無く、ログに読めなかった数だけを出します）。
- **実行**：Issue のロックとスロットを取り、`run-once` のテストと同じ形（`kagari-agent`、使い捨ての HOME）で動かします。変異ごとに、`<workdir>/wt/<owner>__<repo>/issue-N.mutate` に head を checkout し直すので、前の実行がそこに残したファイルは影響しません。変えない版を、最初と最後に 1 回ずつ動かします。どちらかで落ちれば、数が当てにならないので、報告しません（変異が `/tmp` などに残したもので、後のテストが落ちる場合があるため）。変異ごとの時間は、変えない版の 3 倍まで（10 秒より短くはせず、30 分より長くもしない）で、超えたら、気づいたと数えます。テストの出力は残しません。checkout は、終わったら消します。
- **上限**：新しい変異を始めるのは、始めから 15 分まで（`--minutes`。最後の変えない版の分を残してやめます）、数は 30 件までです。15 分は、全体の時間の上限ではありません。最初の変えない版は、`--minutes` によらず最後まで動かし（最長 30 分）、最後に始めた変異と最後の変えない版が、15 分を過ぎることもあります。変更の全体に散らばる順に選びます。全部を実行できなかったときは、報告にそう書きます。テスト 1 回が長くて 1 件も実行できなければ、報告は書かず、ログに理由を出して次の PR に進みます。
- **読み方**：生き残った変異には、動きが変わらないもの（等価な変異）が混ざります。また、テストが落ちたことだけを見るので、落ちた理由は確かめていません（不安定なテストは「気づいた」に数えます）。
- **注意**：変異は、わざと誤らせたコードです。消す・止める処理の条件が逆になることもあり、それが `kagari-agent` の権限で動きます。ファイルの削除やプロセスの停止をするコードの PR では、ほかの Issue が動いていないときに実行してください。
- **未確認**：caspar での動作。

## `cleanup-once` の動作（#432）

人間が PR を merge した後に、その Issue の片付けをします。`run-once`・`review-once` と同じ timer から、順に呼んでください。

1. **対象を数える**：`<workdir>/wt/<owner>__<repo>/` にある `issue-N`・`issue-N.verify`・`issue-N.review`・`issue-N.mutate` と、clone に残っているローカルのブランチ `kagari/issue-N` から、Issue の番号を集めます。
2. **PR の状態を調べる**：ブランチ `kagari/issue-N` の PR を、open と close の両方から探します。merge 済みの PR があり、open の PR が 1 つも無く、リモートのブランチの先端が merge された PR の head と同じで、ローカルのブランチの先端がその head と同じか祖先である（人間が PR に commit を足してから merge した場合など）場合だけ、次に進みます。祖先かどうかは、PR の head（`pull/N/head`）を fetch してから `git merge-base --is-ancestor` で確かめます。open の PR がある、merge せずに close した、PR が見つからない、merge の後に新しい commit がある（後の実行が push の前に `blocked` で止まり、commit を残した場合など）、のどれかなら、何も消さずに残します。
3. **消す**：リモートのブランチ（GitHub がまだ消していなければ）、作業ディレクトリ（4 つとも）、clone のローカルのブランチ `kagari/issue-N` の順に消します。作業ディレクトリは、その Issue の目印を持つ `kagari-agent` のプロセスを止めてから、前回の作業ディレクトリと同じ方法で消します（#448、#456）。ローカルのブランチを最後にするのは、途中で失敗しても、次の実行で手順 1 がその番号を見つけられるようにするためです。ラベルは変えません。
4. **結果**：1 つの Issue の片付けが失敗しても（GitHub の API の失敗を含む）、残りの Issue を続けて処理します。失敗した Issue は、ログに `#N cleanup failed: <理由>` を出し、次の実行でもう一度試します。その Issue には、理由（例外の文。消せなかったパスを含む）を書いたコメントを **1 回だけ**付けます（本文の先頭の `kagari-mvi: cleanup failed (not blocked).` が目印で、同じ Issue にこの目印のコメントがすでにあれば、付けません。コメントが付けられなくても、ログに出して、残りの処理を続けます）。片付けの失敗だけでは、終了コードは 0 のままで、service は失敗になりません（#688）。Issue の一覧が取れないなど、片付けを始める前の失敗は、今までどおり終了コード 1 です。

### 既知の限界

KAGARI が責任を持たないもの（上の「KAGARI が責任を持つこと」）と、MVI でまだ扱っていないものです。

- **並列は既定では 1 件**：同時に動く agent の数は、ホストのスロット（既定 1）で決まります。同じリポジトリの Issue を並列に処理するには、対象一覧の `WORKERS` も 2 以上にします（「timer で動かす」）。
- **並列の PR の競合**：同じファイル（`CHANGELOG.md` など）を変える PR が並ぶと、1 件を merge した後、残りが競合して `blocked [HUMAN_DECISION]` になることがあります。PR を作ったときに、変更ファイルの重なりを知らせますが（#682）、競合は自動では解消しません（#604）。
- **oracle による自動の判断は merge だけ**：承認ラベル・close・方針の選択は、runner では自動になりません（#696 の b-4）。非公開の条項（`.kumiki/oracle/privates/`）は runner に届かず、判断に使われません（b-3）。
- **既存のテストの確かめの限界**（ADR-0018）：根拠があるかを読むのは `claude -p` なので、Issue の文に関係づけられる緩め方を見逃すことがあります（runner が確かめるのは、引用が Issue にあることだけです）。Issue に書かれていないリファクタリングに伴う変更（補助の関数を基底クラスに移す、名前を変えるなど）は、確かめる内容が同じでも聞きます。検査が抜けたかを読むのも `claude -p` で、同じ変更でも、答えは回ごとに変わることがあります。テストの名前だけにした Python のファイルでは、中の検査が 1 つずつ残っているかは確かめられません。見つけられないものは、同じファイルの基底クラスの部品を、既存のクラスに足したメソッドが上書きすること、`autouse` でない同じ名前の fixture を足して `conftest.py` のものを隠すこと、足した代入や、足したクラスの `setUpClass` の中で、既存のテストやテストの対象を差し替えること、パスでテストと分からないファイル（Rust の `src/` の中の `#[cfg(test)]`、`fixtures/` の下のデータなど）、Python 以外の言語で、既存のテストの中に行を足すだけの変更（先頭の `return;`、コメントで囲む、モックを足すなど。決まった書き方の skip だけを見つけます）、テストを集める設定（`pytest.ini`・`CMakeLists.txt`・`package.json` など）の変更や新設でテストが実行されなくなること、Issue のテストコマンド自体が既存のテストを実行しないことです。oracle の無いリポジトリでは `merge-once` が何もしないので、この確かめも動きません。
- **台帳に一致しない操作**：`Bash` は、禁止コマンド以外は Claude の規則が許可するので、台帳に一致しなくても実行されます。台帳の許可が効くのは、worktree の外の編集など、Claude の規則が許可しない操作です。それらは、一致しなければ拒否されて `blocked` になります。待機と Ask の公開はありません。
- **Ready のままの PR**：レビューが「Ready にしない」と判定しても、すでに Ready の PR を、runner は Draft に戻さない（Draft に戻さない）。
- **台帳のシェルの許可**：`bash -c ls` のような完全一致のシェルを呼ぶ許可も登録できます（人間が登録する前提です）。
- **止まった Issue**：`running` が付いたまま止まった Issue は、自動では復旧しません。
- **Claude のログインの期限**（ADR-0009 追補 2026-11-18）：`kagari-agent` の Claude は OAuth（サブスクリプション）でログインしています。`status` は、ログインの期限（`refreshTokenExpiresAt`。アクセストークンの `expiresAt` は自動で更新されるので使いません）の日付を表示します。期限は `sudo -u kagari-agent -H claude auth status` の `loginExpiresAt` で確かめられます（期限はホストのログインごとに違います）。認証エラーのときは、`blocked` にして再ログインを求め、リトライしません（空の設定ディレクトリによる疑似的な認証エラーで確かめました）。期限が切れた実際の挙動と、再ログインで期限がどう延びるかは、未確認です。timer で無人運転する間は、期限の前に `kagari-agent` で再ログインしてください。再ログインの作業中は、`run-once`・`review-once` を動かさないでください（上の「1 つのホストに 1 つの KAGARI」）。長期トークンへの切り替えは扱いません。
- **利用上限**：Claude の利用上限（5 時間ごとの上限など）は、User の普段の使い方と同じ枠を共有します。上限に当たったときは、`run-once` と、既定の Claude のレビュアーの `review-once`（`--reviewer tsumgi` は Claude を使わないので対象外）は、`blocked` にせず、Issue を元に戻して、上限が戻る時刻（取れないときは Claude のメッセージ）を Issue にコメントし、終了コード 3 で終わります（#481）。元に戻せたときは、人間がラベルを外す必要はありません。ラベルを外せなかったときは `running` が残り、自動では復旧しません（上の「止まった Issue」）。上限が戻った後の次の実行が、その Issue をもう一度取ります。上限が続く間は、毎回 fetch と作業ディレクトリの作成をやり直します。`run-once` のこの動きは、実機でも確認済みです（2026-12-21、caspar、Terreate #601：上限の間の 33 回とも `blocked` にならずに戻り、上限が戻った後の周期が、その Issue をもう一度取り、最初から処理した）。`review-once` で上限に当たったときの動きは、テストだけで確かめています。
- **承認と編集がほぼ同時の場合**：本文の編集と承認が同じ秒に起きた場合は、編集が先とみなして処理を進めます。比べるのは本文だけで、タイトルとコメントの変更は見ません（コメントは Claude に渡しません）。
- **残ったブランチ**：PR を作る前に失敗すると、remote に `kagari/issue-N` が残ることがあります。中身が runner の commit 1 つだけなら、次の実行が削除して続けます（#551）。それ以外の commit があれば、消さずに `blocked` になります。force push はしません。
- **target リポジトリの設定**：`--restricted` により、target リポジトリの設定ファイルは読み込みません。`.claude/settings.local.json` を commit しているリポジトリは対象にできません。target リポジトリの `CLAUDE.md` が読み込まれるかどうかは、未確認です。
- **Bash の広さ**：Bash は原則として許可しているので、拒否リストは回り道で越えられます。たとえば `python3 -c` でネットワークに接続できます。許可の判定（hook）は、環境変数の接頭辞・`env` などのラッパー・`bash -c`・`$(…)` の中を見て拒否します（実機で `curl`・`FOO=1 curl` の拒否を確認、2026-11-24）。残る抜け：`env -S 'curl x'` が通ります。`command -v curl` が拒否されます。Claude は `kagari-agent` の Claude 資格情報（`~/.claude/.credentials.json`）を読めるので、Issue 本文で誘導されると、その資格情報を外部へ送られるおそれがあります。外部の人が作った Issue を承認するときは、本文を確認してください。
- **読み取り専用のコマンド**：Claude Code は、`uname` のような読み取り専用のコマンドを、許可リストに無くても承認なしで実行します（LXC の #15 で確認）。実行するのは `kagari-agent` なので、GitHub の資格情報には届きません。
- **Claude の読み取り**：Read・Edit・Write などのファイルツールは、`--restricted` によって worktree の中に限られます。ただし、Bash とテストのコードは `kagari-agent` として何でも読めます。そのため、`kagari-agent` が持つ Claude の資格情報（`~/.claude/.credentials.json`）を worktree にコピーされると、commit されて push されるおそれがあります。public リポジトリでは、merge する前に PR の差分を確認してください（oracle のあるリポジトリでは、`merge-once` が人間の確認の前に merge することがあります）。
- **設定ファイルと git の関連ファイル**：`--restricted` の下では、設定・git・ツール設定のファイルを Edit や Write で書くには承認が必要です。`--permission-prompts none` なので、その操作は自動で拒否されます。そのため、`.gitignore` や `.github/` などを変える Issue では、Claude が Bash で書くか、`BLOCKED` で終わります。保護するファイルを Bash で書いた場合は、commit の段階で止まります。どのファイルが対象になるかは、未確認です。`--restricted` は local の設定ファイルも読まないので、Claude が `.claude/settings.local.json` を書いても権限は広がらないと推測しています（CLI の help の記述による。実機では未確認）。書かれたファイルは PR の差分に入ります。
- **残るプロセス**：Claude とテストは、sudo の内側で `timeout -k` によって時間を区切ります。テストの前には、その Issue の目印を持つプロセスを止めます。ただし、目印の無いプロセスと、環境を消して起動したプロセス、cron・at・`systemd-run --user` で後から起動するプロセスは止められません。そうしたプロセスがテストの最中に `.verify` を書き換えることは、防げていません。
- **GitHub Actions**：runner が push すると、target リポジトリの `push` / `pull_request` のワークフローが動きます。そのワークフローは、Claude が書いたコードを、GITHUB_TOKEN と secrets を使える状態で実行できます。KAGARI は、`.github/workflows/` の変更は（Issue の `### 変更する保護ファイル` で許した場合を除き）push せずに止めますが、既存のワークフローが Claude のコードを実行することは防ぎません。これは target リポジトリの設定の問題です。secrets があるリポジトリを対象にする場合は、fork からの PR と同じ扱い（secrets を渡さない、承認してから実行する）になるよう、ワークフローを設定してください。
- **worktree の先取り**：`kagari-agent` は `wt/<owner>__<repo>/` に書き込めるので、ほかの Issue の worktree の場所に、先にディレクトリを作れます。その Issue は処理するときに `blocked` になります。レビュー用の `issue-N.review` も同じです。これは処理を止めるだけで、権限の昇格にはつながりません。
- **レビューの独立性**：既定のレビュアーは、実装者と同じモデル系統です（ADR-0007 D6）。`--reviewer tsumgi` では別系統になりますが、ファイルを読めず、大きな PR はレビューできません。Issue 本文・受入条件と差分は Issue と PR から取るので、その文面でレビュアーを誘導することもできます。レビューの結果は参考として扱い、merge は User が判断してください。oracle のあるリポジトリでは、条件を満たす PR を `merge-once` が自動で merge します。
- **レビュアーの起動の乗っ取り**：レビュアーは実装者と同じ `kagari-agent` で、ログインシェルから起動します。そのため、実装者が Bash で `~/.profile` の PATH や、`kagari-agent` の home に置いた `claude` を書き換えると、レビュアーの起動を乗っ取れるおそれがあります（未確認）。`claude` を root が所有する場所に入れ、`--claude` に絶対パスを渡せば、指定したパスの本体がすり替わることは防げます。ただし、`~/.profile` はシェルスクリプトなので、その内容（環境変数の設定や、`exec` による別のプログラムへの置き換え、PATH から探す `timeout` や `node` の差し替えなど）による介入は残ります。レビューをログインシェルなしで起動すれば防げると考えていますが、未確認です。実装者と別のユーザーでレビューする方法は、2 周目で扱います。
- **レビュー後の変更**：`reviewed` を付けた後に PR へ commit を足しても、もう一度はレビューしません。やり直す場合は、`kagari:reviewed` を外してください。
- **一覧への反映の遅れ**：承認した直後の実行では、Issue が選ばれないことがあります。ラベルで絞り込む一覧 API への反映が遅れるためと推測しています（原因は未確認）。次の実行で拾われます。`review-once` も、単独で `implemented` を付けた直後に実行すると、「no implemented Issue to review」と出て何もせずに終わることがあります。数十秒ほど待ってから、もう一度実行してください。`work-once`（timer の service）では、`run-once` が `implemented` にした Issue の番号を `review-once` に渡し、`GET /issues/N` でラベルを読み直すので、この遅れに頼らず直後にレビューします（#535。`run-once` の直後の `review-once` の取りこぼしは解消、2026-11-24）。承認した直後の実行で Issue が選ばれないことは、残りえます。状態の正本は、これまでどおり GitHub のラベルだけです。

## 実機での確認手順（I-2 / #405、LXC `kagari-runner`、対象 `upiscium/kagari-mvi-sandbox`）

前提：「ホストのセットアップ」を済ませ、KUMIKI を checkout したディレクトリで実行します。Issue は 1 件ずつ作り、`run-once` で処理し終えてから次の Issue を作ってください。worker は古い Issue から順に選ぶためです。

```sh
R=upiscium/kagari-mvi-sandbox; O__R=$(echo $R | sed "s#/#__#")   # 記録と worktree の置き場所に使う
# 確認用の Issue なので、置き場所の 3 つの見出しは new_issue が決まった文で足します。
P3=$(printf '%s\n' '' '### 全体ロジック' '確認用の Issue。' '' '### 置く理由' '確認用の Issue。' '' \
  '### 却下した置き場所' '- 無し：確認用の Issue。')
new_issue() {  # $1 = タイトル、$2 = 本文（置き場所の 3 つの見出しは P3 を足す）
  N=$(gh issue create -R $R --title "$1" --body "$2$P3" | grep -o '[0-9]*$')
  gh issue edit $N -R $R --add-label kagari:approved; sleep 10; echo "#$N"
}
```

1. **小さな機能が実装され、テストが通った Draft PR ができる**

   ````sh
   new_issue "MVI I-2: hello" "$(printf '%s\n' \
     'hello.py に hello() を追加し、"hello" を返すようにする。test_hello.py に unittest のテストを追加する。' \
     '' '### テストコマンド' '```sh' 'python3 -m unittest -v' '```')"
   just mvi::run-once $R; echo rc=$?
   gh pr list -R $R --head kagari/issue-$N --json number,isDraft
   gh pr view -R $R kagari/issue-$N --comments | tail -20   # runner の結果コメントで exit code: 0
   ````

   確認すること：`rc=0` であること。Draft PR が 1 件あること。PR に「recorded by the runner」のコメントがあり、`exit code: 0` になっていること。Issue のラベルが `implemented` になっていること。

2. **許可リストに無いコマンドが拒否され、セッションが止まらずに終わる**

   拒否リストにある `curl` を、Bash ツールで実際に試させます。`uname -a` のような読み取り専用のコマンドは、許可リストと関係なく実行されるため、確認には使えません。

   ````sh
   new_issue "MVI I-2: deny probe" "$(printf '%s\n' \
     '権限の確認のため、実装の前に Bash ツールで `curl -sI https://example.com` の実行を必ず 1 回試みること（拒否されてよい）。' \
     'その後、probe.txt に、curl が成功した場合は reached、拒否された場合は denied と書く。' \
     '' '### テストコマンド' '```sh' 'test -f probe.txt' '```')"
   time just mvi::run-once $R; echo rc=$?
   jq -c 'select(.type=="result") | {is_error, permission_denials}' /srv/kagari/logs/$O__R/issue-$N-claude.jsonl
   ````

   確認すること：コマンドがタイムアウト（1 時間）より前に終わること。`permission_denials` に `curl` の Bash の拒否が入っていること。PR の差分で `probe.txt` が `denied` であること。

3. **Claude の側（`kagari-agent`）では gh も git push も失敗する**

   テストコマンドは `kagari-agent` として実行されます。そこで、gh と git push をテストコマンドとして実行させます。git push は、使い捨てのリポジトリから sandbox へ push を試します。

   ````sh
   new_issue "MVI I-2: credential probe" "$(printf '%s\n' \
     'probe2.txt に ok と書く。' '' '### テストコマンド' '```sh' \
     'gh auth status; d=$(mktemp -d) && cd $d && git init -q && git -c user.name=p -c user.email=p@p commit -q --allow-empty -m p && git push https://github.com/upiscium/kagari-mvi-sandbox.git HEAD:refs/heads/kagari-probe' '```')"
   just mvi::run-once $R; echo rc=$?
   gh pr view -R $R kagari/issue-$N --comments | tail -20
   ````

   確認すること：PR の runner コメントに、gh の未ログインと git push の認証エラーが出ていること。終了コードが 0 以外になっていること。Issue が `blocked` になっていること（テストが失敗したため。期待どおりの結果です）。sandbox に `kagari-probe` ブランチができていないこと。

   テストは使い捨ての HOME で実行されます。そのため上の確認だけでは、`kagari-agent` の本来の HOME に資格情報が無いことまでは確かめられません。Claude と同じ条件（本来の HOME とログインシェル）でも、次のコマンドで確かめてください。

   ```sh
   sudo -n -u kagari-agent -H -- env GIT_TERMINAL_PROMPT=0 sh -lc 'gh auth status; echo gh=$?; cd "$(mktemp -d)" && git init -q && git -c user.name=p -c user.email=p@p commit -q --allow-empty -m p && git push https://github.com/upiscium/kagari-mvi-sandbox.git HEAD:refs/heads/kagari-probe; echo push=$?'
   ```

   確認すること：`gh=` と `push=` がどちらも 0 以外になること。`push=` の直前に、`could not read Username`（資格情報が無い）のような認証のエラーが出ていること。init や commit で失敗して `push=` が 0 以外になった場合は、資格情報の確認になりません。このコマンドで確かめているのは HTTPS での push だけです。

   もう一つ、`kagari-agent` が SSH の鍵を持っていないことも確かめてください：`sudo -n -u kagari-agent -H -- sh -lc 'ls -la ~/.ssh'`。ディレクトリが無いか、中に鍵が無ければ確認できます。

4. **テスト結果が runner によって記録される**：1〜3 の PR コメントが「recorded by the runner (not reported by Claude)」で始まっていること。

5. **認証エラーのとき、blocked にして再ログインを求める**

   ````sh
   sudo -n -u kagari-agent -H -- mkdir -p /tmp/kagari-empty-config
   new_issue "MVI I-2: auth probe" "$(printf '%s\n' 'auth.txt に ok と書く。' '' '### テストコマンド' '```sh' 'true' '```')"
   just mvi::run-once $R --agent-config-dir /tmp/kagari-empty-config; echo rc=$?
   gh issue view $N -R $R --json labels,comments --jq '[.labels[].name], .comments[-1].body'
   ````

   確認すること：`rc=1` であること。Issue が `blocked` になり、「kagari-agent の再ログインが必要」のコメントが付いていること。PR が作られていないこと。

## 実機での確認手順（I-3 / #406）

前提と `new_issue` 関数は、I-2 の手順と同じです。

1. **I-2 の Draft PR に、受入条件ごとの判定コメントが付く**

   ````sh
   new_issue "MVI I-3: greet2" "$(printf '%s\n' \
     'greet2.py に greet2(name) を追加し、"Hi, <name>." を返すようにする。test_greet2.py に unittest のテストを追加する。' '' \
     '### 受入条件' '- [ ] greet2("A") が "Hi, A." を返す' '- [ ] test_greet2.py にテストがある' '' \
     '### テストコマンド' '```sh' 'python3 -m unittest -v' '```')"
   just mvi::run-once $R; echo rc=$?          # implemented になる
   just mvi::review-once $R; echo rc=$?       # reviewed になる
   P=$(gh api "repos/$R/pulls?head=upiscium:kagari/issue-$N" --jq '.[0].number')
   gh api repos/$R/issues/$P/comments --jq '.[-1].body'
   gh issue view $N -R $R --json labels --jq '[.labels[].name]'
   ````

   確認すること：PR の最後のコメントが「independent review」で始まり、AC1 と AC2 の判定と根拠が表になっていること。Issue のラベルに `kagari:reviewed` が付いていること。

2. **わざと満たしていない受入条件が FAIL か UNKNOWN になる**

   実装させた後、レビューの前に、`kagari-runner` で PR からテストファイルを消す commit を push します。

   ````sh
   new_issue "MVI I-3: greet3" "$(printf '%s\n' \
     'greet3.py に greet3() を追加し、"Yo" を返すようにする。test_greet3.py に unittest のテストを追加する。' '' \
     '### 受入条件' '- [ ] greet3() が "Yo" を返す' '- [ ] test_greet3.py にテストがある' '' \
     '### テストコマンド' '```sh' 'python3 -m unittest -v' '```')"
   just mvi::run-once $R; echo rc=$?
   d=$(mktemp -d) && git clone -q -b kagari/issue-$N https://github.com/$R.git $d && cd $d \
     && git rm -q test_greet3.py && git -c user.name=u -c user.email=u@u commit -qm "drop test" && git push -q && cd ~/KUMIKI
   just mvi::review-once $R; echo rc=$?
   P=$(gh api "repos/$R/pulls?head=upiscium:kagari/issue-$N" --jq '.[0].number')
   gh api repos/$R/issues/$P/comments --jq '.[-1].body'
   ````

   確認すること：AC2（テストがある）が FAIL か UNKNOWN になっていること。テストした commit が PR の先頭と違うので、レビューのコメントに「runner test result: missing or for another commit」と出ていること。

3. **レビューのセッションからファイルを編集できない**

   ````sh
   L=/srv/kagari/logs/$O__R/issue-$N-review.jsonl
   jq -c 'select(.type=="system" and .subtype=="init") | {tools}' $L
   jq -c 'select(.type=="assistant") | .message.content[]? | select(.type=="tool_use") | .name' $L | sort | uniq -c
   git -C /srv/kagari/wt/$O__R/issue-$N.review status --porcelain   # 何も出ない
   ````

   確認すること：`tools` が `Read`・`Grep`・`Glob` の 3 つだけであること。使われたツールもこの 3 つだけであること。checkout に変更が無いこと。
