import os
import sqlite3
import asyncio
from datetime import datetime, timedelta, timezone
from zoneinfo import ZoneInfo
from typing import Optional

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


def parse_dt(value: str) -> datetime:
    return datetime.fromisoformat(value)


def human_duration(seconds: int) -> str:
    seconds = max(0, int(seconds))
    h, rem = divmod(seconds, 3600)
    m, _ = divmod(rem, 60)
    if h:
        return f"{h} sa {m} dk"
    return f"{m} dk"


class Database:
    def __init__(self, path: str):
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

        CREATE INDEX IF NOT EXISTS idx_sessions_guild_started
            ON sessions(guild_id, started_at);

        CREATE INDEX IF NOT EXISTS idx_visits_session_user
            ON visits(session_id, user_id);

        CREATE INDEX IF NOT EXISTS idx_visits_guild_user
            ON visits(guild_id, user_id);

        CREATE TABLE IF NOT EXISTS report_log (
            guild_id INTEGER NOT NULL,
            report_date TEXT NOT NULL,
            report_type TEXT NOT NULL,
            PRIMARY KEY (guild_id, report_date, report_type)
        );
        """)
        self.conn.commit()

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
        INSERT INTO active_visits
            (guild_id, user_id, session_id, display_name, joined_at)
        VALUES (?, ?, ?, ?, ?)
        """, (guild_id, user_id, session_id, display_name, iso(dt)))
        self.conn.commit()

    def finish_visit(self, guild_id: int, user_id: int, left_at: Optional[datetime] = None):
        row = self.active_visit(guild_id, user_id)
        if not row:
            return None

        left = left_at or utcnow()
        joined = parse_dt(row["joined_at"])
        duration = max(0, int((left - joined).total_seconds()))

        self.conn.execute("""
        INSERT INTO visits
            (guild_id, session_id, user_id, display_name, joined_at, left_at, duration_sec)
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

    def session_count(self, guild_id: int, start_utc: datetime, end_utc: Optional[datetime] = None) -> int:
        params = [guild_id, iso(start_utc)]
        sql = """
        SELECT COUNT(*) AS c FROM sessions
        WHERE guild_id=? AND started_at>=?
        """
        if end_utc:
            sql += " AND started_at<?"
            params.append(iso(end_utc))
        return int(self.conn.execute(sql, params).fetchone()["c"])

    def leaderboard(
        self, guild_id: int, start_utc: datetime,
        end_utc: Optional[datetime] = None, user_id: Optional[int] = None
    ):
        cfg = self.get_config(guild_id)
        if not cfg:
            return []
        min_sec = int(cfg["min_minutes"]) * 60

        # A user's multiple reconnects inside the same boss session are combined.
        # The session counts once if combined time reaches the minimum duration.
        where = ["s.guild_id=?", "s.started_at>=?"]
        params = [guild_id, iso(start_utc)]
        if end_utc:
            where.append("s.started_at<?")
            params.append(iso(end_utc))
        if user_id:
            where.append("v.user_id=?")
            params.append(user_id)

        sql = f"""
        WITH per_session AS (
            SELECT
                v.session_id,
                v.user_id,
                MAX(v.display_name) AS display_name,
                SUM(v.duration_sec) AS total_sec
            FROM visits v
            JOIN sessions s ON s.id=v.session_id
            WHERE {' AND '.join(where)}
            GROUP BY v.session_id, v.user_id
            HAVING SUM(v.duration_sec) >= ?
        )
        SELECT
            user_id,
            MAX(display_name) AS display_name,
            COUNT(*) AS attendance_count,
            SUM(total_sec) AS total_sec
        FROM per_session
        GROUP BY user_id
        ORDER BY attendance_count DESC, total_sec DESC, display_name COLLATE NOCASE
        """
        params.append(min_sec)
        return self.conn.execute(sql, params).fetchall()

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
        rows = self.conn.execute("""
        SELECT user_id, MAX(display_name) AS display_name,
               SUM(duration_sec) AS total_sec
        FROM visits
        WHERE session_id=?
        GROUP BY user_id
        HAVING SUM(duration_sec) >= ?
        ORDER BY total_sec DESC
        """, (session["id"], min_sec)).fetchall()
        return session, rows

    def is_report_sent(self, guild_id: int, date_str: str, report_type: str) -> bool:
        row = self.conn.execute("""
        SELECT 1 FROM report_log
        WHERE guild_id=? AND report_date=? AND report_type=?
        """, (guild_id, date_str, report_type)).fetchone()
        return row is not None

    def mark_report_sent(self, guild_id: int, date_str: str, report_type: str):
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

bot = commands.Bot(command_prefix="!", intents=intents)


def local_bounds_today(tz_name: str):
    tz = ZoneInfo(tz_name)
    now_local = datetime.now(tz)
    start_local = now_local.replace(hour=0, minute=0, second=0, microsecond=0)
    end_local = start_local + timedelta(days=1)
    return start_local.astimezone(UTC), end_local.astimezone(UTC), now_local


def rolling_start(days: int) -> datetime:
    return utcnow() - timedelta(days=days)


def report_embed(
    guild: discord.Guild,
    title: str,
    start_utc: datetime,
    end_utc: Optional[datetime] = None
) -> discord.Embed:
    cfg = db.get_config(guild.id)
    rows = db.leaderboard(guild.id, start_utc, end_utc)
    session_total = db.session_count(guild.id, start_utc, end_utc)

    embed = discord.Embed(
        title=f"🐉 VİCTORY • {title}",
        color=discord.Color.red(),
        timestamp=utcnow()
    )
    embed.description = (
        f"**Boss oturumu:** `{session_total}`\n"
        f"**Minimum katılım:** `{cfg['min_minutes']} dakika`\n"
        f"**Katılım mantığı:** Aynı oturumda tekrar girişler tek katılım sayılır."
    )

    if not rows:
        embed.add_field(
            name="Katılım",
            value="Bu aralıkta minimum süreyi geçen kayıt yok.",
            inline=False
        )
        return embed

    lines = []
    medals = ["🥇", "🥈", "🥉"]
    for idx, row in enumerate(rows[:25]):
        mark = medals[idx] if idx < 3 else f"`{idx+1:02}`"
        lines.append(
            f"{mark} **{row['display_name']}** — "
            f"**{row['attendance_count']} katılım** • {human_duration(row['total_sec'])}"
        )

    embed.add_field(name="Katılım Sıralaması", value="\n".join(lines), inline=False)
    if len(rows) > 25:
        embed.set_footer(text=f"İlk 25 kişi gösteriliyor • Toplam {len(rows)} üye")
    else:
        embed.set_footer(text=f"Toplam {len(rows)} katılımcı")
    return embed


async def ensure_config(interaction: discord.Interaction):
    if not interaction.guild:
        await interaction.response.send_message("Bu komut sadece sunucuda kullanılabilir.", ephemeral=True)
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
    """Bot yeniden başladığında mevcut odadaki üyeleri takip altına alır."""
    cfg = db.get_config(guild.id)
    if not cfg:
        return

    channel = guild.get_channel(cfg["voice_channel_id"])
    if not isinstance(channel, (discord.VoiceChannel, discord.StageChannel)):
        return

    current_ids = {m.id for m in channel.members if not m.bot}

    # Eski açık kayıt, kullanıcı artık odada değilse yeniden başlama anında kapat.
    for row in db.active_rows_for_guild(guild.id):
        if row["user_id"] not in current_ids:
            db.finish_visit(guild.id, row["user_id"])

    if not current_ids:
        return

    session = db.get_open_session(guild.id)
    if not session:
        session_id = db.create_session(guild.id, channel.id)
    else:
        session_id = session["id"]

    for member in channel.members:
        if member.bot:
            continue
        if not db.active_visit(guild.id, member.id):
            db.start_visit(guild.id, member.id, session_id, member.display_name)


@bot.event
async def on_ready():
    print("=" * 60)
    print(f"VİCTORY Boss Takip Botu aktif: {bot.user}")
    print(f"Sunucu sayısı: {len(bot.guilds)}")
    print("=" * 60)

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
async def on_voice_state_update(
    member: discord.Member,
    before: discord.VoiceState,
    after: discord.VoiceState
):
    if member.bot or not member.guild:
        return

    cfg = db.get_config(member.guild.id)
    if not cfg:
        return

    target_id = int(cfg["voice_channel_id"])
    before_id = before.channel.id if before.channel else None
    after_id = after.channel.id if after.channel else None

    # Hedef kanalla ilgisi olmayan değişiklikler: mute/deafen vb.
    if before_id != target_id and after_id != target_id:
        return
    if before_id == target_id and after_id == target_id:
        return

    # Boss odasına giriş
    if after_id == target_id and before_id != target_id:
        session = db.get_open_session(member.guild.id)
        if not session:
            session_id = db.create_session(member.guild.id, target_id)
        else:
            session_id = session["id"]
            db.touch_session(session_id)

        db.start_visit(
            member.guild.id,
            member.id,
            session_id,
            member.display_name
        )
        print(f"[GIRIS] {member.guild.name} | {member.display_name}")

    # Boss odasından çıkış / başka odaya geçiş
    if before_id == target_id and after_id != target_id:
        result = db.finish_visit(member.guild.id, member.id)
        if result:
            _, duration = result
            print(
                f"[CIKIS] {member.guild.name} | {member.display_name} | "
                f"{human_duration(duration)}"
            )


@tasks.loop(minutes=1)
async def maintenance_loop():
    db.close_stale_empty_sessions()

    for cfg in db.all_configs():
        guild = bot.get_guild(cfg["guild_id"])
        if not guild:
            continue

        tz = ZoneInfo(cfg["timezone_name"])
        now_local = datetime.now(tz)

        # Günlük otomatik rapor: ayarlanan saatin ilk dakikalarında bir kez.
        if now_local.hour != int(cfg["daily_report_hour"]):
            continue

        date_str = now_local.date().isoformat()
        if db.is_report_sent(guild.id, date_str, "daily"):
            continue

        report_channel = guild.get_channel(cfg["report_channel_id"])
        if not isinstance(report_channel, discord.TextChannel):
            continue

        start_utc, end_utc, _ = local_bounds_today(cfg["timezone_name"])
        embed = report_embed(guild, "GÜNLÜK BOSS RAPORU", start_utc, end_utc)
        try:
            await report_channel.send(embed=embed)
            db.mark_report_sent(guild.id, date_str, "daily")
        except discord.HTTPException as exc:
            print("Günlük rapor gönderilemedi:", repr(exc))


@maintenance_loop.before_loop
async def before_maintenance():
    await bot.wait_until_ready()


@bot.tree.command(name="bosskur", description="Boss ses odası takip sistemini kurar.")
@app_commands.guild_only()
@app_commands.default_permissions(manage_guild=True)
@app_commands.describe(
    kanal="Takip edilecek Boss ses kanalı",
    rapor_kanali="Günlük raporların gönderileceği yazı kanalı",
    minimum_dakika="Bir katılımın geçerli olması için minimum süre",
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
        title="✅ VİCTORY Boss Takibi Kuruldu",
        color=discord.Color.red()
    )
    embed.add_field(name="Takip Odası", value=kanal.mention, inline=True)
    embed.add_field(name="Rapor Kanalı", value=rapor_kanali.mention, inline=True)
    embed.add_field(name="Minimum Süre", value=f"{minimum_dakika} dk", inline=True)
    embed.add_field(name="Oturum Boşluğu", value=f"{oturum_bosluk} dk", inline=True)
    embed.add_field(name="Günlük Rapor", value=f"{rapor_saati:02}:00", inline=True)
    embed.set_footer(text="Saat dilimi: Europe/Istanbul")
    await interaction.response.send_message(embed=embed, ephemeral=True)


@bot.tree.command(name="bossbugun", description="Bugünkü boss katılım raporunu gösterir.")
@app_commands.guild_only()
async def bossbugun(interaction: discord.Interaction):
    cfg = await ensure_config(interaction)
    if not cfg:
        return
    start_utc, end_utc, _ = local_bounds_today(cfg["timezone_name"])
    await interaction.response.send_message(
        embed=report_embed(interaction.guild, "BUGÜNKÜ BOSS RAPORU", start_utc, end_utc)
    )


@bot.tree.command(name="boss15gun", description="Son 15 günlük boss katılım sıralamasını gösterir.")
@app_commands.guild_only()
async def boss15gun(interaction: discord.Interaction):
    cfg = await ensure_config(interaction)
    if not cfg:
        return
    await interaction.response.send_message(
        embed=report_embed(interaction.guild, "SON 15 GÜN", rolling_start(15))
    )


@bot.tree.command(name="boss30gun", description="Son 30 günlük boss katılım sıralamasını gösterir.")
@app_commands.guild_only()
async def boss30gun(interaction: discord.Interaction):
    cfg = await ensure_config(interaction)
    if not cfg:
        return
    await interaction.response.send_message(
        embed=report_embed(interaction.guild, "SON 30 GÜN", rolling_start(30))
    )


@bot.tree.command(name="bosssiralama", description="İstenilen gün aralığında boss katılım sıralaması.")
@app_commands.guild_only()
@app_commands.describe(gun="Kaç günlük sıralama gösterilsin?")
async def bosssiralama(
    interaction: discord.Interaction,
    gun: app_commands.Range[int, 1, 365] = 15
):
    cfg = await ensure_config(interaction)
    if not cfg:
        return
    await interaction.response.send_message(
        embed=report_embed(interaction.guild, f"SON {gun} GÜN", rolling_start(int(gun)))
    )


@bot.tree.command(name="bossuye", description="Bir üyenin boss katılım istatistiğini gösterir.")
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

    rows = db.leaderboard(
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
            f"Son **{gun} gün** içinde minimum `{cfg['min_minutes']} dk` "
            "şartını geçen katılım bulunamadı."
        )
    else:
        row = rows[0]
        embed.add_field(name="Dönem", value=f"Son {gun} gün", inline=True)
        embed.add_field(name="Katılım", value=f"{row['attendance_count']} boss", inline=True)
        embed.add_field(name="Toplam Süre", value=human_duration(row["total_sec"]), inline=True)

    await interaction.response.send_message(embed=embed)


@bot.tree.command(name="bossson", description="Son boss oturumunu ve katılanları gösterir.")
@app_commands.guild_only()
async def bossson(interaction: discord.Interaction):
    cfg = await ensure_config(interaction)
    if not cfg:
        return

    session, rows = db.last_session_details(interaction.guild.id)
    if not session:
        await interaction.response.send_message("Henüz boss oturumu kaydı yok.", ephemeral=True)
        return

    tz = ZoneInfo(cfg["timezone_name"])
    started = parse_dt(session["started_at"]).astimezone(tz)
    ended = parse_dt(session["ended_at"]).astimezone(tz) if session["ended_at"] else None

    embed = discord.Embed(
        title="🐉 VİCTORY • SON BOSS OTURUMU",
        color=discord.Color.red()
    )
    embed.add_field(name="Başlangıç", value=started.strftime("%d.%m.%Y %H:%M"), inline=True)
    embed.add_field(
        name="Durum",
        value=(ended.strftime("%H:%M'de kapandı") if ended else "🟢 Devam ediyor"),
        inline=True
    )

    if rows:
        lines = [
            f"• **{r['display_name']}** — {human_duration(r['total_sec'])}"
            for r in rows[:30]
        ]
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


@bot.tree.command(name="bossdurum", description="Boss takip ayarlarını ve anlık oda durumunu gösterir.")
@app_commands.guild_only()
async def bossdurum(interaction: discord.Interaction):
    cfg = await ensure_config(interaction)
    if not cfg:
        return

    voice = interaction.guild.get_channel(cfg["voice_channel_id"])
    report = interaction.guild.get_channel(cfg["report_channel_id"])
    session = db.get_open_session(interaction.guild.id)

    embed = discord.Embed(title="⚙️ VİCTORY • Boss Takip Durumu", color=discord.Color.red())
    embed.add_field(name="Boss Odası", value=voice.mention if voice else "Bulunamadı", inline=True)
    embed.add_field(name="Rapor Kanalı", value=report.mention if report else "Bulunamadı", inline=True)
    embed.add_field(name="Minimum", value=f"{cfg['min_minutes']} dk", inline=True)
    embed.add_field(name="Boşluk", value=f"{cfg['session_gap_minutes']} dk", inline=True)
    embed.add_field(name="Günlük Rapor", value=f"{cfg['daily_report_hour']:02}:00", inline=True)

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


if __name__ == "__main__":
    if not TOKEN:
        raise SystemExit(
            "\nHATA: DISCORD_TOKEN bulunamadı.\n"
            ".env dosyasını açıp Discord bot tokenini DISCORD_TOKEN= satırına yaz.\n"
        )
    bot.run(TOKEN)
