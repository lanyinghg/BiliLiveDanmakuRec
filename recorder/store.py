"""本地存储：场次 + 弹幕事件（sqlite，WAL）。"""
import os
import sqlite3
import threading
import time


SCHEMA = """
CREATE TABLE IF NOT EXISTS sessions(
    live_key      TEXT PRIMARY KEY,     -- roomId_startTs
    room_id       INTEGER NOT NULL,
    uid           INTEGER,              -- 主播 uid
    uname         TEXT,
    title         TEXT,
    server_start  INTEGER,              -- 官方 live_time（服务器时间，秒）
    started_at    INTEGER,              -- 本地发现开播的时间（ms）
    ended_at      INTEGER,
    status        TEXT DEFAULT 'recording',
    source        TEXT DEFAULT 'follow',  -- follow=关注列表 discover=主动寻播
    area          TEXT,                   -- 分区，形如「虚拟主播/虚拟日常」（开播时快照）
    event_count   INTEGER DEFAULT 0,
    archived      INTEGER DEFAULT 0,      -- 1=已归档进 backup（查询时不再与归档库重复合并）
    archive_live_id TEXT                  -- 归档后的 live_id（UUID），用于和 backup 对账
);
CREATE TABLE IF NOT EXISTS events(
    id        INTEGER PRIMARY KEY AUTOINCREMENT,
    live_key  TEXT NOT NULL,
    ts        INTEGER NOT NULL,         -- 服务器时间（ms）
    type      INTEGER NOT NULL,         -- 0 弹幕 1 礼物 2 舰长 3 SC 4 进场
    uid       INTEGER,
    uname     TEXT,
    message   TEXT,
    price     REAL DEFAULT 0,
    cnt       INTEGER DEFAULT 1,
    emoji     TEXT,
    extra     TEXT
);
CREATE INDEX IF NOT EXISTS idx_ev_live ON events(live_key, ts);
CREATE INDEX IF NOT EXISTS idx_ev_uid ON events(uid, ts);
-- 类型+时间：红包(type=14)等按时间窗口查询走这个索引，毫秒级；没有它 type 无索引要全表扫 ~2.5s
CREATE INDEX IF NOT EXISTS idx_ev_type_ts ON events(type, ts);

-- 礼物明细（含盲盒标记）：算主播流水 + 盲盒盈亏
--   gift_value_coin  礼物价值（金瓜子）→ 主播分成口径
--   paid_value_coin  用户实付（金瓜子）→ 盲盒时 = 盲盒价
--   is_blind=1 时两者不等，差额即盲盒盈亏
CREATE TABLE IF NOT EXISTS gift_records(
    id               INTEGER PRIMARY KEY AUTOINCREMENT,
    live_key         TEXT NOT NULL,
    room_id          INTEGER,
    ts               INTEGER NOT NULL,
    uid              INTEGER,
    uname            TEXT,
    gift_id          INTEGER,
    gift_name        TEXT,
    num              INTEGER DEFAULT 1,
    gift_value_coin  INTEGER DEFAULT 0,
    paid_value_coin  INTEGER DEFAULT 0,
    is_blind         INTEGER DEFAULT 0,
    source           TEXT DEFAULT 'recorder',  -- recorder=实时录制 / archive=历史录播回填
    created_at       TEXT
);
CREATE INDEX IF NOT EXISTS idx_gift_live ON gift_records(live_key, ts);
CREATE INDEX IF NOT EXISTS idx_gift_uid ON gift_records(uid, ts);
CREATE INDEX IF NOT EXISTS idx_gift_blind ON gift_records(is_blind, live_key);

-- 表情字典：名 ↔ 图床地址（实时采集积累）
-- 用途：归档数据里表情是 [URL] 文本、录播姬是 [名称]，靠这张表对齐显示
CREATE TABLE IF NOT EXISTS emoticons(
    url        TEXT PRIMARY KEY,
    name       TEXT,
    count      INTEGER DEFAULT 0,
    first_seen INTEGER,
    last_seen  INTEGER
);
"""


class Store:
    def __init__(self, path: str):
        os.makedirs(os.path.dirname(os.path.abspath(path)), exist_ok=True)
        self.path = path
        self._lock = threading.Lock()
        self.con = sqlite3.connect(path, timeout=30, check_same_thread=False)
        self.con.execute("PRAGMA journal_mode=WAL")
        self.con.execute("PRAGMA synchronous=NORMAL")
        self.con.executescript(SCHEMA)
        # 老库补列（表情 URL），已有则跳过
        cols = {r[1] for r in self.con.execute("PRAGMA table_info(events)")}
        if "emoji" not in cols:
            self.con.execute("ALTER TABLE events ADD COLUMN emoji TEXT")
        # 老库补列（附加信息 JSON）：红包事件存类型/人数/条件等结构化字段（2026-12-22）
        if "extra" not in cols:
            self.con.execute("ALTER TABLE events ADD COLUMN extra TEXT")
        # 老库补索引（type,ts）：2026-12-22 红包统计用；首次建要扫 800 万行 ~30s，已有则瞬时
        try:
            self.con.execute("CREATE INDEX IF NOT EXISTS idx_ev_type_ts ON events(type, ts)")
        except Exception:
            pass
        # 老库补列（场次来源：关注/寻播）
        cols = {r[1] for r in self.con.execute("PRAGMA table_info(sessions)")}
        if "source" not in cols:
            self.con.execute("ALTER TABLE sessions ADD COLUMN source TEXT DEFAULT 'follow'")
        # 老库补列（归档标记）：归档后查询不再与备份库重复合并
        if "archived" not in cols:
            self.con.execute("ALTER TABLE sessions ADD COLUMN archived INTEGER DEFAULT 0")
        if "archive_live_id" not in cols:
            self.con.execute("ALTER TABLE sessions ADD COLUMN archive_live_id TEXT")
        # 老库补列（分区）：前端「正在录制」要显示分区
        if "area" not in cols:
            self.con.execute("ALTER TABLE sessions ADD COLUMN area TEXT")
        # 清理标记：事件已从录制库删掉（data/ 里那份成了唯一副本）。
        # 归档侧看到它就跳过 —— 否则「event_count 还在、实际 0 行」会被判成
        # 「录制库更多」，重写时把好端端的归档副本覆盖成空目录。
        if "pruned_at" not in cols:
            self.con.execute("ALTER TABLE sessions ADD COLUMN pruned_at INTEGER")
        self.con.commit()

    # 开播时间容差：server_start = 服务器Date - live_time，两次采样会差 1~2 秒，
    # 所以同一房间「开播时间相近 且 仍在录」就认为是同一场，必须复用，否则会刷出重复场次。
    SAME_SESSION_TOLERANCE = 120
    # 「把新弹幕接回上一场」的最大回溯时长：新给的开播时间比上一场还早时，
    # 只在这个范围内才认为是同一场（不同接口报的开播时间会有十几分钟误差）。
    REJOIN_BACK_MAX = 6 * 3600
    # 离线弹幕最多接回多久以内的上一场，避免把今天的离线弹幕拼到几天前的场次上
    REJOIN_IDLE_MAX = 12 * 3600

    @staticmethod
    def _is_placeholder(server_start) -> bool:
        """「未开播 · 24h 监控」的占位时间：controller 离线时用 UTC 天界（整天）。"""
        try:
            s = int(server_start or 0)
        except (TypeError, ValueError):
            return False
        return s > 0 and s % 86400 == 0

    # 已归档的事件在录制库里还留着一整份：归档只把 sessions.archived 置 1，不删数据。
    # 留着是为了「data/ 那份副本坏了还能重写」，但久了纯占空间 ——
    # 2026-12-02 开始录制，到 12-09 已经 909 万行 / 1.56 GB，其中 873 万行在 data/ 里
    # 都有副本。这里按天清一遍：只删 events，sessions 行和 gift_records 都保留
    # （归档的容差判断看的是 event_count 列；网页盲盒统计读的是 gift_records）。
    def prune_archived_events(self, keep_days: int = 5, chunk: int = 200) -> tuple[int, int]:
        """删掉「已归档、已收尾、开播时间早于 keep_days」的事件。返回 (场次, 行数)。"""
        import time as _t
        cut = int(_t.time()) - int(keep_days) * 86400
        keys = [r[0] for r in self.con.execute(
            "SELECT s.live_key FROM sessions s "
            "WHERE coalesce(s.archived, 0) = 1 AND coalesce(s.status, '') <> 'recording' "
            "  AND s.server_start < ? "
            "  AND EXISTS (SELECT 1 FROM events e WHERE e.live_key = s.live_key)",
            (cut,)).fetchall()]
        if not keys:
            return 0, 0
        rows = 0
        for i in range(0, len(keys), chunk):
            part = keys[i:i + chunk]
            qm = ",".join("?" * len(part))
            with self._lock:
                cur = self.con.execute(f"DELETE FROM events WHERE live_key IN ({qm})", part)
                rows += cur.rowcount or 0
                self.con.execute(
                    f"UPDATE sessions SET pruned_at=? WHERE live_key IN ({qm})",
                    [int(_t.time())] + part)
                self.con.commit()
            _t.sleep(0.05)      # 让录制端的写入有机会插进来，别长时间占着写锁
        return len(keys), rows

    def _close_other_recording(self, room_id: int, keep_key: str, now_ms: int) -> None:
        """同一个房间只允许一场 recording：把该房间其它还挂着的行收尾。

        主播重开播（server_start 变了）时最典型：旧行没人关就会一直冒充「正在录制」，
        占名额、挡归档（2026-12-09 20:13 的「浅川玉乃」就这么留了 40 分钟）。
        """
        self.con.execute(
            "UPDATE sessions SET status='closed', ended_at=? "
            "WHERE room_id=? AND status='recording' AND live_key<>?",
            (now_ms, room_id, keep_key))

    def open_session(self, room_id: int, uid: int, uname: str, title: str,
                     server_start: int, source: str = "follow",
                     area: str = "") -> str:
        """开播登记。同一场直播重复调用必须返回同一个 live_key。

        24h 监控会让同一个房间在「离线占位 / 正式直播」之间来回切，
        所以这里除了时间相近，还要把两种情况接回上一场，绝不另建一条：
          · 本次是占位时间、上一场是正式直播 → 接在正式场次后面（时间不动）
          · 上一场是占位、本次拿到真实开播时间 → 纠正时间，还是同一场
          · 本次真实开播时间比上一场早（不同接口误差） → 纠正时间，同一场
        """
        now_ms = int(time.time() * 1000)
        with self._lock:
            # 不加 status 条件：一场直播可能跨多次进程重启，
            # 上次已 closed 的同一场（开播时间相近）要接续，而不是另建一条。
            row = self.con.execute(
                "SELECT live_key FROM sessions "
                "WHERE room_id=? AND ABS(server_start - ?) <= ? "
                "ORDER BY ABS(server_start - ?) LIMIT 1",
                (room_id, server_start, self.SAME_SESSION_TOLERANCE, server_start)).fetchone()
            if row is not None:
                # 分区可能后补到（比如关注列表先给、寻播候选后给）：空值不覆盖已有值
                self.con.execute(
                    "UPDATE sessions SET status='recording', ended_at=NULL, "
                    "source=coalesce(?, source), area=coalesce(nullif(?, ''), area) "
                    "WHERE live_key=?",
                    (source, area or "", row[0]))
                self._close_other_recording(room_id, row[0], now_ms)
                self.con.commit()
                return row[0]

            # 同房间最近一场（含已 closed 的）：判断能不能接回去
            last = self.con.execute(
                "SELECT live_key, coalesce(server_start,0), coalesce(title,''), "
                "coalesce(status,''), coalesce(ended_at, started_at, 0) "
                "FROM sessions WHERE room_id=? "
                "ORDER BY coalesce(started_at,0) DESC LIMIT 1",
                (room_id,)).fetchone()
            if last is not None:
                lk, lstart, ltitle, lstatus, lts = last
                new_ph = self._is_placeholder(server_start)
                old_ph = self._is_placeholder(lstart)
                # 还在录 / 刚结束不久，才值得接回去
                idle_ok = (lstatus == "recording") or \
                          (now_ms - int(lts or 0) <= self.REJOIN_IDLE_MAX * 1000)
                rejoin = False
                fix_time = False
                if idle_ok:
                    if new_ph and not old_ph:
                        rejoin = True                      # 离线占位 → 接在正式场次后面
                    elif old_ph and not new_ph:
                        rejoin, fix_time = True, True       # 拿到真实开播时间 → 纠正
                    elif (not new_ph and not old_ph
                          and 0 < int(lstart) - int(server_start) <= self.REJOIN_BACK_MAX):
                        rejoin, fix_time = True, True       # 本次开播时间更早 → 同一场
                if rejoin:
                    if fix_time:
                        self.con.execute(
                            "UPDATE sessions SET server_start=?, status='recording', "
                            "ended_at=NULL, title=coalesce(nullif(?, ''), title), "
                            "source=coalesce(?, source), "
                            "area=coalesce(nullif(?, ''), area) WHERE live_key=?",
                            (server_start, title or "", source, area or "", lk))
                        self.con.commit()
                    # 离线占位（new_ph）不改状态：这一场已经结束/归档，
                    # 只是把离线期间的弹幕接进去，别在「正在录制」里假装还在播。
                    return lk

            # 兜底：这个房间还有 recording 的场次，说明它仍在收数据 —— 直接接回去，
            # 绝不另建一条。以前这里会新建，然后把旧行关成 closed，可旧的 WS 还连着、
            # 事件继续往旧 live_key 写，新行从头到尾 0 条，最后留下一条「时间重叠、
            # 0 条记录」的空壳场次（2026-12-10 用户报的那场）。
            # 真下播重开时旧行早已被 _finalize_stop 收尾成 closed，不会命中这里。
            alive = self.con.execute(
                "SELECT live_key FROM sessions WHERE room_id=? AND status='recording' "
                "ORDER BY coalesce(started_at, 0) DESC LIMIT 1", (room_id,)).fetchone()
            if alive is not None:
                self.con.execute(
                    "UPDATE sessions SET title=coalesce(nullif(?, ''), title), "
                    "source=coalesce(?, source), area=coalesce(nullif(?, ''), area) "
                    "WHERE live_key=?", (title or "", source, area or "", alive[0]))
                self.con.commit()
                return alive[0]

            key = f"{room_id}_{server_start}"
            # 同一个房间不可能同时在录两场。主播重开播（server_start 变了）时，
            # 旧行如果没人关就会一直挂着 recording：占着「正在录制」的名额，
            # 还会挡住归档（2026-12-09 20:13 的「浅川玉乃」就这样留了 40 分钟）。
            self._close_other_recording(room_id, key, now_ms)
            cur = self.con.execute("SELECT status FROM sessions WHERE live_key=?", (key,))
            row = cur.fetchone()
            if row is None:
                self.con.execute(
                    "INSERT INTO sessions(live_key, room_id, uid, uname, title, "
                    "server_start, started_at, status, source, area) "
                    "VALUES(?,?,?,?,?,?,?,'recording',?,?)",
                    (key, room_id, uid, uname, title, server_start,
                     int(time.time() * 1000), source or "follow", area or ""))
                self.con.commit()
            elif (row[0] or "") != "recording":
                # controller 又把这一场下发下来了 —— 说明它还在播（典型场景：录制端重启，
                # reset_recording() 刚把 recording 改成 closed）。状态改回去，否则
                # 「正在录制」列表里没有它、启动补归档还会把它当「已结束未归档」抓走
                # （2026-12-09 18:27 那次重启就这样误标了 5 场）。
                #
                # 这里**不动 archived**：接回旧场次本身没有写入数据，副本是否过期由
                # `add_events()` 负责判断（写了新事件才作废）。以前在 open 这里清标记，
                # 会让「没收到任何新事件的重连」白白触发一次重归档。
                self.con.execute(
                    "UPDATE sessions SET status='recording', ended_at=NULL "
                    "WHERE live_key=?", (key,))
                self.con.commit()
        return key

    def reset_recording(self) -> list[str]:
        """进程启动时把上一轮的 recording 全部收尾，返回被收尾的 live_key。

        上次被强杀时来不及 close，这些场次会永远停在 recording，
        既污染「正在录制」列表，也会让新的录制另建一条重复记录。

        返回列表（不是条数）是为了让调用方能对这些场次补归档：
        收尾只改状态，**归档是 monitor._stop_room 里另外触发的**。
        进程若正好在「下播复查 60 秒」窗口内重启（2026-12-08 21:23 三叶咕那场），
        下播判定丢了 → 这里直接关成 closed → 归档永远不跑 → 场次不进索引、没封面。
        """
        with self._lock:
            keys = [r[0] for r in self.con.execute(
                "SELECT live_key FROM sessions WHERE status='recording'").fetchall()]
            # archived 一起清掉：这一场在跑期间肯定又写入了新事件，
            # 上次归档的副本已经落后。不清的话它下播后会被「只挑 archived=0」的
            # 归档逻辑跳过，那段数据就只剩在 sqlite 里（2026-12-09 21:16 见过 1 例）。
            self.con.execute(
                "UPDATE sessions SET status='closed', ended_at=?, "
                "archived=0, archive_live_id=NULL WHERE status='recording'",
                (int(time.time() * 1000),))
            self.con.commit()
        return keys

    def closed_unarchived(self, days: int = 7) -> list[str]:
        """已经收尾但还没归档的场次（有事件的才要，空场次没东西可归档）。

        `days` 限定时间窗：解析不出 uid 之类的场次会永远停在 archived=0，
        监控每 10 分钟兜底检查时不该反复重试这些老骨头 —— 交给「日常维护」手动补。
        """
        since = int(time.time()) - max(1, int(days)) * 86400
        with self._lock:
            return [r[0] for r in self.con.execute(
                "SELECT live_key FROM sessions "
                "WHERE status='closed' AND coalesce(archived,0)=0 "
                "AND coalesce(event_count,0) > 0 AND coalesce(server_start,0) > ?",
                (since,)).fetchall()]


    def close_session(self, live_key: str, ended_at: int | None = None) -> None:
        """下播收尾：单场 recording → closed。

        ⚠️ 这个方法此前一直被 monitor._stop_room 调用却从未实现，
        导致所有下播场次永远停在 recording（收尾失败、归档不触发、
        「正在录制」列表越积越多）。2026-12-03 补上。

        ended_at：毫秒时间戳；不传 = 当前时间。显式传值用于「兜底收尾残留场次」
        时按最后事件时间（+120s）写回，而不是收尾那一刻的时间。
        """
        with self._lock:
            self.con.execute(
                "UPDATE sessions SET status='closed', ended_at=? "
                "WHERE live_key=? AND status='recording'",
                (int(ended_at) if ended_at else int(time.time() * 1000), live_key))
            self.con.commit()

    def merge_duplicates(self) -> int:
        """合并历史重复场次：同房间、开播时间相近的，只保留事件最多的一条。

        事件会先搬到保留的那条上，不会丢数据。返回删掉的条数。
        """
        removed = 0
        with self._lock:
            rows = self.con.execute(
                "SELECT room_id, live_key, server_start, coalesce(event_count,0) "
                "FROM sessions ORDER BY room_id, server_start").fetchall()

            clusters: list[list[tuple]] = []
            cur: list[tuple] = []
            last_room = None
            for room_id, key, start, cnt in rows:
                if room_id != last_room:
                    if len(cur) > 1:
                        clusters.append(cur)
                    cur = [(key, start, cnt)]
                    last_room = room_id
                elif cur and abs(cur[-1][1] - start) <= self.SAME_SESSION_TOLERANCE:
                    cur.append((key, start, cnt))
                else:
                    if len(cur) > 1:
                        clusters.append(cur)
                    cur = [(key, start, cnt)]
            if len(cur) > 1:
                clusters.append(cur)

            for cl in clusters:
                keep = max(cl, key=lambda x: x[2])      # 事件最多的那条留下
                for key, _start, _cnt in cl:
                    if key == keep[0]:
                        continue
                    self.con.execute("UPDATE events SET live_key=? WHERE live_key=?",
                                     (keep[0], key))
                    self.con.execute("DELETE FROM sessions WHERE live_key=?", (key,))
                    removed += 1

            if removed:
                self.con.execute(
                    "UPDATE sessions SET event_count="
                    "(SELECT count(*) FROM events WHERE events.live_key = sessions.live_key)")
            self.con.commit()
        return removed

    def set_cover(self, live_key: str, url: str) -> None:
        """开播时拉到的封面 URL。归档时直接复用，不用事后补。"""
        # 锁名是 _lock（Store 只有一个写锁，没有 _wlock/_rlock）。
        # 之前写成了不存在的 self._wlock → 每次调用都 AttributeError，
        # 被 monitor 的 try/except 吞掉 → 录制库 cover_url 一直是空的（2026-12-17）。
        with self._lock:
            self.con.execute(
                "UPDATE sessions SET cover_url=? WHERE live_key=?", (url, live_key))
            self.con.commit()

    def recorded_room_ids(self) -> set[int]:
        """历史上录过的全部房间号——主动寻播时避免对同一个人反复开录。"""
        with self._lock:
            rows = self.con.execute("SELECT DISTINCT room_id FROM sessions").fetchall()
        return {int(r[0]) for r in rows if r[0]}

    def add_events(self, live_key: str, events: list[dict]) -> int:
        """批量写入事件（攒批调用），同时累加场次的事件计数。"""
        if not events:
            return 0
        with self._lock:
            # 断流重连/开播补拉会重复写历史弹幕（这几秒的弹幕只能从历史接口拿到），
            # 与已经写过的行内容相同。入库前按「同类型+同 uid+同昵称+同内容+同秒」
            # 过滤，保证同一指纹只存一条 —— 这样补历史是幂等的，不会污染归档。
            #
            # ★ ts 必须按「秒」对齐，不能用原始毫秒：B站 gethistory 的 check_info.ts
            #   是**秒级**时间戳（×1000 后末尾恒为 000，且没有 emoji），实时 WS 给的
            #   是真实毫秒。同一条弹幕两个源的 ts 差几毫秒，用毫秒当指纹就对不上 →
            #   同一条被存两遍（2026-12-18「文字和表情都双倍」）。统一降到秒：
            #   指纹 ts_sec = ts // 1000，历史与实时必然落在同一秒。
            #
            # 指纹里**必须带 uname**：进场/礼物在有些场次 uid 是 0（B站没给或匿名观众），
            # 只按 (ts,type,uid,message) 会把同一秒进来的两个不同用户判成重复，
            # 直接少记一个人（归档侧同样修过，见 archive_recorder.py）。
            # 同一秒同一用户发两条不同内容弹幕是允许的，message 不同即不冲突。
            lo_sec = min(int(e["ts"]) for e in events) // 1000
            hi_sec = max(int(e["ts"]) for e in events) // 1000
            # 查询放宽到整秒：把这一秒内所有毫秒行都取出来（含毫秒尾巴），
            # 再在 Python 侧降到秒比对，才能匹配到实时写的毫秒行。
            exist = {(int(r[0]) // 1000, r[1], r[2], r[3] or "", r[4] or "")
                     for r in self.con.execute(
                         "SELECT ts, type, uid, uname, message FROM events "
                         "WHERE live_key=? AND ts BETWEEN ? AND ?",
                         (live_key, lo_sec * 1000, hi_sec * 1000 + 999))}
            rows = []
            for e in events:
                k = (int(e["ts"]) // 1000, int(e["type"]), int(e.get("uid") or 0),
                     e.get("uname") or "", e.get("message") or "")
                if k in exist:
                    continue
                exist.add(k)
                # 入库仍写原始毫秒 ts（时间轴精度不丢），只有指纹用秒级去重。
                _extra = e.get("extra")
                _extra_s = ""
                if isinstance(_extra, dict) and _extra:
                    import json as _json
                    try:
                        _extra_s = _json.dumps(_extra, ensure_ascii=False, separators=(",", ":"))
                    except Exception:
                        _extra_s = ""
                elif isinstance(_extra, str):
                    _extra_s = _extra
                rows.append((live_key, int(e["ts"]), k[1], k[2], k[3],
                             k[4], e.get("price") or 0.0, e.get("count") or 1,
                             e.get("emoji") or "", _extra_s))
            if not rows:
                return 0
            self.con.executemany(
                "INSERT INTO events(live_key, ts, type, uid, uname, message, price, cnt, emoji, extra) "
                "VALUES(?,?,?,?,?,?,?,?,?,?)", rows)
            self.con.execute(
                "UPDATE sessions SET event_count=event_count+? WHERE live_key=?",
                (len(rows), live_key))
            # 归档副本的失效就发生在这一刻：只要又写进了新事件，data/ 里那份
            # 就和库里对不上了。统一在这里作废，别的路径（接回旧场次、进程重启、
            # 归档后又继续录）都不用各自记得清标记。--unarchived-only 的兜底扫描
            # 与下播时的 --live-key 归档都靠这个标记判断要不要重写。
            self.con.execute(
                "UPDATE sessions SET archived=0, archive_live_id=NULL "
                "WHERE live_key=? AND coalesce(archived,0)=1", (live_key,))
            self.con.commit()
        return len(rows)

    def add_emoticon(self, name: str, url: str) -> None:
        """记录"表情名 ↔ 图床地址"，用于把归档里的 [URL] 与 [名称] 对齐。

        emoticon_unique 是表情规范名（原版 client 的 roomEmojiName 即此），
        与 URL 一一对应；同一 URL 出现多次只累加计数。
        """
        if not name or not url:
            return
        now = int(time.time() * 1000)
        try:
            with self._lock:
                self.con.execute(
                    "INSERT INTO emoticons(name, url, count, first_seen, last_seen) "
                    "VALUES(?,?,1,?,?) ON CONFLICT(url) DO UPDATE SET "
                    "count=count+1, last_seen=excluded.last_seen",
                    (name, url, now, now))
                self.con.commit()
        except Exception:
            pass

    def add_gifts(self, live_key: str, room_id: int, gifts: list[dict]) -> int:
        """写礼物明细（含盲盒标记）。调用方只传 type=1 且带 gift_value_coin 的事件。"""
        if not gifts:
            return 0
        now = time.strftime("%Y-%m-%d %H:%M:%S")
        rows = []
        for e in gifts:
            rows.append((
                live_key, room_id, int(e.get("ts") or 0), int(e.get("uid") or 0),
                e.get("uname") or "", int(e.get("gift_id") or 0),
                e.get("message") or "", int(e.get("count") or 1),
                int(e.get("gift_value_coin") or 0), int(e.get("paid_value_coin") or 0),
                1 if e.get("is_blind") else 0, now,
            ))
        with self._lock:
            self.con.executemany(
                "INSERT INTO gift_records(live_key, room_id, ts, uid, uname, gift_id, "
                "gift_name, num, gift_value_coin, paid_value_coin, is_blind, source, created_at) "
                "VALUES(?,?,?,?,?,?,?,?,?,?,?,'recorder',?)", rows)
            self.con.commit()
        return len(rows)

    def blind_box_stats(self, live_key: str | None = None) -> dict:
        """盲盒盈亏统计。

        live_key 为空 → 全库；否则单场。
        盈亏 = 礼物价值 - 用户实付（正数=开出物比实付值钱）
        """
        where = "WHERE is_blind=1"
        args: tuple = ()
        if live_key:
            where += " AND live_key=?"
            args = (live_key,)
        with self._lock:
            ses = self.con.execute(
                f"SELECT count(*), coalesce(sum(gift_value_coin),0), "
                f"coalesce(sum(paid_value_coin),0) FROM gift_records {where}", args).fetchone()
            users = self.con.execute(
                f"SELECT uid, uname, count(*) c, sum(gift_value_coin) gv, sum(paid_value_coin) pv "
                f"FROM gift_records {where} GROUP BY uid ORDER BY (sum(gift_value_coin)-sum(paid_value_coin)) DESC",
                args).fetchall()
        n, gv, pv = ses[0] or 0, ses[1] or 0, ses[2] or 0
        return {
            "count": n,
            "gift_value": gv / 1000.0,
            "paid_value": pv / 1000.0,
            "profit": (gv - pv) / 1000.0,
            "users": [
                {"uid": u[0], "uname": u[1], "count": u[2],
                 "gift_value": u[3] / 1000.0, "paid_value": u[4] / 1000.0,
                 "profit": (u[3] - u[4]) / 1000.0}
                for u in users
            ],
        }

    def event_count(self, live_key: str) -> int:
        with self._lock:
            return self.con.execute(
                "SELECT count(*) FROM events WHERE live_key=?", (live_key,)).fetchone()[0]

    def events_sum(self, room_ids: list[int]) -> int:
        """这批房间当前 recording 场次已收到的弹幕总数（寻播健康检查用）。

        注意要数 events 表：sessions.event_count 是收尾时才结算的，录制中不可靠。
        """
        ids = [int(r) for r in room_ids if r]
        if not ids:
            return 0
        q = ",".join("?" * len(ids))
        with self._lock:
            row = self.con.execute(
                f"SELECT count(*) FROM events e JOIN sessions s ON s.live_key=e.live_key "
                f"WHERE s.room_id IN ({q}) AND s.status='recording'", ids).fetchone()
        return int((row[0] if row else 0) or 0)

    def recording_sessions(self) -> list[tuple]:
        with self._lock:
            return self.con.execute(
                "SELECT live_key, room_id, uid, uname, title, server_start "
                "FROM sessions WHERE status='recording'").fetchall()
