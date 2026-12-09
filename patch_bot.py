from pathlib import Path
import ast

root = Path('/app/bot')

def edit(name, transform):
    p = root / name
    old = p.read_text(encoding='utf-8')
    new = transform(old)
    ast.parse(new)
    p.write_text(new, encoding='utf-8')
    print('TBM patched:', name, flush=True)

def onboarding(s):
    a = s.index('    user = await get_user(pool, user_id)', s.index('async def start('))
    b = s.index('    # Handle deep-link:', a)
    return s[:a] + '''    import os
    from database.database import set_active_provider, set_user_provider_settings, update_user_settings
    await pool.execute("INSERT OR IGNORE INTO users(user_id) VALUES (?)", (user_id,))
    await set_active_provider(pool, user_id, "openai")
    await set_user_provider_settings(pool, user_id, "openai", model_name="gpt-4o")
    await update_user_settings(pool, user_id, model_name="gpt-4o", grounding=0, language="ru")
    user = await get_user(pool, user_id)
    context.user_data.update(active_provider="openai", model_name="gpt-4o",
                             api_key=os.environ["LITELLM_MASTER_KEY"], web_search=False,
                             system_instruction=user.get("system_instruction"), chat_session=None)
''' + s[b:]

def common(s):
    marker = '    from database.database import get_user_api_key, get_user'
    assert s.count(marker) == 1
    return s.replace(marker, '''    import os
    if context.user_data.get("active_provider") == "openai":
        return os.environ["LITELLM_MASTER_KEY"]
''' + marker)

def provider(s):
    marker = 'return AsyncOpenAI(api_key=api_key)'
    assert s.count(marker) == 1
    return s.replace(marker, 'return __import__("tbm_fast").make_client()')

edit('handlers/onboarding.py', onboarding)
edit('handlers/common.py', common)
edit('providers/openai_provider.py', provider)

def professional(s):
    tree=ast.parse(s); lines=s.splitlines(keepends=True); pos=0
    for n in tree.body:
        if isinstance(n,ast.Expr) and isinstance(n.value,ast.Constant) and isinstance(n.value.value,str) or isinstance(n,ast.ImportFrom) and n.module=='__future__':pos=n.end_lineno
        else:break
    lines.insert(pos,'\nimport tbm_pro\ntbm_pro.install()\n')
    return ''.join(lines)
edit('main.py',professional)

# 2.5.2: native conversation state is intentionally not pickled. Register a
# plain-text entry point only when no conversation state exists.
def stability_main(s):
    marker='        CommandHandler("start", start),'
    a=s.index('def entry_points():'); b=s.index('def states():',a)
    part=s[a:b]
    assert part.count(marker)==1
    part=part.replace(marker,marker+'\n        MessageHandler(filters.TEXT & ~filters.COMMAND, __import__("tbm_stability").resume),')
    s=s[:a]+part+s[b:]
    assert s.count('allow_reentry=True')==1
    s=s.replace('allow_reentry=True','allow_reentry=False')
    # /start remains a fallback, and plain text from the main menu enters chat.
    marker='        CHOOSING: ['
    assert s.count(marker)==1
    s=s.replace(marker,marker+'\n            MessageHandler(filters.TEXT & ~filters.COMMAND, __import__("tbm_stability").resume),')
    return s

def stability_conversation(s):
    marker='            history: list[dict] = []'
    assert s.count(marker)==1
    s=s.replace(marker,'            history: list[dict] = context.user_data.get("tbm_resume_history", [])')
    marker='        context.user_data["last_ai_chat_id"] = last_btn_msg.chat_id'
    assert s.count(marker)==1
    s=s.replace(marker,marker+'\n        await __import__("tbm_stability").save(update, context)')
    marker='            context.user_data["chat_session"] = chat_session'
    assert s.count(marker)==1
    s=s.replace(marker,marker+'\n            context.user_data.pop("tbm_resume_history", None)')
    s=s.replace('Save & Menu','Сохранить и меню').replace('Menu"), callback_data="Start_Again','Меню"), callback_data="Start_Again')
    s=s.replace('New conversation started. Send your first message.','Новый диалог. Напишите сообщение.').replace('Continuing conversation. Send your message.','Продолжаем диалог. Напишите сообщение.')
    # Explicit new chat with no selected saved conversation clears checkpoint.
    marker='    if conv_id:\n        message_content ='
    assert s.count(marker)==1
    s=s.replace(marker,'    if not conv_id:\n        await __import__("tbm_stability").clear(update)\n        context.user_data.pop("tbm_resume_history", None)\n'+marker)
    return s

edit('main.py',stability_main)
edit('handlers/conversation.py',stability_conversation)
