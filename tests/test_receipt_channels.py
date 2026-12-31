"""SQLite integration + Telegram stub: approved receipts only, retries per channel."""
import ast
import asyncio
import html
import sys
import tempfile
import time
import types
from pathlib import Path

root = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(root))

with tempfile.TemporaryDirectory() as tmp:
    config = types.ModuleType('config')
    config.settings = types.SimpleNamespace(db_path=str(Path(tmp)/'test.db'), super_admin_ids=[], admin_ids=[], seller_ids=[])
    sys.modules['config'] = config
    import db
    db.init_db()
    db.init_db()  # Existing installations must retain their data on startup.
    tree = ast.parse((root/'modules/receipt_channels.py').read_text())
    names = {'enqueue_on_approval', 'payment_confirmed', 'receipt_caption', 'publish_pending', 'verify_channel'}
    nodes = [n for n in tree.body if isinstance(n, (ast.FunctionDef, ast.AsyncFunctionDef)) and n.name in names]
    scope = {'db': db, 'html': html, 'time': time}
    exec(compile(ast.fix_missing_locations(ast.Module(body=nodes, type_ignores=[])), 'receipt_channels', 'exec'), scope)
    db.upsert_user(42, 'alice', '<Alice>')
    db.upsert_user(9, 'reviewer', 'Admin')
    for cid in (-1001, -1002):
        db.execute('INSERT INTO receipt_channels VALUES(?,?,?,?,1)', (cid, 'Archive', 9, 'now'))
    db.execute("INSERT INTO card_receipts(id,user_id,kind,entity_id,amount_toman,status,file_type,file_id,submitted_at,reviewed_by,reviewed_at) VALUES(1,42,'wallet',7,100000,'pending','photo','file1','now',9,'now')")
    db.execute("INSERT INTO wallet_charge_requests(id,user_id,amount_toman,status,created_at) VALUES(7,42,100000,'pending','now')")
    class Bot:
        def __init__(self): self.sent=[]; self.fail=True
        async def send_photo(self, cid, file, **kwargs):
            if cid == -1002 and self.fail: raise RuntimeError('Temporary error')
            self.sent.append((cid, file, kwargs))
            return types.SimpleNamespace(message_id=len(self.sent))
        send_document = send_photo
        async def get_chat(self, cid): return types.SimpleNamespace(type='channel', title='Archive', id=cid)
        async def get_me(self): return types.SimpleNamespace(id=88)
        async def get_chat_member(self, cid, uid): return types.SimpleNamespace(status='administrator',can_post_messages=True)
    bot = Bot()
    async def run():
        await scope['verify_channel'](bot, -1001)
        original = bot.get_chat_member
        async def restricted(*args): return types.SimpleNamespace(status='member', can_post_messages=False)
        bot.get_chat_member = restricted
        try:
            await scope['verify_channel'](bot, -1001)
            raise AssertionError('Channel without posting permission accepted')
        except ValueError:
            pass
        bot.get_chat_member = original
        await scope['publish_pending'](bot)
        assert bot.sent == []
        with db.connect() as conn:
            scope['enqueue_on_approval'](conn, 1)
            scope['enqueue_on_approval'](conn, 1)
            conn.commit()
        assert db.fetchone('SELECT COUNT(*) AS n FROM receipt_channel_deliveries')['n'] == 2
        await scope['publish_pending'](bot)
        assert bot.sent == []  # pending receipt is never sent
        db.execute("UPDATE card_receipts SET status='approved' WHERE id=1")
        db.execute('UPDATE receipt_channel_deliveries SET retry_at=0')
        await scope['publish_pending'](bot)
        assert bot.sent == []  # approval alone, before financial confirmation
        db.execute("UPDATE wallet_charge_requests SET status='paid' WHERE id=7")
        db.execute('UPDATE receipt_channel_deliveries SET retry_at=0')
        await scope['publish_pending'](bot)
        assert len(bot.sent) == 1
        assert '&lt;Alice&gt;' in bot.sent[0][2]['caption']
        assert '@alice' in bot.sent[0][2]['caption'] and '100,000' in bot.sent[0][2]['caption']
        bot.fail=False
        db.execute('UPDATE receipt_channel_deliveries SET retry_at=0')
        await scope['publish_pending'](bot)
        assert len(bot.sent) == 2
        await scope['publish_pending'](bot)
        assert len(bot.sent) == 2  # successful channel is not sent twice
        db.execute("INSERT INTO card_receipts(id,user_id,kind,entity_id,amount_toman,status,file_type,file_id,submitted_at) VALUES(2,42,'order',8,20000,'approved','document','file2','now')")
        db.execute("INSERT INTO orders(id,user_id,status,payment_effects_applied) VALUES(8,42,'needs_admin_review',1)")
        with db.connect() as conn:
            scope['enqueue_on_approval'](conn, 2)
            conn.commit()
        db.execute('UPDATE receipt_channels SET is_active=0 WHERE chat_id=-1002')
        await scope['publish_pending'](bot)
        assert len(bot.sent) == 3 and bot.sent[-1][1] == 'file2'
        # Financial acceptance is enough even if service build needs admin review.
        db.execute("UPDATE card_receipts SET status='rejected' WHERE id=2")
        assert not scope['payment_confirmed'](db.fetchone('SELECT * FROM card_receipts WHERE id=2'))
    asyncio.run(run())
    assert db.fetchone('SELECT username FROM bot_users WHERE telegram_id=42')['username']=='alice'
    print('PASS: schema upgrade; permission check; no pending/rejected/unpaid publication; photo/document; multiple channels; retry; no repeat of successful sends; removed channel skipped')
