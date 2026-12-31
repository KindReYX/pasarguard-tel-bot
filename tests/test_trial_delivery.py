"""Exercise the trial callback and shared QR delivery without a live Telegram bot."""
import ast
import asyncio
import contextlib
import html
from pathlib import Path
from types import SimpleNamespace

URL = 'https://example.test/sub/demo?a=1&b=2'
USERNAME = 'test_demo'
TITLE = '✅ سرویس تست ساخته شد'
source = Path(__file__).resolve().parents[1] / 'modules/customer.py'
tree = ast.parse(source.read_text())
names = ('copy_html', '_compose_subscription_caption', 'send_subscription_delivery', 'customer_test_get')
nodes = [node for node in tree.body if getattr(node, 'name', '') in names]
for node in nodes:
    node.decorator_list = []


async def check(*, template=None, reject_caption=False, purchase=False):
    sent = []
    attempts = []
    used = []
    service = {'id': 8, 'service_username': USERNAME, 'subscription_url': URL}

    async def photo(**kw):
        attempts.append(kw)
        if reject_caption and len(attempts) == 1:
            raise RuntimeError('caption rejected')
        sent.append(kw)

    async def unexpected_text(*args, **kwargs):
        raise AssertionError('The delivery must not send or edit a separate text message')

    async def render_html(bot, text, ctx):
        return text.replace('{sub_link}', html.escape(ctx['sub_link'])).replace('{service_name}', html.escape(ctx['service_name']))

    async def render_emoji(bot, text, mode):
        return text.replace('[1234567890123456789]', '<tg-emoji emoji-id="1234567890123456789">⭐</tg-emoji>'), mode

    def async_value(value):
        async def wrapped(*args, **kwargs):
            return value
        return wrapped

    scope = {
        'html': html, 'Any': object, 'Message': object, 'CallbackQuery': object,
        'db': SimpleNamespace(
            fetchone=lambda *a: {'id': 3, 'name': 'Trial product', 'template_id': 9},
            get_setting=lambda key, default=None: template if key == 'service_ready_text' and template is not None else default,
            test_service_eligibility=lambda *a, **k: (True, 0),
            save_user_service=lambda **k: 8,
            mark_test_used=lambda *args, **kwargs: used.append((args, kwargs)),
            get_user_service=lambda *a: service,
            product_context_for_template=lambda *a: {}, record_system_error=lambda *a, **k: None,
        ),
        'api_client': SimpleNamespace(
            get_user_template=async_value({}), generate_unique_test_username=async_value(USERNAME),
            apply_template_username=lambda tpl, name: name,
            build_user_payload_from_template=lambda *a, **k: {},
            create_user=async_value({'username': USERNAME}),
            get_user_config_links=async_value((['config'], {'username': USERNAME}, URL)),
            normalize_subscription_url=lambda url: url,
        ),
        'settings': SimpleNamespace(support_username=''),
        'build_panel_note_for_test': lambda uid: str(uid),
        'user_template_context': lambda *a, **k: {}, 'package_display_name_for_template': lambda _, fallback: fallback,
        'render_template_html': render_html, 'render_custom_emoji_output': render_emoji,
        'edit_runtime': SimpleNamespace(current_render_session=lambda: None, output_passthrough=contextlib.nullcontext),
        'make_qr_file': lambda sub, filename: (sub, filename),
        'edit_or_answer': unexpected_text, 'safe_callback_answer': unexpected_text,
    }
    exec(compile(ast.Module(body=nodes, type_ignores=[]), str(source), 'exec'), scope)
    message = SimpleNamespace(bot=SimpleNamespace(send_photo=photo), chat=SimpleNamespace(id=42), answer=unexpected_text)
    callback = SimpleNamespace(from_user=SimpleNamespace(id=42), message=message, data='cust_test_get:3', answer=async_value(None))
    if purchase:
        await scope['send_subscription_delivery'](message, service, invoice_text='نمونه فاکتور خرید')
        assert 'نمونه فاکتور خرید' in sent[0]['caption'] and TITLE not in sent[0]['caption']
    else:
        await scope['customer_test_get'](callback)
        assert used == [((42, 8), {'product_id': 3})]
        assert TITLE in sent[0]['caption'] and USERNAME in sent[0]['caption']
        if template and not reject_caption:
            assert '<tg-emoji' in sent[0]['caption']
    assert len(sent) == 1 and len(attempts) == (2 if reject_caption else 1)
    assert sent[0]['photo'][0] == URL and html.unescape(sent[0]['caption']).count(URL) == 1


async def main():
    await check()
    await check(template='[1234567890123456789] متن سفارشی {sub_link}')
    await check(template='متن سفارشی', reject_caption=True)
    await check(purchase=True)


asyncio.run(main())
print('PASS: trial confirmation, username and URL in one QR delivery; custom template, fallback and paid invoice')
