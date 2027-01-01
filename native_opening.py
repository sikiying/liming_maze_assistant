"""In-process opening selection over the game's real labyrinth API."""
from __future__ import annotations

from dataclasses import dataclass
import threading
import time

from account_tickets import nonnegative_ticket_count
from native_game_session import NativeGameError, NativeNetworkError
from labyrinth_handoff import _map_signature
from labyrinth_guilds import GUILD_IDS


BLOCK_NAMES = {1: "起点", 2: "普通怪物", 3: "EX怪物", 4: "角色", 5: "事件", 6: "遗物", 7: "商店", 8: "Boss"}
AREA_TYPES = {1: (1, 2, 4, 2, 4, 6), 2: (1, 4, 2, 6, 3, 4, 6),
              3: (1, 2, 6, 4, 3, 7, 8), 4: (1, 4, 3, 5, 3, 2, 4, 7), 5: (1, 2, 6, 3, 6, 3, 7, 8)}
BOSS_SLOTS = {3: (301206, 303306, 319604, 312505, 306604), 5: (302501, 301701, 310103, 315004, 319401)}
BOSS_NAMES = {301206: "巨型魔像", 303306: "暗黑滴水嘴兽", 319604: "冰霜魔狼", 312505: "厄勒克特拉夫人",
              306604: "毒液沙罗曼蛇", 302501: "奇美拉", 301701: "炸脖龙", 310103: "愤怒巨龙",
              315004: "领主哥布林", 319401: "究极守护者"}


class TicketReserveStop(NativeGameError):
    """A known stop before a new opening can use a passport."""

    def __init__(self, label, detail):
        self.label = label
        super().__init__(detail)


def check_opening_tickets(count, reserved):
    reserved = nonnegative_ticket_count(reserved)
    if reserved is None:
        raise TicketReserveStop('保留票数无效', '请将保留票数设为大于或等于 0 的整数后重新启动。')
    count = nonnegative_ticket_count(count)
    if count is None:
        if reserved:
            raise TicketReserveStop('票数待确认', f'本次登录未能确认当前票数，已停止开局以保留 {reserved} 张票。')
    elif count <= reserved:
        raise TicketReserveStop('已保留票数', f'当前票数 {count} 张，保留票数 {reserved} 张，已停止开局。')


class OpeningLimitReached(NativeGameError):
    """A confirmed, unsuccessful search boundary; the last opening is retained."""

    def __init__(self, attempts, limit, enter_id):
        self.attempts, self.limit, self.enter_id = attempts, limit, enter_id
        super().__init__(f"已尝试 {attempts} 次，达到设置的 {limit} 次上限，仍未符合条件；"
                         f"已保留最后一次开局（Enter ID={enter_id}）")


def boss_id(area, quest_id):
    quest = int(quest_id or 0)
    slot = quest // 100 % 100
    if area not in BOSS_SLOTS or quest // 100000 != 7700 + area or not 1 <= slot <= 20:
        return None
    return BOSS_SLOTS[area][(slot - 1) % 5]


@dataclass(frozen=True)
class OpeningConfig:
    guild_id: int
    difficulty: int
    max_count: int
    perfect_start: bool = False
    third_type: str = "事件"
    second_type: str = "遗物"
    area3_bosses: tuple = ()
    area5_bosses: tuple = ()
    until_found: bool = False

    @classmethod
    def from_settings(cls, settings):
        value = cls(int(settings["guild_id"]), int(settings["difficulty"]), int(settings["max_count"]),
                    bool(settings.get("perfect_start")), str(settings.get("third_block_type", "事件")),
                    str(settings.get("second_block_type", "遗物")),
                    tuple(int(x) for x in settings.get("area3_bosses", [])),
                    tuple(int(x) for x in settings.get("area5_bosses", [])),
                    str(settings.get("native_reroll_until_found", False)).strip().lower() in {"true", "1", "yes", "on"})
        if value.guild_id not in GUILD_IDS or not 1 <= value.difficulty <= 5 or not 1 <= value.max_count <= 10000:
            raise NativeGameError("公会、难度或最大重开次数无效")
        if value.third_type not in {"事件", "遗物", "任意"} or value.second_type not in {"商店", "遗物", "任意"}:
            raise NativeGameError("开局格子条件无效")
        for area, choices in ((3, value.area3_bosses), (5, value.area5_bosses)):
            if not set(choices).issubset(BOSS_SLOTS[area]):
                raise NativeGameError(f"区域{area}的 Boss 配置无效")
        return value


def validate_map(nodes, difficulty):
    areas = set(range(1, 4 if difficulty == 1 else 6))
    if not isinstance(nodes, list) or not 5 <= len(nodes) <= 512:
        raise NativeGameError("接口没有返回完整初始地图")
    by_id = {}
    for item in nodes:
        if not isinstance(item, dict):
            raise NativeGameError("地图节点格式无效")
        try:
            node = {k: int(item[k]) for k in ("block_id", "area", "column", "row", "block_type")}
            node["quest_id"] = int(item.get("quest_id") or 0)
            node["next_block_id_list"] = [int(x) for x in item["next_block_id_list"]]
        except (KeyError, TypeError, ValueError):
            raise NativeGameError("地图节点缺少类型、位置或连接关系") from None
        if node["block_id"] <= 0 or node["block_id"] in by_id or node["area"] not in areas or node["column"] <= 0 or node["block_type"] not in BLOCK_NAMES:
            raise NativeGameError("地图节点身份、区域或类型无效")
        by_id[node["block_id"]] = node
    if {n["area"] for n in by_id.values()} != areas:
        raise NativeGameError("地图区域不完整")
    for node in by_id.values():
        for child in node["next_block_id_list"]:
            if child not in by_id:
                raise NativeGameError("地图存在未返回的相邻节点")
            next_node = by_id[child]
            if (next_node["area"], next_node["column"]) <= (node["area"], node["column"]):
                raise NativeGameError("地图连接存在回退或环路")
    return list(by_id.values())


def find_routes(nodes, config: OpeningConfig, *, current_block_id=None):
    """New openings require an exact match. A resumed run must pass through its live block."""
    nodes = validate_map(nodes, config.difficulty)
    anchor = None
    if current_block_id is not None:
        anchor = next((n for n in nodes if n['block_id'] == current_block_id), None)
        if not anchor:
            raise NativeGameError("接口当前位置不在本局完整地图中")
        rows = {}
        for item in nodes:
            if item['row'] != item['block_id'] % 100:
                raise NativeGameError("地图分支编号与行号不一致，未重新寻路")
            rows.setdefault((item['area'], item['column']), []).append(item['row'])
        if any(len(group) > 3 or sorted(group) != list(range(1, len(group) + 1)) for group in rows.values()):
            raise NativeGameError("地图分支行号重复或缺失，未重新寻路")
    routes = {}
    for area in sorted({n["area"] for n in nodes}):
        area_nodes = {n["block_id"]: n for n in nodes if n["area"] == area}
        last = max(n["column"] for n in area_nodes.values())
        if set(n["column"] for n in area_nodes.values()) != set(range(1, last + 1)):
            raise NativeGameError(f"区域{area}地图列不完整")
        selected_bosses = config.area3_bosses if area == 3 else config.area5_bosses if area == 5 else ()
        memo = {}

        def best(candidates):
            # Prefer exact matches, then the fewest remaining deviations. Keep
            # the original deterministic row order when the scores are tied.
            choice = None
            for candidate in sorted(candidates, key=lambda n: (n["row"], n["block_id"])):
                result = visit(candidate)
                if result is not None and (choice is None or result[0] < choice[0]):
                    choice = result
                    if choice[0] == (0, 0):
                        break
            return choice

        def visit(node):
            block = node["block_id"]
            if block in memo:
                return memo[block]
            memo[block] = None
            column, kind = node["column"], node["block_type"]
            if anchor and (area, column) == (anchor['area'], anchor['column']) and block != current_block_id:
                return None
            mismatch = False
            if config.perfect_start:
                expected = {AREA_TYPES[area][column - 1]} if column <= len(AREA_TYPES[area]) else set()
                if area in (3, 5) and column == 3:
                    expected = {5, 6} if config.third_type == "任意" else {5 if config.third_type == "事件" else 6}
                if area == 2 and column == 4:
                    expected = {6, 7} if config.second_type == "任意" else {6 if config.second_type == "遗物" else 7}
                mismatch = kind not in expected
            if mismatch and not anchor:
                return None
            future = anchor and (area, column) > (anchor['area'], anchor['column'])
            cost = (int(bool(mismatch and future)), int(bool(mismatch and not future)))
            if column == last:
                if (not anchor or future) and selected_bosses and (kind != 8 or boss_id(area, node["quest_id"]) not in selected_bosses):
                    return None
                if config.perfect_start and last != len(AREA_TYPES[area]):
                    return None
                memo[block] = (cost, [node])
            else:
                child = best(area_nodes[x] for x in node["next_block_id_list"]
                             if x in area_nodes and area_nodes[x]["column"] == column + 1)
                if child:
                    score, tail = child
                    memo[block] = ((cost[0] + score[0], cost[1] + score[1]), [node] + tail)
            return memo[block]

        route = best(n for n in area_nodes.values() if n["column"] == 1)
        if not route:
            return None
        routes[area] = route[1]
    return routes


def route_text(routes, nodes):
    lines = []
    for area, route in sorted(routes.items()):
        parts = []
        for node in route:
            column = node["column"]
            column_nodes = [n for n in nodes if n["area"] == area and n["column"] == column]
            # The game numbers siblings from bottom to top: 01 is the
            # bottom node, 02 the top of a pair or middle of a triple.
            count, number = len(column_nodes), node["block_id"] % 100
            if count not in (1, 2, 3) or not 1 <= number <= count:
                raise NativeGameError("地图分支编号不支持，未生成猜测路线")
            labels = {1: ("合流",), 2: ("下", "上"), 3: ("下", "中", "上")}
            position = labels[count][number - 1]
            if not position:
                raise NativeGameError("地图分支行号不支持，未生成猜测路线")
            kind = BLOCK_NAMES[node["block_type"]]
            if node["block_type"] == 8:
                name = BOSS_NAMES.get(boss_id(area, node["quest_id"]))
                if not name:
                    raise NativeGameError("地图 Boss 编号无法映射，请更新关卡数据")
                kind += "(" + name + ")"
            parts.append(f"{column}{position}【{kind}】")
        lines.append(f"区域{area}：" + "-".join(parts))
    return "\n".join(lines)


def current_opening_id(top):
    """Interpret a successful labyrinth/top read without accepting an empty response."""
    if not isinstance(top, dict):
        raise NativeGameError('未取得迷宫首页数据')
    value = top.get('enter_id')
    if value is None:
        # The server can omit the optional ID or send null when no run is active.
        # Require actual top data so an unrelated or truncated reply cannot clear
        # a pending verification. Zero points and empty lists are valid.
        counters = ('labyrinth_point', 'labyrinth_reward_received_point',
                    'labyrinth_enhance_point', 'acceptable_mission_count')
        lists = ('labyrinth_enhance_node_list', 'guild_cleared_difficulty_list',
                 'reward_list', 'coin_shop_list', 'skip_id_list')
        if (any(type(top.get(k)) is int and top[k] >= 0 for k in counters)
                or any(isinstance(top.get(k), list) for k in lists)
                or isinstance(top.get('picture_book_info'), dict)):
            return 0
        raise NativeGameError('迷宫首页缺少对局编号和进度信息')
    if isinstance(value, str) and value.isascii() and value.isdigit() and len(value) <= 20:
        value = int(value)
    if type(value) is not int or value < 0:
        raise NativeGameError('迷宫首页返回的对局编号无效')
    return value


class NativeOpeningClient:
    def __init__(self, session, alias: str):
        self.session, self.alias = session, alias
        self._lock = threading.Lock()
        self.last_result = None
        self.last_current_opening = None

    @property
    def logged_in(self):
        # Ready means that the SDK identity can establish a new game session.
        return self.session._sdk_session is not None

    def current_opening(self):
        with self._lock:
            self.last_current_opening = None
            if not self.session.logged_in:
                self.session.reconnect()
            top = self.session.request("labyrinth/top")
            enter_id = current_opening_id(top)
            resume = self.session.request("labyrinth/resume", {"enter_id": enter_id}) if enter_id else None
            current = {"top": top, "resume": resume}
            self.last_current_opening = dict(current, observed_at=time.time())
            return current

    @staticmethod
    def _is_initial(resume, nodes):
        current = int(resume.get('block_id') or 0)
        starts = {n['block_id'] for n in nodes if n['area'] == 1 and n['column'] == 1 and n['block_type'] == 1}
        return current == 0 or current in starts

    def _enter(self, config, stop, progress, before_enter):
        failures = 0
        while True:
            if stop.is_set():
                raise NativeGameError('刷取已停止，未重复提交进入')
            before_enter()
            try:
                return self.session.request('labyrinth/enter', {'guild_id':config.guild_id, 'difficulty':config.difficulty})
            except NativeNetworkError as exc:
                failures += 1
                if progress:
                    progress('进入请求遇到网络异常，正在查询服务端结果：' + str(exc))
                recovered = self._recover_enter(config, stop, progress, failures)
                if recovered is not None:
                    return recovered

    def _recover_enter(self, config, stop, progress, enter_failures):
        # Keep a confirmed ID while retrying resume. A lost read must never
        # restart the whole reroll or cause another enter/retire submission.
        enter_id = 0
        empty_reads = 0
        read_failures = 0
        waited_before_retry = False
        delays = (5, 15, 30, 60)
        while True:
            if stop.is_set():
                raise NativeGameError('刷取已停止，未重复提交进入')
            if not waited_before_retry and stop.wait((0.5, 1, 2)[min(empty_reads, 2)]):
                raise NativeGameError('刷取已停止，未重复提交进入')
            try:
                if not enter_id:
                    top = self.session.request('labyrinth/top')
                    enter_id = int(top.get('enter_id') or 0)
                    if enter_id < 0:
                        raise NativeGameError('开局状态返回无效 Enter ID，已停止，未重复提交进入')
                    if not enter_id:
                        empty_reads += 1
                        if waited_before_retry:
                            if progress:
                                progress('等待后已再次确认服务端当前无开局，重新提交进入；网络重试不计入刷开局次数')
                            return None
                        if empty_reads >= 3:
                            delay = delays[min(enter_failures - 1, len(delays) - 1)]
                            if progress:
                                progress(f'服务端连续三次确认当前无开局；{delay}秒后再次核对，再决定是否重试进入'
                                         f'（第{enter_failures}次网络恢复），可点击停止取消。')
                            if stop.wait(delay):
                                raise NativeGameError('刷取已停止，未重复提交进入')
                            # Recheck after waiting: an earlier timed-out enter
                            # may have finished during the backoff interval.
                            waited_before_retry = True
                        continue
                resumed = self.session.request('labyrinth/resume', {'enter_id':enter_id})
            except NativeNetworkError as exc:
                # Failed reads do not count as evidence that no opening exists.
                empty_reads = 0
                waited_before_retry = False
                delay = delays[min(read_failures, len(delays) - 1)]
                read_failures += 1
                if progress:
                    state = f'已确认开局 {enter_id}，正在读取完整地图' if enter_id else '开局状态尚未确认'
                    progress(f'{state}；查询遇到网络异常，{delay}秒后继续查询，不重复提交进入；'
                             f'可点击停止取消。原因：{exc}')
                if stop.wait(delay):
                    raise NativeGameError('刷取已停止，未重复提交进入')
                continue
            nodes = validate_map(resumed.get('map_list'), config.difficulty)
            if (int(top.get('guild_id') or 0) != config.guild_id or int(top.get('difficulty') or 0) != config.difficulty
                    or not self._is_initial(resumed, nodes)):
                raise NativeGameError('网络恢复后发现不同开局或已推进的进度，已保留并停止刷取')
            if progress:
                progress(f'已通过服务端确认进入成功：Enter ID={enter_id}，继续筛选完整地图')
            return dict(resumed, enter_id=enter_id)

    def _retire(self, enter_id, nodes, config, stop, progress):
        for attempt in range(3):
            try:
                self.session.request('labyrinth/retire', {'enter_id':enter_id})
                return
            except NativeNetworkError:
                if progress:
                    progress(f'撤退请求遇到网络异常，正在核对开局 {enter_id} 的实际状态')
                top = self.session.request('labyrinth/top')
                current_id = int(top.get('enter_id') or 0)
                if current_id == 0:
                    return  # Server completed the retire; never repeat it.
                if current_id != enter_id:
                    raise NativeGameError('服务端已切换到其他开局，已停止，不会撤退新开局')
                resumed = self.session.request('labyrinth/resume', {'enter_id':enter_id})
                actual = validate_map(resumed.get('map_list'), config.difficulty)
                if not self._is_initial(resumed,actual) or _map_signature(actual) != _map_signature(nodes):
                    raise NativeGameError('待撤退开局已经变化或推进，已保留并停止刷取')
                if attempt == 2:
                    raise NativeGameError('同一开局撤退连续失败，已保留并停止刷取')
                if stop.wait(1 + attempt):
                    raise NativeGameError('刷取已停止，保留当前开局')

    def reroll(self, config, *, stop_event=None, progress=None, on_submitted=None, until_found=None,
               reserved_tickets=None):
        if not self._lock.acquire(blocking=False):
            raise NativeGameError("当前账号已有开局任务正在运行")
        self.last_current_opening = None
        stop = stop_event or threading.Event()
        previous_stop = getattr(self.session, "stop_event", None)
        self.session.stop_event = stop
        submitted = False
        def cancelled():
            if stop.is_set():
                raise NativeGameError("刷开局已停止，当前服务端开局保持不变")
        def continuous():
            # The UI publishes settings without worker-thread access to Tk.
            return bool(until_found()) if until_found is not None else config.until_found
        def mark_submitted(*, refunding_existing=False):
            nonlocal submitted
            cancelled()
            # reconnect() refreshes the inventory for this identity. Rerolls
            # without rewards return the passport before the next entry.
            balance = nonnegative_ticket_count(getattr(self.session, 'labyrinth_ticket_count', None))
            reserve = reserved_tickets() if reserved_tickets is not None else 0
            # An existing challenge already has one ticket committed. Allow a
            # free retreat when its refund could fund the next opening.
            needs_refund_check = refunding_existing and balance is not None and balance == nonnegative_ticket_count(reserve)
            if not needs_refund_check:
                check_opening_tickets(balance, reserve)
            if not submitted:
                if on_submitted:
                    on_submitted()
                submitted = True
            return needs_refund_check
        try:
            cancelled()
            # The game may have logged in since the previous network task.
            self.session.reconnect()
            cancelled()
            top = self.session.request("labyrinth/top")
            enter_id = int(top.get("enter_id") or 0)
            if enter_id:
                existing = self.session.request("labyrinth/resume", {"enter_id": enter_id})
                existing_map = validate_map(existing.get("map_list"), int(top.get("difficulty") or config.difficulty))
                if not self._is_initial(existing,existing_map):
                    raise NativeGameError("服务端已有推进中的开局，已保留；请先在游戏中处理该局")
                if int(top.get("guild_id") or 0) == config.guild_id and int(top.get("difficulty") or 0) == config.difficulty:
                    routes = find_routes(existing_map, config)
                    if routes:
                        return self._result(enter_id, existing_map, routes, config, 0)
                    if not continuous():
                        raise NativeGameError("服务端已有开局且不符合当前条件，已保留；开启持续刷取可继续重刷仍在起点的开局")
                    if progress:
                        progress(f"持续刷取：开局 {enter_id} 仍在起点、公会和难度一致但不符合筛选条件，继续重刷")
                    confirm_refund = mark_submitted(refunding_existing=True)
                    self._retire(enter_id, existing_map, config, stop, progress)
                    # At the floor, confirm the refunded stock before entering
                    # again. Never count a hypothetical refund as spendable.
                    if confirm_refund:
                        cancelled()
                        try:
                            self.session.reconnect()
                        except NativeGameError as exc:
                            raise TicketReserveStop('票数待确认', f'旧开局已撤退，未能重新确认返票后的余额，已停止开局。{exc}') from exc
                else:
                    raise NativeGameError("服务端已有开局的公会或难度与当前配置不同，已保留；请先在游戏中处理该局")
            attempt = 0
            while True:
                cancelled()
                attempt += 1
                if progress:
                    count = f"{attempt} 次（持续刷取）" if continuous() else f"{attempt}/{config.max_count} 次"
                    progress(f"内置直连正在刷开局：第 {count}，公会 {config.guild_id}，难度 {config.difficulty}")
                # Login and reading an existing map do not create an opening.
                # Mark before the first enter, including a lost enter response.
                entered = self._enter(config, stop, progress, mark_submitted)
                enter_id = int(entered.get("enter_id") or 0)
                if enter_id <= 0:
                    raise NativeGameError("开局响应没有 Enter ID，已停止，未重发进入请求")
                nodes = validate_map(entered.get("map_list"), config.difficulty)
                routes = find_routes(nodes, config)
                if routes:
                    return self._result(enter_id, nodes, routes, config, attempt)
                cancelled()
                if not continuous() and attempt >= config.max_count:
                    outcome = OpeningLimitReached(attempt, config.max_count, enter_id)
                    self.last_result = dict(status="达到次数上限", log=str(outcome), enter_id=enter_id, attempt=attempt)
                    raise outcome
                self._retire(enter_id, nodes, config, stop, progress)
                if stop.wait(0.25):
                    cancelled()
        finally:
            self.session.release_to_game()
            self.session.stop_event = previous_stop
            self._lock.release()

    def _result(self, enter_id, nodes, routes, config, attempt):
        result = {"status": "成功", "log": route_text(routes, nodes), "enter_id": enter_id,
                  "map_list": nodes, "guild_id": config.guild_id, "difficulty": config.difficulty,
                  "attempt": attempt, "viewer_id": self.session.viewer_id,
                  "backend": "native", "handoff": "restart_game"}
        self.last_result = result
        return result
