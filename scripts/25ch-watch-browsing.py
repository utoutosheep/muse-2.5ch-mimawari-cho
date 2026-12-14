#!/usr/bin/env python3
"""3並び見回りの枠判定と状態注釈（汎用版）。

前提: 共有ロックを取得した見回り回から呼ぶこと。このスクリプト自体は
ロックを取得しない。状態へ書くのは mark-success だけで、os.replace で
原子的に置き換える。due と annotate は読み取りのみ。

枠は1日2枠または3枠（既定3枠 morning=07:00,midday=12:00,evening=20:00。
「3並びを1日2回まで」は枠を2つにすればそのまま実現できる）。
開始時刻は利用者が決める: 環境変数
MIMAWARI_BROWSING_SLOTS="名前=HH:MM,名前=HH:MM"（2〜3枠）で上書きできる。
名前は英小文字で始まる英小文字・数字・_ の任意名（重複不可）、時刻は
書いた順に昇順であること。= の前後の空白は可。HH:MM:SS も読めるが
文書上の書式は HH:MM。下の既定値は例にすぎないので、導入時に自分の
生活に合う時刻へ必ず置き換える（cron側と環境を一致させること）。
タイムゾーンは MIMAWARI_TZ（既定 Asia/Tokyo）、状態は MIMAWARI_STATE。
設定・使い方のミスは traceback ではなく stderr の JSON
{"ok": false, "error": ...} と終了コード2で止まる。範囲は argparse の
エラー（未知の旗・サブコマンド無し等。--help は通常文で終了コード0）、
枠・タイムゾーン・--now・slot_id の不正、状態ファイルが無い／読めない／
JSONでない／形が壊れている、--ids-file が無い／読めない／形が不正、
thread_id の不正まで。状態の書き込み自体の失敗（ディスク等）は設定ミス
ではないのでこの形には寄せない。annotate は枠もタイムゾーンも
要らないので、その設定が壊れていても動く。
slot_id は "YYYY-MM-DD-morning" 等。期限は「現在時刻以前に始まった
一番新しい枠」だけ。記録済みなら期限なし、逃した古い枠は追わない。
そのため深夜など最初の枠より前に初回を迎えると、前日の最後の枠が
期限になり初回全候補がその枠として返る（規則どおりで異常ではない）。
取得失敗時は mark-success を呼ばなければ枠は消費されない。
期限でない古い枠の mark-success も通す（長い回が次の枠開始後に
終わる場合。last は巻き戻らない）。候補0件の annotate（id無し・空配列）は ok で count=0 を返す。
枠の名前・数を後から変えた場合、現行設定に無い名前の古い完了記録は
判定から外す（消しはしない。last が古い名前なら現行分から導き直す）。

使い方:
    25ch-watch-browsing.py due
    25ch-watch-browsing.py mark-success YYYY-MM-DD-morning
    25ch-watch-browsing.py annotate --ids 123,456
--state / --now は試験用上書き。annotate --ids-file は id配列、
thread_id/id を持つオブジェクト配列、thread_ids/candidates/items を
持つオブジェクトを受け付ける。
"""

import argparse
import json
import os
import re
import sys
import tempfile
from datetime import date, datetime, time, timedelta
from pathlib import Path
from zoneinfo import ZoneInfo

DEFAULT_STATE = Path(os.environ.get("MIMAWARI_STATE", Path.home() / "workspace/ops/25ch-watch-state.json")).expanduser()
STATE_KEY = "browsing_patrol"
SLOT_NAME_RE = re.compile(r"^[a-z][a-z0-9_]*$")
SLOT_ID_RE = re.compile(r"^(\d{4}-\d{2}-\d{2})-([a-z][a-z0-9_]*)$")
# completed_slots は新しい順にこの件数まで残す（1日3件で約66日分）。
MAX_COMPLETED_KEPT = 200
_TZ = None
_SLOTS = None


class UsageError(Exception):
    pass


class JsonArgumentParser(argparse.ArgumentParser):
    """argparse のエラーも {"ok": false, ...}＋終了コード2に寄せる。"""

    def error(self, message):
        print(json.dumps({"ok": False, "error": message}, ensure_ascii=False),
              file=sys.stderr)
        raise SystemExit(2)


def tz():
    """MIMAWARI_TZ を検証して返す。不正なら UsageError（JSON＋終了コード2）。"""
    global _TZ
    if _TZ is None:
        name = os.environ.get("MIMAWARI_TZ", "Asia/Tokyo")
        try:
            _TZ = ZoneInfo(name)
        except Exception as exc:
            raise UsageError(f"MIMAWARI_TZ が不正: {name!r}") from exc
    return _TZ


def slots():
    """(slot名, 表示名, 開始時刻) のタプル。2〜3枠・任意名・時刻昇順。"""
    global _SLOTS
    if _SLOTS is not None:
        return _SLOTS
    # Example defaults only -- replace with the adopter's own times.
    spec = os.environ.get("MIMAWARI_BROWSING_SLOTS",
                          "morning=07:00,midday=12:00,evening=20:00")
    labels = {"morning": "朝", "midday": "昼", "evening": "夜"}
    parsed = []
    for part in spec.split(","):
        if not part.strip():
            continue
        name, sep, hhmm = part.partition("=")
        name, hhmm = name.strip(), hhmm.strip()
        if not sep or not SLOT_NAME_RE.match(name):
            raise UsageError(
                f"MIMAWARI_BROWSING_SLOTS の枠が不正: {part.strip()!r}"
                "（名前=HH:MM、名前は英小文字で始まる英小文字・数字・_）")
        try:
            start = time.fromisoformat(hhmm)
        except ValueError as exc:
            raise UsageError(f"枠 {name!r} の時刻が不正: {hhmm!r}（HH:MM）") from exc
        if start.tzinfo is not None:
            raise UsageError(f"枠 {name!r} の時刻にタイムゾーンは付けない: {hhmm!r}")
        parsed.append((name, labels.get(name, name), start))
    if not 2 <= len(parsed) <= 3:
        raise UsageError(
            f"MIMAWARI_BROWSING_SLOTS は2枠または3枠（いま {len(parsed)} 枠）")
    if len({n for n, _, _ in parsed}) != len(parsed):
        raise UsageError("MIMAWARI_BROWSING_SLOTS の枠名が重複している")
    if any(parsed[i][2] >= parsed[i + 1][2] for i in range(len(parsed) - 1)):
        raise UsageError("枠の時刻は書いた順に昇順にすること")
    _SLOTS = tuple(parsed)
    return _SLOTS


def slot_by_name():
    return {name: (label, start) for name, label, start in slots()}


def emit(payload):
    print(json.dumps(payload, ensure_ascii=False, indent=2))


def parse_now(raw):
    if raw is None:
        return datetime.now(tz())
    try:
        parsed = datetime.fromisoformat(raw)
    except ValueError as exc:
        raise UsageError(f"--now を ISO 8601 として読めない: {raw!r}") from exc
    if parsed.tzinfo is None:
        return parsed.replace(tzinfo=tz())
    return parsed.astimezone(tz())


def slot_id_for(day, name):
    return f"{day.isoformat()}-{name}"


def slot_start(day, name):
    _, start = slot_by_name()[name]
    return datetime.combine(day, start, tzinfo=tz())


def parse_slot_id(raw):
    """slot_id を (日付, slot名, 開始日時) にする。不正なら UsageError。"""
    day, name = _slot_id_parts(raw)
    if name not in slot_by_name():
        raise UsageError(
            f"slot_id の枠名が現行設定に無い: {raw!r}"
            f"（現行: {', '.join(slot_by_name())}）")
    return day, name, slot_start(day, name)


def _slot_id_parts(raw):
    """形と日付だけ検証する（現行設定に無い古い枠名もここでは通す）。"""
    match = SLOT_ID_RE.match(raw) if isinstance(raw, str) else None
    if not match:
        raise UsageError(f"slot_id の形が不正: {raw!r}（YYYY-MM-DD-枠名）")
    try:
        day = date.fromisoformat(match.group(1))
    except ValueError as exc:
        raise UsageError(f"slot_id の日付が不正: {raw!r}") from exc
    return day, match.group(2)


def slot_payload(slot_id):
    day, name, start = parse_slot_id(slot_id)
    label, _ = slot_by_name()[name]
    return {
        "slot_id": slot_id,
        "slot": name,
        "slot_label": label,
        "slot_date": day.isoformat(),
        "scheduled_at": start.isoformat(),
    }


def slots_around(now):
    """前日・当日・翌日の全枠を (開始日時, slot_id) の昇順で返す。"""
    result = []
    for offset in (-1, 0, 1):
        day = now.date() + timedelta(days=offset)
        for name, _, _ in slots():
            result.append((slot_start(day, name), slot_id_for(day, name)))
    return sorted(result)


def load_state(path):
    if not path.is_file():
        raise UsageError(f"状態ファイルが無い: {path}")
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (json.JSONDecodeError, OSError, UnicodeDecodeError) as exc:
        raise UsageError(f"状態ファイルが JSON として読めない: {path}: {exc}") from exc
    if not isinstance(data, dict):
        raise UsageError(f"状態ファイルの最上位がオブジェクトでない: {path}")
    return data


def browsing_record(state):
    """browsing_patrol を検証して返す。無ければ空 dict。壊れていれば止める。

    壊れた記録を「未記録」とみなすと済んだ枠を二重実行しうるので、
    形が想定と違う時は推測で進めずエラーにする。
    """
    record = state.get(STATE_KEY)
    if record is None:
        return {}
    if not isinstance(record, dict):
        raise UsageError(f"{STATE_KEY} がオブジェクトでない")
    record = dict(record)
    completed = record.get("completed_slots")
    if completed is not None:
        if not isinstance(completed, dict):
            raise UsageError(f"{STATE_KEY}.completed_slots がオブジェクトでない")
        for slot_id in completed:
            _slot_id_parts(slot_id)  # 形・日付が壊れていれば UsageError
    # 枠の名前・数を変えた後の古い名前の記録は判定から外す（ファイル
    # からは消さない。mark-success の書き戻しでも古い分はそのまま残る
    # よう、呼び出し側は _all_completed を使う）。
    current = {sid: e for sid, e in (completed or {}).items()
               if _slot_id_parts(sid)[1] in slot_by_name()}
    record["_all_completed"] = dict(completed or {})
    record["completed_slots"] = current
    last = record.get("last_completed_slot_id")
    if last is not None:
        _slot_id_parts(last)
        if _slot_id_parts(last)[1] not in slot_by_name():
            last = None
    # last と completed_slots が食い違う（手編集等）場合は、新しい方を
    # 実効の last とする。済んだ枠を二重に期限扱いしないため。
    candidates = list(current) + ([last] if last else [])
    record["last_completed_slot_id"] = (
        max(candidates, key=lambda sid: parse_slot_id(sid)[2]) if candidates else None)
    return record


def cmd_due(args):
    now = parse_now(args.now)
    state = load_state(args.state)
    record = browsing_record(state)
    last = record.get("last_completed_slot_id")

    around = slots_around(now)
    started = [(start, sid) for start, sid in around if start <= now]
    upcoming = [(start, sid) for start, sid in around if start > now]
    latest_start, latest_id = started[-1]
    _, next_id = upcoming[0]

    due = True
    if last is not None:
        _, _, last_start = parse_slot_id(last)
        due = last_start < latest_start

    payload = {
        "ok": True,
        "now": now.isoformat(),
        "due": due,
        "last_completed_slot_id": last,
        "latest_slot": slot_payload(latest_id),
        "next_slot": slot_payload(next_id),
    }
    if due:
        payload.update(slot_payload(latest_id))
        payload["first_recorded_run"] = last is None
    else:
        payload["slot_id"] = None
    emit(payload)
    return 0


def write_state_atomically(path, state):
    text = json.dumps(state, ensure_ascii=False, indent=2) + "\n"
    mode = path.stat().st_mode & 0o777
    fd, tmp_name = tempfile.mkstemp(
        dir=path.parent, prefix=f".{path.name}.", suffix=".tmp"
    )
    tmp = Path(tmp_name)
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as handle:
            handle.write(text)
            handle.flush()
            os.fsync(handle.fileno())
        os.chmod(tmp, mode)
        os.replace(tmp, path)
    except BaseException:
        tmp.unlink(missing_ok=True)
        raise


def cmd_mark_success(args):
    now = parse_now(args.now)
    _, _, start = parse_slot_id(args.slot_id)
    if start > now:
        raise UsageError(
            f"まだ始まっていない枠は記録できない: {args.slot_id}"
            f"（開始 {start.isoformat()}、現在 {now.isoformat()}）"
        )
    state = load_state(args.state)
    record = dict(browsing_record(state))
    all_completed = record.pop("_all_completed", {})
    completed = dict(record.get("completed_slots") or {})
    last = record.get("last_completed_slot_id")

    if args.slot_id in completed:
        stored = (state.get(STATE_KEY) or {}).get("last_completed_slot_id")
        if stored != last:  # 食い違い・古い枠名を実効値へ直して残す
            record["completed_slots"] = all_completed
            state[STATE_KEY] = record
            write_state_atomically(args.state, state)
        emit({
            "ok": True,
            "slot_id": args.slot_id,
            "already_completed": True,
            "last_completed_slot_id": last,
            "recorded": completed[args.slot_id],
        })
        return 0

    entry = {"completed_at": now.isoformat()}
    if args.note:
        entry["note"] = args.note
    completed[args.slot_id] = entry
    # 古い記録で last を巻き戻さない（長い回が次の枠開始後に終わっても安全）。
    if last is None or parse_slot_id(last)[2] < start:
        last = args.slot_id
        record["last_completed_at"] = now.isoformat()
    kept = sorted(completed, key=lambda sid: parse_slot_id(sid)[2])
    kept = kept[-MAX_COMPLETED_KEPT:]
    if last not in kept:  # 件数制限で last 自体は落とさない
        kept.append(last)
    record["last_completed_slot_id"] = last
    # 現行設定に無い古い名前の記録は消さずに残す。
    kept_map = {sid: e for sid, e in all_completed.items() if sid not in completed}
    kept_map.update({sid: completed[sid] for sid in kept})
    record["completed_slots"] = kept_map
    state[STATE_KEY] = record
    write_state_atomically(args.state, state)
    emit({
        "ok": True,
        "slot_id": args.slot_id,
        "already_completed": False,
        "last_completed_slot_id": last,
        "recorded": entry,
    })
    return 0


def coerce_thread_id(value):
    if isinstance(value, bool):
        raise UsageError(f"thread_id が不正: {value!r}")
    if isinstance(value, int):
        thread_id = value
    elif isinstance(value, str) and value.strip().isdigit():
        thread_id = int(value.strip())
    else:
        raise UsageError(f"thread_id が不正: {value!r}")
    if thread_id <= 0:
        raise UsageError(f"thread_id が不正: {value!r}")
    return thread_id


def ids_from_json(data):
    if isinstance(data, dict):
        for key in ("thread_ids", "candidates", "items"):
            if key in data:
                data = data[key]
                break
        else:
            raise UsageError(
                "--ids-file のオブジェクトに thread_ids / candidates / items が無い"
            )
    if not isinstance(data, list):
        raise UsageError("--ids-file は配列か、候補配列を持つオブジェクトにすること")
    ids = []
    for item in data:
        if isinstance(item, dict):
            if "thread_id" in item:
                ids.append(coerce_thread_id(item["thread_id"]))
            elif "id" in item:
                ids.append(coerce_thread_id(item["id"]))
            else:
                raise UsageError(f"候補に thread_id / id が無い: {item!r}")
        else:
            ids.append(coerce_thread_id(item))
    return ids


def collect_ids(args):
    ids = []
    for raw in args.ids or []:
        for part in raw.split(","):
            if part.strip():
                ids.append(coerce_thread_id(part))
    for raw in args.thread_ids or []:
        ids.append(coerce_thread_id(raw))
    if args.ids_file:
        path = Path(args.ids_file).expanduser()
        if not path.is_file():
            raise UsageError(f"--ids-file が無い: {path}")
        try:
            data = json.loads(path.read_text(encoding="utf-8"))
        except (json.JSONDecodeError, OSError, UnicodeDecodeError) as exc:
            raise UsageError(f"--ids-file が JSON として読めない: {exc}") from exc
        ids.extend(ids_from_json(data))
    # 0件は正常（差分0件の回）。呼び出し側が分岐しなくてよいよう空で返す。
    seen = set()
    unique = []
    for thread_id in ids:  # 順序を保って重複除去
        if thread_id not in seen:
            seen.add(thread_id)
            unique.append(thread_id)
    return unique


def as_dict(state, key):
    value = state.get(key)
    return value if isinstance(value, dict) else {}


def last_seen_of(entry):
    if isinstance(entry, dict):
        value = entry.get("last_seen_number")
        if isinstance(value, int) and not isinstance(value, bool):
            return value
    return None


def cmd_annotate(args):
    thread_ids = collect_ids(args)
    state = load_state(args.state)
    mine = {}
    for entry in state.get("my_threads") or []:
        if isinstance(entry, dict) and "thread_id" in entry:
            mine[str(entry["thread_id"])] = entry
    read = as_dict(state, "read_threads")
    starred = as_dict(state, "starred_threads")
    retired = as_dict(state, "retired_threads")
    patrol = as_dict(state, "thread_patrol")

    annotations = []
    for thread_id in thread_ids:
        key = str(thread_id)
        sources = []
        seen_by_source = {}
        for name, table in (
            ("my_threads", mine),
            ("read_threads", read),
            ("starred_threads", starred),
            ("retired_threads", retired),
        ):
            if key in table:
                sources.append(name)
                number = last_seen_of(table[key])
                if number is not None:
                    seen_by_source[name] = number
        if key in patrol:
            sources.append("thread_patrol")
        retired_entry = retired.get(key) if isinstance(retired.get(key), dict) else {}
        patrol_entry = patrol.get(key) if isinstance(patrol.get(key), dict) else {}
        annotations.append({
            "thread_id": thread_id,
            # known/recorded は「状態のどこかに記録がある」だけの意味。
            # detector・段階巡回の対象かどうかは is_patrol_target で見る
            # （自分のスレ＋⭐、retired除く。read_threads は既読記録で
            # 巡回対象ではない。定義の正は state-schema.md）。
            "known": bool(sources),
            "recorded": bool(sources),
            "is_patrol_target": (key in mine or key in starred) and key not in retired,
            "is_read": key in read,
            "is_mine": key in mine,
            # 状態ファイル側の⭐記録。現在の⭐の正はスペース
            # （listStarred と3並びアクションの返り値）で、これは補助。
            "starred_in_state": key in starred,
            "is_retired": key in retired,
            "retired_reason": retired_entry.get("reason"),
            # 記録同士でずれることがあるので最大値を最終確認番号とし、
            # 内訳も返す。一覧のレス数がこれより大きければ新着が確実。
            "last_seen_number": max(seen_by_source.values()) if seen_by_source else None,
            "last_seen_by_source": seen_by_source,
            "last_content_checked_at": patrol_entry.get("last_content_checked_at"),
            "sources": sources,
        })
    emit({"ok": True, "count": len(annotations), "annotations": annotations})
    return 0


def main(argv=None):
    parser = JsonArgumentParser(
        description=(
            "3並び見回り（1日2〜3枠）の枠判定・成功記録・状態注釈。"
            "共有ロック（25ch-watch-lock.py）取得後に呼ぶこと。"
            "このスクリプト自体はロックを取得しない。"
        )
    )
    parser.add_argument(
        "--state", type=lambda raw: Path(raw).expanduser(), default=DEFAULT_STATE,
        help=f"状態ファイル（既定 {DEFAULT_STATE}。サブコマンドより前に置く）",
    )
    sub = parser.add_subparsers(dest="command", required=True,
                                parser_class=JsonArgumentParser)

    p_due = sub.add_parser("due", help="期限枠を判定する（読み取りのみ）")
    p_due.add_argument("--now", help="試験用の現在時刻（ISO 8601）")
    p_due.set_defaults(func=cmd_due)

    p_mark = sub.add_parser(
        "mark-success", help="取得に成功した枠を原子的に記録する"
    )
    p_mark.add_argument("slot_id")
    p_mark.add_argument("--now", help="試験用の現在時刻（ISO 8601）")
    p_mark.add_argument("--note", help="短い補足（任意）")
    p_mark.set_defaults(func=cmd_mark_success)

    p_ann = sub.add_parser("annotate", help="thread_id 群へ状態の注釈を付ける")
    p_ann.add_argument("thread_ids", nargs="*", help="thread_id（空白区切り）")
    p_ann.add_argument("--ids", action="append", help="thread_id（カンマ区切り、複数可）")
    p_ann.add_argument("--ids-file", help="候補 JSON ファイル")
    p_ann.set_defaults(func=cmd_annotate)

    args = parser.parse_args(argv)
    try:
        return args.func(args)
    except UsageError as exc:
        print(json.dumps({"ok": False, "error": str(exc)}, ensure_ascii=False),
              file=sys.stderr)
        return 2


if __name__ == "__main__":
    sys.exit(main())
