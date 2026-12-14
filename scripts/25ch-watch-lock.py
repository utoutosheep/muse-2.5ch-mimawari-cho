#!/usr/bin/env python3
"""Shared run lock for the 2.5ch hook patrol and hourly insurance patrol.

Acquire is atomic because only one process can create the lock directory.
A stale lock is first renamed (also atomic on the same filesystem) before
it is removed, so two contenders cannot both delete a fresh replacement.
Release only removes the lock when the caller's token matches owner.json.

Configuration (environment, so cron and hook can pass one identical set):
MIMAWARI_LOCK_DIR, MIMAWARI_TZ (default Asia/Tokyo) and
MIMAWARI_STALE_LOCK_MINUTES (default 25; --stale-minutes overrides it).
A lock whose age is >= the stale limit is taken over (exactly 25 minutes
counts as stale). Contention is retried 4 times. Refusal, a wrong token
and releasing an absent lock all exit 0: judge by the JSON
(acquired/released), never by the exit code alone. Usage and
configuration mistakes -- argparse errors (unknown flags, a missing
subcommand or token, a non-numeric --stale-minutes; --help stays plain
text, exit 0), a bad MIMAWARI_TZ, and a stale limit that is not a
positive finite number -- print {"ok": false, "error": ...} to stderr
and exit 2. Filesystem failures while taking or releasing the lock are
not configuration mistakes and are not folded into that shape.
--lock-dir goes before the subcommand; --trigger is any short string.
"""

import argparse
import json
import math
import os
import shutil
import sys
import time
import uuid
from datetime import datetime
from pathlib import Path
from zoneinfo import ZoneInfo

DEFAULT_LOCK = Path(os.environ.get("MIMAWARI_LOCK_DIR", Path.home() / "workspace/ops/25ch-watch.lock")).expanduser()
_TZ = None


class UsageError(Exception):
    pass


class JsonArgumentParser(argparse.ArgumentParser):
    """argparse のエラーも {"ok": false, ...}＋終了コード2に寄せる。"""

    def error(self, message):
        print(json.dumps({"ok": False, "error": message}, ensure_ascii=False),
              file=sys.stderr)
        raise SystemExit(2)


def tz():
    global _TZ
    if _TZ is None:
        name = os.environ.get("MIMAWARI_TZ", "Asia/Tokyo")
        try:
            _TZ = ZoneInfo(name)
        except Exception as exc:
            raise UsageError(f"MIMAWARI_TZ が不正: {name!r}") from exc
    return _TZ


def stale_minutes_from(cli_value):
    raw = cli_value if cli_value is not None else os.environ.get(
        "MIMAWARI_STALE_LOCK_MINUTES", "25")
    try:
        value = float(raw)
    except (TypeError, ValueError) as exc:
        raise UsageError(
            f"ロック引き継ぎ分数が数値でない: {raw!r}"
            "（MIMAWARI_STALE_LOCK_MINUTES / --stale-minutes、数値のみ）") from exc
    if not math.isfinite(value) or value <= 0:
        raise UsageError(f"ロック引き継ぎ分数は正の有限な数にすること: {raw!r}")
    return value


def emit(payload):
    print(json.dumps(payload, ensure_ascii=False))


def read_owner(lock_dir):
    try:
        data = json.loads((lock_dir / "owner.json").read_text(encoding="utf-8"))
        return data if isinstance(data, dict) else {}
    except (FileNotFoundError, json.JSONDecodeError, OSError):
        return {}


def lock_age_seconds(lock_dir, now):
    owner = read_owner(lock_dir)
    started = owner.get("started_epoch")
    if isinstance(started, (int, float)):
        return max(0.0, now - float(started)), owner
    try:
        return max(0.0, now - lock_dir.stat().st_mtime), owner
    except FileNotFoundError:
        return 0.0, owner


def acquire(lock_dir, trigger, stale_minutes):
    lock_dir.parent.mkdir(parents=True, exist_ok=True)
    token = uuid.uuid4().hex
    stale_seconds = stale_minutes * 60

    for _ in range(4):
        now = time.time()
        try:
            lock_dir.mkdir()
        except FileExistsError:
            age, owner = lock_age_seconds(lock_dir, now)
            if age < stale_seconds:
                emit({
                    "acquired": False,
                    "reason": "another patrol holds the lock",
                    "lock_dir": str(lock_dir),
                    "age_seconds": round(age, 1),
                    "owner_trigger": owner.get("trigger"),
                    "owner_started_at": owner.get("started_at"),
                })
                return 0
            # Only the contender that successfully renames this exact stale
            # directory may clear it. A loser simply retries mkdir.
            stale_dir = lock_dir.with_name(f"{lock_dir.name}.stale.{token}")
            try:
                os.rename(lock_dir, stale_dir)
            except (FileNotFoundError, FileExistsError, OSError):
                continue
            shutil.rmtree(stale_dir, ignore_errors=True)
            continue

        started_at = datetime.fromtimestamp(now, tz()).isoformat()
        owner = {
            "token": token,
            "trigger": trigger,
            "started_at": started_at,
            "started_epoch": now,
        }
        (lock_dir / "owner.json").write_text(
            json.dumps(owner, ensure_ascii=False, indent=2) + "\n",
            encoding="utf-8",
        )
        emit({
            "acquired": True,
            "token": token,
            "lock_dir": str(lock_dir),
            "trigger": trigger,
            "started_at": started_at,
        })
        return 0

    emit({
        "acquired": False,
        "reason": "lock contention did not settle",
        "lock_dir": str(lock_dir),
    })
    return 0


def release(lock_dir, token):
    owner = read_owner(lock_dir)
    if not lock_dir.exists():
        emit({"released": False, "reason": "lock is absent", "lock_dir": str(lock_dir)})
        return 0
    if owner.get("token") != token:
        emit({
            "released": False,
            "reason": "token does not match the current owner",
            "lock_dir": str(lock_dir),
        })
        return 0
    shutil.rmtree(lock_dir)
    emit({"released": True, "lock_dir": str(lock_dir)})
    return 0


def main():
    parser = JsonArgumentParser()
    parser.add_argument("--lock-dir", type=Path, default=DEFAULT_LOCK,
                        help="ロック配置（サブコマンドより前に置く。既定は MIMAWARI_LOCK_DIR）")
    sub = parser.add_subparsers(dest="command", required=True,
                                parser_class=JsonArgumentParser)
    p_acquire = sub.add_parser("acquire")
    p_acquire.add_argument("--trigger", default="unknown")
    p_acquire.add_argument("--stale-minutes", type=float, default=None,
                           help="既定は環境変数 MIMAWARI_STALE_LOCK_MINUTES、それも無ければ25")
    p_release = sub.add_parser("release")
    p_release.add_argument("token")
    args = parser.parse_args()

    try:
        tz()  # 設定ミスはロックに触れる前に JSON＋終了コード2で止める
        if args.command == "acquire":
            return acquire(args.lock_dir, args.trigger,
                           stale_minutes_from(args.stale_minutes))
        return release(args.lock_dir, args.token)
    except UsageError as exc:
        print(json.dumps({"ok": False, "error": str(exc)}, ensure_ascii=False),
              file=sys.stderr)
        return 2


if __name__ == "__main__":
    sys.exit(main())
