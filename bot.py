import os
import sqlite3
from datetime import datetime, timedelta, timezone
from zoneinfo import ZoneInfo
from typing import Optional, Dict, Tuple

import discord
from discord import app_commands
from discord.ext import commands, tasks
from dotenv import load_dotenv

load_dotenv()

TOKEN = os.getenv("DISCORD_TOKEN", "").strip()
DEV_GUILD_ID = int(os.getenv("GUILD_ID", "0") or 0)
DB_PATH = os.getenv("DB_PATH", "victory_boss.db")
DEFAULT_TZ = "Europe/Istanbul"

UTC = timezone.utc


def utcnow() -> datetime:
    return datetime.now(UTC)


def iso(dt: datetime) -> str:
    return dt.astimezone(UTC).isoformat()


def parse_dt(value: Optional[str]) -> Optional[datetime]:
    return datetime.fromisoformat(value) if value else None


def human_duration(seconds: int) -> str:
    seconds = max(0, int(seconds))
    d, rem = divmod(seconds, 86400)
    h, rem = divmod(rem, 3600)
    m, _ = divmod(rem, 60)
    if d:
        return f"{d} g {h} sa {m} dk"
    if h:
        return f"{h} sa {m} dk"
    return f"{m} dk"


def relative_time_tr(dt: Optional[datetime]) -> str:
    if not dt:
        return "Kayıt yok"
    delta = utcnow() - dt.astimezone(UTC)
    sec = max(0, int(delta.total_seconds()))
    if sec < 60:
        return "Az önce"
    if sec < 3600:
        return f"{sec // 60} dk önce"
    if sec < 86400:
        return f"{sec // 3600} sa önce"
    return f"{sec // 86400} gün önce"


class Database:
    def __init__(self, path: str):
        parent = os.path.dirname(path)
        if parent:
            os.makedirs(parent, exist_ok=True)

        self.conn = sqlite3.connect(path)
        self.conn.row_factory = sqlite3.Row
        self.conn.execute("PRAGMA journal_mode=WAL;")
        self.conn.execute("PRAGMA foreign_keys=ON;")
        self.create_schema()

    def create_schema(self):
        self.conn.executescript("""
        CREATE TABLE IF NOT EXISTS guild_config (
            guild_id INTEGER PRIMARY KEY,
            voice_channel_id INTEGER NOT NULL,
            report_channel_id INTEGER NOT NULL,
            min_minutes INTEGER NOT NULL DEFAULT 3,
            session_gap_minutes INTEGER NOT NULL DEFAULT 5,
            daily_report_hour INTEGER NOT NULL DEFAULT 23,
            timezone_name TEXT NOT NULL DEFAULT 'Europe/Istanbul'
        );

        CREATE TABLE IF NOT EXISTS sessions (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            guild_id INTEGER NOT NULL,
            voice_channel_id INTEGER NOT NULL,
            started_at TEXT NOT NULL,
            last_activity_at TEXT NOT NULL,
            ended_at TEXT
        );

        CREATE TABLE IF NOT EXISTS active_visits (
            guild_id INTEGER NOT NULL,
            user_id INTEGER NOT NULL,
            session_id INTEGER NOT NULL,
            display_name TEXT NOT NULL,
            joined_at TEXT NOT NULL,
            PRIMARY KEY (guild_id, user_id)
        );

        CREATE TABLE IF NOT EXISTS visits (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            guild_id INTEGER NOT NULL,
            session_id INTEGER NOT NULL,
            user_id INTEGER NOT NULL,
            display_name TEXT NOT NULL,
            joined_at TEXT NOT NULL,
            left_at TEXT NOT NULL,
            duration_sec INTEGER NOT NULL DEFAULT 0
        );

        CREATE TABLE IF NOT EXISTS report_log (
            guild_id INTEGER NOT NULL,
            report_date TEXT NOT NULL,
            report_type TEXT NOT NULL,
            PRIMARY KEY (guild_id, report_date, report_type)
        );

        CREATE TABLE IF NOT EXISTS member_stats (
            guild_id INTEGER NOT NULL,
            user_id INTEGER NOT NULL,
            display_name TEXT NOT NULL,
            first_seen_at TEXT NOT NULL,
            last_seen_at TEXT,
            last_voice_at TEXT,
            last_message_at TEXT,
            joined_guild_at TEXT,
            left_guild_at TEXT,
            PRIMARY KEY (guild_id, user_id)
        );

        CREATE TABLE IF NOT EXISTS active_voice (
            guild_id INTEGER NOT NULL,
            user_id INTEGER NOT NULL,
            channel_id INTEGER NOT NULL,
            display_name TEXT NOT NULL,
            joined_at TEXT NOT NULL,
            PRIMARY KEY (guild_id, user_id)
        );

        CREATE TABLE IF NOT EXISTS voice_history (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            guild_id INTEGER NOT NULL,
            user_id INTEGER NOT NULL,
            channel_id INTEGER NOT NULL,
            display_name TEXT NOT NULL,
            joined_at TEXT NOT NULL,
            left_at TEXT NOT NULL,
            duration_sec INTEGER NOT NULL DEFAULT 0
        );

        CREATE TABLE IF NOT EXISTS daily_activity (
            guild_id INTEGER NOT NULL,
            user_id INTEGER NOT NULL,
            activity_date TEXT NOT NULL,
            display_name TEXT NOT NULL,
            voice_sec INTEGER NOT NULL DEFAULT 0,
            message_count INTEGER NOT NULL DEFAULT 0,
            PRIMARY KEY (guild_id, user_id, activity_date)
        );

        CREATE INDEX IF NOT EXISTS idx_sessions_guild_started
            ON sessions(guild_id, started_at);
        CREATE INDEX IF NOT EXISTS idx_visits_session_user
            ON visits(session_id, user_id);
        CREATE INDEX IF NOT EXISTS idx_visits_guild_user
            ON visits(guild_id, user_id);
        CREATE INDEX IF NOT EXISTS idx_voice_history_guild_user
            ON voice_history(guild_id, user_id);
        CREATE INDEX IF NOT EXISTS idx_daily_activity_guild_date
            ON daily_activity(guild_id, activity_date);
        CREATE INDEX IF NOT EXISTS idx_member_stats_last_seen
            ON member_stats(guild_id, last_seen_at);
        """)
        self.conn.commit()

    # ---------------- CONFIG ----------------
    def set_config(
        self, guild_id: int, voice_channel_id: int, report_channel_id: int,
        min_minutes: int, gap_minutes: int, report_hour: int
    ):
        self.conn.execute("""
        INSERT INTO guild_config
            (guild_id, voice_channel_id, report_channel_id, min_minutes,
             session_gap_minutes, daily_report_hour, timezone_name)
        VALUES (?, ?, ?, ?, ?, ?, ?)
        ON CONFLICT(guild_id) DO UPDATE SET
            voice_channel_id=excluded.voice_channel_id,
            report_channel_id=excluded.report_channel_id,
            min_minutes=excluded.min_minutes,
            session_gap_minutes=excluded.session_gap_minutes,
            daily_report_hour=excluded.daily_report_hour,
            timezone_name=excluded.timezone_name
        """, (
            guild_id, voice_channel_id, report_channel_id, min_minutes,
            gap_minutes, report_hour, DEFAULT_TZ
        ))
        self.conn.commit()

    def get_config(self, guild_id: int):
        return self.conn.execute(
            "SELECT * FROM guild_config WHERE guild_id=?", (guild_id,)
        ).fetchone()

    def all_configs(self):
        return self.conn.execute("SELECT * FROM guild_config").fetchall()

    def timezone_name(self, guild_id: int) -> str:
        cfg = self.get_config(guild_id)
        return cfg["timezone_name"] if cfg else DEFAULT_TZ

    # ---------------- MEMBER / GENERAL ACTIVITY ----------------
    def ensure_member(
        self, guild_id: int, user_id: int, display_name: str,
        joined_guild_at: Optional[datetime] = None
    ):
        now_s = iso(utcnow())
        joined_s = iso(joined_guild_at) if joined_guild_at else None
        self.conn.execute("""
        INSERT INTO member_stats(
            guild_id, user_id, display_name, first_seen_at, joined_guild_at
        )
        VALUES (?, ?, ?, ?, ?)
        ON CONFLICT(guild_id, user_id) DO UPDATE SET
            display_name=excluded.display_name,
            joined_guild_at=COALESCE(member_stats.joined_guild_at, excluded.joined_guild_at),
            left_guild_at=NULL
        """, (guild_id, user_id, display_name, now_s, joined_s))
        self.conn.commit()

    def touch_member(
        self, guild_id: int, user_id: int, display_name: str, kind: str = "general"
    ):
        self.ensure_member(guild_id, user_id, display_name)
        now_s = iso(utcnow())
        if kind == "voice":
            self.conn.execute("""
            UPDATE member_stats SET display_name=?, last_seen_at=?, last_voice_at=?
            WHERE guild_id=? AND user_id=?
            """, (display_name, now_s, now_s, guild_id, user_id))
        elif kind == "message":
            self.conn.execute("""
            UPDATE member_stats SET display_name=?, last_seen_at=?, last_message_at=?
            WHERE guild_id=? AND user_id=?
            """, (display_name, now_s, now_s, guild_id, user_id))
        else:
            self.conn.execute("""
            UPDATE member_stats SET display_name=?, last_seen_at=?
            WHERE guild_id=? AND user_id=?
            """, (display_name, now_s, guild_id, user_id))
        self.conn.commit()

    def mark_member_left(self, guild_id: int, user_id: int):
        self.conn.execute("""
        UPDATE member_stats SET left_guild_at=?
        WHERE guild_id=? AND user_id=?
        """, (iso(utcnow()), guild_id, user_id))
        self.conn.commit()

    def member_row(self, guild_id: int, user_id: int):
        return self.conn.execute("""
        SELECT * FROM member_stats WHERE guild_id=? AND user_id=?
        """, (guild_id, user_id)).fetchone()

    def activity_date(self, guild_id: int, dt: Optional[datetime] = None) -> str:
        tz = ZoneInfo(self.timezone_name(guild_id))
        value = (dt or utcnow()).astimezone(tz)
        return value.date().isoformat()

    def add_message_activity(self, guild_id: int, user_id: int, display_name: str):
        self.touch_member(guild_id, user_id, display_name, "message")
        date_str = self.activity_date(guild_id)
        self.conn.execute("""
        INSERT INTO daily_activity(
            guild_id, user_id, activity_date, display_name, message_count
        )
        VALUES (?, ?, ?, ?, 1)
        ON CONFLICT(guild_id, user_id, activity_date) DO UPDATE SET
            display_name=excluded.display_name,
            message_count=daily_activity.message_count+1
        """, (guild_id, user_id, date_str, display_name))
        self.conn.commit()

    def add_voice_daily(
        self, guild_id: int, user_id: int, display_name: str,
        duration_sec: int, event_dt: Optional[datetime] = None
    ):
        date_str = self.activity_date(guild_id, event_dt)
        self.conn.execute("""
        INSERT INTO daily_activity(
            guild_id, user_id, activity_date, display_name, voice_sec
        )
        VALUES (?, ?, ?, ?, ?)
        ON CONFLICT(guild_id, user_id, activity_date) DO UPDATE SET
            display_name=excluded.display_name,
            voice_sec=daily_activity.voice_sec+excluded.voice_sec
        """, (guild_id, user_id, date_str, display_name, max(0, int(duration_sec))))
        self.conn.commit()

    def active_voice_row(self, guild_id: int, user_id: int):
        return self.conn.execute("""
        SELECT * FROM active_voice WHERE guild_id=? AND user_id=?
        """, (guild_id, user_id)).fetchone()

    def start_voice(
        self, guild_id: int, user_id: int, channel_id: int,
        display_name: str, joined_at: Optional[datetime] = None
    ):
        existing = self.active_voice_row(guild_id, user_id)
        if existing:
            if int(existing["channel_id"]) == int(channel_id):
                return
            self.finish_voice(guild_id, user_id)

        dt = joined_at or utcnow()
        self.touch_member(guild_id, user_id, display_name, "voice")
        self.conn.execute("""
        INSERT OR REPLACE INTO active_voice(
            guild_id, user_id, channel_id, display_name, joined_at
        )
        VALUES (?, ?, ?, ?, ?)
        """, (guild_id, user_id, channel_id, display_name, iso(dt)))
        self.conn.commit()

    def finish_voice(
        self, guild_id: int, user_id: int, left_at: Optional[datetime] = None
    ):
        row = self.active_voice_row(guild_id, user_id)
        if not row:
            return None

        left = left_at or utcnow()
        joined = parse_dt(row["joined_at"])
        duration = max(0, int((left - joined).total_seconds()))

        self.conn.execute("""
        INSERT INTO voice_history(
            guild_id, user_id, channel_id, display_name,
            joined_at, left_at, duration_sec
        )
        VALUES (?, ?, ?, ?, ?, ?, ?)
        """, (
            row["guild_id"], row["user_id"], row["channel_id"],
            row["display_name"], row["joined_at"], iso(left), duration
        ))
        self.conn.execute("""
        DELETE FROM active_voice WHERE guild_id=? AND user_id=?
        """, (guild_id, user_id))
        self.conn.commit()

        self.touch_member(guild_id, user_id, row["display_name"], "voice")
        self.add_voice_daily(
            guild_id, user_id, row["display_name"], duration, event_dt=left
        )
        return dict(row), duration

    def active_voice_rows(self, guild_id: int):
        return self.conn.execute("""
        SELECT * FROM active_voice WHERE guild_id=?
        ORDER BY joined_at ASC
        """, (guild_id,)).fetchall()

    def general_activity_for_user(self, guild_id: int, user_id: int, days: int):
        tz = ZoneInfo(self.timezone_name(guild_id))
        start_local = datetime.now(tz).date() - timedelta(days=max(1, days) - 1)
        rows = self.conn.execute("""
        SELECT activity_date, voice_sec, message_count
        FROM daily_activity
        WHERE guild_id=? AND user_id=? AND activity_date>=?
        """, (guild_id, user_id, start_local.isoformat())).fetchall()

        voice_sec = sum(int(r["voice_sec"]) for r in rows)
        messages = sum(int(r["message_count"]) for r in rows)
        active_dates = {
            r["activity_date"] for r in rows
            if int(r["voice_sec"]) > 0 or int(r["message_count"]) > 0
        }

        active = self.active_voice_row(guild_id, user_id)
        if active:
            joined = parse_dt(active["joined_at"])
            live_sec = max(0, int((utcnow() - joined).total_seconds()))
            # Only add live time that overlaps requested window.
            window_start = datetime.combine(
                start_local, datetime.min.time(), tzinfo=tz
            ).astimezone(UTC)
            overlap_start = max(joined, window_start)
            if utcnow() > overlap_start:
                voice_sec += int((utcnow() - overlap_start).total_seconds())
                active_dates.add(datetime.now(tz).date().isoformat())

        return {
            "voice_sec": voice_sec,
            "message_count": messages,
            "active_days": len(active_dates)
        }

    def guild_activity_leaderboard(self, guild_id: int, days: int, members):
        boss_map = {
            int(r["user_id"]): r
            for r in self.boss_leaderboard(guild_id, rolling_start(days))
        }
        result = []
        for member in members:
            if member.bot:
                continue
            self.ensure_member(
                guild_id, member.id, member.display_name,
                member.joined_at if member.joined_at else None
            )
            general = self.general_activity_for_user(guild_id, member.id, days)
            boss = boss_map.get(member.id)
            boss_count = int(boss["attendance_count"]) if boss else 0
            boss_sec = int(boss["total_sec"]) if boss else 0

            # VİCTORY PUANI:
            # Boss = +10
            # Aktif gün = +3
            # Her 30 dk ses aktivitesi = +1
            score = (
                boss_count * 10
                + general["active_days"] * 3
                + general["voice_sec"] // 1800
            )
            stat = self.member_row(guild_id, member.id)
            result.append({
                "user_id": member.id,
                "display_name": member.display_name,
                "score": int(score),
                "boss_count": boss_count,
                "boss_sec": boss_sec,
                "voice_sec": int(general["voice_sec"]),
                "active_days": int(general["active_days"]),
                "message_count": int(general["message_count"]),
                "last_seen_at": stat["last_seen_at"] if stat else None
            })

        result.sort(
            key=lambda x: (
                x["score"], x["boss_count"], x["voice_sec"], x["active_days"]
            ),
            reverse=True
        )
        return result

    # ---------------- BOSS ----------------
    def get_open_session(self, guild_id: int):
        return self.conn.execute("""
        SELECT * FROM sessions
        WHERE guild_id=? AND ended_at IS NULL
        ORDER BY id DESC LIMIT 1
        """, (guild_id,)).fetchone()

    def create_session(self, guild_id: int, voice_channel_id: int) -> int:
        now = iso(utcnow())
        cur = self.conn.execute("""
        INSERT INTO sessions(guild_id, voice_channel_id, started_at, last_activity_at)
        VALUES (?, ?, ?, ?)
        """, (guild_id, voice_channel_id, now, now))
        self.conn.commit()
        return int(cur.lastrowid)

    def touch_session(self, session_id: int):
        self.conn.execute(
            "UPDATE sessions SET last_activity_at=? WHERE id=?",
            (iso(utcnow()), session_id)
        )
        self.conn.commit()

    def close_session(self, session_id: int):
        now = iso(utcnow())
        self.conn.execute("""
        UPDATE sessions
        SET ended_at=?, last_activity_at=?
        WHERE id=? AND ended_at IS NULL
        """, (now, now, session_id))
        self.conn.commit()

    def active_visit(self, guild_id: int, user_id: int):
        return self.conn.execute("""
        SELECT * FROM active_visits
        WHERE guild_id=? AND user_id=?
        """, (guild_id, user_id)).fetchone()

    def start_visit(
        self, guild_id: int, user_id: int, session_id: int,
        display_name: str, joined_at: Optional[datetime] = None
    ):
        if self.active_visit(guild_id, user_id):
            return
        dt = joined_at or utcnow()
        self.conn.execute("""
        INSERT INTO active_visits(
            guild_id, user_id, session_id, display_name, joined_at
        )
        VALUES (?, ?, ?, ?, ?)
        """, (guild_id, user_id, session_id, display_name, iso(dt)))
        self.conn.commit()

    def finish_visit(
        self, guild_id: int, user_id: int, left_at: Optional[datetime] = None
    ):
        row = self.active_visit(guild_id, user_id)
        if not row:
            return None

        left = left_at or utcnow()
        joined = parse_dt(row["joined_at"])
        duration = max(0, int((left - joined).total_seconds()))

        self.conn.execute("""
        INSERT INTO visits(
            guild_id, session_id, user_id, display_name,
            joined_at, left_at, duration_sec
        )
        VALUES (?, ?, ?, ?, ?, ?, ?)
        """, (
            row["guild_id"], row["session_id"], row["user_id"],
            row["display_name"], row["joined_at"], iso(left), duration
        ))
        self.conn.execute("""
        DELETE FROM active_visits WHERE guild_id=? AND user_id=?
        """, (guild_id, user_id))
        self.conn.execute("""
        UPDATE sessions SET last_activity_at=? WHERE id=?
        """, (iso(left), row["session_id"]))
        self.conn.commit()
        return dict(row), duration

    def active_count_for_session(self, session_id: int) -> int:
        return int(self.conn.execute("""
        SELECT COUNT(*) AS c FROM active_visits WHERE session_id=?
        """, (session_id,)).fetchone()["c"])

    def active_rows_for_guild(self, guild_id: int):
        return self.conn.execute("""
        SELECT * FROM active_visits WHERE guild_id=?
        """, (guild_id,)).fetchall()

    def close_stale_empty_sessions(self):
        now = utcnow()
        for cfg in self.all_configs():
            session = self.get_open_session(cfg["guild_id"])
            if not session:
                continue
            if self.active_count_for_session(session["id"]) > 0:
                continue
            last = parse_dt(session["last_activity_at"])
            if now - last >= timedelta(minutes=cfg["session_gap_minutes"]):
                self.close_session(session["id"])

    def session_count(
        self, guild_id: int, start_utc: datetime,
        end_utc: Optional[datetime] = None
    ) -> int:
        params = [guild_id, iso(start_utc)]
        sql = """
        SELECT COUNT(*) AS c FROM sessions
        WHERE guild_id=? AND started_at>=?
        """
        if end_utc:
            sql += " AND started_at<?"
            params.append(iso(end_utc))
        return int(self.conn.execute(sql, params).fetchone()["c"])

    def _boss_per_session(
        self, guild_id: int, start_utc: datetime,
        end_utc: Optional[datetime] = None, user_id: Optional[int] = None
    ):
        cfg = self.get_config(guild_id)
        if not cfg:
            return {}

        session_params = [guild_id, iso(start_utc)]
        session_sql = """
        SELECT id, started_at FROM sessions
        WHERE guild_id=? AND started_at>=?
        """
        if end_utc:
            session_sql += " AND started_at<?"
            session_params.append(iso(end_utc))

        session_rows = self.conn.execute(session_sql, session_params).fetchall()
        session_ids = {int(r["id"]) for r in session_rows}
        if not session_ids:
            return {}

        placeholders = ",".join("?" for _ in session_ids)
        params = list(session_ids)
        closed_sql = f"""
        SELECT session_id, user_id, MAX(display_name) AS display_name,
               SUM(duration_sec) AS total_sec
        FROM visits
        WHERE session_id IN ({placeholders})
        """
        if user_id is not None:
            closed_sql += " AND user_id=?"
            params.append(user_id)
        closed_sql += " GROUP BY session_id, user_id"

        agg: Dict[Tuple[int, int], dict] = {}
        for row in self.conn.execute(closed_sql, params).fetchall():
            key = (int(row["session_id"]), int(row["user_id"]))
            agg[key] = {
                "session_id": key[0],
                "user_id": key[1],
                "display_name": row["display_name"],
                "total_sec": int(row["total_sec"])
            }

        active_params = list(session_ids)
        active_sql = f"""
        SELECT session_id, user_id, display_name, joined_at
        FROM active_visits
        WHERE session_id IN ({placeholders})
        """
        if user_id is not None:
            active_sql += " AND user_id=?"
            active_params.append(user_id)

        now = utcnow()
        for row in self.conn.execute(active_sql, active_params).fetchall():
            uid = int(row["user_id"])
            sid = int(row["session_id"])
            joined = parse_dt(row["joined_at"])
            live_sec = max(0, int((now - joined).total_seconds()))
            key = (sid, uid)
            if key not in agg:
                agg[key] = {
                    "session_id": sid,
                    "user_id": uid,
                    "display_name": row["display_name"],
                    "total_sec": 0
                }
            agg[key]["total_sec"] += live_sec
            agg[key]["display_name"] = row["display_name"]

        return agg

    def boss_leaderboard(
        self, guild_id: int, start_utc: datetime,
        end_utc: Optional[datetime] = None, user_id: Optional[int] = None
    ):
        cfg = self.get_config(guild_id)
        if not cfg:
            return []

        min_sec = int(cfg["min_minutes"]) * 60
        per_session = self._boss_per_session(
            guild_id, start_utc, end_utc, user_id
        )

        users = {}
        for entry in per_session.values():
            if entry["total_sec"] < min_sec:
                continue
            uid = entry["user_id"]
            if uid not in users:
                users[uid] = {
                    "user_id": uid,
                    "display_name": entry["display_name"],
                    "attendance_count": 0,
                    "total_sec": 0
                }
            users[uid]["attendance_count"] += 1
            users[uid]["total_sec"] += entry["total_sec"]
            users[uid]["display_name"] = entry["display_name"]

        result = list(users.values())
        result.sort(
            key=lambda r: (
                r["attendance_count"], r["total_sec"], r["display_name"].lower()
            ),
            reverse=True
        )
        return result

    def last_session_details(self, guild_id: int):
        cfg = self.get_config(guild_id)
        if not cfg:
            return None, []

        session = self.conn.execute("""
        SELECT * FROM sessions
        WHERE guild_id=?
        ORDER BY id DESC LIMIT 1
        """, (guild_id,)).fetchone()
        if not session:
            return None, []

        min_sec = int(cfg["min_minutes"]) * 60
        sid = int(session["id"])

        totals = {}
        for row in self.conn.execute("""
        SELECT user_id, MAX(display_name) AS display_name,
               SUM(duration_sec) AS total_sec
        FROM visits
        WHERE session_id=?
        GROUP BY user_id
        """, (sid,)).fetchall():
            totals[int(row["user_id"])] = {
                "user_id": int(row["user_id"]),
                "display_name": row["display_name"],
                "total_sec": int(row["total_sec"]),
                "active": False
            }

        now = utcnow()
        for row in self.conn.execute("""
        SELECT user_id, display_name, joined_at
        FROM active_visits WHERE session_id=?
        """, (sid,)).fetchall():
            uid = int(row["user_id"])
            live = max(0, int((now - parse_dt(row["joined_at"])).total_seconds()))
            if uid not in totals:
                totals[uid] = {
                    "user_id": uid,
                    "display_name": row["display_name"],
                    "total_sec": 0,
                    "active": True
                }
            totals[uid]["total_sec"] += live
            totals[uid]["display_name"] = row["display_name"]
            totals[uid]["active"] = True

        rows = [r for r in totals.values() if r["total_sec"] >= min_sec]
        rows.sort(key=lambda x: x["total_sec"], reverse=True)
        return session, rows

    # ---------------- REPORT LOG ----------------
    def is_report_sent(
        self, guild_id: int, date_str: str, report_type: str
    ) -> bool:
        row = self.conn.execute("""
        SELECT 1 FROM report_log
        WHERE guild_id=? AND report_date=? AND report_type=?
        """, (guild_id, date_str, report_type)).fetchone()
        return row is not None

    def mark_report_sent(
        self, guild_id: int, date_str: str, report_type: str
    ):
        self.conn.execute("""
        INSERT OR IGNORE INTO report_log(guild_id, report_date, report_type)
        VALUES (?, ?, ?)
        """, (guild_id, date_str, report_type))
        self.conn.commit()


db = Database(DB_PATH)

intents = discord.Intents.default()
intents.guilds = True
intents.voice_states = True
intents.members = True
intents.guild_messages = True
intents.message_content = False

bot = commands.Bot(command_prefix="!", intents=intents)


def local_bounds_today(tz_name: str):
    tz = ZoneInfo(tz_name)
    now_local = datetime.now(tz)
    start_local = now_local.replace(hour=0, minute=0, second=0, microsecond=0)
    end_local = start_local + timedelta(days=1)
    return start_local.astimezone(UTC), end_local.astimezone(UTC), now_local


def rolling_start(days: int) -> datetime:
    return utcnow() - timedelta(days=max(1, int(days)))


def boss_report_embed(
    guild: discord.Guild,
    title: str,
    start_utc: datetime,
    end_utc: Optional[datetime] = None
) -> discord.Embed:
    cfg = db.get_config(guild.id)
    rows = db.boss_leaderboard(guild.id, start_utc, end_utc)
    session_total = db.session_count(guild.id, start_utc, end_utc)

    embed = discord.Embed(
        title=f"🐉 VİCTORY • {title}",
        color=discord.Color.red(),
        timestamp=utcnow()
    )
    embed.description = (
        f"**Boss oturumu:** `{session_total}`\n"
        f"**Minimum katılım:** `{cfg['min_minutes']} dakika`\n"
        "**Canlı hesap:** Odadan çıkmadan minimum süreyi geçen üyeler de sayılır."
    )

    if not rows:
        embed.add_field(
            name="Katılım",
            value="Bu aralıkta minimum süreyi geçen kayıt yok.",
            inline=False
        )
        return embed

    medals = ["🥇", "🥈", "🥉"]
    lines = []
    for idx, row in enumerate(rows[:25]):
        mark = medals[idx] if idx < 3 else f"`{idx+1:02}`"
        lines.append(
            f"{mark} **{row['display_name']}** — "
            f"**{row['attendance_count']} katılım** • "
            f"{human_duration(row['total_sec'])}"
        )

    embed.add_field(
        name="Katılım Sıralaması",
        value="\n".join(lines),
        inline=False
    )
    embed.set_footer(text=f"Toplam {len(rows)} geçerli katılımcı")
    return embed


def guild_report_embed(
    guild: discord.Guild, days: int = 15
) -> discord.Embed:
    members = [m for m in guild.members if not m.bot]
    board = db.guild_activity_leaderboard(guild.id, days, members)

    start = rolling_start(days)
    active_cutoff = iso(start)
    active_count = 0
    passive_3 = 0
    passive_7 = 0
    total_voice = 0

    now = utcnow()
    for item in board:
        total_voice += item["voice_sec"]
        last = parse_dt(item["last_seen_at"])
        if last and last >= start:
            active_count += 1
        if not last or now - last >= timedelta(days=3):
            passive_3 += 1
        if not last or now - last >= timedelta(days=7):
            passive_7 += 1

    embed = discord.Embed(
        title=f"🏰 VİCTORY • {days} GÜNLÜK LONCA RAPORU",
        color=discord.Color.dark_red(),
        timestamp=utcnow()
    )
    embed.description = (
        f"**Toplam üye:** `{len(members)}`\n"
        f"**Son {days} günde aktif:** `{active_count}`\n"
        f"**3+ gündür görünmeyen:** `{passive_3}`\n"
        f"**7+ gündür görünmeyen:** `{passive_7}`\n"
        f"**Toplam ses aktivitesi:** `{human_duration(total_voice)}`"
    )

    if board:
        medals = ["🥇", "🥈", "🥉"]
        lines = []
        for idx, row in enumerate(board[:15]):
            mark = medals[idx] if idx < 3 else f"`{idx+1:02}`"
            lines.append(
                f"{mark} **{row['display_name']}** — "
                f"**{row['score']} puan** • "
                f"{row['boss_count']} boss • "
                f"{human_duration(row['voice_sec'])}"
            )
        embed.add_field(
            name="VİCTORY Aktivite Sıralaması",
            value="\n".join(lines),
            inline=False
        )

    embed.add_field(
        name="Puan Formülü",
        value="Boss `+10` • Aktif gün `+3` • Her 30 dk ses `+1`",
        inline=False
    )
    embed.set_footer(
        text="Mesaj sayısı aktiviteyi gösterir fakat puanı şişirmemesi için puana eklenmez."
    )
    return embed


async def ensure_config(interaction: discord.Interaction):
    if not interaction.guild:
        await interaction.response.send_message(
            "Bu komut sadece sunucuda kullanılabilir.", ephemeral=True
        )
        return None
    cfg = db.get_config(interaction.guild.id)
    if not cfg:
        await interaction.response.send_message(
            "Bot henüz kurulmamış. Bir yönetici `/bosskur` komutunu kullanmalı.",
            ephemeral=True
        )
        return None
    return cfg


async def reconcile_guild(guild: discord.Guild):
    # Üye listesini kaydet.
    for member in guild.members:
        if member.bot:
            continue
        db.ensure_member(
            guild.id, member.id, member.display_name,
            member.joined_at if member.joined_at else None
        )

    # Genel ses kanalı takibini yeniden kur.
    current_voice = {}
    for channel in guild.voice_channels:
        for member in channel.members:
            if member.bot:
                continue
            current_voice[member.id] = (member, channel)

    for row in db.active_voice_rows(guild.id):
        if int(row["user_id"]) not in current_voice:
            db.finish_voice(guild.id, int(row["user_id"]))

    for member, channel in current_voice.values():
        active = db.active_voice_row(guild.id, member.id)
        if not active:
            db.start_voice(
                guild.id, member.id, channel.id, member.display_name
            )
        elif int(active["channel_id"]) != channel.id:
            db.finish_voice(guild.id, member.id)
            db.start_voice(
                guild.id, member.id, channel.id, member.display_name
            )

    # Boss takibi.
    cfg = db.get_config(guild.id)
    if not cfg:
        return

    channel = guild.get_channel(cfg["voice_channel_id"])
    if not isinstance(channel, (discord.VoiceChannel, discord.StageChannel)):
        return

    current_ids = {m.id for m in channel.members if not m.bot}

    for row in db.active_rows_for_guild(guild.id):
        if int(row["user_id"]) not in current_ids:
            db.finish_visit(guild.id, int(row["user_id"]))

    if not current_ids:
        return

    session = db.get_open_session(guild.id)
    if not session:
        session_id = db.create_session(guild.id, channel.id)
    else:
        session_id = int(session["id"])

    for member in channel.members:
        if member.bot:
            continue
        if not db.active_visit(guild.id, member.id):
            db.start_visit(
                guild.id, member.id, session_id, member.display_name
            )


@bot.event
async def on_ready():
    print("=" * 66)
    print(f"VİCTORY Lonca Takip Sistemi V2 aktif: {bot.user}")
    print(f"Sunucu sayısı: {len(bot.guilds)}")
    print(f"DB: {DB_PATH}")
    print("=" * 66)

    for guild in bot.guilds:
        await reconcile_guild(guild)

    if not maintenance_loop.is_running():
        maintenance_loop.start()

    try:
        if DEV_GUILD_ID:
            guild_obj = discord.Object(id=DEV_GUILD_ID)
            bot.tree.copy_global_to(guild=guild_obj)
            synced = await bot.tree.sync(guild=guild_obj)
            print(f"{len(synced)} slash komutu sunucuya senkronlandı.")
        else:
            synced = await bot.tree.sync()
            print(f"{len(synced)} global slash komutu senkronlandı.")
    except Exception as exc:
        print("Slash komut senkron hatası:", repr(exc))


@bot.event
async def on_member_join(member: discord.Member):
    if member.bot:
        return
    db.ensure_member(
        member.guild.id, member.id, member.display_name,
        member.joined_at if member.joined_at else utcnow()
    )
    db.touch_member(
        member.guild.id, member.id, member.display_name, "general"
    )


@bot.event
async def on_member_remove(member: discord.Member):
    if member.bot:
        return
    db.mark_member_left(member.guild.id, member.id)


@bot.event
async def on_member_update(before: discord.Member, after: discord.Member):
    if after.bot:
        return
    db.ensure_member(
        after.guild.id, after.id, after.display_name,
        after.joined_at if after.joined_at else None
    )


@bot.event
async def on_message(message: discord.Message):
    if not message.guild or message.author.bot:
        return
    # Mesaj içeriği okunmaz. Yalnızca kullanıcının aktif olduğu kaydedilir.
    if isinstance(message.author, discord.Member):
        db.add_message_activity(
            message.guild.id,
            message.author.id,
            message.author.display_name
        )


@bot.event
async def on_voice_state_update(
    member: discord.Member,
    before: discord.VoiceState,
    after: discord.VoiceState
):
    if member.bot or not member.guild:
        return

    guild_id = member.guild.id
    before_id = before.channel.id if before.channel else None
    after_id = after.channel.id if after.channel else None

    # Sadece mute/deafen değiştiyse kanal katılımı değişmedi.
    if before_id == after_id:
        return

    # GENEL LONCA SES AKTİVİTESİ
    if before_id is not None:
        db.finish_voice(guild_id, member.id)

    if after_id is not None:
        db.start_voice(
            guild_id, member.id, after_id, member.display_name
        )
    else:
        db.touch_member(
            guild_id, member.id, member.display_name, "voice"
        )

    # BOSS TAKİBİ
    cfg = db.get_config(guild_id)
    if not cfg:
        return

    target_id = int(cfg["voice_channel_id"])

    if before_id != target_id and after_id != target_id:
        return

    if after_id == target_id and before_id != target_id:
        session = db.get_open_session(guild_id)
        if not session:
            session_id = db.create_session(guild_id, target_id)
        else:
            session_id = int(session["id"])
            db.touch_session(session_id)

        db.start_visit(
            guild_id,
            member.id,
            session_id,
            member.display_name
        )
        print(f"[BOSS GIRIS] {member.guild.name} | {member.display_name}")

    if before_id == target_id and after_id != target_id:
        result = db.finish_visit(guild_id, member.id)
        if result:
            _, duration = result
            print(
                f"[BOSS CIKIS] {member.guild.name} | "
                f"{member.display_name} | {human_duration(duration)}"
            )


@tasks.loop(minutes=1)
async def maintenance_loop():
    db.close_stale_empty_sessions()

    for cfg in db.all_configs():
        guild = bot.get_guild(int(cfg["guild_id"]))
        if not guild:
            continue

        tz = ZoneInfo(cfg["timezone_name"])
        now_local = datetime.now(tz)

        # Rapor saati gelmediyse işlem yok.
        if now_local.hour != int(cfg["daily_report_hour"]):
            continue

        report_channel = guild.get_channel(int(cfg["report_channel_id"]))
        if not isinstance(report_channel, discord.TextChannel):
            continue

        date_str = now_local.date().isoformat()

        # Günlük boss raporu.
        if not db.is_report_sent(guild.id, date_str, "daily_boss"):
            start_utc, end_utc, _ = local_bounds_today(cfg["timezone_name"])
            try:
                await report_channel.send(
                    embed=boss_report_embed(
                        guild, "GÜNLÜK BOSS RAPORU", start_utc, end_utc
                    )
                )
                db.mark_report_sent(guild.id, date_str, "daily_boss")
            except discord.HTTPException as exc:
                print("Günlük boss raporu gönderilemedi:", repr(exc))

        # Her ayın 1'i ve 16'sında son 15 günlük lonca raporu.
        if now_local.day in (1, 16):
            if not db.is_report_sent(guild.id, date_str, "guild_15"):
                try:
                    await report_channel.send(
                        embed=guild_report_embed(guild, 15)
                    )
                    db.mark_report_sent(guild.id, date_str, "guild_15")
                except discord.HTTPException as exc:
                    print("15 günlük lonca raporu gönderilemedi:", repr(exc))


@maintenance_loop.before_loop
async def before_maintenance():
    await bot.wait_until_ready()


# ==============================================================
# BOSS KOMUTLARI
# ==============================================================

@bot.tree.command(
    name="bosskur",
    description="Boss ses odası takip sistemini kurar."
)
@app_commands.guild_only()
@app_commands.default_permissions(manage_guild=True)
@app_commands.describe(
    kanal="Takip edilecek Boss ses kanalı",
    rapor_kanali="Raporların gönderileceği yazı kanalı",
    minimum_dakika="Geçerli katılım için minimum süre",
    oturum_bosluk="Oda boşaldıktan kaç dakika sonra boss oturumu kapansın",
    rapor_saati="Günlük rapor saati (Türkiye saati, 0-23)"
)
async def bosskur(
    interaction: discord.Interaction,
    kanal: discord.VoiceChannel,
    rapor_kanali: discord.TextChannel,
    minimum_dakika: app_commands.Range[int, 1, 120] = 3,
    oturum_bosluk: app_commands.Range[int, 1, 60] = 5,
    rapor_saati: app_commands.Range[int, 0, 23] = 23
):
    db.set_config(
        interaction.guild.id,
        kanal.id,
        rapor_kanali.id,
        int(minimum_dakika),
        int(oturum_bosluk),
        int(rapor_saati)
    )
    await reconcile_guild(interaction.guild)

    embed = discord.Embed(
        title="✅ VİCTORY Takip Sistemi Kuruldu",
        color=discord.Color.red()
    )
    embed.add_field(name="Boss Odası", value=kanal.mention, inline=True)
    embed.add_field(name="Rapor Kanalı", value=rapor_kanali.mention, inline=True)
    embed.add_field(name="Minimum", value=f"{minimum_dakika} dk", inline=True)
    embed.add_field(name="Oturum Boşluğu", value=f"{oturum_bosluk} dk", inline=True)
    embed.add_field(name="Günlük Rapor", value=f"{rapor_saati:02}:00", inline=True)
    embed.add_field(
        name="Lonca Takibi",
        value="Tüm ses kanalları + son görülme + aktivite puanı aktif.",
        inline=False
    )
    embed.set_footer(text="Saat dilimi: Europe/Istanbul")
    await interaction.response.send_message(embed=embed, ephemeral=True)


@bot.tree.command(
    name="bossbugun",
    description="Bugünkü boss katılım raporunu gösterir."
)
@app_commands.guild_only()
async def bossbugun(interaction: discord.Interaction):
    cfg = await ensure_config(interaction)
    if not cfg:
        return
    start_utc, end_utc, _ = local_bounds_today(cfg["timezone_name"])
    await interaction.response.send_message(
        embed=boss_report_embed(
            interaction.guild, "BUGÜNKÜ BOSS RAPORU", start_utc, end_utc
        )
    )


@bot.tree.command(
    name="boss15gun",
    description="Son 15 günlük boss katılım sıralamasını gösterir."
)
@app_commands.guild_only()
async def boss15gun(interaction: discord.Interaction):
    if not await ensure_config(interaction):
        return
    await interaction.response.send_message(
        embed=boss_report_embed(
            interaction.guild, "SON 15 GÜN", rolling_start(15)
        )
    )


@bot.tree.command(
    name="boss30gun",
    description="Son 30 günlük boss katılım sıralamasını gösterir."
)
@app_commands.guild_only()
async def boss30gun(interaction: discord.Interaction):
    if not await ensure_config(interaction):
        return
    await interaction.response.send_message(
        embed=boss_report_embed(
            interaction.guild, "SON 30 GÜN", rolling_start(30)
        )
    )


@bot.tree.command(
    name="bosssiralama",
    description="İstenilen gün aralığında boss katılım sıralaması."
)
@app_commands.guild_only()
@app_commands.describe(gun="Kaç günlük sıralama gösterilsin?")
async def bosssiralama(
    interaction: discord.Interaction,
    gun: app_commands.Range[int, 1, 365] = 15
):
    if not await ensure_config(interaction):
        return
    await interaction.response.send_message(
        embed=boss_report_embed(
            interaction.guild,
            f"SON {gun} GÜN",
            rolling_start(int(gun))
        )
    )


@bot.tree.command(
    name="bossuye",
    description="Bir üyenin boss katılım istatistiğini gösterir."
)
@app_commands.guild_only()
@app_commands.describe(uye="Bakılacak üye", gun="Kaç günlük kayıt?")
async def bossuye(
    interaction: discord.Interaction,
    uye: discord.Member,
    gun: app_commands.Range[int, 1, 365] = 15
):
    cfg = await ensure_config(interaction)
    if not cfg:
        return

    rows = db.boss_leaderboard(
        interaction.guild.id,
        rolling_start(int(gun)),
        user_id=uye.id
    )
    embed = discord.Embed(
        title=f"🐉 {uye.display_name} • Boss Katılımı",
        color=discord.Color.red()
    )
    embed.set_thumbnail(url=uye.display_avatar.url)

    if not rows:
        embed.description = (
            f"Son **{gun} gün** içinde minimum "
            f"`{cfg['min_minutes']} dk` şartını geçen katılım bulunamadı."
        )
    else:
        row = rows[0]
        embed.add_field(name="Dönem", value=f"Son {gun} gün", inline=True)
        embed.add_field(
            name="Katılım",
            value=f"{row['attendance_count']} boss",
            inline=True
        )
        embed.add_field(
            name="Boss Süresi",
            value=human_duration(row["total_sec"]),
            inline=True
        )

    await interaction.response.send_message(embed=embed)


@bot.tree.command(
    name="bossson",
    description="Son boss oturumunu ve katılanları gösterir."
)
@app_commands.guild_only()
async def bossson(interaction: discord.Interaction):
    cfg = await ensure_config(interaction)
    if not cfg:
        return

    session, rows = db.last_session_details(interaction.guild.id)
    if not session:
        await interaction.response.send_message(
            "Henüz boss oturumu kaydı yok.", ephemeral=True
        )
        return

    tz = ZoneInfo(cfg["timezone_name"])
    started = parse_dt(session["started_at"]).astimezone(tz)
    ended = (
        parse_dt(session["ended_at"]).astimezone(tz)
        if session["ended_at"] else None
    )

    embed = discord.Embed(
        title="🐉 VİCTORY • SON BOSS OTURUMU",
        color=discord.Color.red()
    )
    embed.add_field(
        name="Başlangıç",
        value=started.strftime("%d.%m.%Y %H:%M"),
        inline=True
    )
    embed.add_field(
        name="Durum",
        value=(
            ended.strftime("%H:%M'de kapandı")
            if ended else "🟢 Devam ediyor"
        ),
        inline=True
    )

    if rows:
        lines = []
        for r in rows[:30]:
            live = " 🟢" if r.get("active") else ""
            lines.append(
                f"• **{r['display_name']}** — "
                f"{human_duration(r['total_sec'])}{live}"
            )
        embed.add_field(
            name=f"Geçerli Katılımcılar ({len(rows)})",
            value="\n".join(lines),
            inline=False
        )
    else:
        embed.add_field(
            name="Katılımcılar",
            value="Henüz minimum süreyi tamamlayan kayıt yok.",
            inline=False
        )

    await interaction.response.send_message(embed=embed)


@bot.tree.command(
    name="bossdurum",
    description="Boss takip ayarlarını ve anlık oda durumunu gösterir."
)
@app_commands.guild_only()
async def bossdurum(interaction: discord.Interaction):
    cfg = await ensure_config(interaction)
    if not cfg:
        return

    voice = interaction.guild.get_channel(int(cfg["voice_channel_id"]))
    report = interaction.guild.get_channel(int(cfg["report_channel_id"]))
    session = db.get_open_session(interaction.guild.id)

    embed = discord.Embed(
        title="⚙️ VİCTORY • Boss Takip Durumu",
        color=discord.Color.red()
    )
    embed.add_field(
        name="Boss Odası",
        value=voice.mention if voice else "Bulunamadı",
        inline=True
    )
    embed.add_field(
        name="Rapor Kanalı",
        value=report.mention if report else "Bulunamadı",
        inline=True
    )
    embed.add_field(
        name="Minimum",
        value=f"{cfg['min_minutes']} dk",
        inline=True
    )
    embed.add_field(
        name="Boşluk",
        value=f"{cfg['session_gap_minutes']} dk",
        inline=True
    )
    embed.add_field(
        name="Günlük Rapor",
        value=f"{cfg['daily_report_hour']:02}:00",
        inline=True
    )

    if voice and hasattr(voice, "members"):
        names = [m.display_name for m in voice.members if not m.bot]
        embed.add_field(
            name=f"Şu an odada ({len(names)})",
            value=", ".join(names[:25]) if names else "Kimse yok",
            inline=False
        )

    embed.add_field(
        name="Aktif Oturum",
        value=(f"#{session['id']}" if session else "Yok"),
        inline=True
    )
    await interaction.response.send_message(embed=embed)


# ==============================================================
# LONCA TAKİP KOMUTLARI
# ==============================================================

@bot.tree.command(
    name="loncarapor",
    description="Loncanın genel aktivite ve katılım raporunu gösterir."
)
@app_commands.guild_only()
@app_commands.describe(gun="Kaç günlük rapor?")
async def loncarapor(
    interaction: discord.Interaction,
    gun: app_commands.Range[int, 1, 365] = 15
):
    await interaction.response.send_message(
        embed=guild_report_embed(interaction.guild, int(gun))
    )


@bot.tree.command(
    name="puanlar",
    description="VİCTORY aktivite puanı sıralamasını gösterir."
)
@app_commands.guild_only()
@app_commands.describe(gun="Kaç günlük puan?")
async def puanlar(
    interaction: discord.Interaction,
    gun: app_commands.Range[int, 1, 365] = 15
):
    members = [m for m in interaction.guild.members if not m.bot]
    board = db.guild_activity_leaderboard(
        interaction.guild.id, int(gun), members
    )

    embed = discord.Embed(
        title=f"🏆 VİCTORY • SON {gun} GÜN PUAN TABLOSU",
        color=discord.Color.gold(),
        timestamp=utcnow()
    )
    medals = ["🥇", "🥈", "🥉"]
    if board:
        lines = []
        for idx, row in enumerate(board[:25]):
            mark = medals[idx] if idx < 3 else f"`{idx+1:02}`"
            lines.append(
                f"{mark} **{row['display_name']}** — "
                f"**{row['score']}** • {row['boss_count']} boss • "
                f"{row['active_days']} aktif gün"
            )
        embed.description = "\n".join(lines)
    else:
        embed.description = "Henüz aktivite verisi yok."

    embed.set_footer(
        text="Boss +10 • Aktif gün +3 • Her 30 dk ses +1"
    )
    await interaction.response.send_message(embed=embed)


@bot.tree.command(
    name="uye",
    description="Üyenin birleşik VİCTORY profilini gösterir."
)
@app_commands.guild_only()
@app_commands.describe(uye="Bakılacak üye", gun="Kaç günlük profil?")
async def uye(
    interaction: discord.Interaction,
    uye: discord.Member,
    gun: app_commands.Range[int, 1, 365] = 15
):
    db.ensure_member(
        interaction.guild.id, uye.id, uye.display_name,
        uye.joined_at if uye.joined_at else None
    )
    general = db.general_activity_for_user(
        interaction.guild.id, uye.id, int(gun)
    )
    boss_rows = db.boss_leaderboard(
        interaction.guild.id, rolling_start(int(gun)), user_id=uye.id
    )
    boss_count = (
        int(boss_rows[0]["attendance_count"]) if boss_rows else 0
    )
    boss_sec = int(boss_rows[0]["total_sec"]) if boss_rows else 0
    score = (
        boss_count * 10
        + general["active_days"] * 3
        + general["voice_sec"] // 1800
    )
    stat = db.member_row(interaction.guild.id, uye.id)
    last_seen = parse_dt(stat["last_seen_at"]) if stat else None
    active_voice = db.active_voice_row(interaction.guild.id, uye.id)

    embed = discord.Embed(
        title=f"👤 VİCTORY • {uye.display_name}",
        color=discord.Color.dark_red(),
        timestamp=utcnow()
    )
    embed.set_thumbnail(url=uye.display_avatar.url)
    embed.add_field(name="Dönem", value=f"Son {gun} gün", inline=True)
    embed.add_field(name="VİCTORY Puanı", value=f"🏆 {score}", inline=True)
    embed.add_field(
        name="Durum",
        value="🟢 Ses kanalında" if active_voice else relative_time_tr(last_seen),
        inline=True
    )
    embed.add_field(name="Boss", value=f"{boss_count} katılım", inline=True)
    embed.add_field(
        name="Boss Süresi",
        value=human_duration(boss_sec),
        inline=True
    )
    embed.add_field(
        name="Toplam Ses",
        value=human_duration(general["voice_sec"]),
        inline=True
    )
    embed.add_field(
        name="Aktif Gün",
        value=str(general["active_days"]),
        inline=True
    )
    embed.add_field(
        name="Mesaj Aktivitesi",
        value=str(general["message_count"]),
        inline=True
    )
    if uye.joined_at:
        embed.add_field(
            name="Sunucuya Katılım",
            value=uye.joined_at.astimezone(
                ZoneInfo(db.timezone_name(interaction.guild.id))
            ).strftime("%d.%m.%Y"),
            inline=True
        )

    await interaction.response.send_message(embed=embed)


@bot.tree.command(
    name="pasifler",
    description="Belirli süredir aktivitesi olmayan üyeleri listeler."
)
@app_commands.guild_only()
@app_commands.describe(gun="Kaç gündür görünmeyenler?")
async def pasifler(
    interaction: discord.Interaction,
    gun: app_commands.Range[int, 1, 90] = 7
):
    cutoff = utcnow() - timedelta(days=int(gun))
    rows = []

    for member in interaction.guild.members:
        if member.bot:
            continue
        db.ensure_member(
            interaction.guild.id, member.id, member.display_name,
            member.joined_at if member.joined_at else None
        )
        stat = db.member_row(interaction.guild.id, member.id)
        last = parse_dt(stat["last_seen_at"]) if stat else None
        if not last or last < cutoff:
            rows.append((member, last))

    rows.sort(
        key=lambda item: item[1] or datetime(1970, 1, 1, tzinfo=UTC)
    )

    embed = discord.Embed(
        title=f"⚠️ VİCTORY • {gun}+ GÜNDÜR PASİF",
        color=discord.Color.orange(),
        timestamp=utcnow()
    )
    if rows:
        lines = []
        for member, last in rows[:30]:
            lines.append(
                f"• **{member.display_name}** — {relative_time_tr(last)}"
            )
        embed.description = "\n".join(lines)
        embed.set_footer(
            text=(
                f"Toplam {len(rows)} üye • "
                "Bot kurulmadan önceki geçmiş aktivite bilinmez."
            )
        )
    else:
        embed.description = f"{gun}+ gündür pasif üye bulunmuyor."

    await interaction.response.send_message(embed=embed)


@bot.tree.command(
    name="aktifler",
    description="Şu anda ses kanallarında bulunan VİCTORY üyelerini gösterir."
)
@app_commands.guild_only()
async def aktifler(interaction: discord.Interaction):
    now = utcnow()
    rows = []
    for channel in interaction.guild.voice_channels:
        for member in channel.members:
            if member.bot:
                continue
            active = db.active_voice_row(
                interaction.guild.id, member.id
            )
            sec = 0
            if active:
                sec = max(
                    0,
                    int((now - parse_dt(active["joined_at"])).total_seconds())
                )
            rows.append((member, channel, sec))

    rows.sort(key=lambda x: x[2], reverse=True)

    embed = discord.Embed(
        title="🟢 VİCTORY • ŞU AN AKTİF",
        color=discord.Color.green(),
        timestamp=utcnow()
    )
    if rows:
        lines = [
            f"• **{m.display_name}** — {ch.name} • {human_duration(sec)}"
            for m, ch, sec in rows[:40]
        ]
        embed.description = "\n".join(lines)
        embed.set_footer(text=f"Ses kanallarında {len(rows)} üye")
    else:
        embed.description = "Şu anda ses kanalında üye yok."

    await interaction.response.send_message(embed=embed)


@bot.tree.command(
    name="loncadurum",
    description="VİCTORY loncasının anlık durumunu gösterir."
)
@app_commands.guild_only()
async def loncadurum(interaction: discord.Interaction):
    members = [m for m in interaction.guild.members if not m.bot]
    voice_members = []
    for channel in interaction.guild.voice_channels:
        voice_members.extend([m for m in channel.members if not m.bot])

    cfg = db.get_config(interaction.guild.id)
    boss_count = 0
    boss_name = "Kurulmamış"
    if cfg:
        boss_channel = interaction.guild.get_channel(
            int(cfg["voice_channel_id"])
        )
        if boss_channel and hasattr(boss_channel, "members"):
            boss_count = len([m for m in boss_channel.members if not m.bot])
            boss_name = boss_channel.name

    embed = discord.Embed(
        title="🏰 VİCTORY • ANLIK LONCA DURUMU",
        color=discord.Color.dark_red(),
        timestamp=utcnow()
    )
    embed.add_field(name="Üye", value=str(len(members)), inline=True)
    embed.add_field(
        name="Ses Kanallarında",
        value=f"🟢 {len(voice_members)}",
        inline=True
    )
    embed.add_field(
        name=f"Boss: {boss_name}",
        value=f"🐉 {boss_count}",
        inline=True
    )
    embed.add_field(
        name="Takip",
        value="Ses aktivitesi • Boss • Son görülme • Puan",
        inline=False
    )
    await interaction.response.send_message(embed=embed)


if __name__ == "__main__":
    if not TOKEN:
        raise SystemExit(
            "\nHATA: DISCORD_TOKEN bulunamadı.\n"
            "Railway Variables içine DISCORD_TOKEN ekle.\n"
        )
    bot.run(TOKEN)
