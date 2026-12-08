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
