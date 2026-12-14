#!/usr/bin/env python3
"""Staged change detector for known 2.5ch threads.

The hook polls about every 10 minutes, but this script fetches only threads
whose per-thread next_check_at is due.  Intervals grow with time since the
last detected change, by default: <=1d 10m, <=3d 30m, <=7d 2h, <=30d 6h,
then daily.  A detected change resets last_changed_at, returning the
thread to the first stage.  The age brackets (1/3/7/30 days) are fixed;
the five intervals can be replaced with MIMAWARI_DETECTOR_STAGE_SECONDS,
five comma-separated positive integers in seconds, strictly ascending
(equal neighbours are rejected), spaces allowed -- the default is
"600,1800,7200,21600,86400".  A poll cadence slower than the first
stage simply means the first stage is checked at poll cadence.

Fetch failures never retire a thread here.  HTTP 404/410 must occur at least
3 times spanning at least 24 hours before the thread is merely marked
``unavailable_candidate`` for the hourly AI patrol to confirm with
read_thread.  Other failures are temporary.  Threads the AI has confirmed
retired (1000 posts/locked/unavailable) in the watch state's
``retired_threads`` are skipped.

Known/patrol-target definition (canonical text in state-schema.md): my
threads + starred threads, minus retired. read_threads is only a read
record and is never patrolled here.

Fixed constants, also listed in state-schema.md: default stage intervals
600/1800/7200/21600/86400s (replaceable as above; the retry delays below
do not follow the stages); retry delay 1800s after a temporary failure,
21600s after a 404/410, 86400s once unavailable_candidate. The permanent
counter resets only on HTTP 200, so the rule is "404/410 at least 3 times
spanning at least 24 hours with no 200 in between" (temporary failures in
between do not reset it; 404 and 410 add together). check_interval_secs
always holds the stage interval, so after a failure it can differ from the
actual gap to next_check_at. Fetches use curl --max-time 10, no redirects,
an explicit User-Agent, subprocess timeout 15s.

Load spreading: every next_check_at gets a small deterministic jitter
derived from the thread id (0-179s), and if it would land in minutes
00-04 of an hour it is pushed to minute 05 or later. This only restrains
the periodic detector; a user opening a page is never blocked by it.

dry_run always uses a different file from production:
MIMAWARI_DETECTOR_DRY_STATE if set, otherwise the production path
(MIMAWARI_DETECTOR_STATE or the default) with ".dry" inserted before the
extension. If the dry path resolves (symlinks and ".." included) to the
production path, that is refused as a configuration mistake rather than
letting a dry run write production state.

Error scope: configuration mistakes -- a bad MIMAWARI_TZ, a bad
MIMAWARI_DETECTOR_STAGE_SECONDS, a dry path identical to production,
and any command-line argument (this script takes none; everything is
environment, so an argument means a miswired hook) -- print
{"ok": false, ...} to stderr and exit 2, checked before the watch
state is read. An unreadable watch state is not in
that class: it prints a silent decision and exits 0. A corrupt detector
state file is re-baselined, but the payload carries state_warning so the
lost round is not silent.
"""
import hashlib
import json
import os
import re
import subprocess
import sys
import tempfile
from datetime import datetime, timedelta, timezone
from html.parser import HTMLParser
from pathlib import Path
from zoneinfo import ZoneInfo

HOME = Path.home()
# Standard paths; override for tests or a different layout.
WATCH_STATE = Path(os.environ.get("MIMAWARI_STATE", HOME / "workspace/ops/25ch-watch-state.json")).expanduser()
_TZ = None
_STAGES = None
DEFAULT_STAGE_SECONDS = (600, 1800, 7200, 21600, 86400)


class UsageError(Exception):
    pass


def tz():
    global _TZ
    if _TZ is None:
        name = os.environ.get("MIMAWARI_TZ", "Asia/Tokyo")
        try:
            _TZ = ZoneInfo(name)
        except Exception as exc:
            raise UsageError(f"MIMAWARI_TZ が不正: {name!r}") from exc
    return _TZ


def stage_seconds():
    """段階間隔5個（秒）。MIMAWARI_DETECTOR_STAGE_SECONDS で差し替え可。

    未設定なら既定。設定するなら正の整数5個をカンマ区切りで厳密に
    昇順（等しい隣も不可。空白は可）。空文字列・個数違い・小数・
    符号付き等は設定ミスとして UsageError（JSON＋終了コード2）。
    年齢の区切り（1/3/7/30日）と失敗時の再試行遅延はここでは変わらない。
    """
    global _STAGES
    if _STAGES is not None:
        return _STAGES
    raw = os.environ.get("MIMAWARI_DETECTOR_STAGE_SECONDS")
    if raw is None:
        _STAGES = DEFAULT_STAGE_SECONDS
        return _STAGES
    parts = [part.strip() for part in raw.split(",")]
    if len(parts) != 5 or any(not re.fullmatch(r"[0-9]+", part) for part in parts):
        raise UsageError(
            f"MIMAWARI_DETECTOR_STAGE_SECONDS が不正: {raw!r}"
            "（秒の正の整数5個をカンマ区切り、例 600,1800,7200,21600,86400）")
    values = tuple(int(part) for part in parts)
    if any(value <= 0 for value in values):
        raise UsageError(
            f"MIMAWARI_DETECTOR_STAGE_SECONDS は正の整数にすること: {raw!r}")
    if any(values[i] >= values[i + 1] for i in range(len(values) - 1)):
        raise UsageError(
            f"MIMAWARI_DETECTOR_STAGE_SECONDS は厳密に昇順にすること"
            f"（等しい隣も不可）: {raw!r}")
    _STAGES = values
    return _STAGES


PERMANENT_STATUSES = {404, 410}


class VisibleText(HTMLParser):
    def __init__(self):
        super().__init__(convert_charrefs=True)
        self.parts = []
        self.skip_depth = 0

    def handle_starttag(self, tag, attrs):
        if tag in {"script", "style", "noscript", "svg"}:
            self.skip_depth += 1
        elif tag in {"br", "p", "div", "li", "article", "section", "tr"}:
            self.parts.append("\n")

    def handle_endtag(self, tag):
        if tag in {"script", "style", "noscript", "svg"} and self.skip_depth:
            self.skip_depth -= 1
        elif tag in {"p", "div", "li", "article", "section", "tr"}:
            self.parts.append("\n")

    def handle_data(self, data):
        if not self.skip_depth:
            self.parts.append(data)


def fingerprint(html):
    parser = VisibleText()
    parser.feed(html)
    text = "".join(parser.parts)
    text = re.sub(r"勢い\s*[\d,]+/日", "", text)
    text = re.sub(
        r"最終更新[:：]\s*\d{4}/\d{2}/\d{2}(?:\([^)]*\))?\s*"
        r"\d{2}:\d{2}:\d{2}(?:\.\d+)?",
        "",
        text,
    )
    lines = [re.sub(r"\s+", " ", line).strip() for line in text.splitlines()]
    normalized = "\n".join(line for line in lines if line)
    return hashlib.sha256(normalized.encode("utf-8")).hexdigest()


def parse_time(value):
    if not isinstance(value, str):
        return None
    try:
        dt = datetime.fromisoformat(value)
    except ValueError:
        return None
    return dt if dt.tzinfo else dt.replace(tzinfo=tz())


def iso(dt):
    return dt.astimezone(tz()).isoformat() if dt else None


def interval_secs(last_changed_at, now):
    age = (now - last_changed_at).total_seconds() if last_changed_at else 0
    day = 86400
    stages = stage_seconds()
    if age <= day:
        return stages[0]
    if age <= 3 * day:
        return stages[1]
    if age <= 7 * day:
        return stages[2]
    if age <= 30 * day:
        return stages[3]
    return stages[4]


def new_entry(now, fp=None):
    return {
        "fingerprint": fp,
        "last_changed_at": iso(now),
        "last_detected_change_at": None,
        "last_checked_at": None,
        "next_check_at": iso(now),
        "check_interval_secs": stage_seconds()[0],
        "status": "active",
        "consecutive_failures": 0,
        "permanent_failures": 0,
        "first_permanent_failure_at": None,
        "last_failure_at": None,
        "last_http_status": None,
    }


def migrate_state(old, now):
    """Accept v2 or the legacy {thread_id: fingerprint} mapping.

    Legacy threads keep their fingerprint; unknown change time starts at
    migration time (the safe first stage), due immediately.
    """
    if isinstance(old, dict) and isinstance(old.get("threads"), dict):
        threads = {}
        for tid, entry in old["threads"].items():
            if str(tid).isdigit() and isinstance(entry, dict):
                merged = new_entry(now)
                merged.update(entry)
                threads[str(tid)] = merged
        return {"version": 2, "threads": threads}
    threads = {}
    if isinstance(old, dict):
        for tid, fp in old.items():
            if str(tid).isdigit() and isinstance(fp, str):
                threads[str(tid)] = new_entry(now, fp)
    return {"version": 2, "threads": threads}


def known_thread_ids(data):
    ids = set()
    for item in data.get("my_threads", []):
        if isinstance(item, dict) and str(item.get("thread_id", "")).isdigit():
            ids.add(str(item["thread_id"]))
    starred = data.get("starred_threads", {})
    if isinstance(starred, dict):
        ids.update(str(k) for k in starred if str(k).isdigit())
    elif isinstance(starred, list):
        for item in starred:
            if isinstance(item, dict) and str(item.get("thread_id", "")).isdigit():
                ids.add(str(item["thread_id"]))
    retired = data.get("retired_threads", {})
    if isinstance(retired, dict):
        ids -= {str(k) for k in retired}
    elif isinstance(retired, list):
        for item in retired:
            if isinstance(item, dict):
                ids.discard(str(item.get("thread_id", "")))
            else:
                ids.discard(str(item))
    return sorted(ids, key=int)


def fetch(thread_id):
    """Return (http_status_or_None, html). Network errors raise."""
    completed = subprocess.run(
        [
            "curl", "--silent", "--show-error",
            "--max-time", "10", "--max-redirs", "0",
            "--user-agent", "Muse-25ch-detector/1.0",
            "--write-out", "\n%{http_code}",
            f"https://25ch.jp/thread/{thread_id}",
        ],
        check=True, capture_output=True, text=True,
        encoding="utf-8", errors="replace", timeout=15,
    )
    body, _, code = completed.stdout.rpartition("\n")
    return (int(code) if code.strip().isdigit() else None), body


def jitter_secs(thread_id):
    """スレid由来の決定的ジッター（0〜179秒）。同じスレでは毎回同じ。"""
    return (int(thread_id) * 37) % 180 if str(thread_id).isdigit() else 0


def avoid_top_of_hour(moment, thread_id):
    """毎時00〜04分に落ちる定期取得を05分以降へずらす。"""
    moment = moment.astimezone(tz())
    if moment.minute < 5:
        moment = moment.replace(minute=5, second=0, microsecond=0) + timedelta(
            seconds=jitter_secs(thread_id) % 120)
    return moment


def schedule(entry, now, delay=None, thread_id="0"):
    secs = interval_secs(parse_time(entry.get("last_changed_at")), now)
    entry["check_interval_secs"] = secs
    target = now + timedelta(
        seconds=(delay if delay is not None else secs) + jitter_secs(thread_id))
    entry["next_check_at"] = iso(avoid_top_of_hour(target, thread_id))


def run(ids, state, now, fetch_fn=fetch):
    threads = state["threads"]
    changed, baseline, failures, checked, skipped = [], [], [], [], []
    for tid in ids:
        entry = threads.get(tid)
        if entry is None:
            entry = threads[tid] = new_entry(now)
        due = parse_time(entry.get("next_check_at"))
        if due and due > now:
            skipped.append(tid)
            continue
        checked.append(tid)
        entry["last_checked_at"] = iso(now)
        status, html, error = None, "", None
        try:
            status, html = fetch_fn(tid)
        except Exception as exc:  # network/timeout: temporary
            error = type(exc).__name__
        entry["last_http_status"] = status
        if error or status != 200:
            entry["consecutive_failures"] = entry.get("consecutive_failures", 0) + 1
            entry["last_failure_at"] = iso(now)
            failures.append({"thread_id": tid, "http_status": status, "error": error})
            if status in PERMANENT_STATUSES:
                if not entry.get("first_permanent_failure_at"):
                    entry["first_permanent_failure_at"] = iso(now)
                entry["permanent_failures"] = entry.get("permanent_failures", 0) + 1
                first = parse_time(entry["first_permanent_failure_at"])
                if entry["permanent_failures"] >= 3 and first and now - first >= timedelta(hours=24):
                    entry["status"] = "unavailable_candidate"
                    schedule(entry, now, delay=86400, thread_id=tid)
                else:
                    schedule(entry, now, delay=21600, thread_id=tid)
            else:
                schedule(entry, now, delay=1800, thread_id=tid)
            continue
        current = fingerprint(html)
        entry.update(status="active", consecutive_failures=0, permanent_failures=0,
                     first_permanent_failure_at=None)
        if not entry.get("fingerprint"):
            entry["fingerprint"] = current
            entry["last_changed_at"] = iso(now)
            baseline.append(tid)
        elif entry["fingerprint"] != current:
            entry["fingerprint"] = current
            entry["last_changed_at"] = iso(now)  # reset to the first stage
            entry["last_detected_change_at"] = iso(now)
            changed.append(tid)
        schedule(entry, now, thread_id=tid)
    # Keep entries for currently known threads only; retired/removed ids
    # are recorded in the watch state, not patrolled here.
    state["threads"] = {tid: threads[tid] for tid in ids if tid in threads}
    candidates = [t for t in ids if state["threads"].get(t, {}).get("status") == "unavailable_candidate"]
    return {"checked_thread_ids": checked, "skipped_thread_ids": skipped,
            "changed_thread_ids": changed, "baseline_thread_ids": baseline,
            "failures": failures, "unavailable_candidate_thread_ids": candidates}


def load_state(path):
    return load_state_with_warning(path)[0]


def load_state_with_warning(path):
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except FileNotFoundError:
        return {}, None
    except (json.JSONDecodeError, OSError) as exc:
        # 壊れた状態は空として再baselineするが、黙って飛ばさない。
        return {}, f"detector state unreadable, re-baselined: {type(exc).__name__}"
    if not isinstance(data, dict):
        return {}, "detector state was not an object, re-baselined"
    return data, None


def detector_state_path(dry):
    """本番パスと dry パス。dry は常に本番と別ファイル。

    明示された dry パスでも導出パスでも、resolve 後（シンボリック
    リンクや ".." を畳んだ後）に本番と同一なら設定ミスとして拒否する。
    dry 実行が本番状態を書く事故を、名前の見た目でなく実体で止める。
    """
    production = Path(os.environ.get(
        "MIMAWARI_DETECTOR_STATE",
        HOME / "hooks/state/25ch-watch-detector.json")).expanduser()
    if not dry:
        return production
    dry_env = os.environ.get("MIMAWARI_DETECTOR_DRY_STATE")
    candidate = (Path(dry_env).expanduser() if dry_env else
                 production.with_name(production.stem + ".dry" + production.suffix))
    if candidate.resolve() == production.resolve():
        raise UsageError(
            "dry 状態パスが本番と同一ファイルを指している"
            f"（dry: {candidate} / 本番: {production}）。"
            "MIMAWARI_DETECTOR_DRY_STATE を本番と別ファイルにすること")
    return candidate


def save_state(path, state):
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp = tempfile.mkstemp(dir=path.parent, prefix=path.name + ".", suffix=".tmp")
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as f:
            json.dump(state, f, ensure_ascii=False, indent=2, sort_keys=True)
            f.write("\n")
        os.replace(tmp, path)
    finally:
        if os.path.exists(tmp):
            os.unlink(tmp)


def main():
    dry = os.environ.get("HATCH_HOOK_DRY_RUN") == "1"
    try:
        # 設定ミス（余分な引数・TZ・段階間隔・dry=本番）は状態を読む前に
        # 全部止める。状態が読めない回でも設定ミスが silent に化けない。
        if len(sys.argv) > 1:
            raise UsageError(
                f"このスクリプトは引数を取らない（設定は全部環境変数）: {sys.argv[1:]!r}")
        now = datetime.now(tz())
        stage_seconds()
        state_path = detector_state_path(dry)
    except UsageError as exc:
        print(json.dumps({"ok": False, "error": str(exc)}, ensure_ascii=False),
              file=sys.stderr)
        return 2
    try:
        ids = known_thread_ids(json.loads(WATCH_STATE.read_text(encoding="utf-8")))
    except Exception as exc:
        print(json.dumps({"decision": "silent",
                          "reason": "25ch detector could not read the watch state",
                          "payload": {"error": type(exc).__name__, "dry_run": dry}},
                         ensure_ascii=False))
        return 0
    raw_state, state_warning = load_state_with_warning(state_path)
    state = migrate_state(raw_state, now)
    payload = run(ids, state, now)
    payload["dry_run"] = dry
    payload["state_warning"] = state_warning
    save_state(state_path, state)
    if payload["changed_thread_ids"]:
        decision = "wake"
        reason = "Known 2.5ch threads changed: " + ", ".join(payload["changed_thread_ids"])
    else:
        decision = "silent"
        reason = "No due known 2.5ch thread changed"
    print(json.dumps({"decision": decision, "reason": reason, "payload": payload},
                     ensure_ascii=False))
    return 0


if __name__ == "__main__":
    sys.exit(main())
