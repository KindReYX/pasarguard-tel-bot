"""Regression cases for custom package selection and paid provisioning."""
import ast
import asyncio
import contextlib
import json
import math
import sys
import time
from pathlib import Path
from types import SimpleNamespace, ModuleType

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
GIB = 1024**3
MONTH = 30 * 86400


def load(path, names, scope):
    nodes = []
    for node in ast.parse((ROOT / path).read_text()).body:
        if getattr(node, 'name', None) in names:
            node.decorator_list.clear()
            nodes.append(node)
    assert {node.name for node in nodes} == set(names)
    future = ast.ImportFrom(module='__future__', names=[ast.alias(name='annotations')], level=0)
    exec(compile(ast.fix_missing_locations(ast.Module(body=[future, *nodes], type_ignores=[])), str(path), 'exec'), scope)


def async_result(value):
    async def call(*args, **kwargs):
        return value
    return call


class State:
    def __init__(self):
        self.data, self.current = {}, None

    async def clear(self):
        self.data, self.current = {}, None

    async def update_data(self, **kw):
        self.data.update(kw)

    async def get_data(self):
        return dict(self.data)

    async def set_state(self, value):
        self.current = value.state

    async def get_state(self):
        return self.current


def callback(data, user_id=42):
    answers = []

    async def answer(text='', **kw):
        answers.append((text, kw))

    return SimpleNamespace(data=data, from_user=SimpleNamespace(id=user_id), answer=answer, answers=answers)


class ServiceBuildError(Exception):
    def __init__(self, message, **kwargs):
        super().__init__(message)


async def main():
    product = {'id': 8, 'name': 'Gaming', 'is_active': 1, 'custom_enabled': 1, 'custom_base_template_id': '55',
               'custom_min_gb': 5, 'custom_max_gb': 25, 'custom_months_json': '[1,2]',
               'custom_users_enabled': 0, 'custom_user_counts_json': '[2,3]',
               'custom_month_values_json': '{"1":1000,"2":1500}', 'custom_user_values_json': '{"2":500}'}
    service = {'id': 9, 'package_id': 'custom:99:5:1:1:8', 'service_username': 'existing',
               'panel_username': 'existing', 'subscription_url': 'https://example.test/sub/svc'}
    product_rows = {8: product}
    db = ModuleType('db')
    db.get_setting = lambda key, default=None: 1 if key == 'default_hwid_limit' else default
    db.get_user_service = lambda sid, uid: service if (sid, uid) == (9, 42) else None
    db.fetchone = lambda q, params: product_rows.get(params[0])
    db.add_notification = lambda *a: None
    saved = []
    db.save_user_service = lambda **data: saved.append(data)
    sys.modules['db'] = db
    api_scope = {'time': time, 'panel_timestamp': lambda value: int(value or 0),
                 'apply_template_username': lambda template, username: username}
    load('api_client.py', ['parse_custom_package_id', 'custom_template_override', 'build_user_payload_from_template',
                          'build_renew_payload', 'normalize_renewal_mode'], api_scope)
    api = SimpleNamespace(**{key: value for key, value in api_scope.items() if not key.startswith('_')})
    template_calls = []
    updates, creates, resets = [], [], []

    async def template(template_id):
        template_calls.append(template_id)
        assert template_id == '55', ('unexpected template lookup', template_id)
        return {'hwid_limit': 1, 'group_ids': [4, 5]}

    async def update(username, payload):
        updates.append((username, payload))
        return {**payload, 'group_ids': [4, 5]}

    async def create(tpl, username, note):
        creates.append(api.build_user_payload_from_template(tpl, username, note))
        return {'username': username}, username

    async def reset(username):
        resets.append(username)

    api.get_user_template = template
    api.update_user = update
    api.get_user = async_result({'data_limit': 5*GIB, 'expire': int(time.time())+MONTH, 'status': 'active', 'hwid_limit': 1, 'group_ids': [4, 5]})
    api.create_user_with_unique_username = create
    api.reset_user_traffic = reset
    api.get_user_config_links = async_result((['config'], {'username': 'new_service'}, service['subscription_url']))
    api.extract_subscription_url = lambda _: service['subscription_url']
    api.extract_config_links = lambda _: ['config']
    state_type = SimpleNamespace(**{key: SimpleNamespace(state=key) for key in ('volume', 'month', 'users')})
    texts, invoices = [], []

    async def edit(msg, text, **kw):
        texts.append(text)

    async def preinvoice(c, state):
        invoices.append(await state.get_data())

    scope = {'api_client': api, 'db': db, 'json': json, 'math': math, 'CustomBuyState': state_type,
             'CustomerBuyState': SimpleNamespace(waiting_username=SimpleNamespace(state='username')),
             'InlineKeyboardButton': dict, 'InlineKeyboardMarkup': dict,
             'edit_or_answer': edit, 'show_preinvoice': preinvoice, 'get_pack_meta': lambda *_: {},
             'username_rules_text': lambda pack, *_: (pack['name'], '', {}), 'ServiceBuildError': ServiceBuildError,
             'build_panel_note_for_order': lambda _: '42', '_service_failure': lambda exc, **kw: (str(exc), kw)}
    edit_runtime = ModuleType('modules.edit_runtime')
    edit_runtime.text_hint = lambda **kw: contextlib.nullcontext()
    sys.modules['modules.edit_runtime'] = edit_runtime
    load('modules/custom_packages.py', ['row', 'loads', 'resolve_custom_base_template_id', 'calc_price', 'positive_options', 'volume_bounds',
         'custom_available', 'customer_back_kb', 'start_custom_flow', 'start_custom_renewal', 'months_keyboard',
         'cust_start', 'cust_volume', 'cust_month', 'cust_user', 'cust_custom_volume_back', 'finish_custom'], scope)
    custom_module = ModuleType('modules.custom_packages')
    custom_module.start_custom_renewal = scope['start_custom_renewal']
    sys.modules['modules.custom_packages'] = custom_module
    load('modules/customer.py', ['service_renew', 'create_or_renew_service_for_order'], scope)
    provision = scope['create_or_renew_service_for_order']
    state = State()

    # Start with stale checkout data, and an existing trial-affected account capped at one.
    state.data['final_toman'] = 1
    await scope['service_renew'](callback('cust_service_renew:9'), state)
    assert await state.get_state() == 'volume' and 'چند گیگ' in texts[-1] and 'final_toman' not in state.data
    await scope['cust_volume'](SimpleNamespace(text='12', answer=async_result(None)), state)
    invalid = callback('cust_custom_month:6')
    await scope['cust_month'](invalid, state)
    assert invalid.answers[0][1].get('show_alert') and not invoices
    await scope['cust_month'](callback('cust_custom_month:2'), state)
    quote = invoices[-1]
    assert quote['package_id'] == 'custom:99:12:2:0:8'
    assert quote['order_type'] == 'renew' and quote['renew_service_id'] == 9
    assert quote['service_username'] == 'existing' and quote['price_toman'] == 18000
    order = dict(quote, id=201, user_id=42, service_id=9)
    ok, _, _ = await provision(order)
    assert ok and not template_calls and not creates
    assert updates[-1][0] == 'existing' and updates[-1][1]['hwid_limit'] == 0
    assert updates[-1][1]['data_limit'] == 17*GIB and 'group_ids' not in updates[-1][1]
    assert abs(updates[-1][1]['expire'] - (int(time.time()) + 3*MONTH)) <= 2
    assert saved[-1]['package_id'] == quote['package_id'] and saved[-1]['service_username'] == 'existing'
    mode_setting = db.get_setting
    db.get_setting = lambda k, d=None: 'replace' if k == 'renewal_mode' else mode_setting(k, d)
    await provision(order)
    assert resets == ['existing'] and updates[-1][1]['data_limit'] == 12*GIB
    assert abs(updates[-1][1]['expire'] - (int(time.time()) + 2*MONTH)) <= 2
    db.get_setting = mode_setting
    try:
        await provision(dict(order, user_id=123))
        raise AssertionError('Renewed another customer’s order')
    except ServiceBuildError:
        pass
    assert len(updates) == 2

    for enable, expected in ((False, 0), (True, 2)):
        product['custom_users_enabled'] = int(enable)
        await scope['cust_start'](callback('cust_custom:8'), state)
        await scope['cust_volume'](SimpleNamespace(text='10', answer=async_result(None)), state)
        await scope['cust_month'](callback('cust_custom_month:1'), state)
        if enable:
            assert await state.get_state() == 'users'
            bad = callback('cust_custom_user:1')
            await scope['cust_user'](bad, state)
            assert bad.answers[0][1].get('show_alert') and not state.data.get('package_id')
            await scope['cust_user'](callback('cust_custom_user:2'), state)
        quote = await state.get_data()
        assert quote['package_id'] == f'custom:55:10:1:{expected}:8' and quote['order_type'] == 'new'
        assert quote['price_toman'] == 10000 + (500 if enable else 0)
        await provision(dict(quote, id=202, user_id=42, customer_username='new_service'))
        assert creates[-1]['hwid_limit'] == expected and creates[-1]['group_ids'] == [4, 5]
    assert api.build_user_payload_from_template({}, 'regular')['hwid_limit'] == 1
    assert 'hwid_limit' not in api.build_renew_payload({'hwid_limit': 1}, {})
    assert api.parse_custom_package_id('55') is None
    assert api.parse_custom_package_id('custom:55:10:1:1:8')[3] == 1


asyncio.run(main())
print('PASS: custom purchase and renewal, pricing, stale selections, disabled/selected HWID, and unchanged regular behavior')
