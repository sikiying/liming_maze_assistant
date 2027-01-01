# -*- coding: utf-8 -*-
"""Read-only API test view. Product images belong exclusively to this page."""
from __future__ import annotations

import json
import tkinter as tk
from datetime import datetime
from tkinter import ttk

from labyrinth_api_test import (
    ApiTestSession,
    extract_api_choices,
    extract_candidate_units,
    role_selection_rule,
    shop_test_rows,
)
from labyrinth_shop import extract_alpha_rupee, extract_shop_snapshot


API_STATUS_TYPE_NAMES = {
    0: "层起点",
    1: "战斗成功·角色三选一",
    2: "属性三选一",
    4: "事件格子",
    5: "战斗格子",
    6: "BOSS战斗格子",
    7: "商店",
    9: "遗物三选一",
}


class ApiTestPage(ttk.Frame):
    def __init__(self, master, *, serial_var, get_path, on_start, on_stop,
                 connection_status, resolve_product, resolve_unit=None,
                 resolve_battle_quest=None):
        super().__init__(master, padding=10)
        self.serial_var = serial_var
        self.get_path = get_path
        self.on_start = on_start
        self.on_stop = on_stop
        self.connection_status = connection_status
        self.resolve_product = resolve_product
        self.resolve_unit = resolve_unit or (lambda unit: {"name": f"角色 {unit.get('unitId')}"})
        # Resolver accepts quest_id plus the optional enemy_id.  Keep the
        # one-argument fallback compatible with older integrations.
        self.resolve_battle_quest = resolve_battle_quest or (lambda quest_id, enemy_id=None: {})
        self.session = None
        self.serial = ""
        self.event_count = 0
        self.shop_count = 0
        self.choice_count = 0
        self.candidate_count = 0
        self.start_point_count = 0
        self.latest_alpha_rupee = None
        self.cards = []
        self.photos = {}
        self.closed = False
        self._testing = False
        self.status = tk.StringVar(value="等待测试：选择设备后开始，在游戏内手动移动、购买、刷新或完成战斗。")
        self.follow = tk.BooleanVar(value=True)
        toolbar = ttk.Frame(self)
        toolbar.pack(fill="x", pady=(0, 6))
        ttk.Label(toolbar, text="当前设备：").pack(side="left")
        ttk.Label(toolbar, textvariable=serial_var).pack(side="left", padx=(0, 12))
        self.start_button = ttk.Button(toolbar, text="开始接口测试", command=self.start)
        self.start_button.pack(side="left", padx=4)
        self.stop_button = ttk.Button(toolbar, text="停止测试", command=self.stop, state="disabled")
        self.stop_button.pack(side="left", padx=4)
        ttk.Button(toolbar, text="清空展示", command=self.clear).pack(side="left", padx=4)
        ttk.Checkbutton(toolbar, text="跟随最新返回", variable=self.follow).pack(side="left", padx=8)
        ttk.Label(self, textvariable=self.status, wraplength=1080).pack(fill="x", pady=4)
        ttk.Label(self, text="测试时监听 /labyrinth/ 下的接口，包括商店刷新、战斗结束和后续选择。每次返回单独追加；商品、角色和奖励图片只在此测试页显示，运行日志保持纯文字。"
                  "手动对照时请先停止第8页实时识别。", wraplength=1080, foreground="#555555").pack(fill="x", pady=(0, 8))
        panes = ttk.Panedwindow(self, orient="horizontal")
        panes.pack(fill="both", expand=True)
        recognized = ttk.LabelFrame(panes, text="已识别内容 · 商店 / 关卡 / 三选一历史", padding=6)
        returned = ttk.LabelFrame(panes, text="接口返回 · 解码 JSON（不含会话标识）", padding=6)
        panes.add(recognized, weight=3)
        panes.add(returned, weight=2)
        self.history = self._text_box(recognized, width=62, wrap="word")
        self.raw = self._text_box(returned, width=42, wrap="none")
        self.history.bind("<Configure>", self._resize_cards)
        self._poll_id = self.after(300, self.poll)

    @staticmethod
    def _text_box(parent, *, width, wrap):
        parent.rowconfigure(0, weight=1)
        parent.columnconfigure(0, weight=1)
        view = tk.Text(parent, width=width, height=25, wrap=wrap, state="disabled",
                       background="#fafafa", relief="flat", padx=6, pady=6)
        scrollbar = ttk.Scrollbar(parent, orient="vertical", command=view.yview)
        view.configure(yscrollcommand=scrollbar.set)
        view.grid(row=0, column=0, sticky="nsew")
        scrollbar.grid(row=0, column=1, sticky="ns")
        if wrap == "none":
            horizontal = ttk.Scrollbar(parent, orient="horizontal", command=view.xview)
            view.configure(xscrollcommand=horizontal.set)
            horizontal.grid(row=1, column=0, sticky="ew")
        return view

    def start(self):
        if self.session is not None and self.session.active:
            return
        serial = self.serial_var.get().strip()
        if not serial:
            self.status.set("请先在第8页选择一个 ADB 设备，再开始接口测试。")
            return
        session = None
        try:
            session = ApiTestSession(self.get_path(serial))
            session.start()
            self.on_start(serial)
            self.session = session
            self.serial = serial
            self._testing = True
            self.start_button.configure(state="disabled")
            self.stop_button.configure(state="normal")
            self.status.set(f"测试中 · {serial} · 等待新的迷宫接口返回；请在游戏内手动操作。")
        except Exception as exc:
            if session is not None:
                session.stop()
            self.status.set(f"无法开始测试：{exc}")

    def stop(self):
        if self.session is None or not self._testing:
            return
        self._testing = False
        self.session.stop()
        self._read_events()
        self.on_stop()
        self.start_button.configure(state="normal")
        self.stop_button.configure(state="disabled")
        self.status.set(f"测试已停止 · 共 {self.event_count} 次返回 / {self.shop_count} 次商店 / "
                        f"{self.candidate_count} 次角色候选 / {self.choice_count} 次三选一；历史已保留。")

    def clear(self):
        for card in self.cards:
            card.destroy()
        self.cards.clear()
        self.photos.clear()
        for view in (self.history, self.raw):
            view.configure(state="normal")
            view.delete("1.0", "end")
            view.configure(state="disabled")
        self.event_count = self.shop_count = self.choice_count = self.candidate_count = 0
        self.start_point_count = 0

    def _resize_cards(self, _event=None):
        width = max(240, self.history.winfo_width() - 32)
        for card in self.cards:
            card.configure(width=width)
            columns = max(1, int(getattr(card, "_wrap_columns", 1)))
            for label in getattr(card, "_wrapping_labels", []):
                label.configure(wraplength=max(60, (width - 24) // columns - 16))

    def _read_events(self):
        if self.session is not None:
            for event in self.session.read_events():
                self.append_event(event)

    def poll(self):
        if self.closed:
            return
        try:
            if self.session is not None and self.session.active:
                if self.serial_var.get().strip() != self.serial:
                    self.stop()
                    self.status.set("设备已切换，已停止旧设备测试；请选择设备后重新开始。")
                else:
                    self.session.heartbeat()
                    self._read_events()
                    connected, message = self.connection_status(self.serial)
                    if not connected:
                        self.stop()
                        self.status.set(message)
                    else:
                        self.status.set(f"测试中 · {self.serial} · {message} · "
                                        f"{self.event_count} 次返回 / {self.shop_count} 次商店快照")
        except Exception as exc:
            self.stop()
            self.status.set(f"接口测试读取失败：{exc}")
        finally:
            self._poll_id = self.after(300, self.poll)

    def append_event(self, event: dict):
        self.event_count += 1
        stamp = datetime.fromtimestamp(event.get("observedAt", 0)).strftime("%H:%M:%S.%f")[:-3]
        title = f"#{self.event_count}  {stamp}  {event.get('endpoint', '-')}"
        for view in (self.history, self.raw):
            view.configure(state="normal")
            view.insert("end", "————————————————————————————\n" + title + "\n")
        self.raw.insert("end", json.dumps({"httpStatus": event.get("httpStatus"),
                                          "resultCode": event.get("resultCode"),
                                          "data": event.get("responseData"),
                                          "parseError": event.get("error", ""),
                                          "processingError": event.get("processingError", "")},
                                         ensure_ascii=False, indent=2) + "\n\n")
        data = event.get("responseData") or {}
        status = data.get("status", {}) if isinstance(data, dict) else {}
        if not isinstance(status, dict):
            status = {}
        response_alpha_rupee = extract_alpha_rupee(data)
        if response_alpha_rupee is not None:
            self.latest_alpha_rupee = response_alpha_rupee
        status_type = status.get("type", "未返回")
        endpoint = str(event.get("endpoint", "") or "")
        progress = event.get("progress")
        if isinstance(progress, dict):
            self.latest_area = progress.get("area")
        try:
            status_label = API_STATUS_TYPE_NAMES.get(int(status_type), "")
        except (TypeError, ValueError):
            status_label = ""
        # status.type=0 的含义依赖接口：只有 resume 返回的 type=0
        # 才表示进入某层起点。event_effect 的 type=0 是事件效果完成
        # （通常伴随 reward_list），不能计入起点。
        if endpoint == "/labyrinth/resume" and str(status_type) == "0":
            self.start_point_count += 1
            area = progress.get("area") if isinstance(progress, dict) else None
            try:
                area = int(area)
            except (TypeError, ValueError):
                area = None
            status_label = f"第{area}层起点" if area is not None else "层起点（接口未返回层数）"
        role_mode, required_count = role_selection_rule(status)
        if str(status_type) == "1" and status.get("candidate_unit_list") and role_mode == "grid":
            status_label = f"{'开局角色选择' if required_count == 3 else '角色邀请'}（选择{required_count}名）"
        elif endpoint == "/labyrinth/event_effect" and str(status_type) == "0":
            status_label = "事件效果完成（奖励已发放）" if data.get("reward_list") else "事件效果完成"
        quest_id = status.get("quest_id", status.get("questId"))
        enemy_id = status.get("enemy_id", status.get("enemyId"))
        if quest_id is not None or enemy_id is not None:
            try:
                quest_mapping = self.resolve_battle_quest(quest_id, enemy_id)
            except TypeError:
                # Third-party/test callbacks written before enemy_id support.
                quest_mapping = self.resolve_battle_quest(quest_id)
        else:
            quest_mapping = {}
        if isinstance(quest_mapping, dict) and quest_mapping:
            quest_kind_value = str(quest_mapping.get("kind", "")).lower()
            quest_kind = "BOSS" if quest_kind_value == "boss" else ("EX" if quest_kind_value == "ex" else "普通")
            quest_name = str(quest_mapping.get("name", "") or "")
            status_label = f"战斗格子 · {quest_kind}" + (f" · {quest_name}" if quest_name else "")
        # battle_finish responses use result_type to report the outcome.  A
        # failed Boss battle can still carry status.type=6 (the Boss grid
        # type), while a successful response commonly has status.type=0;
        # neither should be interpreted as a layer-start response here.
        result_type = data.get("result_type", data.get("resultType")) if isinstance(data, dict) else None
        if endpoint in ("/labyrinth/boss_battle_finish", "/labyrinth/battle_finish"):
            if result_type in (0, "0"):
                status_label = "BOSS战斗失败" if endpoint == "/labyrinth/boss_battle_finish" else "战斗失败"
            elif result_type in (2, "2"):
                status_label = "BOSS战斗成功" if endpoint == "/labyrinth/boss_battle_finish" else "战斗成功"
        self.history.insert("end", f"HTTP={event.get('httpStatus')}  result_code={event.get('resultCode')}  "
                                   f"status.type={status_type}"
                                   f"{(' · ' + status_label) if status_label else ''}\n")
        if quest_id is not None or enemy_id is not None:
            mapping_text = ""
            if isinstance(quest_mapping, dict) and quest_mapping:
                quest_kind_value = str(quest_mapping.get("kind", "")).lower()
                quest_kind = "BOSS" if quest_kind_value == "boss" else ("EX" if quest_kind_value == "ex" else "普通")
                mapping_text = f" · {quest_kind} · {quest_mapping.get('name', '')}"
            else:
                mapping_text = " · 未配置关卡类型（可在第21页填写）"
            identifiers = []
            if quest_id is not None:
                identifiers.append(f"quest_id={quest_id}")
            if enemy_id is not None:
                identifiers.append(f"enemy_id={enemy_id}")
            self.history.insert("end", f"{' · '.join(identifiers)}{mapping_text}\n")
        if (event.get("endpoint") == "/labyrinth/battle_finish" and
                status_type in (9, "9") and isinstance(data, dict) and
                data.get("result_type", data.get("resultType")) in (2, "2")):
            self.history.insert("end", "战斗成功奖励：遗物三选一；选择后继续等待角色三选一返回。\n")
        if (endpoint == "/labyrinth/boss_battle_finish" and isinstance(data, dict)
                and data.get("result_type", data.get("resultType")) in (2, "2")):
            reward_text = "已返回奖励" if data.get("reward_list") else "未返回奖励列表"
            self.history.insert("end", f"BOSS战斗成功：{reward_text}；等待后续接口状态。\n")
        if event.get("error"):
            self.history.insert("end", "解析提示：" + event["error"] + "\n")
        if event.get("processingError"):
            self.history.insert("end", "进度关联提示（响应仍有效）：" + event["processingError"] + "\n")
        if isinstance(progress, dict):
            self.history.insert("end", f"当前位置：currentBlockId={progress.get('currentBlockId')}  "
                                       f"区域{progress.get('area')} / 第{progress.get('column')}列 / 行{progress.get('row')}\n")
        event_id = status.get("event_id", status.get("eventId"))
        if event_id:
            self.history.insert("end", f"识别到事件：event_id={event_id}\n")
        candidates = event.get("candidateUnits")
        if not isinstance(candidates, list) or not candidates:
            candidates = extract_candidate_units(data)
        choices = event.get("choices")
        if not isinstance(choices, dict) or not choices.get("choices"):
            choices = extract_api_choices(data)
        if candidates:
            self.candidate_count += 1
            if (str(event.get("endpoint", "")) == "/labyrinth/event_effect"
                    or len(candidates) > 3
                    or (isinstance(status, dict) and status.get("type") == 1
                        and len(candidates) != 3)):
                self._append_invitation_units(candidates, status=status)
            else:
                self._append_candidate_units(candidates)
        if choices.get("choices"):
            self.choice_count += 1
            self._append_choices(choices)
        shop = event.get("shop")
        # Recognition is based on the decoded response itself, independent of
        # whether the route/request correlation or live-state publication ran.
        if (not isinstance(shop, dict) or not shop.get("active")) and isinstance(data, dict):
            shop = extract_shop_snapshot(
                {"data": data}, currency_override=self.latest_alpha_rupee
            ).to_public_dict()
        elif (isinstance(shop, dict) and shop.get("active")
              and shop.get("afterCurrencyNum") is None
              and self.latest_alpha_rupee is not None):
            shop = dict(shop)
            shop["afterCurrencyNum"] = self.latest_alpha_rupee
            shop["currencySource"] = "alpha_rupee"
        if isinstance(shop, dict) and shop.get("active"):
            if shop.get("afterCurrencyNum") is not None:
                self.latest_alpha_rupee = shop["afterCurrencyNum"]
            self.shop_count += 1
            self._append_shop(shop)
        elif (not candidates and not choices.get("choices") and
              (status_type == 7 or (isinstance(data, dict) and "shop_lineup_list" in data))):
            self.history.insert("end", "本次返回未识别到商店商品。\n")
        self.history.insert("end", "\n")
        for view in (self.history, self.raw):
            view.configure(state="disabled")
            if self.follow.get():
                view.see("end")

    def _append_shop(self, shop: dict):
        rows = shop_test_rows(shop)
        balance = shop.get("afterCurrencyNum")
        self.history.insert("end", f"识别到商店 · 快照{self.shop_count} · {len(rows)}件商品 · "
                                   f"金币={balance if balance is not None else '未返回'}\n"
                                   f"shop_group_id={shop.get('shopGroupId')}  "
                                   f"shop_reset_count={shop.get('shopResetCount')}\n")
        card = ttk.LabelFrame(self.history, text=f"商店快照 {self.shop_count} · 已售出移到最后 / 金币不足保留原位", padding=8)
        card.columnconfigure(1, weight=1)
        card._wrapping_labels = []
        for index, row in enumerate(rows):
            product = self.resolve_product(row)
            icon_path = str(product.get("icon", ""))
            if icon_path not in self.photos:
                self.photos[icon_path] = product.get("load_image", lambda: None)()
            image = self.photos[icon_path]
            label = ttk.Label(card, image=image) if image is not None else ttk.Label(card, text="暂无\n图标")
            label.grid(row=index * 3, column=0, rowspan=2, padx=(0, 8), pady=4)
            name = product.get("name") or f"商品 {row.get('reward_id')}"
            main = ttk.Label(card, text=f"{index + 1}. {name} ×{row.get('reward_count', 1)}  "
                                       f"价格：{row.get('price', 0)}  {row['buyState']}",
                             wraplength=460, foreground="#187343" if row["canBuy"] else "#777777")
            main.grid(row=index * 3, column=1, sticky="ew", pady=(4, 0))
            details = ttk.Label(card, text=f"接口槽{row['apiSlot']} / lineup_id={row.get('lineup_id')} / "
                                          f"reward_type={row.get('reward_type')} / ID={row.get('reward_id')} / "
                                          f"is_sold={row.get('is_sold')} / availability={row.get('availability')}",
                                wraplength=460, foreground="#666666")
            details.grid(row=index * 3 + 1, column=1, sticky="ew", pady=(0, 4))
            card._wrapping_labels.extend([main, details])
            if index < len(rows) - 1:
                ttk.Separator(card).grid(row=index * 3 + 2, column=0, columnspan=2, sticky="ew")
        if not rows:
            ttk.Label(card, text="接口未返回商品列表，等待后续返回。").grid(row=0, column=0)
        self.cards.append(card)
        self.history.window_create("end", window=card)
        self.history.insert("end", "\n")
        self._resize_cards()

    def _append_candidate_units(self, candidates: list):
        """Render battle-finish candidates in the API's left/middle/right order."""
        self.history.insert("end", f"战斗成功后角色三选一 · 已识别 {len(candidates)} 个候选\n")
        card = ttk.LabelFrame(self.history, text="角色候选 · 左 / 中 / 右", padding=8)
        for column in range(3):
            card.columnconfigure(column, weight=1)
        card._wrapping_labels = []
        slot_names = ("左", "中", "右")
        for column, unit in enumerate(candidates[:3]):
            product = self.resolve_unit(unit) or {}
            icon_path = str(product.get("icon", ""))
            cache_key = "unit:" + icon_path
            if cache_key not in self.photos:
                self.photos[cache_key] = product.get("load_image", lambda: None)()
            image = self.photos[cache_key]
            image_label = ttk.Label(card, image=image) if image is not None else ttk.Label(card, text="暂无\n图标")
            image_label.grid(row=0, column=column, padx=8, pady=(2, 4))
            unit_id = unit.get("unitId")
            name = product.get("name") or f"角色 {unit_id}"
            unit_type = unit.get("unitType")
            marker = "是" if unit.get("whiteMarker") else "否"
            npc = "NPC" if unit.get("isNpc") else "普通角色"
            main = ttk.Label(card, text=f"{slot_names[column]}：{name}", anchor="center",
                             wraplength=180, justify="center")
            main.grid(row=1, column=column, sticky="ew", padx=4)
            details = ttk.Label(card, text=f"unit_id={unit_id}\nunit_type={unit_type} · {npc}\n右上白色标识：{marker}",
                                foreground="#666666", anchor="center", justify="center", wraplength=180)
            details.grid(row=2, column=column, sticky="ew", padx=4, pady=(2, 4))
            card._wrapping_labels.extend([main, details])
        self.cards.append(card)
        self.history.window_create("end", window=card)
        self.history.insert("end", "\n")

    def _append_invitation_units(self, candidates: list, *, status: dict):
        """Render the complete event invitation roster in API order.

        Event 1107 is a one-of-many selection, so showing only the first three
        would hide valid choices.  This grid intentionally lives only in the
        test view; production logs remain text-only.
        """
        item_id = status.get("item_id", status.get("itemId")) if isinstance(status, dict) else None
        self.history.insert(
            "end", f"事件角色邀请 · 可选择 1 名 · 共 {len(candidates)} 名候选"
            + (f" · item_id={item_id}" if item_id is not None else "") + "\n"
        )
        card = ttk.LabelFrame(self.history, text="角色列表 · 接口返回顺序", padding=6)
        columns = 6
        card._wrap_columns = columns
        for column in range(columns):
            card.columnconfigure(column, weight=1)
        card._wrapping_labels = []
        for index, unit in enumerate(candidates):
            row, column = divmod(index, columns)
            product = self.resolve_unit(unit) or {}
            icon_path = str(product.get("icon", ""))
            cache_key = "invite:" + icon_path
            if cache_key not in self.photos:
                self.photos[cache_key] = product.get("load_image", lambda: None)()
            image = self.photos[cache_key]
            image_label = ttk.Label(card, image=image) if image is not None else ttk.Label(card, text="暂无图标")
            image_label.grid(row=row * 3, column=column, padx=3, pady=(2, 0))
            unit_id = unit.get("unitId")
            name = product.get("name") or f"角色 {unit_id}"
            npc = "NPC/白标" if unit.get("whiteMarker") else "普通"
            label = ttk.Label(card, text=f"{index + 1}. {name}", anchor="center",
                             wraplength=120, justify="center")
            label.grid(row=row * 3 + 1, column=column, sticky="ew", padx=2)
            detail = ttk.Label(card, text=f"id={unit_id}\n{npc}", foreground="#666666",
                               anchor="center", justify="center")
            detail.grid(row=row * 3 + 2, column=column, sticky="ew", padx=2, pady=(0, 4))
            card._wrapping_labels.extend([label, detail])
        self.cards.append(card)
        self.history.window_create("end", window=card)
        self.history.insert("end", "\n")
        self._resize_cards()

    def _append_choices(self, choices: dict):
        status_type = choices.get("statusType")
        title = "属性三选一" if status_type == 2 else "遗物三选一" if status_type == 9 else "接口三选一"
        odds = choices.get("oddsId")
        remain = choices.get("remainChoiceCount")
        self.history.insert("end", f"{title} · odds_id={odds if odds is not None else '-'} · 剩余选择={remain if remain is not None else '-'}\n")
        card = ttk.LabelFrame(self.history, text=title, padding=8)
        for column in range(3):
            card.columnconfigure(column, weight=1)
        card._wrapping_labels = []
        for column, choice in enumerate(choices.get("choices", [])[:3]):
            product = self.resolve_product({
                "reward_type": choice.get("rewardType"),
                "reward_id": choice.get("rewardId"),
                "reward_count": choice.get("rewardCount", 1),
            }) or {}
            icon_path = str(product.get("icon", ""))
            cache_key = "choice:" + icon_path
            if cache_key not in self.photos:
                self.photos[cache_key] = product.get("load_image", lambda: None)()
            image = self.photos[cache_key]
            image_label = ttk.Label(card, image=image) if image is not None else ttk.Label(card, text="暂无\n图标")
            image_label.grid(row=0, column=column, padx=8, pady=(2, 4))
            attr_name = choice.get("attributeName") or ""
            name = attr_name or product.get("name") or f"奖励 {choice.get('rewardId')}"
            main = ttk.Label(card, text=f"选项 {choice.get('choiceNum')}：{name} ×{choice.get('rewardCount', 1)}",
                             anchor="center", wraplength=180, justify="center")
            main.grid(row=1, column=column, sticky="ew", padx=4)
            details = ttk.Label(card, text=f"reward_type={choice.get('rewardType')}\nreward_id={choice.get('rewardId')}",
                                foreground="#666666", anchor="center", justify="center", wraplength=180)
            details.grid(row=2, column=column, sticky="ew", padx=4, pady=(2, 4))
            card._wrapping_labels.extend([main, details])
        self.cards.append(card)
        self.history.window_create("end", window=card)
        self.history.insert("end", "\n")

    def close(self):
        self.closed = True
        self.after_cancel(self._poll_id)
        if self.session is not None:
            self.session.stop()
