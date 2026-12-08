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
    return s.replace(marker, 'return AsyncOpenAI(api_key=__import__("os").environ["LITELLM_MASTER_KEY"], base_url="http://127.0.0.1:4000/v1", timeout=60, max_retries=0)')

edit('handlers/onboarding.py', onboarding)
edit('handlers/common.py', common)
edit('providers/openai_provider.py', provider)
