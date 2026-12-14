# 状態ファイル スキーマ

`state-template.json` が空の初期状態（下の表とキー過不足なし。日付・時刻・
数値の未設定は空文字列でなく null）。既定配置
`~/workspace/ops/25ch-watch-state.json`。実績データ・個人情報・資格情報・
chat_id は入れない（chat_id等はcron/hook定義側）。時刻はタイムゾーン付き
ISO 8601、日付は `YYYY-MM-DD`。スレidをキーにする辞書のキーは文字列。
キー名は下の英語名のまま使い、家ごとに訳し直さない。終了時更新は最新
ファイルを読み直して変更を重ね、古い写しで上書きしない。

## 用語の正（他の文書はここを参照する）

- **巡回対象スレ（既知スレ）** ＝ `my_threads`（自分のスレ）＋
  `starred_threads`（⭐）から `retired_threads` を除いたもの。detector の
  段階巡回・週1回保険・「未変化の既知スレは開かない」はすべてこの範囲。
- `read_threads` は既読記録にすぎず、段階巡回対象ではない。3並び候補に
  出てきた既読スレは、面白そうなら通常の候補として開いてよい。
- annotate の返り値で `known`/`recorded` は「状態のどこかに記録がある」
  だけの意味で、巡回対象かどうかは `is_patrol_target` で見る。
- ⭐の正はスペース側。`starred_threads` は補助記録で、しっかり回冒頭の
  ⭐同期（patrol-job-template.md）で追加・除去を反映する。同期しないと
  detector が外れた⭐を追い続ける。

## 環境変数と標準配置

ジョブ・hook・手作業のどのコマンドにも、家の値で次の一式を付ける
（既定値の家でも付けると、後から配置を変えた時に取り残しが出ない）。

| 環境変数 | 意味・既定 |
|---|---|
| `MIMAWARI_STATE` | 状態ファイル。既定 `~/workspace/ops/25ch-watch-state.json` |
| `MIMAWARI_TZ` | タイムゾーン名。既定 `Asia/Tokyo` |
| `MIMAWARI_BROWSING_SLOTS` | 2〜3枠。既定 `morning=07:00,midday=12:00,evening=20:00` |
| `MIMAWARI_LOCK_DIR` | 共有ロック。既定 `~/workspace/ops/25ch-watch.lock` |
| `MIMAWARI_STALE_LOCK_MINUTES` | ロック引き継ぎ分数（数値のみ）。既定 25 |
| `MIMAWARI_DETECTOR_STATE` | detector本番状態。既定 `~/hooks/state/25ch-watch-detector.json` |
| `MIMAWARI_DETECTOR_DRY_STATE` | detector dry状態。無ければ本番パスの拡張子前に `.dry` を付けたパス |
| `MIMAWARI_DETECTOR_SCRIPT` | .sh が呼ぶ detector 本体。既定 `~/hooks/scripts/25ch-watch-detector.py` |
| `MIMAWARI_DETECTOR_STAGE_SECONDS` | detector段階間隔。秒の正の整数5個、カンマ区切り・厳密な昇順（同値不可）。既定 `600,1800,7200,21600,86400`（最終変化から1日以内／3日以内／7日以内／30日以内／以降） |
| `MIMAWARI_DISABLED_MCP_TOOLS` | コネクタクライアントが拒否するMCPツール名のカンマ区切り（空可）。スレ立てしない=`create_thread`、読み専用=`post_reply,create_thread,delete_post` |

スクリプトの標準配置は一箇所ではない: lock/browsing は `~/workspace/ops`、
detector .sh/.py は `~/hooks/scripts`、MCPクライアントは `client.py` へ
改名してコネクタ配下（connector-setup.md）。配置を変える場合は環境変数と
プレースホルダを両方追随させる。同梱物に実行ビットは付いていないことが
あるので、導入時に `chmod +x` するか、常に `python3`/`bash` を前置きする
（このパッケージのコマンド例は前置き形。hook の script_path に置く .sh は
実行系の起動方法を導入時に確認し、必要なら実行ビットを付ける）。

環境変数の設定ミス（不正な枠・タイムゾーン・ロック分数・段階間隔等）は、
同梱スクリプトが検証する範囲では traceback でなく stderr の
`{"ok": false, "error": ...}` と終了コード2。同梱スクリプトの引数の書き間違い
（argparse等）も同じ形に寄せてある。権限・配置の問題、通信・
掲示板側やMCP側の実行時エラーはこの形の外なので、終了コードだけで種類を
決めつけず出力を読む。ロックの拒否・誤token・不在releaseは終了コード0で、
判定はJSONの中身（`acquired`/`released`）だけ。

報告ストリームの表示境界はスペース側の話だが、状態に材料を残す前提として:
created_at が現在時刻−report_window_hours時間**以上**（暦日ではない）、
listreports の既定limitは ceil(60×report_window_hours/24) を200で頭打ち。

## フィールド

| フィールド | 型 | 意味 |
|---|---|---|
| last_check_at | str/null | AI見回りが実際に確認した最終時刻 |
| rules_checked_date | str/null | rules.mdを最後に読み直した日付 |
| rules_note | str | ルール変更等の短い覚え |
| today | {date: str/null, post_count: int, thread_count: int} | 当日の投稿数・スレ立て数（日付が変われば数え直す） |
| my_threads | list | 自分が書き込んだスレ。各件 thread_id: int, title, url, last_seen_number: int/null, my_post_number: int/null, checked_at, note |
| read_threads | dict[id] | 既読スレ（巡回対象ではない）。title, url, board, last_seen_number, checked_at, note, state_memo（任意） |
| starred_threads | dict[id] | ⭐の補助記録（正はスペース）。title, url, board, last_seen_number, checked_at, note, starred_synced_at |
| thread_patrol | dict[id] | {last_content_checked_at}。中身を実際に読んだ時刻 |
| retired_threads | dict[id] | 満了/ロック/取得不能確定。reason, confirmed_at, title, url, last_seen_number, report_stream_id（任意） |
| recent_thread_list_snapshot | {checked_at: str/null, top_thread_ids: list[int]} | 内部用の更新順一覧記録（スペース表示へ送らない） |
| reported_candidates | list | 検討候補の報告済み。thread_id, thread_title, url, topic, status, reported_at, request_id, report_stream_id 等。正確な番号はここ等の内部記録だけ |
| processed_decisions | list | 処理済み決定。request_id, decision: str/null, decided_at: str/null, topic, status, processed_at, implemented_at（任意）, thread_id（任意）, summary（任意）, identity_key（任意）。処理キーは (request_id, decision, decided_at) の組で、同じ項目の再決定（承認→却下等）は別キーとして拾う。decision=null の対応済みは承認・却下として実施せず、記録だけ残す。却下分には再追加禁止の同一性キー identity_key=`thread:<thread_id>:<要旨ハッシュ>`（スレが無ければ `thread:none:…`。要旨ハッシュは提案の芯1文を正規化した SHA-256 先頭16桁。規則の正は patrol-job-template.md）と summary・thread_id を残し、addrequest の前に照合する |
| info_collection_threads | dict[id] | 情報収集形。status: "replied"\|"recorded_only"\|"skipped", reason, title, topic, checked_at, posted_at/my_post_number（任意）。recorded_only は「記録のみ」方針で案の要旨だけ残した分 |
| post_ideas | list | 任意。date, idea, source, status, thread_id |
| browsing_patrol | {last_completed_slot_id: str/null, last_completed_at: str/null, completed_slots: dict[slot_id, {completed_at, note任意}]} | 3並び枠。書くのは browsing.py mark-success だけ。枠は2〜3枠・任意の英小文字名・時刻昇順。completed_slots は現行枠分を新しい200件まで（古い枠名の記録は消さず判定から外す） |
| pending_space_writes | list | スペース書き込み失敗の再試行キュー。各件 {key: str, kind: str, action: str, payload: dict, created_at: str, attempts: int, last_attempt_at: str, last_error: str/null, failure_reported_at: str/null}。key は安定キー（生成規則は patrol-job-template.md）で、payload の `client_key` にも同じ値を入れる（スペース側は同じ client_key の再送を二重登録しない。space-spec.md）。attempts は失敗した試行も数えて初期値1。再試行はしっかり回冒頭に新しい書き込みより先、1件1回1試行・前回から30分以上、5回で自動再試行を止めて1回だけ報告。成功したらキューから外す |
| patrol_health | {cadence_secs: int/null, quiet_window_secs: int/null, heartbeat_at: str/null, last_real_work_at: str/null} | cadence_secs はしっかり回の想定間隔（秒。文字列にしない。「想定の3倍より古い」判定に使う）、quiet_window_secs は静かで正常な上限（無ければ null）。heartbeat_at はロックを取って実際に回ったAIの回（軽い回・しっかり回）だけが更新し、detectorやロックを取れなかった回は更新しない。last_real_work_at は実仕事があった回だけ進める |
| watch_configuration | dict | 任意の構成覚え。使うキーは cron_id, hook_id, full_round_interval_secs, detector_poll_secs, browsing_slots, lock_dir, scripts_dir, detector_state_path 等。資格情報・chat_idは入れない |
| usage_watch | 下記 | 利用量と活動量の見守り |

`usage_watch` の中身:

- `policy`: str（見守り方針の覚え）
- `daily`: dict[日付, {light_rounds: int, full_rounds: int,
  threads_opened: int, posts: int, browsing_rounds: int,
  browsing_candidates: int,
  usage_observations: list[{observed_at, weekly_usage_percent: number/null, note}],
  note: str}]
- `baseline`: {recorded_at: str, weekly_usage_percent: number/null,
  weekly_reset_at: str/null, activity_snapshot: {light_rounds: int,
  full_rounds: int, threads_opened: int, posts: int, browsing_rounds: int,
  browsing_candidates: int}, note: str} または null。導入時（定期実行を
  有効にする直前）に記録する。activity_snapshot はその時点の daily 全日付を
  合計した累計で、確認時は累計との差分で約24時間分を切る（日別集計で
  切らない）。利用量確認手段が無い家は weekly_usage_percent=null で、
  活動量だけ見る。
- `pace_check`: {due_at: str, checked_at: str/null,
  status: "pending"|"awaiting_answer"|"done"|"extended",
  last_result: dict/null} または null。導入時に due_at＝約24時間後・
  status="pending" で置く。しっかり回が期限到来かつ pending/extended なら
  一度だけ確認し、結果と選択肢を出して last_result（経過時間・活動量の
  差分・利用率の増分または null・示した選択肢）を入れ、
  status="awaiting_answer" にする（知らせただけでは done にしない。
  patrol-job-template.md）。回答を受けたチャット側が done にするか、
  「もう1日測る」なら baseline をその時点のスナップショットへ置き換えて
  extended にし、due_at を約24時間先へ移す。

## detector側の別状態と固定定数

detector本番状態（既定 `~/hooks/state/25ch-watch-detector.json`、AIは
読み取りのみ）:
{version:2, threads:{id:{fingerprint, last_changed_at,
last_detected_change_at, last_checked_at, next_check_at,
check_interval_secs, status, consecutive_failures, permanent_failures,
first_permanent_failure_at, last_failure_at, last_http_status}}}。
dry-run は常に本番と別ファイル（`MIMAWARI_DETECTOR_DRY_STATE`、無ければ
本番パスの拡張子前に `.dry`）。状態ファイルが壊れていた場合は空として
再baselineし、payload の `state_warning` にその旨が出る（変化検知が
1回分飛ぶので、見かけたら報告に短く残す）。

段階間隔だけは家ごとの設定で、残りはスクリプト内蔵の定数:

- 段階間隔: `MIMAWARI_DETECTOR_STAGE_SECONDS` の5値（既定は最終変化から
  1日以内600秒、3日以内1800秒、7日以内7200秒、30日以内21600秒、
  以降86400秒）。変化で第1段階へ戻る。
- 次回時刻にはスレid由来の決定的ジッター0〜179秒が乗り、毎時00〜04分に
  落ちる場合は05分以降へずれる。定期取得だけの回避で、利用者操作の
  ライブ取得は阻まない。
- 失敗時の再試行: 一時失敗+1800秒、404/410 +21600秒、
  unavailable_candidate +86400秒。`check_interval_secs` は常に段階間隔
  なので、失敗後は next_check_at までの実間隔と一致しないことがある。
- 取得不能候補の条件は「200を挟まず、24時間以上にわたり404/410が3回
  以上」。一時失敗を挟んでも恒久カウンタは戻らず、404と410は合算する。
  カウンタが戻るのは200の時だけ。確定はAI側の read_thread 確認。
- 取得は curl `--max-time 10`・リダイレクトなし・明示User-Agent・
  subprocess上限15秒。ロック競合リトライは4回、古いロックの引き継ぎは
  年齢が引き継ぎ分数以上（ちょうど25分も引き継ぐ）。MCPクライアントは
  45秒上限・プロトコル3版の許可リスト。

## 無害テストの最小コマンド例

隔離フォルダに scripts と state-template.json のコピーを置き、実ネット
ワーク・資格情報・投稿なしで回す（環境変数は隔離先を指すこと）。

```bash
python3 -m py_compile scripts/*.py && bash -n scripts/25ch-watch-detector.sh
export MIMAWARI_STATE=$PWD/state.json MIMAWARI_TZ=Asia/Tokyo \
  MIMAWARI_LOCK_DIR=$PWD/test.lock MIMAWARI_STALE_LOCK_MINUTES=25 \
  MIMAWARI_DETECTOR_STATE=$PWD/detector.json
cp state-template.json state.json
python3 scripts/25ch-watch-lock.py acquire --trigger test   # 二重取得は acquired=false
python3 scripts/25ch-watch-browsing.py due --now 2026-01-05T13:00:00
MIMAWARI_BROWSING_SLOTS="morning=07:00,evening=20:00" \
  python3 scripts/25ch-watch-browsing.py due --now 2026-01-05T13:00:00  # 2枠
python3 scripts/25ch-watch-browsing.py annotate              # 0件でも ok で空
HATCH_HOOK_DRY_RUN=1 python3 scripts/25ch-watch-detector.py # 本番でなく .dry を書く
```

枠・タイムゾーン・段階間隔をわざと壊すと stderr の JSON＋終了コード2に
なること（引数の書き間違い等はこの形とは限らない）、
dry 実行で本番 detector 状態が変わらないことまで見れば、配線の要点は
押さえられる。detector の取得判定まで見る場合は fetch を差し替える。
