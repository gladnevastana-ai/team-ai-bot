"""Bounded text checkpoints for native AnyAIChat conversations."""
import asyncio
import json
import logging
import os
import sqlite3
from contextlib import closing
import tbm_memory as memory

log = logging.getLogger('tbm.stability')
MAX_MESSAGES = 24
MAX_BYTES = 48_000


def clean_history(items):
    out = []
    for item in items[-MAX_MESSAGES:]:
        if not isinstance(item, dict):
            continue
        role = item.get('role')
        if role == 'model':
            role = 'assistant'
        text = item.get('content')
        if role in ('user', 'assistant') and isinstance(text, str) and text:
            out.append({'role': role, 'content': text[:6000]})
    # Never carry a pending user prompt or a leading orphan assistant.
    while out and out[-1]['role'] != 'assistant':
        out.pop()
    while out and (out[0]['role'] != 'user' or len(json.dumps(out, ensure_ascii=False).encode()) > MAX_BYTES):
        out.pop(0)
    return out


def checkpoint(uid, history=None, clear=False):
    with closing(sqlite3.connect(memory.DB, timeout=3)) as c, c:
        c.execute('CREATE TABLE IF NOT EXISTS tbm_active_text (user_id INTEGER PRIMARY KEY, history TEXT NOT NULL)')
        if clear:
            c.execute('DELETE FROM tbm_active_text WHERE user_id=?', (int(uid),))
        elif history is not None:
            safe = clean_history(history)
            if safe:
                c.execute('INSERT INTO tbm_active_text VALUES (?,?) ON CONFLICT(user_id) DO UPDATE SET history=excluded.history', (int(uid), json.dumps(safe, ensure_ascii=False)))
            else:
                c.execute('DELETE FROM tbm_active_text WHERE user_id=?', (int(uid),))
        else:
            row = c.execute('SELECT history FROM tbm_active_text WHERE user_id=?', (int(uid),)).fetchone()
            return clean_history(json.loads(row[0])) if row else []


async def save(update, context):
    try:
        session = context.user_data.get('chat_session')
        if session is not None:
            await asyncio.to_thread(checkpoint, update.effective_user.id, session.get_history_as_dicts())
        else:
            await asyncio.to_thread(checkpoint, update.effective_user.id, clear=True)
    except Exception as exc:
        log.warning('TBM checkpoint failed: %s', type(exc).__name__)


async def clear(update):
    try:
        await asyncio.to_thread(checkpoint, update.effective_user.id, clear=True)
    except Exception as exc:
        log.warning('TBM checkpoint clear failed: %s', type(exc).__name__)


async def resume(update, context):
    # Imports deferred until native handlers and DB are initialized.
    from tbm_pro import authorized
    from handlers.conversation import reply_and_new_message
    from handlers.common import _get_pool
    from database.database import get_user, set_active_provider, set_user_provider_settings, update_user_settings
    if not authorized(update):
        return None
    uid = update.effective_user.id
    try:
        pool = _get_pool(context)
        user = await get_user(pool, uid)
        if not user:
            await pool.execute('INSERT OR IGNORE INTO users(user_id) VALUES (?)', (uid,))
            await set_active_provider(pool, uid, 'openai')
            await set_user_provider_settings(pool, uid, 'openai', model_name='gpt-4o')
            await update_user_settings(pool, uid, model_name='gpt-4o', grounding=0, language='ru')
            user = await get_user(pool, uid)
        if not context.user_data.get('chat_session') and not context.user_data.get('conversation_id'):
            history = await asyncio.to_thread(checkpoint, uid)
            context.user_data['tbm_resume_history'] = history
            log.info('TBM auto session restored text_messages=%d', len(history))
        # Use local router, never require user to enter a key.
        context.user_data.update(active_provider='openai', model_name='gpt-4o', api_key=os.environ['LITELLM_MASTER_KEY'])
        context.user_data.setdefault('web_search', False)
        return await reply_and_new_message(update, context)
    except Exception as exc:
        log.warning('TBM session recovery failed: %s', type(exc).__name__)
        await update.effective_message.reply_text('Не удалось восстановить чат. Попробуйте /start или /status. Сохранённые заметки не удалены.')
        return None
