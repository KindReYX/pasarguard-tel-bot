"""Exercise maintenance gating before business handlers, including stale buttons."""
import ast
import asyncio
import sys
import types
from pathlib import Path

root = Path(__file__).resolve().parents[1]
class Message:
    def __init__(self, uid=42):
        self.from_user=types.SimpleNamespace(id=uid)
        self.bot=None
        self.text='هر دکمه، نه فقط استارت'
class CallbackQuery:
    def __init__(self, message=True, uid=42):
        self.from_user=types.SimpleNamespace(id=uid)
        self.message=Message() if message else None
        self.bot=None
        self.answered=[]
    async def answer(self, *args, **kwargs): self.answered.append((args, kwargs))
values={'maintenance_mode':True, 'maintenance_text':'سلام {name} [1234567890123456789] در حال تعمیر {support}', 'support_username':'@support'}
db=types.SimpleNamespace(get_setting=lambda k,d=None:values.get(k,d))
utils=types.ModuleType('utils')
sent=[]
async def answer_template(message,template,ctx,**kwargs): sent.append((template,ctx))
async def render_plain(bot,text): return text
utils.answer_template=answer_template
utils.user_template_context=lambda u,**kw:{'name':str(u.id),**kw}
utils.render_template_text=lambda t,c:t.replace('{name}',c['name'])
utils.render_custom_emoji_plain=render_plain
perms=types.ModuleType('permissions');perms.is_staff=lambda uid:uid==9
cfg=types.ModuleType('config');cfg.settings=types.SimpleNamespace(support_username='@fallback')
sys.modules.update({'utils':utils,'permissions':perms,'config':cfg})
tree=ast.parse((root/'modules/security.py').read_text())
node=next(n for n in tree.body if isinstance(n,ast.ClassDef) and n.name=='MaintenanceMiddleware')
scope={'BaseMiddleware':object,'Message':Message,'CallbackQuery':CallbackQuery,'db':db}
exec(compile(ast.fix_missing_locations(ast.Module(body=[node],type_ignores=[])),'maintenance','exec'),scope)
gate=scope['MaintenanceMiddleware']()
calls=[]
async def handler(event,data): calls.append(event);return 'ran'
async def main():
    await gate(handler,Message(),{})
    assert not calls and sent[-1][1]['name']=='42'
    cb=CallbackQuery()
    await gate(handler,cb,{})
    assert not calls and cb.answered and len(sent)==2
    inline=CallbackQuery(message=False)
    await gate(handler,inline,{})
    assert inline.answered[0][1]['show_alert'] and not calls
    await gate(handler,Message(uid=9),{})
    assert len(calls)==1  # admin can always reach the off switch
    values['maintenance_mode']=False
    assert await gate(handler,Message(),{})=='ran'
    assert len(calls)==2
asyncio.run(main())

# Opening either admin menu must not alter the mode.
tree=ast.parse((root/'modules/settings.py').read_text())
for name in ('maintenance_quick_toggle','toggle_maintenance'):
    node=next(n for n in tree.body if isinstance(n,ast.AsyncFunctionDef) and n.name==name)
    assert not any(isinstance(n,ast.Call) and isinstance(n.func,ast.Attribute) and n.func.attr=='set_setting' for n in ast.walk(node))
save=next(n for n in tree.body if isinstance(n,ast.AsyncFunctionDef) and n.name=='maintenance_text_save')
save.decorator_list=[]
for arg in save.args.args: arg.annotation=None
db.set_setting=lambda k,v:values.__setitem__(k,v)
scope.update({'is_super_admin':perms.is_staff,'maintenance_menu':lambda:None,
              'message_text_with_custom_emoji_tokens':lambda m:m.text})
exec(compile(ast.fix_missing_locations(ast.Module(body=[save],type_ignores=[])),'maintenance-save','exec'),scope)
class State:
    cleared=False
    async def clear(self):self.cleared=True
async def save_test():
    state=State();message=Message(uid=9)
    message.text='[1234567890123456789] سلام {name} تعمیر {support}'
    async def answer(*args,**kwargs):pass
    message.answer=answer
    await scope['maintenance_text_save'](message,state)
    assert values['maintenance_text']==message.text and state.cleared
asyncio.run(save_test())
bot=(root/'bot.py').read_text()
assert 'dp.message.outer_middleware(MaintenanceMiddleware())' in bot
assert 'dp.callback_query.outer_middleware(MaintenanceMiddleware())' in bot
print('PASS: messages, callbacks and inline callbacks blocked; admin bypass and off mode; opening menu does not toggle')
