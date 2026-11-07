"""Approved receipt archive. Pending uploads are never published to channels."""
from __future__ import annotations

import asyncio
import html
import time
from datetime import datetime, timezone

from aiogram import F, Router
from aiogram.fsm.context import FSMContext
from aiogram.fsm.state import State, StatesGroup
from aiogram.types import CallbackQuery, Message, InlineKeyboardButton, InlineKeyboardMarkup

import db
from permissions import is_super_admin
from utils import edit_or_answer

router = Router()


class ChannelState(StatesGroup):
    forwarded_post = State()


def channel_menu_button():
    return [InlineKeyboardButton(text='📣 کانال‌های فیش تأییدشده', callback_data='receipt_channels:home')]


async def verify_channel(bot, chat_id: int):
    chat = await bot.get_chat(chat_id)
    if getattr(chat.type, 'value', chat.type) != 'channel':
        raise ValueError('لطفاً پیام یک کانال را فوروارد کنید، نه گروه.')
    me = await bot.get_me()
    member = await bot.get_chat_member(chat_id, me.id)
    if getattr(member.status, 'value', member.status) != 'administrator' or not member.can_post_messages:
        raise ValueError('بات را ادمین کانال کنید و دسترسی ارسال پیام را فعال کنید.')
    return chat


@router.callback_query(F.data == 'receipt_channels:home')
async def channels_home(callback: CallbackQuery, state: FSMContext):
    if not is_super_admin(callback.from_user.id):
        await callback.answer('تنظیم کانال فقط برای سوپرادمین است.', show_alert=True)
        return
    await state.clear()
    channels = db.fetchall('SELECT * FROM receipt_channels WHERE is_active=1 ORDER BY added_at')
    kb = [[InlineKeyboardButton(text='➕ افزودن کانال با فوروارد', callback_data='receipt_channels:add')]]
    for row in channels:
        kb.append([InlineKeyboardButton(text=f'🗑 {row["title"]}', callback_data=f'receipt_channels:remove:{row["chat_id"]}')])
    pending = db.fetchone("SELECT COUNT(*) AS n FROM receipt_channel_deliveries d JOIN receipt_channels c ON c.chat_id=d.chat_id WHERE c.is_active=1 AND d.status IN ('pending','failed','sending')") or {}
    kb.append([InlineKeyboardButton(text='🔙 فیش‌ها', callback_data='cardadmin:pending')])
    await edit_or_answer(callback,
        f'📣 کانال‌های فیش تأییدشده\n\nکانال‌های فعال: {len(channels)}\nارسال‌های در صف یا ناموفق: {pending.get("n", 0)}\n\n'
        'بات باید ادمین کانال و دارای مجوز ارسال باشد. فقط فیش‌های تأییدشده بعدی ارسال می‌شوند. برای حذف کانال، دکمه آن را بزنید.',
        reply_markup=InlineKeyboardMarkup(inline_keyboard=kb))
    await callback.answer()


@router.callback_query(F.data == 'receipt_channels:add')
async def channel_add(callback: CallbackQuery, state: FSMContext):
    if not is_super_admin(callback.from_user.id):
        await callback.answer('دسترسی ندارید.', show_alert=True)
        return
    await state.set_state(ChannelState.forwarded_post)
    await edit_or_answer(callback, 'ابتدا بات را ادمین کانال با مجوز ارسال کنید؛ سپس یک پیام از همان کانال را اینجا فوروارد کنید.\nبرای لغو /cancel بفرستید.', reply_markup=InlineKeyboardMarkup(inline_keyboard=[[InlineKeyboardButton(text='❌ انصراف', callback_data='receipt_channels:home')]]))
    await callback.answer()


@router.message(ChannelState.forwarded_post)
async def channel_forward(message: Message, state: FSMContext):
    if not is_super_admin(message.from_user.id):
        return
    if message.text == '/cancel':
        await state.clear()
        await message.answer('افزودن کانال لغو شد.')
        return
    origin = message.forward_origin
    chat = getattr(origin, 'chat', None)
    origin_type = getattr(origin, 'type', '')
    if not chat or getattr(origin_type, 'value', origin_type) != 'channel':
        await message.answer('یک پیام را مستقیماً از کانال فوروارد کنید؛ کپی پیام یا پیام با مبدأ پنهان قابل استفاده نیست.')
        return
    try:
        checked = await verify_channel(message.bot, chat.id)
    except ValueError as exc:
        await message.answer(str(exc))
        return
    except Exception as exc:
        db.record_system_error('receipt_channels.verify', str(exc), user_id=message.from_user.id)
        await message.answer('دسترسی کانال بررسی نشد. عضویت و مجوز ارسال بات را بررسی کنید و دوباره پیام را فوروارد کنید.')
        return
    await state.update_data(receipt_channel_id=checked.id)
    await message.answer(f'کانال «{html.escape(checked.title or str(checked.id))}» بررسی شد.\nفیش‌ها ممکن است اطلاعات بانکی و مشخصات مشتری داشته باشند. ارسال فیش‌های تأییدشده بعدی به این کانال را تأیید می‌کنید؟', parse_mode='HTML', reply_markup=InlineKeyboardMarkup(inline_keyboard=[
        [InlineKeyboardButton(text='✅ ثبت کانال', callback_data=f'receipt_channels:save:{checked.id}')],
        [InlineKeyboardButton(text='❌ انصراف', callback_data='receipt_channels:home')],
    ]))


@router.callback_query(F.data.startswith('receipt_channels:save:'))
async def channel_save(callback: CallbackQuery, state: FSMContext):
    if not is_super_admin(callback.from_user.id):
        await callback.answer('دسترسی ندارید.', show_alert=True)
        return
    chat_id = int(callback.data.rsplit(':', 1)[1])
    data = await state.get_data()
    if data.get('receipt_channel_id') != chat_id:
        await callback.answer('درخواست منقضی شده است؛ دوباره فوروارد کنید.', show_alert=True)
        return
    try:
        chat = await verify_channel(callback.bot, chat_id)
    except Exception:
        await callback.answer('مجوز ارسال بات در کانال تأیید نشد.', show_alert=True)
        return
    db.execute('''INSERT INTO receipt_channels(chat_id,title,added_by,added_at,is_active) VALUES(?,?,?,?,1)
        ON CONFLICT(chat_id) DO UPDATE SET title=excluded.title, added_by=excluded.added_by, added_at=excluded.added_at, is_active=1''',
        (chat_id, chat.title or str(chat_id), callback.from_user.id, datetime.now(timezone.utc).isoformat()))
    await channels_home(callback, state)


@router.callback_query(F.data.startswith('receipt_channels:remove:'))
async def channel_remove(callback: CallbackQuery):
    if not is_super_admin(callback.from_user.id):
        await callback.answer('دسترسی ندارید.', show_alert=True)
        return
    chat_id = int(callback.data.rsplit(':', 1)[1])
    await edit_or_answer(callback, 'ارسال فیش‌های بعدی و ارسال‌های معوق به این کانال متوقف شود؟', reply_markup=InlineKeyboardMarkup(inline_keyboard=[
        [InlineKeyboardButton(text='✅ حذف کانال', callback_data=f'receipt_channels:delete:{chat_id}')],
        [InlineKeyboardButton(text='❌ انصراف', callback_data='receipt_channels:home')],
    ]))
    await callback.answer()


@router.callback_query(F.data.startswith('receipt_channels:delete:'))
async def channel_delete(callback: CallbackQuery, state: FSMContext):
    if not is_super_admin(callback.from_user.id):
        await callback.answer('دسترسی ندارید.', show_alert=True)
        return
    chat_id = int(callback.data.rsplit(':', 1)[1])
    with db.connect() as conn:
        conn.execute('UPDATE receipt_channels SET is_active=0 WHERE chat_id=?', (chat_id,))
        conn.execute("UPDATE receipt_channel_deliveries SET status='cancelled' WHERE chat_id=? AND status!='sent'", (chat_id,))
        conn.commit()
    await channels_home(callback, state)


def enqueue_on_approval(conn, receipt_id: int):
    """Called in the SAME transaction that accepts the receipt, before commit."""
    conn.execute('''INSERT OR IGNORE INTO receipt_channel_deliveries(receipt_id,chat_id)
        SELECT ?,chat_id FROM receipt_channels WHERE is_active=1''', (int(receipt_id),))


def payment_confirmed(receipt: dict) -> bool:
    if receipt.get('status') not in ('approved', 'needs_review'):
        return False
    if receipt['kind'] == 'wallet':
        request = db.get_wallet_charge_request(int(receipt['entity_id'])) or {}
        return request.get('status') == 'paid'
    order = db.get_order(int(receipt['entity_id'])) or {}
    return bool(int(order.get('payment_effects_applied') or 0))


def receipt_caption(receipt: dict) -> str:
    def esc(value, limit=100):
        return html.escape(str(value or '—')[:limit])
    user = db.fetchone('SELECT username,first_name FROM bot_users WHERE telegram_id=?', (int(receipt['user_id']),)) or {}
    reviewer = db.fetchone('SELECT username,first_name FROM bot_users WHERE telegram_id=?', (int(receipt.get('reviewed_by') or 0),)) or {}
    kind = 'شارژ کیف پول' if receipt['kind'] == 'wallet' else ('تمدید سرویس' if receipt.get('order_type') == 'renew' else 'خرید سرویس')
    details = ''
    if receipt['kind'] == 'order':
        order = db.get_order(int(receipt['entity_id'])) or {}
        total = int(order.get('amount_toman') or order.get('amount') or 0)
        discount = int(order.get('discount_amount') or 0)
        wallet = int(order.get('wallet_used') or 0)
        details = (f'مبلغ اصلی: {total+discount:,} | تخفیف: {discount:,}\n'
                   f'پس از تخفیف: {total:,} | کیف پول: {wallet:,} تومان\n')
    return (
        f'✅ فیش کارت‌به‌کارت تأییدشده\n'
        f'فیش: #{int(receipt["id"])} | شناسه درخواست: {int(receipt["entity_id"])}\n'
        f'نوع: {kind}\n'
        f'مبلغ واریزی: {int(receipt["amount_toman"]):,} تومان\n'
        f'کاربر: {esc(user.get("first_name"), 50)} | {esc("@" + user["username"] if user.get("username") else "—", 40)}\n'
        f'شناسه تلگرام: <code>{int(receipt["user_id"])}</code>\n'
        f'بسته: {esc(receipt.get("package_name"), 80)}\n'
        f'نام سرویس: {esc(receipt.get("customer_username"), 40)}\n'
        f'{details}'
        f'توضیح فیش: {esc(receipt.get("caption"), 80)}\n'
        f'ارسال فیش: {esc(receipt.get("submitted_at"), 35)}\n'
        f'تأیید: {esc(receipt.get("reviewed_at"), 35)}\n'
        f'ادمین تأییدکننده: {esc("@" + reviewer["username"] if reviewer.get("username") else reviewer.get("first_name"), 40)} '
        f'(<code>{int(receipt.get("reviewed_by") or 0)}</code>)'
    )


async def publish_pending(bot):
    jobs = db.fetchall('''SELECT d.receipt_id,d.chat_id FROM receipt_channel_deliveries d
        JOIN receipt_channels c ON c.chat_id=d.chat_id WHERE c.is_active=1
        AND d.status IN ('pending','failed','sending') AND d.retry_at<=? LIMIT 20''', (time.time(),))
    for job in jobs:
        receipt = db.fetchone('SELECT * FROM card_receipts WHERE id=?', (job['receipt_id'],))
        if not receipt or not payment_confirmed(receipt):
            db.execute('UPDATE receipt_channel_deliveries SET retry_at=? WHERE receipt_id=? AND chat_id=?', (time.time()+60, job['receipt_id'], job['chat_id']))
            continue
        with db.connect() as conn:
            cur = conn.execute("UPDATE receipt_channel_deliveries SET status='sending',retry_at=? WHERE receipt_id=? AND chat_id=? AND status IN ('pending','failed','sending') AND retry_at<=?", (time.time()+300, job['receipt_id'], job['chat_id'], time.time()))
            conn.commit()
        if cur.rowcount != 1:
            continue
        try:
            caption = receipt_caption(receipt)
            if receipt['file_type'] == 'photo':
                msg = await bot.send_photo(job['chat_id'], receipt['file_id'], caption=caption, parse_mode='HTML')
            elif receipt['file_type'] == 'document':
                msg = await bot.send_document(job['chat_id'], receipt['file_id'], caption=caption, parse_mode='HTML')
            else:
                raise ValueError('Receipt media is missing')
            db.execute("UPDATE receipt_channel_deliveries SET status='sent',message_id=?,last_error=NULL WHERE receipt_id=? AND chat_id=?", (msg.message_id, job['receipt_id'], job['chat_id']))
        except Exception as exc:
            delay = max(90, int(getattr(exc, 'retry_after', 0) or 0))
            db.execute("UPDATE receipt_channel_deliveries SET status='failed',attempts=attempts+1,retry_at=?,last_error=? WHERE receipt_id=? AND chat_id=?", (time.time()+delay, str(exc)[:500], job['receipt_id'], job['chat_id']))
            db.record_system_error('receipt_channels.publish', str(exc), entity_type='card_receipt', entity_id=str(job['receipt_id']))


async def worker(bot):
    while True:
        try:
            await publish_pending(bot)
        except Exception as exc:
            db.record_system_error('receipt_channels.worker', str(exc))
        await asyncio.sleep(15)
