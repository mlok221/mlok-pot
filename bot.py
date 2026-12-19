# ===== keep-alive =====
from flask import Flask
from threading import Thread
import os
import json
import logging

logging.getLogger("werkzeug").setLevel(logging.ERROR)

app = Flask(__name__)

@app.route("/")
def home():
    return "✅ Bot is alive!"

def _run():
    port = int(os.environ.get("PORT", 8080))
    try:
        app.run(host="0.0.0.0", port=port, threaded=True)
    except OSError:
        pass

_keep_alive_started = False
def keep_alive():
    global _keep_alive_started
    if _keep_alive_started:
        return
    _keep_alive_started = True
    Thread(target=_run, daemon=True).start()

# ===== Discord bot =====
import discord
from discord.ext import commands, tasks
from discord import app_commands
import asyncio

DEBUG = True

intents = discord.Intents.default()
intents.guilds = True
intents.members = True
intents.messages = True
intents.message_content = True
intents.voice_states = True

bot = commands.Bot(command_prefix="!", intents=intents)

# ===== IDs (تُضبط عبر متغيرات البيئة قبل التشغيل) =====
SOURCE_CHANNEL_ID = int(os.getenv("SOURCE_CHANNEL_ID", "0"))
TARGET_CHANNEL_ID = int(os.getenv("TARGET_CHANNEL_ID", "0"))
DEFAULT_HEARTBEAT_CHANNEL_ID = int(os.getenv("DEFAULT_HEARTBEAT_CHANNEL_ID", "0"))

# ===== ملف حفظ الإعدادات والرومات المثبتة =====
SETTINGS_FILE = "bot_settings.json"

def load_settings() -> dict:
    if os.path.exists(SETTINGS_FILE):
        try:
            with open(SETTINGS_FILE, "r", encoding="utf-8") as f:
                data = json.load(f)
                if isinstance(data, dict):
                    return data
        except Exception:
            pass
    return {
        "auto_delete_source": True,
        "pinned_voice_channels": {},
        "heartbeat_channel_id": DEFAULT_HEARTBEAT_CHANNEL_ID,
    }

def save_settings(data: dict):
    try:
        with open(SETTINGS_FILE, "w", encoding="utf-8") as f:
            json.dump(data, f, ensure_ascii=False, indent=2)
    except Exception as e:
        print(f"⚠️ فشل حفظ الإعدادات: {e}")

settings = load_settings()
auto_delete_source = bool(settings.get("auto_delete_source", True))
heartbeat_channel_id = settings.get("heartbeat_channel_id", DEFAULT_HEARTBEAT_CHANNEL_ID)
if "heartbeat_channel_id" not in settings:
    settings["heartbeat_channel_id"] = heartbeat_channel_id
    save_settings(settings)

pinned_voice_channels = {
    int(k): int(v)
    for k, v in (settings.get("pinned_voice_channels") or {}).items()
}

def set_pinned_channel(guild_id: int, channel_id: int | None):
    if channel_id is None:
        pinned_voice_channels.pop(guild_id, None)
    else:
        pinned_voice_channels[guild_id] = channel_id
    settings["pinned_voice_channels"] = {
        str(k): v for k, v in pinned_voice_channels.items()
    }
    save_settings(settings)

# ===== متغيرات التحكم بالمسح =====
voice_clients = {}
cancel_clear_channels = set()
voice_guard_locks = {}

def get_voice_lock(guild_id: int) -> asyncio.Lock:
    if guild_id not in voice_guard_locks:
        voice_guard_locks[guild_id] = asyncio.Lock()
    return voice_guard_locks[guild_id]

def dbg(msg):
    if DEBUG:
        print(msg)

def is_admin(member: discord.abc.User | None) -> bool:
    if not isinstance(member, discord.Member):
        return False
    return member.guild_permissions.administrator or member.guild_permissions.manage_guild

def perms_ok(member: discord.Member, channel: discord.abc.GuildChannel):
    p = channel.permissions_for(member)
    return {
        "view": p.view_channel,
        "read_history": p.read_message_history,
        "send": p.send_messages,
        "manage": p.manage_messages,
        "embed_links": p.embed_links,
        "attach_files": p.attach_files,
    }

async def ensure_voice_connected(guild: discord.Guild, target_channel: discord.VoiceChannel) -> discord.VoiceClient:
    vc = guild.voice_client or voice_clients.get(guild.id)
    if vc:
        if vc.is_connected():
            if vc.channel and vc.channel.id != target_channel.id:
                await vc.move_to(target_channel)
            voice_clients[guild.id] = vc
            return vc
        try:
            await vc.disconnect(force=True)
        except Exception:
            pass

    vc = await target_channel.connect(reconnect=True, timeout=15.0)
    voice_clients[guild.id] = vc
    return vc

async def enforce_pinned_voice(guild: discord.Guild):
    pinned_id = pinned_voice_channels.get(guild.id)
    if not pinned_id:
        return

    target_ch = guild.get_channel(pinned_id)
    if not isinstance(target_ch, discord.VoiceChannel):
        return

    lock = get_voice_lock(guild.id)
    async with lock:
        if pinned_voice_channels.get(guild.id) != pinned_id:
            return

        current_vc = guild.voice_client or voice_clients.get(guild.id)
        in_right_channel = (
            current_vc is not None
            and current_vc.is_connected()
            and current_vc.channel is not None
            and current_vc.channel.id == pinned_id
        )
        if in_right_channel:
            voice_clients[guild.id] = current_vc
            return

        try:
            await ensure_voice_connected(guild, target_ch)
            dbg(f"🔒 تم إرجاع البوت للروم المثبت: {target_ch.name}")
        except Exception as e:
            print(f"⚠️ فشل رجوع البوت للروم المثبت ({target_ch.name}): {e}")

@tasks.loop(seconds=8)
async def voice_watch_loop():
    for guild in bot.guilds:
        if guild.id in pinned_voice_channels:
            await enforce_pinned_voice(guild)

@voice_watch_loop.before_loop
async def before_voice_watch_loop():
    await bot.wait_until_ready()

# ===== حلقة إرسال وحذف رسالة كل 5 دقائق =====
@tasks.loop(minutes=5)
async def chat_heartbeat_loop():
    if not heartbeat_channel_id:
        return
    ch = bot.get_channel(int(heartbeat_channel_id))
    if isinstance(ch, discord.TextChannel):
        try:
            await ch.send("🟢", delete_after=2)
            dbg(f"💓 Heartbeat sent & auto-deleted in #{ch.name} ({ch.id})")
        except Exception as e:
            print(f"⚠️ فشل إرسال نبضة الشات: {e}")

@chat_heartbeat_loop.before_loop
async def before_chat_heartbeat_loop():
    await bot.wait_until_ready()

@bot.event
async def on_ready():
    print(f"✅ Logged in as {bot.user} (id={bot.user.id})")
    print(f"🗑️ حالة الحذف التلقائي في المصدر: {'مفعّل' if auto_delete_source else 'متوقف'}")
    print(f"💓 روم النبضة الدورية (كل 5 دقائق): {heartbeat_channel_id}")

    if not voice_watch_loop.is_running():
        voice_watch_loop.start()
    if not chat_heartbeat_loop.is_running():
        chat_heartbeat_loop.start()

    try:
        synced = await bot.tree.sync()
        print(f"✅ تمت مزامنة {len(synced)} أمر سلاش")
    except Exception as e:
        print(f"❌ فشل مزامنة الأوامر: {e}")

    for g in bot.guilds:
        print(f"• Guild: {g.name} ({g.id}) — me: {g.me}")
        if g.id in pinned_voice_channels:
            await enforce_pinned_voice(g)
        src = g.get_channel(SOURCE_CHANNEL_ID) if SOURCE_CHANNEL_ID else None
        dst = g.get_channel(TARGET_CHANNEL_ID) if TARGET_CHANNEL_ID else None
        hb = g.get_channel(int(heartbeat_channel_id)) if heartbeat_channel_id else None
        print(f"  SRC: {getattr(src, 'name', None)} ({SOURCE_CHANNEL_ID})")
        print(f"  DST: {getattr(dst, 'name', None)} ({TARGET_CHANNEL_ID})")
        print(f"  HB : {getattr(hb, 'name', None)} ({heartbeat_channel_id})")
        if src and g.me:
            print("  SRC perms:", perms_ok(g.me, src))
        if dst and g.me:
            print("  DST perms:", perms_ok(g.me, dst))

# ===== حماية الثبات الفورية في الروم الصوتي =====
@bot.event
async def on_voice_state_update(member: discord.Member, before: discord.VoiceState, after: discord.VoiceState):
    if not bot.user or member.id != bot.user.id:
        return

    guild = member.guild
    pinned_id = pinned_voice_channels.get(guild.id)
    if not pinned_id:
        return

    if after.channel is None or after.channel.id != pinned_id:
        await asyncio.sleep(1)
        await enforce_pinned_voice(guild)

# ===== أوامر السلاش =====
@bot.tree.command(name="join", description="🔒 [إداري] إدخال البوت للروم الصوتي وتثبيته 24/7")
@app_commands.default_permissions(manage_guild=True)
async def slash_join(interaction: discord.Interaction):
    if not interaction.guild:
        return await interaction.response.send_message("❌ هذا الأمر يعمل داخل السيرفرات فقط.", ephemeral=True)

    if not is_admin(interaction.user):
        return await interaction.response.send_message("❌ هذا الأمر مخصص للإداريين فقط.", ephemeral=True)

    if not interaction.user.voice or not interaction.user.voice.channel:
        return await interaction.response.send_message("❌ ادخل الروم الصوتي اللي تبي أثبت فيه أول!", ephemeral=True)

    voice_channel = interaction.user.voice.channel
    if not isinstance(voice_channel, discord.VoiceChannel):
        return await interaction.response.send_message("❌ اختر روم صوتي عادي.", ephemeral=True)

    await interaction.response.defer()

    try:
        set_pinned_channel(interaction.guild.id, voice_channel.id)
        await ensure_voice_connected(interaction.guild, voice_channel)
        await interaction.followup.send(
            f"🔒 تم تثبيت البوت في **{voice_channel.name}** — لن يخرج إلا بأمرك `/leave`."
        )
    except Exception as e:
        await interaction.followup.send(f"❌ ما قدرت أدخل الروم: {str(e)[:1500]}", ephemeral=True)

@bot.tree.command(name="leave", description="🚪 [إداري] فك تثبيت البوت وإخراجه من الروم الصوتي")
@app_commands.default_permissions(manage_guild=True)
async def slash_leave(interaction: discord.Interaction):
    if not interaction.guild:
        return await interaction.response.send_message("❌ هذا الأمر يعمل داخل السيرفرات فقط.", ephemeral=True)

    if not is_admin(interaction.user):
        return await interaction.response.send_message("❌ هذا الأمر مخصص للإداريين فقط.", ephemeral=True)

    guild_id = interaction.guild.id
    set_pinned_channel(guild_id, None)
    vc = voice_clients.pop(guild_id, None) or interaction.guild.voice_client

    if vc:
        if vc.is_connected():
            await vc.disconnect(force=True)
        await interaction.response.send_message("🚪 تم فك التثبيت وإخراج البوت من الروم الصوتي.")
    else:
        await interaction.response.send_message("ℹ️ البوت أصلاً مو داخل أي روم صوتي.", ephemeral=True)

@bot.tree.command(name="heartbeat_chat", description="💓 [إداري] تشغيل/إيقاف إرسال رسالة وحذفها كل 5 دقائق في الروم")
@app_commands.describe(الروم="الروم النصي المطلوب (اتركه فارغاً لاستخدام الروم الحالي أو للإيقاف)")
@app_commands.default_permissions(manage_guild=True)
async def slash_heartbeat_chat(interaction: discord.Interaction, الروم: discord.TextChannel | None = None):
    global heartbeat_channel_id
    if not interaction.guild:
        return await interaction.response.send_message("❌ هذا الأمر يعمل داخل السيرفرات فقط.", ephemeral=True)

    if not is_admin(interaction.user):
        return await interaction.response.send_message("❌ هذا الأمر مخصص للإداريين فقط.", ephemeral=True)

    if heartbeat_channel_id and الروم is None:
        heartbeat_channel_id = None
        settings["heartbeat_channel_id"] = None
        save_settings(settings)
        return await interaction.response.send_message("🛑 تم **إيقاف** إرسال وحذف الرسالة كل 5 دقائق.", ephemeral=True)

    target_ch = الروم or (interaction.channel if isinstance(interaction.channel, discord.TextChannel) else None)
    if not target_ch:
        return await interaction.response.send_message("❌ اختر روم نصي صحيح.", ephemeral=True)

    heartbeat_channel_id = target_ch.id
    settings["heartbeat_channel_id"] = heartbeat_channel_id
    save_settings(settings)
    await interaction.response.send_message(
        f"✅ تم **تفعيل** إرسال رسالة وحذفها تلقائياً كل **5 دقائق** في {target_ch.mention} (لإيقافها اكتب `/heartbeat_chat` مرة ثانية).",
        ephemeral=True,
    )

@bot.tree.command(name="clear", description="🧹 حذف عدد محدد من الرسائل في القناة")
@app_commands.describe(العدد="عدد الرسائل المراد حذفها (من 1 إلى 100)")
@app_commands.default_permissions(manage_messages=True)
async def slash_clear(interaction: discord.Interaction, العدد: app_commands.Range[int, 1, 100]):
    if not interaction.guild or not isinstance(interaction.channel, discord.TextChannel):
        return await interaction.response.send_message(
            "❌ هذا الأمر يعمل داخل القنوات النصية في السيرفرات فقط.",
            ephemeral=True,
        )

    member = interaction.user if isinstance(interaction.user, discord.Member) else None
    if not member or not member.guild_permissions.manage_messages:
        return await interaction.response.send_message(
            "❌ ما عندك صلاحية **Manage Messages** لاستخدام هذا الأمر.",
            ephemeral=True,
        )

    bot_perms = interaction.channel.permissions_for(interaction.guild.me)
    if not (bot_perms.manage_messages and bot_perms.read_message_history):
        return await interaction.response.send_message(
            "❌ لازم يكون عندي صلاحية **Manage Messages** و **Read Message History** في هذي القناة.",
            ephemeral=True,
        )

    channel_id = interaction.channel.id
    cancel_clear_channels.discard(channel_id)
    await interaction.response.defer(ephemeral=True)

    try:
        deleted = await interaction.channel.purge(
            limit=العدد,
            check=lambda m: channel_id not in cancel_clear_channels,
        )
        if channel_id in cancel_clear_channels:
            cancel_clear_channels.discard(channel_id)
            await interaction.followup.send(
                f"🛑 تم إيقاف الحذف! (حُذف **{len(deleted)}** رسالة قبل الإيقاف).",
                ephemeral=True,
            )
        else:
            await interaction.followup.send(
                f"🧹 تم حذف **{len(deleted)}** رسالة بنجاح.",
                ephemeral=True,
            )
    except discord.Forbidden:
        await interaction.followup.send(
            "❌ ما قدرت أحذف الرسائل؛ تأكد من صلاحياتي في القناة أو أن الرسائل ليست أقدم من 14 يوماً.",
            ephemeral=True,
        )
    except discord.HTTPException as e:
        await interaction.followup.send(
            f"❌ صار خطأ أثناء الحذف: {str(e)[:1500]}",
            ephemeral=True,
        )

@bot.tree.command(name="stop_clear", description="🛑 [إداري] إيقاف عملية حذف الرسائل (/clear) الجارية في القناة فوراً")
@app_commands.default_permissions(manage_messages=True)
async def slash_stop_clear(interaction: discord.Interaction):
    if not interaction.guild or not isinstance(interaction.channel, discord.TextChannel):
        return await interaction.response.send_message("❌ هذا الأمر يعمل داخل القنوات النصية فقط.", ephemeral=True)

    member = interaction.user if isinstance(interaction.user, discord.Member) else None
    if not member or not member.guild_permissions.manage_messages:
        return await interaction.response.send_message("❌ ما عندك صلاحية **Manage Messages**.", ephemeral=True)

    cancel_clear_channels.add(interaction.channel.id)
    await interaction.response.send_message("🛑 تم إرسال أمر إيقاف الحذف في هذه القناة فوراً.", ephemeral=True)

@bot.tree.command(name="toggle_delete", description="🔄 [إداري] تشغيل أو إيقاف حذف الرسائل التلقائي في قناة المصدر")
@app_commands.default_permissions(manage_guild=True)
async def slash_toggle_delete(interaction: discord.Interaction):
    global auto_delete_source
    if not interaction.guild:
        return await interaction.response.send_message("❌ هذا الأمر يعمل داخل السيرفرات فقط.", ephemeral=True)

    if not is_admin(interaction.user):
        return await interaction.response.send_message("❌ هذا الأمر مخصص للإداريين فقط.", ephemeral=True)

    auto_delete_source = not auto_delete_source
    settings["auto_delete_source"] = auto_delete_source
    save_settings(settings)

    if auto_delete_source:
        await interaction.response.send_message("✅ تم **تفعيل** حذف الرسائل التلقائي في قناة المصدر بعد نسخها.")
    else:
        await interaction.response.send_message("🛑 تم **إيقاف** حذف الرسائل التلقائي في قناة المصدر (سينسخ البوت الرسائل فقط بدون حذف).")

# ===== نقل الرسائل من المصدر للهدف + حذف بالأصل =====
def format_quote(text: str, max_len: int = 1800) -> str:
    cleaned = text.strip()[:max_len]
    if len(text.strip()) > max_len:
        cleaned += "…"
    return "\n".join([f"> {line}" if line.strip() else ">" for line in cleaned.splitlines()])

@bot.event
async def on_message(message: discord.Message):
    if bot.user and message.author.id == bot.user.id:
        return

    await bot.process_commands(message)

    if message.guild is None:
        return

    if not SOURCE_CHANNEL_ID or not TARGET_CHANNEL_ID:
        return

    if message.channel.id != SOURCE_CHANNEL_ID:
        return

    dbg(
        f"[HIT] on_message in SRC: msg_id={message.id} author={message.author} "
        f"content_len={len(message.content) if message.content else 0} "
        f"embeds={len(message.embeds)} atts={len(message.attachments)}"
    )

    dest = message.guild.get_channel(TARGET_CHANNEL_ID)
    if dest is None:
        print("⚠️ TARGET_CHANNEL_ID غير صحيح أو البوت ما يشوف القناة.")
        return

    src_perms = perms_ok(message.guild.me, message.channel)
    dst_perms = perms_ok(message.guild.me, dest)

    if not (dst_perms["send"] and dst_perms["view"]):
        print("❌ ما أقدر أرسل في القناة الهدف. عدّل صلاحيات Send/View.")
        return
    if not (src_perms["view"] and src_perms["read_history"]):
        print("❌ ما أقدر أقرأ في قناة المصدر. عدّل View/Read History.")
        return

    parts = [f"🎶 رسالة من {message.author.mention} في {message.channel.mention}:"]
    if message.content and message.content.strip():
        parts.append(f"📄 النص:\n{format_quote(message.content)}")

    txt = "\n".join(parts).strip()
    sent_anything = False

    if txt:
        try:
            await dest.send(txt)
            sent_anything = True
        except Exception as e:
            print("❌ فشل إرسال النص:", e)
            return

    for emb in message.embeds:
        if dst_perms["embed_links"]:
            try:
                rebuilt = discord.Embed.from_dict(emb.to_dict())
                await dest.send(embed=rebuilt)
                sent_anything = True
            except Exception as e:
                print("⚠️ فشل إرسال Embed:", e)

    for a in message.attachments:
        try:
            await dest.send(f"📎 {a.filename}: {a.url}")
            sent_anything = True
        except Exception as e:
            print("⚠️ فشل إرسال مرفق:", e)

    if sent_anything and auto_delete_source:
        try:
            await message.delete()
            dbg("-> deleted source message")
        except discord.Forbidden:
            print("⚠️ ما عندي Manage Messages لحذف الرسالة في المصدر!")
        except discord.HTTPException as e:
            print("⚠️ حذف الرسالة فشل:", e)

# ===== أوامر تشخيص =====
@bot.command()
async def ids(ctx):
    """يبين لك ID القناة الحالية والسيرفر"""
    await ctx.send(
        f"Guild: `{ctx.guild.name}` ({ctx.guild.id})\n"
        f"Channel: `{ctx.channel.name}` ({ctx.channel.id})\n"
        f"SRC={SOURCE_CHANNEL_ID}  DST={TARGET_CHANNEL_ID}"
    )

@bot.command()
async def diag(ctx):
    """يفحص الصلاحيات ويطبعها"""
    src = ctx.guild.get_channel(SOURCE_CHANNEL_ID) if SOURCE_CHANNEL_ID else None
    dst = ctx.guild.get_channel(TARGET_CHANNEL_ID) if TARGET_CHANNEL_ID else None
    me = ctx.guild.me
    msg = [
        f"Me: {me} ({me.id})",
        f"AutoDelete: {auto_delete_source}",
        f"PinnedVoice: {pinned_voice_channels.get(ctx.guild.id)}",
        f"HeartbeatChannel: {heartbeat_channel_id}",
        f"SRC: {getattr(src, 'name', None)} ({SOURCE_CHANNEL_ID}) perms={perms_ok(me, src) if src else 'N/A'}",
        f"DST: {getattr(dst, 'name', None)} ({TARGET_CHANNEL_ID}) perms={perms_ok(me, dst) if dst else 'N/A'}",
        f"Intents.message_content={bot.intents.message_content}",
    ]
    await ctx.send("```\n" + "\n".join(map(str, msg)) + "\n```")

# ===== تشغيل =====
keep_alive()
TOKEN = os.getenv("TOKEN")
if not TOKEN:
    print("❌ ما لقيت TOKEN في Secrets باسم TOKEN.")
else:
    try:
        bot.run(TOKEN)
    except discord.errors.PrivilegedIntentsRequired:
        print("❌ فعّل Message Content + Server Members من Developer Portal.")
    except discord.errors.LoginFailure:
        print("❌ التوكن غير صحيح.")