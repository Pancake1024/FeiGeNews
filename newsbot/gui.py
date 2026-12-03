from __future__ import annotations

import io
import os
import sys
import threading
from datetime import datetime, timezone
import tkinter as tk
import tkinter.font as tkfont
from contextlib import redirect_stderr, redirect_stdout
from tkinter import messagebox, ttk

from newsbot.cli import load_env_file, main as cli_main
from newsbot.single_instance import SingleInstance
from newsbot.paths import app_dir
from newsbot.pipeline import min_interval, next_publish_at, open_state, post_interval_minutes
from newsbot.schedule_win import (
    install_task,
    remove_task,
    set_enabled,
    supported,
    status_text,
    task_snapshot,
)
from newsbot.sources import load_feed_entries, save_feed_entries
from newsbot.watch import HANDLE_RE, WATCH_PATH, load_watch_config

ENV_PATH = app_dir() / ".env"
ENV_KEYS = (
    ("X_CLIENT_ID", "Client ID"),
    ("X_CLIENT_SECRET", "Client Secret"),
    ("X_ACCESS_TOKEN", "Access Token"),
    ("X_REFRESH_TOKEN", "Refresh Token"),
)


def run_gui() -> None:
    instance = SingleInstance("FeiGeNews")
    if not instance.primary:
        instance.request_focus("FeiGeNews")
        return
    root = tk.Tk()
    app = App(root)

    def watch_second_launch() -> None:
        if instance.was_requested():
            app._restore_from_tray()
        root.after(200, watch_second_launch)

    root.after(200, watch_second_launch)
    root.mainloop()


class App:
    def __init__(self, root: tk.Tk):
        self.root = root
        self.busy = False
        self.buttons: list[ttk.Button] = []
        self.font = _ui_font()
        root.title("FeiGeNews")
        root.geometry("960x760")
        root.minsize(820, 620)
        self._style()
        self._build()
        self._load_settings()
        self._show_saved_draft()
        self._load_history()
        self._countdown_tick = 0
        self._task_next = None
        self._task_state = ""
        self._task_known = False
        self._querying_task = False
        self._tray = None
        self._tray_after = None
        self._hiding_to_tray = False
        self._show_task_status()
        self._tick_countdown()
        root.protocol("WM_DELETE_WINDOW", self._on_close)
        if sys.platform == "win32":
            root.bind("<Unmap>", self._minimize_to_tray)

    def _style(self) -> None:
        style = ttk.Style()
        if sys.platform == "win32":
            style.theme_use("vista")
        style.configure("TButton", padding=(10, 6))
        style.configure("TLabel", font=(self.font, 10))
        style.configure("Title.TLabel", font=(self.font, 16, "bold"))
        style.configure("Countdown.TLabel", font=(self.font, 14, "bold"))
        style.configure("Hint.TLabel", font=(self.font, 9), foreground="#555555")

    def _build(self) -> None:
        frame = ttk.Frame(self.root, padding=12)
        frame.pack(fill="both", expand=True)
        ttk.Label(frame, text="FeiGeNews", style="Title.TLabel").pack(anchor="w")
        ttk.Label(
            frame,
            text="获取草稿、发帖、填写密钥和关注账号、查看历史。最小化会收到托盘；关掉窗口会先暂停自动发布。",
            style="Hint.TLabel",
        ).pack(anchor="w", pady=(2, 10))

        self.notebook = ttk.Notebook(frame)
        self.notebook.pack(fill="both", expand=True)
        self.notebook.bind("<<NotebookTabChanged>>", self._tab_changed)
        self._build_publish(self._tab("发布"))
        self._build_settings(self._tab("配置"))
        self._build_history(self._tab("历史"))
        self._build_schedule(self._tab("自动运行"))

        self.status = ttk.Label(frame, text="就绪", relief="sunken", anchor="w", padding=(6, 3))
        self.status.pack(fill="x", pady=(8, 0))

    def _tab(self, title: str) -> ttk.Frame:
        page = ttk.Frame(self.notebook, padding=10)
        self.notebook.add(page, text=title)
        return page

    def _build_publish(self, page: ttk.Frame) -> None:
        self.next_post = ttk.Label(page, text="下次发布：计算中…", style="Countdown.TLabel")
        self.next_post.pack(anchor="w", pady=(0, 6))
        self.draft_meta = ttk.Label(page, text="还没有草稿。", style="Hint.TLabel")
        self.draft_meta.pack(anchor="w")
        self.draft = _text(page, height=12)
        self.draft.pack(fill="both", expand=True, pady=8)
        row = ttk.Frame(page)
        row.pack(fill="x")
        self._button(row, "获取草稿", lambda: self._run_cli(["next"], self._after_draft)).pack(side="left")
        self._button(row, "重新挑选", lambda: self._run_cli(["next", "--latest"], self._after_draft)).pack(
            side="left", padx=6
        )
        self._button(row, "换一条", lambda: self._run_cli(["skip"], self._after_draft)).pack(side="left")
        self._button(row, "发帖", self._confirm_post).pack(side="left", padx=6)
        self.output = _text(page, height=8)
        self.output.pack(fill="both", expand=True, pady=(8, 0))

    def _build_settings(self, page: ttk.Frame) -> None:
        self.config_canvas = tk.Canvas(page, highlightthickness=0, borderwidth=0)
        scroll = ttk.Scrollbar(page, orient="vertical", command=self.config_canvas.yview)
        self.config_inner = ttk.Frame(self.config_canvas)
        self.config_window = self.config_canvas.create_window((0, 0), window=self.config_inner, anchor="nw")
        self.config_inner.bind(
            "<Configure>",
            lambda _event: self.config_canvas.configure(scrollregion=self.config_canvas.bbox("all")),
        )
        self.config_canvas.bind(
            "<Configure>",
            lambda event: self.config_canvas.itemconfigure(self.config_window, width=event.width),
        )
        self.config_canvas.configure(yscrollcommand=scroll.set)
        self._config_scroll = scroll

        form = ttk.LabelFrame(self.config_inner, text="X 令牌", padding=8)
        form.pack(fill="x", padx=2, pady=(0, 8))
        ttk.Label(
            form,
            text="填写 Keys and tokens 里 OAuth 2.0 keys 的四项。点 Access Token 的 Regenerate，会同时给出 Access Token 和 Refresh Token。这一页没有 Access Token Secret。",
            style="Hint.TLabel",
            wraplength=760,
        ).grid(row=0, column=0, columnspan=2, sticky="w", pady=(0, 6))
        self.fields: dict[str, tk.StringVar] = {}
        for row, (key, label) in enumerate(ENV_KEYS, start=1):
            ttk.Label(form, text=label, width=22).grid(row=row, column=0, sticky="w", pady=3)
            var = tk.StringVar()
            self.fields[key] = var
            ttk.Entry(form, textvariable=var, show="*").grid(row=row, column=1, sticky="ew", padx=6)
        form.columnconfigure(1, weight=1)
        numbers = ttk.Frame(form)
        numbers.grid(row=len(ENV_KEYS) + 1, column=0, columnspan=2, sticky="w", pady=(6, 0))
        ttk.Label(numbers, text="发帖间隔（分钟）").pack(side="left")
        self.interval = tk.StringVar(value="60")
        ttk.Entry(numbers, textvariable=self.interval, width=8).pack(side="left", padx=(6, 16))
        ttk.Label(numbers, text="新闻时效（小时）").pack(side="left")
        self.max_age = tk.StringVar(value="36")
        ttk.Entry(numbers, textvariable=self.max_age, width=8).pack(side="left", padx=6)
        hot = ttk.Frame(form)
        hot.grid(row=len(ENV_KEYS) + 2, column=0, columnspan=2, sticky="ew", pady=(8, 0))
        ttk.Label(hot, text="热门关键词", width=22).pack(side="left")
        self.hot_keywords = tk.StringVar()
        ttk.Entry(hot, textvariable=self.hot_keywords).pack(side="left", fill="x", expand=True, padx=6)
        ttk.Label(
            form,
            text="用逗号分隔。新闻标题或摘要里出现任意一个，这条会排到未命中的新闻前面。留空则只按时间和重要性挑选。",
            style="Hint.TLabel",
            wraplength=760,
        ).grid(row=len(ENV_KEYS) + 3, column=0, columnspan=2, sticky="w", pady=(4, 0))

        ai = ttk.LabelFrame(self.config_inner, text="AI 总结", padding=8)
        ai.pack(fill="x", padx=2, pady=(0, 8))
        ttk.Label(
            ai,
            text="填写后，每一轮从最新新闻里按重要性选一条，写成纯文字总结，并在句子里说明来源。排序条数决定交给 AI 比较的新闻数量，默认 50。不发链接，也不单列原标题。接口兼容 OpenAI，例如 DeepSeek 把地址改成 https://api.deepseek.com，模型填 deepseek-chat。",
            style="Hint.TLabel",
            wraplength=760,
        ).pack(anchor="w")
        form = ttk.Frame(ai)
        form.pack(fill="x", pady=(6, 0))
        self.ai_key = tk.StringVar()
        self.ai_base = tk.StringVar()
        self.ai_model = tk.StringVar()
        self.ai_language = tk.StringVar(value="中文")
        ai_rows = (
            ("密钥", self.ai_key, True),
            ("接口地址", self.ai_base, False),
            ("模型", self.ai_model, False),
        )
        for row, (label, var, secret) in enumerate(ai_rows):
            ttk.Label(form, text=label, width=22).grid(row=row, column=0, sticky="w", pady=3)
            ttk.Entry(form, textvariable=var, show="*" if secret else "").grid(
                row=row, column=1, sticky="ew", padx=6
            )
        ttk.Label(form, text="总结语言", width=22).grid(row=len(ai_rows), column=0, sticky="w", pady=3)
        ttk.Combobox(
            form,
            textvariable=self.ai_language,
            values=("中文", "English"),
            state="readonly",
            width=18,
        ).grid(row=len(ai_rows), column=1, sticky="w", padx=6)
        ttk.Label(form, text="排序条数", width=22).grid(row=len(ai_rows) + 1, column=0, sticky="w", pady=3)
        self.rank_limit = tk.StringVar(value="50")
        ttk.Entry(form, textvariable=self.rank_limit, width=8).grid(
            row=len(ai_rows) + 1, column=1, sticky="w", padx=6
        )
        form.columnconfigure(1, weight=1)
        self._button(ai, "测试连接", self._test_ai).pack(anchor="w", pady=(6, 0))

        feeds = ttk.LabelFrame(self.config_inner, text="新闻源", padding=8)
        feeds.pack(fill="x", padx=2, pady=8)
        ttk.Label(
            feeds,
            text="勾选后才会采集。可以改名称和 RSS 地址，也可以添加新的来源。",
            style="Hint.TLabel",
        ).pack(anchor="w")
        header = ttk.Frame(feeds)
        header.pack(fill="x", pady=(6, 0))
        ttk.Label(header, text="启用", width=6).pack(side="left")
        ttk.Label(header, text="名称", width=16).pack(side="left", padx=4)
        ttk.Label(header, text="RSS 地址").pack(side="left", padx=4)
        self.feed_box = ttk.Frame(feeds)
        self.feed_box.pack(fill="x")
        self.feed_rows: list[dict] = []
        self._button(feeds, "添加新闻源", lambda: self._add_feed_row()).pack(anchor="w", pady=(6, 0))

        watch = ttk.LabelFrame(self.config_inner, text="关注账号", padding=8)
        watch.pack(fill="x", padx=2, pady=8)
        ttk.Label(
            watch,
            text="用户名不要带 @。关键词用逗号分隔，命中任意一个才写成纯文字；留空则采用该账号的原创推文。导入我的关注会把当前账号正在关注的人补进来，已有账号不会重复。",
            style="Hint.TLabel",
        ).pack(anchor="w")
        exclude_row = ttk.Frame(watch)
        exclude_row.pack(fill="x", pady=(6, 0))
        ttk.Label(exclude_row, text="排除词", width=8).pack(side="left")
        self.excludes = tk.StringVar()
        ttk.Entry(exclude_row, textvariable=self.excludes).pack(side="left", fill="x", expand=True, padx=4)
        header = ttk.Frame(watch)
        header.pack(fill="x", pady=(6, 0))
        ttk.Label(header, text="用户名", width=18).pack(side="left")
        ttk.Label(header, text="关键词").pack(side="left", padx=4)
        self.watch_box = ttk.Frame(watch)
        self.watch_box.pack(fill="x")
        self.watch_rows: list[dict] = []
        watch_actions = ttk.Frame(watch)
        watch_actions.pack(anchor="w", pady=(6, 0))
        self._button(watch_actions, "添加账号", lambda: self._add_watch_row()).pack(side="left")
        self._button(watch_actions, "导入我的关注", self._import_following).pack(side="left", padx=6)

        self.check_output = _text(page, height=6)
        self.check_output.pack(side="bottom", fill="x", pady=(8, 0))
        actions = ttk.Frame(page)
        actions.pack(side="bottom", fill="x")
        self._button(actions, "保存配置", self._save_all).pack(side="left")
        self._button(actions, "检查配置", lambda: self._run_cli(["doctor"], self._after_check)).pack(
            side="left", padx=6
        )
        self._config_scroll.pack(side="right", fill="y")
        self.config_canvas.pack(side="left", fill="both", expand=True)

    def _build_history(self, page: ttk.Frame) -> None:
        row = ttk.Frame(page)
        row.pack(fill="x")
        self._button(row, "刷新", self._load_history).pack(side="left")
        self.history_pending = ttk.Label(page, text="", style="Hint.TLabel")
        self.history_pending.pack(anchor="w", pady=6)
        columns = ("when", "status", "source", "title")
        self.history = ttk.Treeview(page, columns=columns, show="headings")
        headings = ("时间", "状态", "来源", "内容")
        widths = (140, 70, 120, 480)
        for name, heading, width in zip(columns, headings, widths):
            self.history.heading(name, text=heading)
            self.history.column(name, width=width, anchor="w")
        scroll = ttk.Scrollbar(page, orient="vertical", command=self.history.yview)
        self.history.configure(yscrollcommand=scroll.set)
        self.history.pack(side="left", fill="both", expand=True)
        scroll.pack(side="right", fill="y")

    def _build_schedule(self, page: ttk.Frame) -> None:
        ttk.Label(
            page,
            text="按配置里的发帖间隔自动发一条。关注账号里有符合条件的新内容就写成纯文字，否则在最新新闻里按重要性选一条，总结后发出。帖子不带链接。电脑需要开着并保持登录。",
            wraplength=760,
        ).pack(anchor="w")
        self.task_label = ttk.Label(page, text="", style="Title.TLabel")
        self.task_label.pack(anchor="w", pady=12)
        if not supported():
            ttk.Label(page, text="这一页的计划任务只在 Windows 上可用。").pack(anchor="w")
            return
        row = ttk.Frame(page)
        row.pack(anchor="w")
        self.start_button = self._button(row, "开始自动运行", self._install_task)
        self.start_button.pack(side="left")
        self._button(row, "暂停", lambda: self._change_task(False)).pack(side="left", padx=6)
        self._button(row, "恢复", lambda: self._change_task(True)).pack(side="left")
        self._button(row, "删除任务", self._remove_task).pack(side="left", padx=6)

    def _button(self, parent, text: str, command) -> ttk.Button:
        button = ttk.Button(parent, text=text, command=command)
        self.buttons.append(button)
        return button

    def _load_settings(self) -> None:
        values = _read_env()
        for key, _label in ENV_KEYS:
            self.fields[key].set(values.get(key, ""))
        self._loaded_access = values.get("X_ACCESS_TOKEN", "")
        self._loaded_refresh = values.get("X_REFRESH_TOKEN", "")
        self.interval.set(values.get("X_MIN_INTERVAL_MINUTES", "60") or "60")
        self.max_age.set(values.get("NEWS_MAX_AGE_HOURS", "36") or "36")
        from newsbot.summarize import DEFAULT_BASE_URL, DEFAULT_MODEL

        self.ai_key.set(values.get("AI_API_KEY", ""))
        self.ai_base.set(values.get("AI_BASE_URL", "") or DEFAULT_BASE_URL)
        self.ai_model.set(values.get("AI_MODEL", "") or DEFAULT_MODEL)
        self.ai_language.set("English" if (values.get("AI_LANGUAGE") or "").strip().casefold() == "en" else "中文")
        self.rank_limit.set(values.get("AI_RANK_LIMIT", "50") or "50")
        self.hot_keywords.set(values.get("HOT_KEYWORDS", ""))
        for item in self.feed_rows:
            item["frame"].destroy()
        self.feed_rows.clear()
        for entry in load_feed_entries():
            self._add_feed_row(entry["name"], entry["url"], entry["enabled"])
        watched = load_watch_config()
        self.excludes.set(", ".join(watched.excludes))
        for item in self.watch_rows:
            item["frame"].destroy()
        self.watch_rows.clear()
        for account in watched.accounts:
            self._add_watch_row(account.handle, ", ".join(account.keywords))
        if not self.watch_rows:
            self._add_watch_row()
        self._bind_config_scroll()

    def _add_feed_row(self, name: str = "", url: str = "", enabled: bool = True) -> None:
        row = ttk.Frame(self.feed_box)
        row.pack(fill="x", pady=2)
        enabled_var = tk.BooleanVar(value=enabled)
        name_var = tk.StringVar(value=name)
        url_var = tk.StringVar(value=url)
        ttk.Checkbutton(row, variable=enabled_var).pack(side="left", padx=(8, 0))
        ttk.Entry(row, textvariable=name_var, width=16).pack(side="left", padx=4)
        ttk.Entry(row, textvariable=url_var).pack(side="left", fill="x", expand=True, padx=4)
        item = {"frame": row, "enabled": enabled_var, "name": name_var, "url": url_var}
        ttk.Button(row, text="删除", command=lambda: self._remove_feed_row(item)).pack(side="left")
        self.feed_rows.append(item)
        self._bind_config_scroll()

    def _add_watch_row(self, handle: str = "", keywords: str = "") -> None:
        row = ttk.Frame(self.watch_box)
        row.pack(fill="x", pady=2)
        handle_var = tk.StringVar(value=handle)
        keyword_var = tk.StringVar(value=keywords)
        ttk.Entry(row, textvariable=handle_var, width=18).pack(side="left")
        ttk.Entry(row, textvariable=keyword_var).pack(side="left", fill="x", expand=True, padx=4)
        item = {"frame": row, "handle": handle_var, "keywords": keyword_var}
        ttk.Button(row, text="删除", command=lambda: self._remove_watch_row(item)).pack(side="left")
        self.watch_rows.append(item)
        self._bind_config_scroll()

    def _remove_feed_row(self, item: dict) -> None:
        item["frame"].destroy()
        self.feed_rows.remove(item)

    def _remove_watch_row(self, item: dict) -> None:
        item["frame"].destroy()
        self.watch_rows.remove(item)

    def _bind_config_scroll(self) -> None:
        def wheel(event):
            self.config_canvas.yview_scroll(int(-event.delta / 120), "units")

        def bind(widget):
            widget.bind("<MouseWheel>", wheel)
            for child in widget.winfo_children():
                bind(child)

        bind(self.config_inner)

    def _save_all(self) -> None:
        interval = self.interval.get().strip()
        max_age = self.max_age.get().strip()
        rank_count = self.rank_limit.get().strip()
        if (
            not interval.isdigit()
            or int(interval) <= 0
            or not max_age.isdigit()
            or int(max_age) <= 0
            or not rank_count.isdigit()
            or int(rank_count) <= 0
        ):
            messagebox.showwarning("配置", "发帖间隔、新闻时效和排序条数都要填大于 0 的整数。")
            return
        ai_key = self.ai_key.get().strip()
        ai_base = self.ai_base.get().strip()
        ai_model = self.ai_model.get().strip()
        if ai_key and (not ai_base.startswith(("http://", "https://")) or not ai_model):
            messagebox.showwarning("AI 总结", "填写密钥后，还需要 http 或 https 接口地址，以及模型名称。")
            return
        feeds = []
        for item in self.feed_rows:
            name = item["name"].get().strip()
            url = item["url"].get().strip()
            if not name and not url:
                continue
            if not name or not url.startswith(("http://", "https://")):
                messagebox.showwarning("新闻源", "每一条新闻源都需要名称，以及 http 或 https 开头的地址。")
                return
            feeds.append({"name": name, "url": url, "enabled": bool(item["enabled"].get())})
        accounts = []
        seen = set()
        for item in self.watch_rows:
            handle = item["handle"].get().strip().lstrip("@")
            keywords = item["keywords"].get().strip()
            if not handle and not keywords:
                continue
            if not HANDLE_RE.fullmatch(handle):
                messagebox.showwarning("关注账号", f"用户名无效：{handle or '（空）'}。只能用字母、数字和下划线，最长 15 位。")
                return
            key = handle.casefold()
            if key in seen:
                messagebox.showwarning("关注账号", f"@{handle} 重复了。")
                return
            seen.add(key)
            accounts.append((handle, keywords))

        token_values = {key: self.fields[key].get().strip() for key, _label in ENV_KEYS}
        if (
            token_values.get("X_REFRESH_TOKEN") == getattr(self, "_loaded_refresh", "")
            and os.environ.get("X_REFRESH_TOKEN")
            and os.environ.get("X_REFRESH_TOKEN") != token_values["X_REFRESH_TOKEN"]
        ):
            token_values["X_REFRESH_TOKEN"] = os.environ["X_REFRESH_TOKEN"]
            token_values["X_ACCESS_TOKEN"] = os.environ.get("X_ACCESS_TOKEN") or token_values["X_ACCESS_TOKEN"]
            self.fields["X_REFRESH_TOKEN"].set(token_values["X_REFRESH_TOKEN"])
            self.fields["X_ACCESS_TOKEN"].set(token_values["X_ACCESS_TOKEN"])
        self._loaded_access = token_values["X_ACCESS_TOKEN"]
        self._loaded_refresh = token_values["X_REFRESH_TOKEN"]
        lines = [f"{key}={token_values[key]}" for key, _label in ENV_KEYS]
        lines.append(f"X_MIN_INTERVAL_MINUTES={interval}")
        lines.append(f"NEWS_MAX_AGE_HOURS={max_age}")
        lines.append(f"AI_API_KEY={ai_key}")
        lines.append(f"AI_BASE_URL={ai_base}")
        lines.append(f"AI_MODEL={ai_model}")
        lines.append("AI_LANGUAGE=" + ("en" if self.ai_language.get() == "English" else "zh"))
        lines.append(f"AI_RANK_LIMIT={rank_count}")
        lines.append("HOT_KEYWORDS=" + " ".join(self.hot_keywords.get().split()))
        ENV_PATH.write_text("\n".join(lines) + "\n", encoding="utf-8")
        load_env_file(override=True)
        save_feed_entries(feeds)
        WATCH_PATH.write_text(_watch_text(self.excludes.get(), accounts), encoding="utf-8-sig")
        enabled = sum(1 for item in feeds if item["enabled"])
        self.status.configure(text=f"配置已保存。启用 {enabled} 个新闻源，{len(accounts)} 个关注账号。")
        self._paint_countdown()

    def _show_saved_draft(self) -> None:
        pending = open_state().pending
        if not pending:
            _set_text(self.draft, "还没有草稿。点击「获取草稿」。")
            self.draft_meta.configure(text="还没有草稿。")
            return
        _set_text(self.draft, pending.get("text") or "")
        kind = "转载" if pending.get("kind") == "repost" else "新闻"
        if pending.get("summarized"):
            kind += "，已总结"
        self.draft_meta.configure(text=f"当前草稿（{kind}）：{pending.get('source', '')}")

    def _load_history(self) -> None:
        state = open_state()
        children = self.history.get_children()
        if children:
            self.history.delete(*children)
        labels = {"posted": "已发", "skipped": "跳过", "failed": "失败"}
        for item in reversed(state.records[-50:]):
            self.history.insert(
                "",
                "end",
                values=(
                    _local_time(item.get("at")),
                    labels.get(item.get("status"), item.get("status") or ""),
                    item.get("source") or "",
                    item.get("title") or "",
                ),
            )
        if state.pending:
            self.history_pending.configure(
                text=f"当前未发送草稿：{state.pending.get('source', '')} {state.pending.get('title', '')}"
            )
        elif not state.records:
            self.history_pending.configure(text="还没有记录。")
        else:
            self.history_pending.configure(text="")

    def _show_task_status(self) -> None:
        if not hasattr(self, "task_label"):
            return
        state, nxt = task_snapshot()
        self._task_state = state
        self._task_next = nxt
        self._task_known = True
        self.task_label.configure(text="当前状态：" + status_text(state))
        self._apply_schedule_buttons()
        self._paint_countdown()

    def _apply_schedule_buttons(self) -> None:
        button = getattr(self, "start_button", None)
        if button is None or not self._task_known or self.busy:
            return
        if self._task_state in {"Ready", "Running", "Disabled", "Queued"}:
            button.state(["disabled"])
        else:
            button.state(["!disabled"])

    def _tab_changed(self, _event=None) -> None:
        if self.notebook.tab(self.notebook.select(), "text") == "自动运行":
            self._show_task_status()
        if self.notebook.tab(self.notebook.select(), "text") == "历史":
            self._load_history()

    def _confirm_post(self) -> None:
        if not messagebox.askyesno("发帖", "把当前草稿发到 X？"):
            return
        self._run_cli(["post"], self._after_post)

    def _after_draft(self, text: str) -> None:
        _set_text(self.output, text or "完成。")
        self._show_saved_draft()

    def _after_post(self, text: str) -> None:
        _set_text(self.output, text or "完成。")
        self._show_saved_draft()
        self._load_history()
        self._paint_countdown()

    def _tick_countdown(self) -> None:
        self._countdown_tick += 1
        if self._countdown_tick == 1 or self._countdown_tick % 60 == 0:
            self._reload_task_next()
        self._paint_countdown()
        self.root.after(1000, self._tick_countdown)

    def _reload_task_next(self) -> None:
        if self._querying_task:
            return
        self._querying_task = True

        def target() -> None:
            try:
                state, result = task_snapshot()
            except Exception:
                state, result = "unknown", None

            def finish() -> None:
                self._querying_task = False
                self._task_state = state
                self._task_next = result
                self._task_known = True
                self._apply_schedule_buttons()
                self._paint_countdown()

            try:
                self.root.after(0, finish)
            except tk.TclError:
                self._querying_task = False

        threading.Thread(target=target, daemon=True).start()

    def _paint_countdown(self) -> None:
        if not hasattr(self, "next_post"):
            return
        if not self._task_known:
            self.next_post.configure(text="下次发布：计算中…")
            return
        if self._task_state == "Disabled":
            self.next_post.configure(text="下次发布：已暂停")
            return
        load_env_file()
        last = open_state().last_posted_at()
        now = datetime.now(timezone.utc)
        task_next = self._task_next if self._task_known else None
        target = next_publish_at(last, min_interval(), now, task_next)
        remaining = int((target - now).total_seconds())
        if remaining <= 0:
            text = "下次发布：现在可以发"
        else:
            days, rest = divmod(remaining, 86400)
            hours, rest = divmod(rest, 3600)
            minutes, seconds = divmod(rest, 60)
            parts = []
            if days:
                parts.append(f"{days}天")
            if days or hours:
                parts.append(f"{hours}小时")
            parts.append(f"{minutes:02d}分{seconds:02d}秒")
            when = target.astimezone().strftime("%H:%M")
            text = f"下次发布：{''.join(parts)}后（{when}）"
        if self._task_known and self._task_next is None:
            text += "（自动运行未开启）"
        self.next_post.configure(text=text)

    def _after_check(self, text: str) -> None:
        _set_text(self.check_output, text or "检查完成。")

    def _import_following(self) -> None:
        def work() -> tuple[list[str], bool]:
            load_env_file(override=True)
            from newsbot.watch import list_following

            return list_following()

        self._run(work, self._merge_following, "正在读取我的关注…")

    def _merge_following(self, result: tuple[list[str], bool]) -> None:
        handles, truncated = result
        existing: set[str] = set()
        blank = []
        for item in self.watch_rows:
            handle = item["handle"].get().strip().lstrip("@")
            if handle:
                existing.add(handle.casefold())
            elif not item["keywords"].get().strip():
                blank.append(item)
        fresh = [handle for handle in handles if handle.casefold() not in existing]
        if not fresh:
            text = "你关注的账号都已经在配置里。"
            self.status.configure(text="没有新的关注账号。")
            _set_text(self.check_output, text)
            return
        notice = f"将新增 {len(fresh)} 个账号。已有账号和关键词保持不变。"
        if truncated:
            notice += "关注人数很多，这次只读取了前 5000 个。"
        notice += "\n关键词留空时，这些账号的原创帖会写成纯文字发出。确定加入？"
        if not messagebox.askyesno("导入关注", notice):
            self.status.configure(text="已取消导入。")
            return
        for item in blank:
            self._remove_watch_row(item)
        for handle in fresh:
            self._add_watch_row(handle, "")
        accounts = []
        for item in self.watch_rows:
            handle = item["handle"].get().strip().lstrip("@")
            if handle:
                accounts.append((handle, item["keywords"].get().strip()))
        WATCH_PATH.write_text(_watch_text(self.excludes.get(), accounts), encoding="utf-8-sig")
        text = f"已加入 {len(fresh)} 个关注账号，并写入配置。"
        self.status.configure(text=text)
        _set_text(self.check_output, text)

    def _test_ai(self) -> None:
        key = self.ai_key.get().strip()
        base = self.ai_base.get().strip()
        model = self.ai_model.get().strip()

        def work() -> str:
            from newsbot.summarize import SummaryError, probe

            try:
                return probe(key, base, model)
            except SummaryError as error:
                return f"连接失败：{error}"

        def done(text: str) -> None:
            self._after_check(text)
            self.status.configure(text=(text or "完成。").splitlines()[0][:80])

        self._run(work, done, "正在测试 AI 连接…")

    def _install_task(self) -> None:
        load_env_file()
        minutes = post_interval_minutes()
        if not messagebox.askyesno("自动运行", f"从大约 2 分钟后开始，每 {minutes} 分钟自动发一条？"):
            return
        self._run_task(install_task)

    def _minimize_to_tray(self, event: tk.Event) -> None:
        if event.widget is not self.root or self._hiding_to_tray:
            return
        try:
            iconic = self.root.state() == "iconic"
        except tk.TclError:
            return
        if not iconic:
            return
        self._hiding_to_tray = True
        try:
            self.root.withdraw()
            if not self._ensure_tray():
                self.root.deiconify()
                self.root.iconify()
        finally:
            self._hiding_to_tray = False

    def _ensure_tray(self) -> bool:
        if self._tray is None:
            from newsbot.tray_win import TrayIcon

            self._tray = TrayIcon(self._restore_from_tray, self._on_close)
        shown = self._tray.show()
        if shown and self._tray_after is None:
            self._pump_tray()
        return shown

    def _pump_tray(self) -> None:
        action = ""
        if self._tray is not None:
            self._tray.pump()
            action = self._tray.take_pending()
        if action == "open":
            self._restore_from_tray()
        elif action == "exit":
            self._on_close()
        try:
            if self._tray is not None and self.root.winfo_exists():
                self._tray_after = self.root.after(150, self._pump_tray)
        except tk.TclError:
            return

    def _restore_from_tray(self) -> None:
        self.root.deiconify()
        try:
            self.root.state("normal")
        except tk.TclError:
            return
        self.root.lift()
        self.root.focus_force()

    def _remove_tray(self) -> None:
        if self._tray_after is not None:
            self.root.after_cancel(self._tray_after)
            self._tray_after = None
        if self._tray is not None:
            self._tray.remove()
            self._tray = None

    def _on_close(self) -> None:
        self._restore_from_tray()
        if self.busy:
            messagebox.showinfo("请稍候", "当前操作还没完成，完成后再关闭。")
            return
        if not messagebox.askokcancel("关闭", "关闭窗口会暂停自动发布，到点不再发帖。确定关闭？"):
            return
        if supported():
            result = set_enabled(False)
            if result == "操作没有完成。":
                messagebox.showerror("没有暂停", "自动发布没有暂停，窗口保持打开。")
                return
        self._remove_tray()
        self.root.destroy()

    def _change_task(self, enabled: bool) -> None:
        self._run_task(lambda: set_enabled(enabled))

    def _remove_task(self) -> None:
        if not messagebox.askyesno("删除任务", "删除后不再自动发帖。确定删除？"):
            return
        self._run_task(remove_task)

    def _run_task(self, work) -> None:
        def finish(text: str) -> None:
            self._show_task_status()
            self.status.configure(text=text)

        self._run(work, finish, "正在设置计划任务…")

    def _run_cli(self, args: list[str], done) -> None:
        def work() -> str:
            load_env_file(override=True)
            output = io.StringIO()
            errors = io.StringIO()
            with redirect_stdout(output), redirect_stderr(errors):
                try:
                    cli_main(args)
                except SystemExit:
                    pass
            text = output.getvalue().strip()
            extra = errors.getvalue().strip()
            if extra:
                text = f"{text}\n{extra}".strip()
            return text

        self._run(work, done, "正在处理…")

    def _run(self, work, done, status: str) -> None:
        if self.busy:
            return
        self.busy = True
        for button in self.buttons:
            button.state(["disabled"])
        self.status.configure(text=status)

        def target() -> None:
            try:
                result = work()
                error = None
            except Exception as caught:
                result = None
                error = caught
            self.root.after(0, lambda: self._finish(result, error, done))

        threading.Thread(target=target, daemon=True).start()

    def _finish(self, result, error: Exception | None, done) -> None:
        self.busy = False
        for button in self.buttons:
            button.state(["!disabled"])
        self._apply_schedule_buttons()
        if error is not None:
            self.status.configure(text="这次没有完成。")
            messagebox.showerror("FeiGeNews", str(error))
            return
        done(result)
        if self.status.cget("text") == "正在处理…" or self.status.cget("text") == "正在设置计划任务…":
            self.status.configure(text="完成。")


def _text(parent, height: int, readonly: bool = True) -> tk.Text:
    widget = tk.Text(parent, height=height, wrap="word", font=(_ui_font(), 10), relief="solid", borderwidth=1)
    if readonly:
        widget.configure(state="disabled")
    return widget


def _set_text(widget: tk.Text, text: str, readonly: bool = True) -> None:
    widget.configure(state="normal")
    widget.delete("1.0", "end")
    widget.insert("1.0", text)
    if readonly:
        widget.configure(state="disabled")


def _read_env() -> dict[str, str]:
    if not ENV_PATH.exists():
        return {}
    values: dict[str, str] = {}
    for line in ENV_PATH.read_text(encoding="utf-8-sig").splitlines():
        text = line.strip()
        if not text or text.startswith("#") or "=" not in text:
            continue
        key, value = text.split("=", 1)
        values[key.strip()] = value.strip().strip('"').strip("'")
    return values


def _watch_text(excludes: str, accounts: list[tuple[str, str]]) -> str:
    words = [part.strip() for part in excludes.replace("，", ",").split(",") if part.strip()]
    lines = ["# 由程序保存。也可以在配置页里修改。", ""]
    if words:
        lines.append("排除: " + ", ".join(words))
        lines.append("")
    for handle, keywords in accounts:
        keyword_text = ", ".join(part.strip() for part in keywords.replace("，", ",").split(",") if part.strip())
        lines.append(f"{handle} | {keyword_text}" if keyword_text else handle)
    if not accounts:
        lines.append("# 还没有关注账号")
    return "\n".join(lines) + "\n"


def _local_time(value: str | None) -> str:
    from newsbot.cli import fmt_time

    return fmt_time(value)


def _ui_font() -> str:
    families = set(tkfont.families())
    for name in ("Microsoft YaHei UI", "Microsoft YaHei", "PingFang SC", "Segoe UI"):
        if name in families:
            return name
    return "TkDefaultFont"
