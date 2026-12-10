# -*- coding: utf-8 -*-
"""
ACE — Professional Telegram Bot (bilingual AR/EN, button-driven).

This module is the Telegram front-end for the ACE BR Rank Glory system. It is a
self-contained bot built on aiohttp (already required by the ACE core) and it
reuses the SAME users / coupons store as the web panel, so a code generated in
the web admin panel works in the bot and vice-versa.

Design goals (per the product spec):
  * Subscription / activation-code system. Every user needs a code from the
    admin. A code can carry one or more squads (1 squad = 4 bots) and can be
    single-use or multi-use. Each squad operation deducts from the user balance.
  * Squad command:  ``ME <ID CLAN>``  (also BD / IND / ID / PK / VN / TH / BR / NA).
    The bot looks up the clan name and launches the squad, then reports the
    result.
  * Everything is driven by organised inline buttons, in Arabic AND English.
  * Private-chat only (blocked in groups).
  * Full admin control panel: add/delete users, create/manage codes, add/deduct
    balance, view users / operation statistics, broadcast, set webhook.

Contact / Developer : @ace_vvxx
Admin Telegram ID   : 8378737863

Configuration (environment variables):
    TELEGRAM_BOT_TOKEN   — token from @BotFather (required to run)
    TELEGRAM_ADMIN_ID    — admin numeric id (default 8378737863)
    TELEGRAM_DEV         — developer handle (default @ace_vvxx)

Modes:
    * Polling  — used on a persistent host (VPS / Pterodactyl / "pella").
    * Webhook  — used on serverless (Vercel) via /api/telegram/webhook.

NOTE: Actually launching bots (4 guest accounts joining a clan) is long-running
and must run on a persistent host. On serverless the code is redeemed but the
squad launch is best-effort only.
"""

import asyncio
import html
import json
import os
import secrets
import time

import aiohttp

# ---- Configuration ---------------------------------------------------------
BOT_TOKEN = os.environ.get("TELEGRAM_BOT_TOKEN", "").strip()
ADMIN_ID = str(os.environ.get("TELEGRAM_ADMIN_ID", "8378737863")).strip()
DEV_HANDLE = os.environ.get("TELEGRAM_DEV", "@ace_vvxx").strip()
API_BASE = "https://api.telegram.org/bot{token}/{method}"

BOTS_PER_SQUAD = 4
DEFAULT_REGION = "ME"
REGIONS = ["ME", "BD", "IND", "ID", "PK", "VN", "TH", "BR", "NA"]
REGION_NAMES = {
    "ME": "🇸🇦 Middle East",
    "BD": "🇧🇩 Bangladesh",
    "IND": "🇮🇳 India",
    "ID": "🇮🇩 Indonesia",
    "PK": "🇵🇰 Pakistan",
    "VN": "🇻🇳 Vietnam",
    "TH": "🇹🇭 Thailand",
    "BR": "🇧🇷 Brazil",
    "NA": "🇺🇸 North America",
}

# In-memory state: pending flows (clan id, custom-code wizard, add-balance...)
_flows = {}        # chat_id -> dict(flow=..., step=..., data={...})
_poll_task = None
_session = None
_offset = 0


def enabled() -> bool:
    return bool(BOT_TOKEN)


# ============================================================================
#  i18n — Arabic / English
# ============================================================================
T = {
    "ar": {
        "lang_name": "العربية",
        "choose_lang": "🌐 اختر لغتك / Choose your language",
        "lang_set": "✅ تم ضبط اللغة على العربية.",
        "welcome": (
            "👋 أهلاً <b>{name}</b> في <b>ACE GLORY</b>\n\n"
            "🤖 بوت تشغيل سكوادات BR Rank Glory.\n"
            "🎟️ <b>كل عملية سكواد تخصم من رصيدك (سكواد = 4 بوتات)</b>\n\n"
            "🆔 معرّفك: <code>{uid}</code>\n"
            "💰 رصيدك: <b>{credits}</b> كريدت ({squads} سكواد)\n"
            "🌍 المنطقة: <b>{region}</b>\n\n"
            "استخدم الأزرار بالأسفل للتحكم الكامل."
        ),
        "btn_squad": "🚀 تشغيل سكواد",
        "btn_balance": "💰 رصيدك",
        "btn_redeem": "🎟️ تفعيل كود",
        "btn_mysquads": "📦 سكواداتي",
        "btn_region": "🌍 المنطقة",
        "btn_lang": "🌐 اللغة",
        "btn_help": "📖 المساعدة",
        "btn_admin": "🛠️ لوحة الأدمن",
        "btn_back": "⬅️ رجوع",
        "btn_main": "🏠 القائمة الرئيسية",
        "btn_cancel": "✖️ إلغاء",
        "balance_text": (
            "💰 <b>رصيدك</b>\n\n"
            "• الكريدت: <b>{credits}</b>\n"
            "• يكفي لـ: <b>{squads}</b> سكواد (كل سكواد 4 بوتات)\n"
            "• المنطقة: <b>{region}</b>\n"
            "• اللغة: <b>{lang_name}</b>\n\n"
            "🎟️ فعّل كوداً لزيادة رصيدك."
        ),
        "squads_empty": "📦 لا توجد سكوادات بعد. شغّل سكواداً أولاً.",
        "squads_title": "📦 <b>سكواداتك</b>\n",
        "squad_line": "• كلان <code>{clan}</code> — {region} — {count} بوت — {when}",
        "ask_code": "🎟️ أرسل الكود الذي حصلت عليه من الأدمن (مثال: <code>ACE-1A2B3C4D</code>).",
        "code_ok": (
            "✅ <b>تم تفعيل الكود!</b>\n"
            "🎁 أُضيف لرصيدك: <b>{credits}</b> كريدت ({squads} سكواد)\n"
            "💰 رصيدك الآن: <b>{balance}</b>"
        ),
        "code_invalid": "❌ الكود غير صحيح أو غير موجود.",
        "code_exhausted": "⚠️ هذا الكود وصل إلى الحد الأقصى للاستخدام.",
        "code_used": "⚠️ لقد استخدمت هذا الكود من قبل.",
        "code_no_user": "❌ الحساب غير موجود.",
        "ask_squad": (
            "🚀 <b>تشغيل سكواد</b>\n\n"
            "أرسل الأمر بالشكل: <code>ME 12345678</code>\n"
            "أي: <b>رمز المنطقة ثم ID الكلان</b>.\n\n"
            "🌍 المناطق المدعومة: ME / BD / IND / ID / PK / VN / TH / BR / NA\n"
            "أو اختر المنطقة من الأزرار ثم أرسل ID الكلان."
        ),
        "squad_bad_format": (
            "❌ صيغة غير صحيحة. أرسل مثل: <code>ME 12345678</code>\n"
            "أو اختر منطقة ثم أرسل ID الكلان."
        ),
        "squad_no_credits": (
            "❌ رصيدك غير كافٍ. تحتاج <b>{need}</b> كريدت (سكواد واحد) "
            "ولديك <b>{have}</b>.\nفعّل كوداً أولاً."
        ),
        "squad_busy": "⏳ هناك سكواد آخر قيد الإنشاء الآن. انتظر قليلاً ثم أعد المحاولة.",
        "squad_launching": (
            "🚀 <b>جارٍ تشغيل السكواد...</b>\n\n"
            "• الكلان: <b>{clan_name}</b> (<code>{clan}</code>)\n"
            "• المنطقة: <b>{region}</b>\n"
            "• البوتات: <b>{count}</b>\n"
            "• الرصيد المتبقي: <b>{balance}</b> كريدت\n\n"
            "⏳ سيصلك إشعار عند اكتمال التشغيل."
        ),
        "squad_done": (
            "✅ <b>اكتمل تشغيل السكواد!</b>\n\n"
            "• الكلان: <b>{clan_name}</b> (<code>{clan}</code>)\n"
            "• المنطقة: <b>{region}</b>\n"
            "• البوتات النشطة: <b>{ok}</b> / {count}\n"
            "• الحالة: {status}"
        ),
        "squad_failed": (
            "⚠️ <b>تعذّر إكمال التشغيل</b>\n"
            "• الكلان: <code>{clan}</code> — {region}\n"
            "• السبب: {reason}\n"
            "تم خصم الرصيد. تواصل مع المطوّر {dev}."
        ),
        # ---- squad control panel ----
        "squad_panel_title": "🎮 <b>لوحة تحكّم السكواد — Clash Squad</b>",
        "squad_panel_mode": "🎯 الوضع: <b>Clash Squad (CS Ranked)</b> — الهدف: <b>{target}</b> GLORY لكل سكواد",
        "squad_panel_clan": "🏰 الكلان: <b>{clan_name}</b> (<code>{clan}</code>)",
        "squad_panel_region": "🌍 المنطقة: <b>{region}</b>",
        "squad_panel_status": "📡 الحالة: {status}",
        "squad_panel_bots": "🤖 <b>البوتات ({n}):</b>\n{bots}",
        "squad_bot_line": "• {icon} <code>{name}</code> — {status} — {matches} مباراة",
        "squad_panel_glory": "🏆 <b>GLORY المُجمّع:</b> <b>{gained}</b> / <b>{target}</b> ({pct}%) — إجمالي الكلان: <b>{total}</b>",
        "squad_panel_glory_pending": "🏆 <b>GLORY المُجمّع:</b> جارٍ الجمع الآن... الهدف <b>{target}</b>. اضغط «تحديث GLORY».",
        "squad_panel_hint": "استخدم الأزرار بالأسفل للتحكم بالسكواد مباشرةً.",
        "btn_stop": "⏸️ إيقاف",
        "btn_start": "▶️ تشغيل",
        "btn_restart": "🔄 إعادة تشغيل",
        "btn_refresh": "🔄 تحديث GLORY",
        "squad_stopped": "⏸️ تم إيقاف جميع بوتات السكواد.",
        "squad_started": "▶️ تم تشغيل جميع بوتات السكواد.",
        "squad_restarted": "🔄 تمت إعادة تشغيل السكواد ({n} بوت).",
        "squad_not_found": "⚠️ لم أجد هذا السكواد. تأكد أنه ما زال نشطاً.",
        "squad_status_running": "🟢 يعمل",
        "squad_status_stopped": "🔴 متوقف",
        "squad_status_partial": "🟡 جزئي ({alive}/{total})",
        "region_title": "🌍 اختر منطقة السكواد:",
        "region_set": "✅ تم ضبط المنطقة على: <b>{region}</b>",
        "region_invalid": "❌ منطقة غير مدعومة. اختر من الأزرار.",
        "help_text": (
            "📖 <b>المساعدة — ACE GLORY</b>\n\n"
            "🎟️ <b>التفعيل:</b> أرسل الكود من الأدمن عبر زر «تفعيل كود».\n"
            "🚀 <b>تشغيل سكواد:</b> أرسل <code>ME 12345678</code> "
            "(رمز المنطقة + ID الكلان). كل سكواد = 4 بوتات ويخصم من رصيدك.\n"
            "💰 <b>الرصيد:</b> زر «رصيدك».\n"
            "🌍 <b>المناطق:</b> ME / BD / IND / ID / PK / VN / TH / BR / NA\n"
            "🌐 <b>اللغة:</b> زر «اللغة» للتبديل بين العربية والإنجليزية.\n\n"
            "🔒 البوت يعمل في المحادثة الخاصة فقط.\n"
            "👨‍💻 المطوّر: {dev}"
        ),
        "private_only": "🔒 البوت يعمل في المحادثة الخاصة فقط. راسلني على الخاص: @{bot}",
        "unknown": "💡 استخدم الأزرار أو أرسل كوداً / أمر سكواد مثل <code>ME 12345678</code>.",
        "admin_only": "⛔ هذا الأمر للأدمن فقط.",
        # ---- admin panel ----
        "admin_title": (
            "🛠️ <b>لوحة تحكم الأدمن — ACE</b>\n\n"
            "👥 المستخدمون: <b>{users}</b> (تلقرام: {tg})\n"
            "🎟️ الأكواد: <b>{codes}</b> (مستخدمة: {used})\n"
            "📦 الفرق النشطة: <b>{teams}</b>\n\n"
            "اختر الإجراء:"
        ),
        "btn_gen1": "🎟️ كود سكواد واحد",
        "btn_gen3": "🎟️ كود 3 سكوادات",
        "btn_gen_custom": "⚙️ كود مخصص",
        "btn_codes": "📋 الأكواد",
        "btn_users": "👥 المستخدمون",
        "btn_stats": "📊 الإحصائيات",
        "btn_addbal": "➕ إضافة رصيد",
        "btn_dedbal": "➖ خصم رصيد",
        "btn_adduser": "👤 إضافة مستخدم",
        "btn_deluser": "🗑️ حذف مستخدم",
        "btn_broadcast": "📢 بث رسالة",
        "btn_setwebhook": "🔗 ضبط الويب هوك",
        "gen_ok": (
            "✅ <b>تم إنشاء {n} كود</b>\n"
            "📦 كل كود = <b>{squads}</b> سكواد ({credits} بوت)\n"
            "🔁 عدد الاستخدامات لكل كود: <b>{uses}</b>\n\n{codes}"
        ),
        "ask_custom_squads": "⚙️ <b>كود مخصص</b>\nأرسل عدد السكوادات لكل كود (1-10):",
        "ask_custom_count": "أرسل عدد الأكواد المطلوب إنشاؤها (1-50):",
        "ask_custom_uses": "أرسل عدد مرات استخدام كل كود (1-1000):",
        "bad_number": "❌ أرسل رقماً صحيحاً ضمن النطاق.",
        "codes_empty": "📋 لا توجد أكواد بعد.",
        "codes_title": "📋 <b>الأكواد</b> (آخر {n})\n",
        "code_line": "• <code>{code}</code> — {credits} كريدت — استُخدم {uses}/{maxuses}",
        "users_empty": "👥 لا يوجد مستخدمون.",
        "users_title": "👥 <b>المستخدمون</b> (آخر {n})\n",
        "user_line": "{tag} <code>{name}</code> — {credits} كريدت — {squads} سكواد",
        "stats_title": (
            "📊 <b>إحصائيات ACE</b>\n\n"
            "• إجمالي المستخدمين: <b>{users}</b>\n"
            "• مستخدمو تلقرام: <b>{tg}</b>\n"
            "• إجمالي الأكواد: <b>{codes}</b>\n"
            "• أكواد مستخدمة: <b>{used}</b>\n"
            "• إجمالي الرصيد الموزّع: <b>{credits}</b>\n"
            "• الفرق النشطة: <b>{teams}</b>\n"
            "• عمليات السكواد: <b>{ops}</b>"
        ),
        "ask_addbal_user": "➕ <b>إضافة رصيد</b>\nأرسل اسم المستخدم أو معرّف تلقرام:",
        "ask_addbal_amount": "أرسل عدد الكريدت المراد إضافته لـ <b>{target}</b>:",
        "ask_dedbal_user": "➖ <b>خصم رصيد</b>\nأرسل اسم المستخدم أو معرّف تلقرام:",
        "ask_dedbal_amount": "أرسل عدد الكريدت المراد خصمه من <b>{target}</b>:",
        "bal_added": "✅ أُضيف <b>{amount}</b> كريدت لـ <b>{target}</b>. الرصيد الآن: <b>{balance}</b>",
        "bal_deducted": "✅ خُصم <b>{amount}</b> كريدت من <b>{target}</b>. الرصيد الآن: <b>{balance}</b>",
        "user_not_found": "❌ لم أجد المستخدم <b>{target}</b>.",
        "ask_adduser": "👤 <b>إضافة مستخدم</b>\nأرسل معرّف تلقرام (أو <code>tg_ID</code>) والرصيد الابتدائي بهذا الشكل:\n<code>123456789 20</code>",
        "user_added": "✅ أُضيف المستخدم <b>{target}</b> برصيد <b>{credits}</b>.",
        "user_exists": "ℹ️ المستخدم <b>{target}</b> موجود بالفعل (رصيده {credits}).",
        "ask_deluser": "🗑️ <b>حذف مستخدم</b>\nأرسل اسم المستخدم أو معرّف تلقرام:",
        "user_deleted": "✅ حُذف المستخدم <b>{target}</b>.",
        "cannot_delete_admin": "⛔ لا يمكن حذف حساب الأدمن.",
        "ask_broadcast": "📢 <b>بث رسالة</b>\nأرسل نص الرسالة لإرسالها لكل مستخدمي تلقرام:",
        "broadcast_done": "✅ تم إرسال الرسالة إلى <b>{sent}</b> مستخدم.",
        "ask_webhook": "🔗 أرسل رابط الويب هوك الكامل، مثال:\n<code>https://your-app.vercel.app/api/telegram/webhook</code>",
        "webhook_result": "🔗 نتيجة ضبط الويب هوك:\n<code>{res}</code>",
        "cancelled": "✖️ تم الإلغاء.",
        "op_ok": "✅ تم.",
    },
    "en": {
        "lang_name": "English",
        "choose_lang": "🌐 Choose your language / اختر لغتك",
        "lang_set": "✅ Language set to English.",
        "welcome": (
            "👋 Welcome <b>{name}</b> to <b>ACE GLORY</b>\n\n"
            "🤖 BR Rank Glory squad bot.\n"
            "🎟️ <b>Each squad operation deducts from your balance (1 squad = 4 bots)</b>\n\n"
            "🆔 Your ID: <code>{uid}</code>\n"
            "💰 Balance: <b>{credits}</b> credits ({squads} squads)\n"
            "🌍 Region: <b>{region}</b>\n\n"
            "Use the buttons below for full control."
        ),
        "btn_squad": "🚀 Launch Squad",
        "btn_balance": "💰 Balance",
        "btn_redeem": "🎟️ Redeem Code",
        "btn_mysquads": "📦 My Squads",
        "btn_region": "🌍 Region",
        "btn_lang": "🌐 Language",
        "btn_help": "📖 Help",
        "btn_admin": "🛠️ Admin Panel",
        "btn_back": "⬅️ Back",
        "btn_main": "🏠 Main Menu",
        "btn_cancel": "✖️ Cancel",
        "balance_text": (
            "💰 <b>Your Balance</b>\n\n"
            "• Credits: <b>{credits}</b>\n"
            "• Enough for: <b>{squads}</b> squads (1 squad = 4 bots)\n"
            "• Region: <b>{region}</b>\n"
            "• Language: <b>{lang_name}</b>\n\n"
            "🎟️ Redeem a code to top up."
        ),
        "squads_empty": "📦 No squads yet. Launch one first.",
        "squads_title": "📦 <b>Your Squads</b>\n",
        "squad_line": "• Clan <code>{clan}</code> — {region} — {count} bots — {when}",
        "ask_code": "🎟️ Send the code you got from the admin (e.g. <code>ACE-1A2B3C4D</code>).",
        "code_ok": (
            "✅ <b>Code redeemed!</b>\n"
            "🎁 Added to balance: <b>{credits}</b> credits ({squads} squads)\n"
            "💰 Balance now: <b>{balance}</b>"
        ),
        "code_invalid": "❌ Invalid or unknown code.",
        "code_exhausted": "⚠️ This code has reached its usage limit.",
        "code_used": "⚠️ You already redeemed this code.",
        "code_no_user": "❌ Account not found.",
        "ask_squad": (
            "🚀 <b>Launch Squad</b>\n\n"
            "Send the command like: <code>ME 12345678</code>\n"
            "i.e. <b>region code then clan ID</b>.\n\n"
            "🌍 Supported regions: ME / BD / IND / ID / PK / VN / TH / BR / NA\n"
            "Or pick a region from the buttons then send the clan ID."
        ),
        "squad_bad_format": (
            "❌ Bad format. Send e.g. <code>ME 12345678</code>\n"
            "or pick a region then send the clan ID."
        ),
        "squad_no_credits": (
            "❌ Insufficient balance. You need <b>{need}</b> credits (one squad) "
            "and have <b>{have}</b>.\nRedeem a code first."
        ),
        "squad_busy": "⏳ Another squad is being launched. Wait a moment and retry.",
        "squad_launching": (
            "🚀 <b>Launching squad...</b>\n\n"
            "• Clan: <b>{clan_name}</b> (<code>{clan}</code>)\n"
            "• Region: <b>{region}</b>\n"
            "• Bots: <b>{count}</b>\n"
            "• Remaining balance: <b>{balance}</b> credits\n\n"
            "⏳ You will be notified when it completes."
        ),
        "squad_done": (
            "✅ <b>Squad launched!</b>\n\n"
            "• Clan: <b>{clan_name}</b> (<code>{clan}</code>)\n"
            "• Region: <b>{region}</b>\n"
            "• Active bots: <b>{ok}</b> / {count}\n"
            "• Status: {status}"
        ),
        "squad_failed": (
            "⚠️ <b>Launch could not complete</b>\n"
            "• Clan: <code>{clan}</code> — {region}\n"
            "• Reason: {reason}\n"
            "Credits were deducted. Contact developer {dev}."
        ),
        # ---- squad control panel ----
        "squad_panel_title": "🎮 <b>Squad Control Panel — Clash Squad</b>",
        "squad_panel_mode": "🎯 Mode: <b>Clash Squad (CS Ranked)</b> — Target: <b>{target}</b> GLORY per squad",
        "squad_panel_clan": "🏰 Clan: <b>{clan_name}</b> (<code>{clan}</code>)",
        "squad_panel_region": "🌍 Region: <b>{region}</b>",
        "squad_panel_status": "📡 Status: {status}",
        "squad_panel_bots": "🤖 <b>Bots ({n}):</b>\n{bots}",
        "squad_bot_line": "• {icon} <code>{name}</code> — {status} — {matches} matches",
        "squad_panel_glory": "🏆 <b>GLORY collected:</b> <b>{gained}</b> / <b>{target}</b> ({pct}%) — Clan total: <b>{total}</b>",
        "squad_panel_glory_pending": "🏆 <b>GLORY collected:</b> collecting now... target <b>{target}</b>. Tap «Refresh GLORY».",
        "squad_panel_hint": "Use the buttons below to control the squad directly.",
        "btn_stop": "⏸️ Stop",
        "btn_start": "▶️ Start",
        "btn_restart": "🔄 Restart",
        "btn_refresh": "🔄 Refresh GLORY",
        "squad_stopped": "⏸️ All squad bots stopped.",
        "squad_started": "▶️ All squad bots started.",
        "squad_restarted": "🔄 Squad restarted ({n} bots).",
        "squad_not_found": "⚠️ Squad not found. Make sure it is still active.",
        "squad_status_running": "🟢 Running",
        "squad_status_stopped": "🔴 Stopped",
        "squad_status_partial": "🟡 Partial ({alive}/{total})",
        "region_title": "🌍 Choose squad region:",
        "region_set": "✅ Region set to: <b>{region}</b>",
        "region_invalid": "❌ Unsupported region. Pick from the buttons.",
        "help_text": (
            "📖 <b>Help — ACE GLORY</b>\n\n"
            "🎟️ <b>Activation:</b> send the admin code via the «Redeem Code» button.\n"
            "🚀 <b>Launch squad:</b> send <code>ME 12345678</code> "
            "(region code + clan ID). Each squad = 4 bots and deducts from balance.\n"
            "💰 <b>Balance:</b> «Balance» button.\n"
            "🌍 <b>Regions:</b> ME / BD / IND / ID / PK / VN / TH / BR / NA\n"
            "🌐 <b>Language:</b> «Language» button to switch AR/EN.\n\n"
            "🔒 The bot works in private chat only.\n"
            "👨‍💻 Developer: {dev}"
        ),
        "private_only": "🔒 The bot works in private chat only. Message me in private: @{bot}",
        "unknown": "💡 Use the buttons, or send a code / squad command like <code>ME 12345678</code>.",
        "admin_only": "⛔ Admin only.",
        # ---- admin panel ----
        "admin_title": (
            "🛠️ <b>ACE Admin Panel</b>\n\n"
            "👥 Users: <b>{users}</b> (Telegram: {tg})\n"
            "🎟️ Codes: <b>{codes}</b> (used: {used})\n"
            "📦 Active teams: <b>{teams}</b>\n\n"
            "Choose an action:"
        ),
        "btn_gen1": "🎟️ 1-Squad Code",
        "btn_gen3": "🎟️ 3-Squad Code",
        "btn_gen_custom": "⚙️ Custom Code",
        "btn_codes": "📋 Codes",
        "btn_users": "👥 Users",
        "btn_stats": "📊 Statistics",
        "btn_addbal": "➕ Add Balance",
        "btn_dedbal": "➖ Deduct Balance",
        "btn_adduser": "👤 Add User",
        "btn_deluser": "🗑️ Delete User",
        "btn_broadcast": "📢 Broadcast",
        "btn_setwebhook": "🔗 Set Webhook",
        "gen_ok": (
            "✅ <b>Created {n} code(s)</b>\n"
            "📦 Each code = <b>{squads}</b> squad(s) ({credits} bots)\n"
            "🔁 Uses per code: <b>{uses}</b>\n\n{codes}"
        ),
        "ask_custom_squads": "⚙️ <b>Custom code</b>\nSend number of squads per code (1-10):",
        "ask_custom_count": "Send how many codes to create (1-50):",
        "ask_custom_uses": "Send how many times each code can be used (1-1000):",
        "bad_number": "❌ Send a valid number within range.",
        "codes_empty": "📋 No codes yet.",
        "codes_title": "📋 <b>Codes</b> (last {n})\n",
        "code_line": "• <code>{code}</code> — {credits} credits — used {uses}/{maxuses}",
        "users_empty": "👥 No users.",
        "users_title": "👥 <b>Users</b> (last {n})\n",
        "user_line": "{tag} <code>{name}</code> — {credits} credits — {squads} squads",
        "stats_title": (
            "📊 <b>ACE Statistics</b>\n\n"
            "• Total users: <b>{users}</b>\n"
            "• Telegram users: <b>{tg}</b>\n"
            "• Total codes: <b>{codes}</b>\n"
            "• Used codes: <b>{used}</b>\n"
            "• Total credits distributed: <b>{credits}</b>\n"
            "• Active teams: <b>{teams}</b>\n"
            "• Squad operations: <b>{ops}</b>"
        ),
        "ask_addbal_user": "➕ <b>Add balance</b>\nSend the username or Telegram ID:",
        "ask_addbal_amount": "Send credits to add to <b>{target}</b>:",
        "ask_dedbal_user": "➖ <b>Deduct balance</b>\nSend the username or Telegram ID:",
        "ask_dedbal_amount": "Send credits to deduct from <b>{target}</b>:",
        "bal_added": "✅ Added <b>{amount}</b> credits to <b>{target}</b>. Balance now: <b>{balance}</b>",
        "bal_deducted": "✅ Deducted <b>{amount}</b> credits from <b>{target}</b>. Balance now: <b>{balance}</b>",
        "user_not_found": "❌ User <b>{target}</b> not found.",
        "ask_adduser": "👤 <b>Add user</b>\nSend Telegram ID (or <code>tg_ID</code>) and starting credits like:\n<code>123456789 20</code>",
        "user_added": "✅ Added user <b>{target}</b> with <b>{credits}</b> credits.",
        "user_exists": "ℹ️ User <b>{target}</b> already exists (balance {credits}).",
        "ask_deluser": "🗑️ <b>Delete user</b>\nSend the username or Telegram ID:",
        "user_deleted": "✅ Deleted user <b>{target}</b>.",
        "cannot_delete_admin": "⛔ Cannot delete the admin account.",
        "ask_broadcast": "📢 <b>Broadcast</b>\nSend the message text to deliver to all Telegram users:",
        "broadcast_done": "✅ Message sent to <b>{sent}</b> user(s).",
        "ask_webhook": "🔗 Send the full webhook URL, e.g.\n<code>https://your-app.vercel.app/api/telegram/webhook</code>",
        "webhook_result": "🔗 Webhook result:\n<code>{res}</code>",
        "cancelled": "✖️ Cancelled.",
        "op_ok": "✅ Done.",
    },
}


def tr(lang: str, key: str, **kw) -> str:
    """Translate a key, falling back to English then to the key itself."""
    lang = lang if lang in T else "ar"
    s = T.get(lang, {}).get(key) or T["en"].get(key) or key
    try:
        return s.format(**kw)
    except Exception:
        return s


# ============================================================================
#  Telegram API helpers
# ============================================================================
async def _get_session() -> aiohttp.ClientSession:
    global _session
    if _session is None or _session.closed:
        _session = aiohttp.ClientSession(timeout=aiohttp.ClientTimeout(total=60))
    return _session


async def api_call(method: str, **params):
    if not BOT_TOKEN:
        return {"ok": False, "description": "TELEGRAM_BOT_TOKEN not set"}
    url = API_BASE.format(token=BOT_TOKEN, method=method)
    try:
        sess = await _get_session()
        async with sess.post(url, json=params) as resp:
            return await resp.json(content_type=None)
    except Exception as exc:
        return {"ok": False, "description": str(exc)}


async def send_message(chat_id, text, reply_markup=None, parse_mode="HTML"):
    params = {"chat_id": chat_id, "text": text, "disable_web_page_preview": True}
    if parse_mode:
        params["parse_mode"] = parse_mode
    if reply_markup:
        params["reply_markup"] = reply_markup
    return await api_call("sendMessage", **params)


async def edit_message(chat_id, message_id, text, reply_markup=None, parse_mode="HTML"):
    params = {"chat_id": chat_id, "message_id": message_id, "text": text,
              "disable_web_page_preview": True}
    if parse_mode:
        params["parse_mode"] = parse_mode
    if reply_markup:
        params["reply_markup"] = reply_markup
    r = await api_call("editMessageText", **params)
    if not r.get("ok"):
        # Fall back to a fresh message if editing failed (e.g. same content)
        return await send_message(chat_id, text, reply_markup=reply_markup)
    return r


async def answer_callback(callback_id, text=None, show_alert=False):
    params = {"callback_query_id": callback_id}
    if text:
        params["text"] = text
        params["show_alert"] = bool(show_alert)
    return await api_call("answerCallbackQuery", **params)


async def set_webhook(url: str, secret_token: str = ""):
    params = {"url": url, "allowed_updates": ["message", "edited_message", "callback_query"]}
    if secret_token:
        params["secret_token"] = secret_token
    return await api_call("setWebhook", **params)


async def delete_webhook():
    return await api_call("deleteWebhook", drop_pending_updates=False)


# ============================================================================
#  Inline keyboards
# ============================================================================
def _btn(text, data):
    return {"text": text, "callback_data": data}


def main_menu(lang: str, is_admin: bool = False):
    rows = [
        [_btn(tr(lang, "btn_squad"), "menu:squad"), _btn(tr(lang, "btn_balance"), "menu:balance")],
        [_btn(tr(lang, "btn_redeem"), "menu:redeem"), _btn(tr(lang, "btn_mysquads"), "menu:mysquads")],
        [_btn(tr(lang, "btn_region"), "menu:region"), _btn(tr(lang, "btn_lang"), "menu:lang")],
        [_btn(tr(lang, "btn_help"), "menu:help")],
    ]
    if is_admin:
        rows.append([_btn(tr(lang, "btn_admin"), "menu:admin")])
    return {"inline_keyboard": rows}


def region_menu(lang: str):
    rows = []
    row = []
    for i, r in enumerate(REGIONS):
        row.append(_btn(REGION_NAMES.get(r, r), f"region:{r}"))
        if len(row) == 3:
            rows.append(row)
            row = []
    if row:
        rows.append(row)
    rows.append([_btn(tr(lang, "btn_main"), "menu:main")])
    return {"inline_keyboard": rows}


def lang_menu(lang: str):
    return {"inline_keyboard": [
        [_btn("🇸🇦 العربية", "lang:ar"), _btn("🇬🇧 English", "lang:en")],
        [_btn(tr(lang, "btn_main"), "menu:main")],
    ]}


def back_menu(lang: str, back="menu:main"):
    return {"inline_keyboard": [[_btn(tr(lang, "btn_back"), back)]]}


def admin_menu(lang: str):
    return {"inline_keyboard": [
        [_btn(tr(lang, "btn_gen1"), "admin:gen1"), _btn(tr(lang, "btn_gen3"), "admin:gen3")],
        [_btn(tr(lang, "btn_gen_custom"), "admin:custom"), _btn(tr(lang, "btn_codes"), "admin:codes")],
        [_btn(tr(lang, "btn_users"), "admin:users"), _btn(tr(lang, "btn_stats"), "admin:stats")],
        [_btn(tr(lang, "btn_addbal"), "admin:addbal"), _btn(tr(lang, "btn_dedbal"), "admin:dedbal")],
        [_btn(tr(lang, "btn_adduser"), "admin:adduser"), _btn(tr(lang, "btn_deluser"), "admin:deluser")],
        [_btn(tr(lang, "btn_broadcast"), "admin:broadcast"), _btn(tr(lang, "btn_setwebhook"), "admin:setwebhook")],
        [_btn(tr(lang, "btn_main"), "menu:main")],
    ]}


def cancel_menu(lang: str):
    return {"inline_keyboard": [[_btn(tr(lang, "btn_cancel"), "flow:cancel")]]}


# ============================================================================
#  ACE data bridge (lazy import to avoid circular import)
# ============================================================================
def _ace():
    import app as ace  # imported lazily at runtime
    return ace


def _tg_username(user_id) -> str:
    return f"tg_{user_id}"


def _ensure_user(user_id, tg_username=None) -> str:
    ace = _ace()
    username = _tg_username(user_id)
    users = ace.load_users()
    changed = False
    if username not in users:
        users[username] = {
            "password": ace._hash_password(secrets.token_urlsafe(12)),
            "is_admin": False,
            "credits": 0,
            "guilds": [],
            "created": time.time(),
            "telegram_id": str(user_id),
            "telegram_username": tg_username or "",
            "source": "telegram",
            "lang": "ar",
            "region": DEFAULT_REGION,
        }
        changed = True
    else:
        u = users[username]
        if tg_username and u.get("telegram_username") != tg_username:
            u["telegram_username"] = tg_username
            changed = True
        if "lang" not in u:
            u["lang"] = "ar"
            changed = True
        if "region" not in u:
            u["region"] = DEFAULT_REGION
            changed = True
    if changed:
        ace.save_users(users)
    return username


def _get_user(username: str) -> dict:
    ace = _ace()
    return ace.load_users().get(username, {})


def _set_fields(username: str, **fields):
    ace = _ace()
    users = ace.load_users()
    if username in users:
        users[username].update(fields)
        ace.save_users(users)
        return users[username]
    return {}


def _get_credits(username: str) -> int:
    return int(_get_user(username).get("credits", 0) or 0)


def _lang_of(username: str) -> str:
    return str(_get_user(username).get("lang") or "ar")


def _region_of(username: str) -> str:
    r = str(_get_user(username).get("region") or DEFAULT_REGION).upper()
    return r if r in REGIONS else DEFAULT_REGION


def _find_user(target: str):
    """Resolve a username or telegram id to the stored username key."""
    ace = _ace()
    users = ace.load_users()
    t = str(target or "").strip()
    if t in users:
        return t
    # try tg_<id>
    cand = f"tg_{t}"
    if cand in users:
        return cand
    # search by telegram_id / telegram_username
    for name, u in users.items():
        if str(u.get("telegram_id")) == t or str(u.get("telegram_username", "")).lower() == t.lower().lstrip("@"):
            return name
    return None


def _generate_codes(squads: int, count: int, uses: int = 1):
    ace = _ace()
    squads = max(1, min(10, int(squads)))
    count = max(1, min(50, int(count)))
    uses = max(1, min(1000, int(uses)))
    credits = squads * BOTS_PER_SQUAD
    coupons = ace.load_coupons()
    codes = []
    for _ in range(count):
        while True:
            code = "ACE-" + secrets.token_hex(4).upper()
            if code not in coupons:
                break
        coupons[code] = {
            "credits": credits,
            "squads": squads,
            "max_uses": uses,
            "uses": 0,
            "redeemed_by": [],
            "created": time.time(),
            "used_by": None,
            "created_via": "telegram",
        }
        codes.append(code)
    ace.save_coupons(coupons)
    return codes, credits, squads, uses


# ============================================================================
#  Squad parsing + launching
# ============================================================================
def parse_squad(text: str, default_region: str = DEFAULT_REGION):
    """Parse 'ME 12345678' / 'BD 12345678' / '/squad ME 123' / '12345678'.

    Returns (region, clan_id) or None.
    """
    t = (text or "").strip()
    if t.lower().startswith("/squad"):
        t = t[6:].strip()
    parts = t.replace(",", " ").split()
    if not parts:
        return None
    # region + clan
    if len(parts) >= 2 and parts[0].upper() in REGIONS:
        region = parts[0].upper()
        clan = parts[1].strip()
        if clan.isdigit():
            return region, clan
        return None
    # only clan id -> default region
    if len(parts) == 1 and parts[0].isdigit():
        return default_region, parts[0]
    return None


async def _clan_name(clan_id: str, region: str) -> str:
    ace = _ace()
    try:
        info = await asyncio.wait_for(
            ace.fetch_clan_info_live(str(clan_id), region=region), timeout=8.0
        )
        if isinstance(info, dict):
            name = info.get("clan_name") or info.get("name")
            if name:
                return str(name)
    except Exception:
        pass
    return f"Guild {clan_id}"


def _find_team(clan_id: str = "", group_id: str = "", uids=None) -> dict:
    """Locate a team file by group_id / clan_id / account uids (newest wins)."""
    ace = _ace()
    try:
        teams = ace.load_all_team_files()
    except Exception:
        teams = []
    want_uids = set(str(u) for u in (uids or []) if u)
    best = None
    for t in teams:
        tgid = str(t.get("group_id") or t.get("clan_id") or "")
        tcid = str(t.get("clan_id") or "")
        if group_id and tgid != str(group_id):
            continue
        if clan_id and tcid != str(clan_id):
            continue
        if want_uids:
            tuids = set(str(a.get("uid")) for a in t.get("accounts", []))
            if not (want_uids & tuids):
                continue
        if best is None or float(t.get("created_at") or 0) > float(best.get("created_at") or 0):
            best = t
    return best or {}


def _team_snapshot(team: dict) -> dict:
    """Collect live bot status + GLORY for a squad team dict."""
    ace = _ace()
    cid = str(team.get("clan_id") or "")
    reg = str(team.get("region") or DEFAULT_REGION).upper()
    try:
        hist = ace._load_clan_history()
    except Exception:
        hist = {}
    ch = hist.get(cid, {}) if isinstance(hist, dict) else {}
    mg_map = ch.get("member_glory", {}) or {}
    init_map = ch.get("initial_member_glory", {}) or {}
    c_data = {}
    try:
        cached = getattr(ace, "_clan_info_cache", {}).get(cid) or {}
        c_data = dict(cached.get("data") or ch.get("last_info") or {})
    except Exception:
        c_data = {}

    bots = []
    gained_total = 0
    glory_total = 0
    alive = 0
    all_paused = True
    for a in team.get("accounts", []):
        auid = str(a.get("uid") or "")
        gid = str(a.get("account_id") or auid)
        try:
            live = ace.bot_state.get_account(auid) or ace.bot_state.get_account(gid) or {}
        except Exception:
            live = {}
        st = str(live.get("status") or "CONNECTING").upper()
        paused = bool(live.get("is_paused") or st == "PAUSED")
        mp = int(live.get("matches_played", live.get("matches", 0)) or 0)
        mg = int(mg_map.get(gid) or mg_map.get(auid) or 0)
        img = int(init_map.get(gid) or init_map.get(auid) or 0)
        gain = max(0, mg - img) if img > 0 else mg
        gained_total += gain
        glory_total += mg
        if not paused and any(k in st for k in ("ONLINE", "IN_MATCH", "SEARCHING", "IN_TEAM", "JOINING", "CONNECTING")):
            alive += 1
        if not paused:
            all_paused = False
        bots.append({
            "name": live.get("nickname") or a.get("nickname") or a.get("name") or f"ACE_{auid[-4:]}",
            "uid": auid,
            "status": st,
            "paused": paused,
            "matches": mp,
            "glory": mg,
            "gained": gain,
        })

    clan_total = int(c_data.get("total_glory", 0) or 0)
    init_total = int(ch.get("initial_total_glory") or clan_total or 0)
    clan_gained = max(0, clan_total - init_total) if init_total > 0 else 0

    # ---- Clash Squad glory progress toward the 1,000,000 target ----
    per_match = int(getattr(ace, "GLORY_PER_MATCH", 2500) or 2500)
    target = int(getattr(ace, "TARGET_GLORY_PER_SQUAD", 1_000_000) or 1_000_000)
    matches_total = sum(int(b.get("matches", 0) or 0) for b in bots)
    # Glory collected = matches played x glory-per-match, capped at the target.
    collected = min(target, matches_total * per_match)
    # If the real clan already shows a bigger gain, prefer that so nothing is under-reported.
    if gained_total > collected:
        collected = min(target, gained_total)
    pct = int((collected * 100) / target) if target > 0 else 0

    return {
        "bots": bots,
        "gained": gained_total,
        "glory": glory_total,
        "clan_total": clan_total,
        "clan_gained": clan_gained,
        "matches_total": matches_total,
        "collected": collected,
        "target": target,
        "pct": pct,
        "per_match": per_match,
        "alive": alive,
        "total": len(bots),
        "all_paused": all_paused and bool(bots),
        "clan_name": c_data.get("clan_name") or team.get("clan_name") or f"Guild {cid}",
        "clan_id": cid,
        "region": reg,
        "group_id": str(team.get("group_id") or cid),
    }


def _squad_panel_text(lang: str, team: dict) -> str:
    snap = _team_snapshot(team)
    if not snap["bots"]:
        return tr(lang, "squad_not_found")
    if snap["all_paused"]:
        status = tr(lang, "squad_status_stopped")
    elif snap["alive"] >= snap["total"]:
        status = tr(lang, "squad_status_running")
    else:
        status = tr(lang, "squad_status_partial", alive=snap["alive"], total=snap["total"])

    bot_lines = []
    for b in snap["bots"]:
        icon = "⏸️" if b["paused"] else "🟢"
        bot_lines.append(tr(lang, "squad_bot_line",
                            icon=icon,
                            name=html.escape(str(b["name"])),
                            status=b["status"],
                            matches=b["matches"]))
    if snap["collected"] > 0 or snap["clan_total"] > 0:
        glory_line = tr(lang, "squad_panel_glory",
                        gained=snap["collected"], target=snap["target"],
                        pct=snap["pct"], total=snap["clan_total"])
    else:
        glory_line = tr(lang, "squad_panel_glory_pending", target=snap["target"])

    return "\n".join([
        tr(lang, "squad_panel_title"),
        "",
        tr(lang, "squad_panel_mode", target=snap["target"]),
        tr(lang, "squad_panel_clan",
           clan_name=html.escape(str(snap["clan_name"])),
           clan=html.escape(str(snap["clan_id"]))),
        tr(lang, "squad_panel_region", region=snap["region"]),
        tr(lang, "squad_panel_status", status=status),
        "",
        tr(lang, "squad_panel_bots", n=snap["total"], bots="\n".join(bot_lines)),
        "",
        glory_line,
        "",
        tr(lang, "squad_panel_hint"),
    ])


def squad_control_menu(lang: str, group_id: str, paused: bool):
    gid = str(group_id)
    if paused:
        toggle = _btn(tr(lang, "btn_start"), f"sq:resume:{gid}")
    else:
        toggle = _btn(tr(lang, "btn_stop"), f"sq:pause:{gid}")
    return {"inline_keyboard": [
        [toggle, _btn(tr(lang, "btn_restart"), f"sq:restart:{gid}")],
        [_btn(tr(lang, "btn_refresh"), f"sq:refresh:{gid}")],
        [_btn(tr(lang, "btn_mysquads"), "menu:mysquads"), _btn(tr(lang, "btn_main"), "menu:main")],
    ]}


def mysquads_menu(lang: str, ctx):
    """Buttons to open the control panel for each of the user's squads."""
    ace = _ace()
    u = _get_user(ctx["username"])
    guilds = (u.get("guilds") or [])[-8:]
    rows = []
    seen = set()
    for g in reversed(guilds):
        cid = str(g.get("clan_id") or g.get("guild_id") or "")
        if not cid or cid in seen:
            continue
        team = _find_team(clan_id=cid)
        if not team:
            continue
        seen.add(cid)
        gid = str(team.get("group_id") or cid)
        name = team.get("clan_name") or g.get("clan_name") or cid
        label = f"🎮 {name}"
        rows.append([_btn(label[:60], f"sq:refresh:{gid}")])
    rows.append([_btn(tr(lang, "btn_main"), "menu:main")])
    return {"inline_keyboard": rows}


async def _squad_action(group_id: str, action: str):
    """Pause / resume / restart a squad; mirrors app.api_team_action."""
    ace = _ace()
    team = _find_team(group_id=group_id)
    if not team:
        return None, 0
    accs = team.get("accounts", [])
    affected = 0
    if action in ("pause", "resume"):
        state = (action == "pause")
        for a in accs:
            u = str(a.get("uid") or a.get("account_id") or "")
            if u:
                try:
                    ace.bot_state.toggle_pause(u, state)
                    affected += 1
                except Exception:
                    pass
    elif action == "restart":
        try:
            affected = ace._restart_team_accounts(team)
        except Exception:
            affected = 0
    return team, affected


async def do_squad(chat_id, ctx, region: str, clan_id: str):
    """Deduct credits and launch one squad; report clan name + result."""
    ace = _ace()
    lang = ctx["lang"]
    username = ctx["username"]

    u = _get_user(username)
    if not u:
        await send_message(chat_id, tr(lang, "code_no_user"))
        return
    credits = int(u.get("credits", 0) or 0)
    if credits < BOTS_PER_SQUAD:
        await send_message(chat_id, tr(lang, "squad_no_credits",
                                      need=BOTS_PER_SQUAD, have=credits))
        return
    if getattr(ace.bot_state, "creating", False):
        await send_message(chat_id, tr(lang, "squad_busy"))
        return

    clan_name = await _clan_name(clan_id, region)

    # Deduct + record
    users = ace.load_users()
    uu = users.get(username)
    if not uu or int(uu.get("credits", 0)) < BOTS_PER_SQUAD:
        await send_message(chat_id, tr(lang, "squad_no_credits",
                                      need=BOTS_PER_SQUAD, have=int((uu or {}).get("credits", 0))))
        return
    uu["credits"] = int(uu.get("credits", 0)) - BOTS_PER_SQUAD
    uu.setdefault("guilds", []).append({
        "guild_id": str(clan_id),
        "clan_id": str(clan_id),
        "clan_name": clan_name,
        "count": BOTS_PER_SQUAD,
        "region": region,
        "at": time.time(),
        "via": "telegram",
    })
    uu["squad_ops"] = int(uu.get("squad_ops", 0)) + 1
    ace.save_users(users)
    balance = uu["credits"]

    await send_message(chat_id, tr(lang, "squad_launching",
                                  clan_name=html.escape(clan_name),
                                  clan=html.escape(str(clan_id)),
                                  region=region, count=BOTS_PER_SQUAD,
                                  balance=balance),
                       reply_markup=main_menu(lang, ctx["is_admin"]))

    # Launch in background + follow-up report
    asyncio.create_task(_launch_and_report(chat_id, lang, username, region, clan_id, clan_name))


async def _launch_and_report(chat_id, lang, username, region, clan_id, clan_name):
    ace = _ace()
    try:
        accounts = await ace.create_four_accounts(
            region, str(clan_id), BOTS_PER_SQUAD, "ACE", owner_username=username
        )
        ok = len(accounts or [])
        if ok:
            # Locate the freshly-saved team and show the full control panel
            uids = [a.get("uid") for a in accounts if isinstance(a, dict)]
            team = _find_team(clan_id=str(clan_id), uids=uids) or _find_team(clan_id=str(clan_id))
            if team:
                snap = _team_snapshot(team)
                await send_message(
                    chat_id,
                    _squad_panel_text(lang, team),
                    reply_markup=squad_control_menu(lang, snap["group_id"], snap["all_paused"]),
                )
            else:
                status = "✅ Online" if lang == "en" else "✅ متصل"
                await send_message(chat_id, tr(lang, "squad_done",
                                              clan_name=html.escape(clan_name),
                                              clan=html.escape(str(clan_id)),
                                              region=region, ok=ok,
                                              count=BOTS_PER_SQUAD, status=status))
        else:
            await send_message(chat_id, tr(lang, "squad_failed",
                                          clan=html.escape(str(clan_id)),
                                          region=region,
                                          reason=("No accounts created" if lang == "en" else "لم يتم إنشاء أي حساب"),
                                          dev=DEV_HANDLE))
    except Exception as exc:
        await send_message(chat_id, tr(lang, "squad_failed",
                                      clan=html.escape(str(clan_id)),
                                      region=region, reason=html.escape(str(exc))[:200],
                                      dev=DEV_HANDLE))


# ============================================================================
#  Message builders
# ============================================================================
def _welcome_text(ctx) -> str:
    lang = ctx["lang"]
    credits = _get_credits(ctx["username"])
    return tr(lang, "welcome",
              name=html.escape(ctx["display_name"]),
              uid=ctx["user_id"],
              credits=credits,
              squads=credits // BOTS_PER_SQUAD,
              region=_region_of(ctx["username"]))


def _balance_text(ctx) -> str:
    lang = ctx["lang"]
    credits = _get_credits(ctx["username"])
    return tr(lang, "balance_text",
              credits=credits, squads=credits // BOTS_PER_SQUAD,
              region=_region_of(ctx["username"]),
              lang_name=T.get(lang, {}).get("lang_name", lang))


def _mysquads_text(ctx) -> str:
    lang = ctx["lang"]
    u = _get_user(ctx["username"])
    guilds = u.get("guilds") or []
    if not guilds:
        return tr(lang, "squads_empty")
    lines = [tr(lang, "squads_title")]
    for g in guilds[-15:]:
        when = time.strftime("%Y-%m-%d %H:%M", time.localtime(g.get("at", 0)))
        lines.append(tr(lang, "squad_line",
                        clan=html.escape(str(g.get("clan_id") or g.get("guild_id") or "?")),
                        region=g.get("region", "?"),
                        count=g.get("count", BOTS_PER_SQUAD),
                        when=when))
    return "\n".join(lines)


def _admin_text(ctx) -> str:
    ace = _ace()
    lang = ctx["lang"]
    users = ace.load_users()
    coupons = ace.load_coupons()
    tg = sum(1 for u in users.values() if u.get("source") == "telegram")
    used = sum(1 for c in coupons.values() if c.get("used_by") or (c.get("uses") or 0) > 0)
    try:
        teams = len(ace.load_all_team_files())
    except Exception:
        teams = 0
    return tr(lang, "admin_title", users=len(users), tg=tg,
              codes=len(coupons), used=used, teams=teams)


def _stats_text(ctx) -> str:
    ace = _ace()
    lang = ctx["lang"]
    users = ace.load_users()
    coupons = ace.load_coupons()
    tg = sum(1 for u in users.values() if u.get("source") == "telegram")
    used = sum(1 for c in coupons.values() if c.get("used_by") or (c.get("uses") or 0) > 0)
    total_credits = sum(int(u.get("credits", 0) or 0) for u in users.values() if u.get("source") == "telegram")
    ops = sum(int(u.get("squad_ops", 0) or 0) for u in users.values())
    try:
        teams = len(ace.load_all_team_files())
    except Exception:
        teams = 0
    return tr(lang, "stats_title", users=len(users), tg=tg, codes=len(coupons),
              used=used, credits=total_credits, teams=teams, ops=ops)


def _codes_text(ctx) -> str:
    ace = _ace()
    lang = ctx["lang"]
    coupons = ace.load_coupons()
    if not coupons:
        return tr(lang, "codes_empty")
    items = sorted(coupons.items(), key=lambda kv: kv[1].get("created", 0), reverse=True)[:30]
    lines = [tr(lang, "codes_title", n=len(items))]
    for code, rec in items:
        lines.append(tr(lang, "code_line", code=html.escape(code),
                        credits=rec.get("credits", 0),
                        uses=rec.get("uses", 1 if rec.get("used_by") else 0),
                        maxuses=rec.get("max_uses", 1)))
    return "\n".join(lines)


def _users_text(ctx) -> str:
    ace = _ace()
    lang = ctx["lang"]
    users = ace.load_users()
    rows = [(n, u) for n, u in users.items() if n != "admin"]
    if not rows:
        return tr(lang, "users_empty")
    rows = rows[-40:]
    lines = [tr(lang, "users_title", n=len(rows))]
    for name, u in rows:
        tag = "📱" if u.get("source") == "telegram" else "🌐"
        lines.append(tr(lang, "user_line", tag=tag, name=html.escape(name),
                        credits=u.get("credits", 0),
                        squads=int(u.get("credits", 0) or 0) // BOTS_PER_SQUAD))
    return "\n".join(lines)


# ============================================================================
#  Context
# ============================================================================
def _make_ctx(frm: dict, chat: dict) -> dict:
    user_id = frm.get("id")
    tg_username = frm.get("username")
    username = _ensure_user(user_id, tg_username)
    return {
        "user_id": user_id,
        "username": username,
        "tg_username": tg_username,
        "display_name": frm.get("first_name") or tg_username or "friend",
        "chat_id": chat.get("id"),
        "is_admin": str(user_id) == ADMIN_ID,
        "lang": _lang_of(username),
    }


# ============================================================================
#  Callback query handler (all buttons)
# ============================================================================
async def _handle_callback(cb: dict):
    cb_id = cb.get("id")
    data = cb.get("data") or ""
    frm = cb.get("from", {}) or {}
    msg = cb.get("message", {}) or {}
    chat = msg.get("chat", {}) or {}
    chat_id = chat.get("id")
    message_id = msg.get("message_id")

    if chat.get("type") and chat.get("type") != "private":
        await answer_callback(cb_id, "Private chat only", show_alert=True)
        return

    ctx = _make_ctx(frm, chat)
    lang = ctx["lang"]
    is_admin = ctx["is_admin"]

    async def show(text, markup):
        await answer_callback(cb_id)
        if message_id:
            await edit_message(chat_id, message_id, text, reply_markup=markup)
        else:
            await send_message(chat_id, text, reply_markup=markup)

    # ---- navigation ----
    if data in ("menu:main", "menu:start"):
        await show(_welcome_text(ctx), main_menu(lang, is_admin))
        return
    if data == "menu:balance":
        await show(_balance_text(ctx), back_menu(lang))
        return
    if data == "menu:mysquads":
        await show(_mysquads_text(ctx), mysquads_menu(lang, ctx))
        return
    if data == "menu:help":
        await show(tr(lang, "help_text", dev=DEV_HANDLE), back_menu(lang))
        return
    if data == "menu:lang":
        await show(tr(lang, "choose_lang"), lang_menu(lang))
        return
    if data == "menu:region":
        await show(tr(lang, "region_title"), region_menu(lang))
        return
    if data == "menu:squad":
        _flows[chat_id] = {"flow": "squad", "data": {}}
        await show(tr(lang, "ask_squad"), cancel_menu(lang))
        return
    if data == "menu:redeem":
        _flows[chat_id] = {"flow": "redeem", "data": {}}
        await show(tr(lang, "ask_code"), cancel_menu(lang))
        return

    # ---- language ----
    if data.startswith("lang:"):
        newlang = data.split(":", 1)[1]
        if newlang in ("ar", "en"):
            _set_fields(ctx["username"], lang=newlang)
            ctx["lang"] = newlang
            lang = newlang
        await show(tr(lang, "lang_set"), main_menu(lang, is_admin))
        return

    # ---- region ----
    if data.startswith("region:"):
        reg = data.split(":", 1)[1].upper()
        if reg in REGIONS:
            _set_fields(ctx["username"], region=reg)
            await show(tr(lang, "region_set", region=reg), main_menu(lang, is_admin))
        else:
            await show(tr(lang, "region_invalid"), region_menu(lang))
        return

    # ---- flow cancel ----
    if data == "flow:cancel":
        _flows.pop(chat_id, None)
        await show(tr(lang, "cancelled"), main_menu(lang, is_admin))
        return

    # ---- squad control panel ----
    if data.startswith("sq:"):
        parts = data.split(":")
        if len(parts) >= 3:
            action, gid = parts[1], parts[2]
            if action in ("pause", "resume", "restart"):
                team, affected = await _squad_action(gid, action)
                if not team:
                    await answer_callback(cb_id, tr(lang, "squad_not_found"), show_alert=True)
                    return
                key = {"pause": "squad_stopped", "resume": "squad_started",
                       "restart": "squad_restarted"}[action]
                await answer_callback(cb_id, tr(lang, key, n=affected))
                snap = _team_snapshot(team)
                if message_id:
                    await edit_message(chat_id, message_id, _squad_panel_text(lang, team),
                                       reply_markup=squad_control_menu(lang, snap["group_id"], snap["all_paused"]))
                else:
                    await send_message(chat_id, _squad_panel_text(lang, team),
                                       reply_markup=squad_control_menu(lang, snap["group_id"], snap["all_paused"]))
                return
            if action == "refresh":
                team = _find_team(group_id=gid)
                if not team:
                    await answer_callback(cb_id, tr(lang, "squad_not_found"), show_alert=True)
                    return
                try:
                    ace = _ace()
                    cid = str(team.get("clan_id") or "")
                    reg = str(team.get("region") or DEFAULT_REGION)
                    if cid:
                        await asyncio.wait_for(ace.fetch_clan_info_live(cid, region=reg), timeout=6.0)
                except Exception:
                    pass
                snap = _team_snapshot(team)
                await answer_callback(cb_id, "🔄")
                if message_id:
                    await edit_message(chat_id, message_id, _squad_panel_text(lang, team),
                                       reply_markup=squad_control_menu(lang, snap["group_id"], snap["all_paused"]))
                return
        await answer_callback(cb_id)
        return

    # ---- admin panel ----
    if data == "menu:admin":
        if not is_admin:
            await answer_callback(cb_id, tr(lang, "admin_only"), show_alert=True)
            return
        await show(_admin_text(ctx), admin_menu(lang))
        return
    if data.startswith("admin:"):
        if not is_admin:
            await answer_callback(cb_id, tr(lang, "admin_only"), show_alert=True)
            return
        action = data.split(":", 1)[1]
        await _handle_admin_action(cb_id, chat_id, message_id, ctx, action, show)
        return

    await answer_callback(cb_id)


async def _handle_admin_action(cb_id, chat_id, message_id, ctx, action, show):
    lang = ctx["lang"]

    if action == "gen1":
        codes, credits, squads, uses = _generate_codes(1, 1, 1)
        body = "\n".join(f"<code>{c}</code>" for c in codes)
        await show(tr(lang, "gen_ok", n=len(codes), squads=squads, credits=credits,
                      uses=uses, codes=body), admin_menu(lang))
        return
    if action == "gen3":
        codes, credits, squads, uses = _generate_codes(3, 1, 1)
        body = "\n".join(f"<code>{c}</code>" for c in codes)
        await show(tr(lang, "gen_ok", n=len(codes), squads=squads, credits=credits,
                      uses=uses, codes=body), admin_menu(lang))
        return
    if action == "custom":
        _flows[chat_id] = {"flow": "custom_code", "step": "squads", "data": {}}
        await show(tr(lang, "ask_custom_squads"), cancel_menu(lang))
        return
    if action == "codes":
        await show(_codes_text(ctx), admin_menu(lang))
        return
    if action == "users":
        await show(_users_text(ctx), admin_menu(lang))
        return
    if action == "stats":
        await show(_stats_text(ctx), admin_menu(lang))
        return
    if action == "addbal":
        _flows[chat_id] = {"flow": "addbal", "step": "user", "data": {}}
        await show(tr(lang, "ask_addbal_user"), cancel_menu(lang))
        return
    if action == "dedbal":
        _flows[chat_id] = {"flow": "dedbal", "step": "user", "data": {}}
        await show(tr(lang, "ask_dedbal_user"), cancel_menu(lang))
        return
    if action == "adduser":
        _flows[chat_id] = {"flow": "adduser", "step": "input", "data": {}}
        await show(tr(lang, "ask_adduser"), cancel_menu(lang))
        return
    if action == "deluser":
        _flows[chat_id] = {"flow": "deluser", "step": "input", "data": {}}
        await show(tr(lang, "ask_deluser"), cancel_menu(lang))
        return
    if action == "broadcast":
        _flows[chat_id] = {"flow": "broadcast", "step": "input", "data": {}}
        await show(tr(lang, "ask_broadcast"), cancel_menu(lang))
        return
    if action == "setwebhook":
        _flows[chat_id] = {"flow": "setwebhook", "step": "input", "data": {}}
        await show(tr(lang, "ask_webhook"), cancel_menu(lang))
        return

    await show(_admin_text(ctx), admin_menu(lang))


# ============================================================================
#  Flow (conversation) handler — returns True if consumed
# ============================================================================
async def _handle_flow(chat_id, ctx, text) -> bool:
    flow = _flows.get(chat_id)
    if not flow:
        return False
    lang = ctx["lang"]
    name = flow.get("flow")
    step = flow.get("step")
    data = flow.get("data", {})
    username = ctx["username"]

    # ---- redeem ----
    if name == "redeem":
        _flows.pop(chat_id, None)
        await _do_redeem(chat_id, ctx, text)
        return True

    # ---- squad ----
    if name == "squad":
        parsed = parse_squad(text, _region_of(username))
        if not parsed:
            await send_message(chat_id, tr(lang, "squad_bad_format"), reply_markup=cancel_menu(lang))
            return True
        _flows.pop(chat_id, None)
        region, clan = parsed
        await do_squad(chat_id, ctx, region, clan)
        return True

    # ---- custom code wizard ----
    if name == "custom_code":
        if not text.strip().isdigit():
            await send_message(chat_id, tr(lang, "bad_number"), reply_markup=cancel_menu(lang))
            return True
        n = int(text.strip())
        if step == "squads":
            if not (1 <= n <= 10):
                await send_message(chat_id, tr(lang, "bad_number"), reply_markup=cancel_menu(lang))
                return True
            data["squads"] = n
            flow["step"] = "count"
            await send_message(chat_id, tr(lang, "ask_custom_count"), reply_markup=cancel_menu(lang))
            return True
        if step == "count":
            if not (1 <= n <= 50):
                await send_message(chat_id, tr(lang, "bad_number"), reply_markup=cancel_menu(lang))
                return True
            data["count"] = n
            flow["step"] = "uses"
            await send_message(chat_id, tr(lang, "ask_custom_uses"), reply_markup=cancel_menu(lang))
            return True
        if step == "uses":
            if not (1 <= n <= 1000):
                await send_message(chat_id, tr(lang, "bad_number"), reply_markup=cancel_menu(lang))
                return True
            data["uses"] = n
            _flows.pop(chat_id, None)
            codes, credits, squads, uses = _generate_codes(data["squads"], data["count"], n)
            body = "\n".join(f"<code>{c}</code>" for c in codes)
            await send_message(chat_id, tr(lang, "gen_ok", n=len(codes), squads=squads,
                                          credits=credits, uses=uses, codes=body),
                               reply_markup=admin_menu(lang))
            return True

    # ---- add / deduct balance ----
    if name in ("addbal", "dedbal"):
        if step == "user":
            target = _find_user(text)
            if not target:
                await send_message(chat_id, tr(lang, "user_not_found", target=html.escape(text)),
                                   reply_markup=cancel_menu(lang))
                return True
            data["target"] = target
            flow["step"] = "amount"
            key = "ask_addbal_amount" if name == "addbal" else "ask_dedbal_amount"
            await send_message(chat_id, tr(lang, key, target=html.escape(target)),
                               reply_markup=cancel_menu(lang))
            return True
        if step == "amount":
            if not text.strip().isdigit():
                await send_message(chat_id, tr(lang, "bad_number"), reply_markup=cancel_menu(lang))
                return True
            amount = int(text.strip())
            target = data.get("target")
            ace = _ace()
            users = ace.load_users()
            if target not in users:
                _flows.pop(chat_id, None)
                await send_message(chat_id, tr(lang, "user_not_found", target=html.escape(str(target))),
                                   reply_markup=admin_menu(lang))
                return True
            if name == "addbal":
                users[target]["credits"] = int(users[target].get("credits", 0)) + amount
            else:
                users[target]["credits"] = max(0, int(users[target].get("credits", 0)) - amount)
            ace.save_users(users)
            _flows.pop(chat_id, None)
            key = "bal_added" if name == "addbal" else "bal_deducted"
            await send_message(chat_id, tr(lang, key, amount=amount, target=html.escape(str(target)),
                                          balance=users[target]["credits"]),
                               reply_markup=admin_menu(lang))
            return True

    # ---- add user ----
    if name == "adduser":
        _flows.pop(chat_id, None)
        parts = text.split()
        if not parts:
            await send_message(chat_id, tr(lang, "bad_number"), reply_markup=admin_menu(lang))
            return True
        raw = parts[0].strip()
        credits = int(parts[1]) if len(parts) > 1 and parts[1].isdigit() else 0
        ace = _ace()
        users = ace.load_users()
        key = raw if raw in users else (f"tg_{raw}" if raw.isdigit() else raw)
        if key in users:
            await send_message(chat_id, tr(lang, "user_exists", target=html.escape(key),
                                          credits=users[key].get("credits", 0)),
                               reply_markup=admin_menu(lang))
            return True
        users[key] = {
            "password": ace._hash_password(secrets.token_urlsafe(12)),
            "is_admin": False,
            "credits": credits,
            "guilds": [],
            "created": time.time(),
            "telegram_id": raw if raw.isdigit() else "",
            "source": "telegram",
            "lang": "ar",
            "region": DEFAULT_REGION,
        }
        ace.save_users(users)
        await send_message(chat_id, tr(lang, "user_added", target=html.escape(key), credits=credits),
                           reply_markup=admin_menu(lang))
        return True

    # ---- delete user ----
    if name == "deluser":
        _flows.pop(chat_id, None)
        target = _find_user(text)
        if not target:
            await send_message(chat_id, tr(lang, "user_not_found", target=html.escape(text)),
                               reply_markup=admin_menu(lang))
            return True
        if target == "admin":
            await send_message(chat_id, tr(lang, "cannot_delete_admin"),
                               reply_markup=admin_menu(lang))
            return True
        ace = _ace()
        users = ace.load_users()
        users.pop(target, None)
        ace.save_users(users)
        await send_message(chat_id, tr(lang, "user_deleted", target=html.escape(target)),
                           reply_markup=admin_menu(lang))
        return True

    # ---- broadcast ----
    if name == "broadcast":
        _flows.pop(chat_id, None)
        ace = _ace()
        users = ace.load_users()
        sent = 0
        for _, u in users.items():
            tid = u.get("telegram_id")
            if tid:
                r = await send_message(tid, f"📢 <b>ACE</b>\n\n{html.escape(text)}")
                if r.get("ok"):
                    sent += 1
        await send_message(chat_id, tr(lang, "broadcast_done", sent=sent),
                           reply_markup=admin_menu(lang))
        return True

    # ---- set webhook ----
    if name == "setwebhook":
        _flows.pop(chat_id, None)
        url = text.strip()
        r = await set_webhook(url)
        await send_message(chat_id, tr(lang, "webhook_result",
                                      res=html.escape(json.dumps(r)[:400])),
                           reply_markup=admin_menu(lang))
        return True

    return False


async def _do_redeem(chat_id, ctx, code):
    ace = _ace()
    lang = ctx["lang"]
    username = ctx["username"]
    ok, credits, extra = ace.coupon_consume(code, username)
    if not ok:
        msg = {
            "invalid": tr(lang, "code_invalid"),
            "exhausted": tr(lang, "code_exhausted"),
            "already_used_by_you": tr(lang, "code_used"),
            "no_user": tr(lang, "code_no_user"),
        }.get(extra, tr(lang, "code_invalid"))
        await send_message(chat_id, msg, reply_markup=main_menu(lang, ctx["is_admin"]))
        return
    await send_message(chat_id, tr(lang, "code_ok", credits=credits,
                                  squads=credits // BOTS_PER_SQUAD, balance=extra),
                       reply_markup=main_menu(lang, ctx["is_admin"]))


# ============================================================================
#  Update handler
# ============================================================================
async def handle_update(update: dict):
    # ---- callback queries (button presses) ----
    if update.get("callback_query"):
        try:
            await _handle_callback(update["callback_query"])
        except Exception:
            pass
        return

    msg = update.get("message") or update.get("edited_message") or {}
    if not msg:
        return
    chat = msg.get("chat", {}) or {}
    chat_id = chat.get("id")
    if chat_id is None:
        return
    text = (msg.get("text") or "").strip()
    frm = msg.get("from", {}) or {}
    if not text:
        return

    # ---- private only ----
    if chat.get("type") and chat.get("type") != "private":
        try:
            bot_username = ""
            me = await api_call("getMe")
            if me.get("ok"):
                bot_username = me.get("result", {}).get("username", "")
            await send_message(chat_id, tr("ar", "private_only", bot=bot_username or "ACE_bot"))
        except Exception:
            pass
        return

    ctx = _make_ctx(frm, chat)
    lang = ctx["lang"]
    is_admin = ctx["is_admin"]

    # ---- pending conversation flows first ----
    try:
        if await _handle_flow(chat_id, ctx, text):
            return
    except Exception:
        pass

    # ---- commands ----
    if text.startswith("/"):
        cmd_raw, _, args = text.partition(" ")
        cmd = cmd_raw.split("@")[0].lower()
        args = args.strip()

        if cmd in ("/start", "/menu"):
            # show language picker on very first /start if no lang chosen? keep simple
            await send_message(chat_id, _welcome_text(ctx), reply_markup=main_menu(lang, is_admin))
            return
        if cmd == "/help":
            await send_message(chat_id, tr(lang, "help_text", dev=DEV_HANDLE),
                               reply_markup=back_menu(lang))
            return
        if cmd == "/id":
            await send_message(chat_id, f"🆔 <code>{ctx['user_id']}</code>")
            return
        if cmd == "/balance":
            await send_message(chat_id, _balance_text(ctx), reply_markup=back_menu(lang))
            return
        if cmd == "/lang":
            await send_message(chat_id, tr(lang, "choose_lang"), reply_markup=lang_menu(lang))
            return
        if cmd == "/region":
            if args and args.upper() in REGIONS:
                _set_fields(ctx["username"], region=args.upper())
                await send_message(chat_id, tr(lang, "region_set", region=args.upper()),
                                   reply_markup=main_menu(lang, is_admin))
            else:
                await send_message(chat_id, tr(lang, "region_title"), reply_markup=region_menu(lang))
            return
        if cmd == "/code":
            if args:
                await _do_redeem(chat_id, ctx, args)
            else:
                _flows[chat_id] = {"flow": "redeem", "data": {}}
                await send_message(chat_id, tr(lang, "ask_code"), reply_markup=cancel_menu(lang))
            return
        if cmd == "/squad":
            if args:
                parsed = parse_squad(args, _region_of(ctx["username"]))
                if parsed:
                    await do_squad(chat_id, ctx, parsed[0], parsed[1])
                else:
                    await send_message(chat_id, tr(lang, "squad_bad_format"),
                                       reply_markup=cancel_menu(lang))
            else:
                _flows[chat_id] = {"flow": "squad", "data": {}}
                await send_message(chat_id, tr(lang, "ask_squad"), reply_markup=cancel_menu(lang))
            return
        if cmd == "/admin":
            if not is_admin:
                await send_message(chat_id, tr(lang, "admin_only"))
                return
            await send_message(chat_id, _admin_text(ctx), reply_markup=admin_menu(lang))
            return

        # admin text shortcuts
        if cmd in ("/gen", "/gen1", "/gen3", "/stats", "/users", "/broadcast", "/setwebhook"):
            if not is_admin:
                await send_message(chat_id, tr(lang, "admin_only"))
                return
            if cmd == "/gen1":
                codes, credits, squads, uses = _generate_codes(1, 1, 1)
                body = "\n".join(f"<code>{c}</code>" for c in codes)
                await send_message(chat_id, tr(lang, "gen_ok", n=len(codes), squads=squads,
                                              credits=credits, uses=uses, codes=body),
                                   reply_markup=admin_menu(lang))
                return
            if cmd == "/gen3":
                codes, credits, squads, uses = _generate_codes(3, 1, 1)
                body = "\n".join(f"<code>{c}</code>" for c in codes)
                await send_message(chat_id, tr(lang, "gen_ok", n=len(codes), squads=squads,
                                              credits=credits, uses=uses, codes=body),
                                   reply_markup=admin_menu(lang))
                return
            if cmd == "/gen":
                parts = args.split()
                squads = int(parts[0]) if len(parts) > 0 and parts[0].isdigit() else 1
                count = int(parts[1]) if len(parts) > 1 and parts[1].isdigit() else 1
                uses = int(parts[2]) if len(parts) > 2 and parts[2].isdigit() else 1
                codes, credits, sq, us = _generate_codes(squads, count, uses)
                body = "\n".join(f"<code>{c}</code>" for c in codes)
                await send_message(chat_id, tr(lang, "gen_ok", n=len(codes), squads=sq,
                                              credits=credits, uses=us, codes=body),
                                   reply_markup=admin_menu(lang))
                return
            if cmd == "/stats":
                await send_message(chat_id, _stats_text(ctx), reply_markup=admin_menu(lang))
                return
            if cmd == "/users":
                await send_message(chat_id, _users_text(ctx), reply_markup=admin_menu(lang))
                return
            if cmd == "/broadcast":
                if not args:
                    _flows[chat_id] = {"flow": "broadcast", "step": "input", "data": {}}
                    await send_message(chat_id, tr(lang, "ask_broadcast"), reply_markup=cancel_menu(lang))
                    return
                ace = _ace()
                users = ace.load_users()
                sent = 0
                for _, u in users.items():
                    tid = u.get("telegram_id")
                    if tid:
                        r = await send_message(tid, f"📢 <b>ACE</b>\n\n{html.escape(args)}")
                        if r.get("ok"):
                            sent += 1
                await send_message(chat_id, tr(lang, "broadcast_done", sent=sent),
                                   reply_markup=admin_menu(lang))
                return
            if cmd == "/setwebhook":
                if not args:
                    _flows[chat_id] = {"flow": "setwebhook", "step": "input", "data": {}}
                    await send_message(chat_id, tr(lang, "ask_webhook"), reply_markup=cancel_menu(lang))
                    return
                r = await set_webhook(args)
                await send_message(chat_id, tr(lang, "webhook_result",
                                              res=html.escape(json.dumps(r)[:400])),
                                   reply_markup=admin_menu(lang))
                return

        await send_message(chat_id, tr(lang, "unknown"), reply_markup=main_menu(lang, is_admin))
        return

    # ---- plain text: squad command or code ----
    parsed = parse_squad(text, _region_of(ctx["username"]))
    if parsed:
        await do_squad(chat_id, ctx, parsed[0], parsed[1])
        return

    upper = text.upper()
    if upper.startswith("ACE-") and len(upper) >= 8:
        await _do_redeem(chat_id, ctx, upper)
        return

    await send_message(chat_id, tr(lang, "unknown"), reply_markup=main_menu(lang, is_admin))


# ============================================================================
#  Polling loop (persistent hosts)
# ============================================================================
async def polling_loop():
    global _offset
    await delete_webhook()
    while True:
        try:
            r = await api_call(
                "getUpdates",
                offset=_offset,
                timeout=30,
                allowed_updates=["message", "edited_message", "callback_query"],
            )
            if not r.get("ok"):
                await asyncio.sleep(3)
                continue
            for upd in r.get("result", []):
                _offset = max(_offset, int(upd.get("update_id", 0)) + 1)
                try:
                    await handle_update(upd)
                except Exception:
                    pass
        except asyncio.CancelledError:
            raise
        except Exception:
            await asyncio.sleep(3)


def start_polling():
    global _poll_task
    if not enabled():
        return None
    if _poll_task is None or _poll_task.done():
        _poll_task = asyncio.create_task(polling_loop())
    return _poll_task


# ============================================================================
#  Webhook entry (serverless)
# ============================================================================
async def handle_webhook_request(request):
    """aiohttp handler for POST /api/telegram/webhook."""
    try:
        update = await request.json()
    except Exception:
        return aiohttp.web.json_response({"ok": False, "error": "bad json"}, status=400)
    try:
        await handle_update(update)
    except Exception:
        pass
    return aiohttp.web.json_response({"ok": True})
