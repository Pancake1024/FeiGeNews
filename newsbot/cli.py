from __future__ import annotations

import argparse
import os
import sys
from datetime import datetime, timezone

from newsbot.compose import weighted_len
from newsbot.pipeline import (
    LOCK_PATH,
    ROOT,
    choose,
    load_candidates,
    log_event,
    make_pending,
    max_age,
    normalize_pending,
    min_interval,
    open_state,
    pending_usable,
    write_pending_file,
)
from newsbot.rss import fetch_feed
from newsbot.sources import load_feeds
from newsbot.store import FileLock
from newsbot.xpost import (
    ApiError,
    CredentialsError,
    DependencyError,
    credential_flags,
    ensure_ready,
    publish_item,
    verify_account,
)


def main(argv: list[str] | None = None) -> int:
    _configure_stdio()
    load_env_file()
    parser = argparse.ArgumentParser(
        prog="newsbot",
        description="收集一条世界新闻，整理成推文。默认只生成草稿，不会发帖。",
        formatter_class=argparse.RawDescriptionHelpFormatter,
        epilog=(
            "示例：\n"
            "  .\\scripts\\run.ps1                 查看或生成草稿\n"
            "  .\\scripts\\run.ps1 next --latest   按当前规则重新挑选\n"
            "  .\\scripts\\run.ps1 post            发到你自己的 X 账号\n"
            "  .\\scripts\\run.ps1 skip            跳过当前草稿\n"
            "  .\\scripts\\run.ps1 doctor          检查新闻源和密钥\n"
        ),
    )
    commands = parser.add_subparsers(dest="cmd")

    next_cmd = commands.add_parser("next", help="选出下一条草稿")
    next_cmd.add_argument(
        "--latest",
        action="store_true",
        help="按当前规则重新挑选一条",
    )
    commands.add_parser("post", help="把当前草稿发到 X；没有草稿时按当前规则选一条")
    commands.add_parser("auto", help="自动运行：优先转载关注账号，否则发最重要的一条新闻")
    commands.add_parser("skip", help="跳过当前草稿并另选一条")
    commands.add_parser("history", help="查看最近的处理记录")
    commands.add_parser("doctor", help="检查新闻源和 X 密钥")

    resolve_cmd = commands.add_parser("resolve", help="补记上一次不确定的发送结果")
    resolve_cmd.add_argument("--posted", default="", help="已经发出时，填推文编号")
    resolve_cmd.add_argument("--failed", action="store_true", help="确认没有发出")

    parser.set_defaults(cmd="next")
    args = parser.parse_args(argv)
    try:
        if args.cmd == "post":
            return command_post()
        if args.cmd == "auto":
            return command_post(exact_draft=False)
        if args.cmd == "skip":
            return command_skip()
        if args.cmd == "history":
            return command_history()
        if args.cmd == "doctor":
            return command_doctor()
        if args.cmd == "resolve":
            return command_resolve(args.posted.strip(), args.failed)
        return command_next(getattr(args, "latest", False))
    except TimeoutError as error:
        print(error)
        return 1


def command_next(latest: bool) -> int:
    if open_state().posting:
        return _uncertain()

    stories, warnings = load_candidates()
    now = datetime.now(timezone.utc)
    age = max_age()
    with FileLock(LOCK_PATH):
        state = open_state()
        if state.posting:
            return _uncertain()
        current = state.pending if pending_usable(state.pending, now, age) else None
        chosen = (
            choose(
                stories,
                _ids_without(state, "id"),
                _ids_without(state, "title_key"),
                now,
                age,
            )
            if stories
            else None
        )
        newer = False
        if current is None and chosen is None:
            state.pending = None
            state.save()
            write_pending_file(None)
            pending = None
        elif current is not None and not _prefer_repost(current, chosen) and (
            not latest or chosen is None or chosen.id == current.get("id")
        ):
            pending = normalize_pending(current)
            newer = bool(chosen and chosen.id != pending.get("id"))
            if pending is not current:
                state.pending = pending
                state.save()
            write_pending_file(pending)
        else:
            try:
                pending = make_pending(chosen, now)
            except ValueError as error:
                print(error)
                return 1
            state.pending = pending
            state.save()
            write_pending_file(pending)

    _print_warnings(warnings)
    if pending is None:
        if not stories:
            print("没有读到新闻。")
            log_event("next failed")
            return 1
        print(f"过去 {int(age.total_seconds() // 3600)} 小时内没有还没处理过的新闻。")
        log_event("next empty")
        return 0

    if pending.get("kind") == "repost":
        print("下一条待发（转载关注账号，还没有发送）")
    elif pending.get("summarized"):
        print("下一条待发（已按重要性挑选并总结，还没有发送）")
    else:
        print("下一条待发（还没有发送）")
    print()
    print(pending["text"])
    print()
    print(f"长度：{weighted_len(pending['text'])} / 280")
    if pending.get("summarized"):
        print("正文是纯文字总结，来源写在句子里，不含链接。")
    elif pending.get("summary_note"):
        print(pending["summary_note"])
    if pending.get("published"):
        print(f"新闻时间：{fmt_time(pending['published'])}")
    print()
    print("确认发送：.\\scripts\\run.ps1 post")
    print("换一条：.\\scripts\\run.ps1 skip")
    if newer and getattr(chosen, "kind", "") == "repost":
        print("有关注账号的新内容。换成它：.\\scripts\\run.ps1 next --latest")
    elif newer:
        print("还有另一条候选。重新挑选：.\\scripts\\run.ps1 next --latest")
    if pending.get("kind") == "repost":
        print("确认后会发成纯文字，不带原帖链接。")
    log_event(f"next {pending.get('source')} {pending.get('title')}")
    return 0


def command_post(exact_draft: bool = True) -> int:
    try:
        ensure_ready()
    except (CredentialsError, DependencyError) as error:
        print(error)
        print("密钥写在项目目录的 .env 里，格式见 .env.example。")
        log_event("post missing credentials")
        return 2

    now = datetime.now(timezone.utc)
    with FileLock(LOCK_PATH):
        state = open_state()
        if state.posting:
            return _uncertain()
        if _wait_message(state, now):
            return 0
        pending = state.pending if pending_usable(state.pending, now, max_age()) else None

    upgrade = pending is not None and not exact_draft and pending.get("kind") != "repost"
    if pending is None or upgrade:
        stories, warnings = load_candidates()
        _print_warnings(warnings)
        now = datetime.now(timezone.utc)
        with FileLock(LOCK_PATH):
            state = open_state()
            if state.posting:
                return _uncertain()
            if _wait_message(state, datetime.now(timezone.utc)):
                return 0
            chosen = choose(
                stories,
                _ids_without(state, "id"),
                _ids_without(state, "title_key"),
                now,
                max_age(),
            )
            if upgrade and not (chosen and chosen.kind == "repost"):
                if not pending_usable(state.pending, datetime.now(timezone.utc), max_age()):
                    print("草稿刚刚变了，请再运行一次 post。")
                    return 1
                pending = state.pending
            elif chosen is None:
                print("没有可发的内容。")
                log_event("post empty")
                return 0
            else:
                try:
                    pending = make_pending(chosen, now)
                except ValueError as error:
                    print(error)
                    return 1
            _arm(state, pending)
    else:
        with FileLock(LOCK_PATH):
            state = open_state()
            if state.posting:
                return _uncertain()
            if _wait_message(state, datetime.now(timezone.utc)):
                return 0
            if not pending_usable(state.pending, datetime.now(timezone.utc), max_age()):
                print("草稿刚刚变了，请再运行一次 post。")
                return 1
            pending = state.pending
            _arm(state, pending)

    if weighted_len(pending["text"]) > 280:
        _restore(pending)
        print("文案超过 280，已取消发送。")
        return 1

    try:
        tweet_id, sent_as = publish_item(pending)
    except (CredentialsError, DependencyError) as error:
        _restore(pending)
        print(error)
        log_event("post missing credentials")
        return 2
    except ApiError as error:
        if error.retryable:
            _restore(pending)
        else:
            _finish(pending, "failed", "")
        print(error)
        log_event(f"post error {error}")
        return 1

    _finish(pending, "posted", tweet_id)
    if sent_as == "retweet":
        print("已转帖。")
        print(pending.get("url") or "")
    else:
        print("已发送。")
        print(f"https://x.com/i/web/status/{tweet_id}")
    log_event(f"posted {sent_as} {tweet_id} {pending.get('title')}")
    return 0


def command_skip() -> int:
    now = datetime.now(timezone.utc)
    with FileLock(LOCK_PATH):
        state = open_state()
        if state.posting:
            return _uncertain()
        pending = state.pending
        if pending:
            record = dict(pending)
            record["status"] = "skipped"
            record["at"] = now.isoformat()
            state.records.append(record)
            state.pending = None
            state.save()
            write_pending_file(None)
            print(f"已跳过：{pending.get('source')} {pending.get('title')}")
            log_event(f"skip {pending.get('title')}")
        else:
            print("当前没有草稿，改为另找一条。")
    return command_next(False)


def command_history() -> int:
    state = open_state()
    if state.posting:
        print("有一笔发送结果还没记完。先到 X 上确认，再用 resolve 补记。")
        print()
    if state.pending:
        print(f"当前草稿：{state.pending.get('source')} {state.pending.get('title')}")
        print()
    if not state.records:
        print("还没有记录。")
        return 0
    labels = {"posted": "已发", "skipped": "跳过", "failed": "失败", "pending": "草稿"}
    for item in reversed(state.records[-15:]):
        label = labels.get(item.get("status"), item.get("status"))
        print(f"{fmt_time(item.get('at'))}  {label}  {item.get('source')}  {item.get('title')}")
    return 0


def _prefer_repost(current: dict, chosen) -> bool:
    return bool(
        chosen is not None
        and getattr(chosen, "kind", "") == "repost"
        and current.get("kind") != "repost"
    )


def command_doctor() -> int:
    print("新闻源")
    healthy = 0
    feeds = load_feeds()
    if not feeds:
        print("  没有启用的新闻源。")
    for index, feed in enumerate(feeds):
        try:
            count = len(fetch_feed(feed, index))
        except Exception as error:
            detail = str(error).strip().splitlines()
            text = detail[0][:120] if detail else error.__class__.__name__
            print(f"  {feed.name:<12} 失败  {text}")
            continue
        healthy += 1
        print(f"  {feed.name:<12} 正常  {count} 条")

    print()
    print("关注账号")
    from newsbot.watch import load_watch_config

    watched = load_watch_config()
    if not watched.accounts:
        print("  未配置。编辑项目目录里的「关注账号.txt」。")
    else:
        for account in watched.accounts:
            if account.keywords:
                words = "、".join(account.keywords)
                print(f"  @{account.handle}  关键词：{words}")
            else:
                print(f"  @{account.handle}  原创推文")
        if watched.excludes:
            print("  排除：" + "、".join(watched.excludes))
        for error in watched.errors:
            print(f"  {error}")
    print()
    print("AI 总结")
    from newsbot.summarize import SummaryError, ai_configured, ai_status, probe

    print(f"  {ai_status()}")
    if ai_configured():
        try:
            print(f"  {probe()}")
        except SummaryError as error:
            print(f"  连接失败：{error}")
    print()
    print("X 发帖")
    flags = credential_flags()
    for name, present in flags.items():
        print(f"  {name:<24} {'已填写' if present else '未填写'}")
    if not all(flags.values()):
        print()
        print("在 .env 里填入 OAuth 2.0 的 Client ID、Client Secret、Access Token 和 Refresh Token 后才能发帖。")
        print("它们在 Keys and tokens 的 OAuth 2.0 keys 里。不要填 Bearer Token。")
        return 0 if healthy else 1
    try:
        username = verify_account()
    except (CredentialsError, DependencyError, ApiError) as error:
        print()
        print(error)
        return 1
    print()
    print(f"密钥可用，将发到 @{username}")
    return 0 if healthy else 1


def command_resolve(posted_id: str, failed: bool) -> int:
    if not posted_id and not failed:
        print("请指定 --posted 推文编号，或加上 --failed。")
        return 2
    with FileLock(LOCK_PATH):
        state = open_state()
        posting = state.posting
        if not posting:
            print("没有一笔结果不确定的发送。")
            return 0
        record = dict(posting)
        record["at"] = datetime.now(timezone.utc).isoformat()
        if failed:
            record["status"] = "failed"
            record["tweet_id"] = ""
            print("已记为发送失败。")
        else:
            record["status"] = "posted"
            record["tweet_id"] = posted_id
            print(f"已补记为已发送：{posted_id}")
        state.records.append(record)
        state.posting = None
        state.save()
        write_pending_file(None)
    return 0


def _wait_message(state, now: datetime) -> bool:
    last = state.last_posted_at()
    wait = min_interval()
    if last is None or now - last >= wait:
        return False
    minutes = max(1, int((wait - (now - last)).total_seconds() // 60))
    print(f"距离上一条不足间隔，大约 {minutes} 分钟后再发。")
    log_event("post wait")
    return True


def _arm(state, pending: dict) -> None:
    state.posting = pending
    state.pending = None
    state.save()
    write_pending_file(None)


def _restore(pending: dict) -> None:
    with FileLock(LOCK_PATH):
        state = open_state()
        if not state.posting or state.posting.get("id") != pending.get("id"):
            return
        state.pending = pending
        state.posting = None
        state.save()
        write_pending_file(pending)


def _finish(pending: dict, status: str, tweet_id: str) -> None:
    with FileLock(LOCK_PATH):
        state = open_state()
        if state.posting and state.posting.get("id") not in {None, pending.get("id")}:
            return
        record = dict(pending)
        record["status"] = status
        record["tweet_id"] = tweet_id
        record["at"] = datetime.now(timezone.utc).isoformat()
        state.records.append(record)
        state.posting = None
        state.pending = None
        state.save()
        write_pending_file(None)


def _ids_without(state, field: str) -> set[str]:
    found = {item.get(field) for item in state.records if item.get(field)}
    if state.posting and state.posting.get(field):
        found.add(state.posting[field])
    return found


def _uncertain() -> int:
    print("上一次发送没有记完结果。请先打开 X 确认那条是否已经发出。")
    print("如果发出了：.\\scripts\\run.ps1 resolve --posted 推文编号")
    print("如果没发出：.\\scripts\\run.ps1 resolve --failed")
    return 2


def _print_warnings(warnings: list[str]) -> None:
    for warning in warnings:
        print(f"提醒：{warning}")


def fmt_time(value: str | None) -> str:
    if not value:
        return ""
    try:
        parsed = datetime.fromisoformat(value)
    except ValueError:
        return value
    if parsed.tzinfo is None:
        parsed = parsed.replace(tzinfo=timezone.utc)
    return parsed.astimezone().strftime("%Y-%m-%d %H:%M")


def load_env_file(override: bool = False) -> None:
    path = ROOT / ".env"
    if not path.exists():
        return
    for line in path.read_text(encoding="utf-8-sig").splitlines():
        text = line.strip()
        if not text or text.startswith("#") or "=" not in text:
            continue
        key, value = text.split("=", 1)
        key = key.strip()
        value = value.strip().strip('"').strip("'")
        if key and (override or key not in os.environ):
            os.environ[key] = value


def _configure_stdio() -> None:
    for stream in (sys.stdout, sys.stderr):
        reconfigure = getattr(stream, "reconfigure", None)
        if reconfigure is None:
            continue
        try:
            reconfigure(encoding="utf-8", errors="replace")
        except Exception:
            pass
