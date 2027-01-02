#!/usr/bin/env python3
"""Проверка реального членства в чатах. Без флагов только показывает статус.
С --join вступает не больше чем в один публичный чат в час."""
import asyncio, json, sys
from datetime import datetime, timezone
LOG = None
from pathlib import Path
sys.path.insert(0, str(Path(__file__).resolve().parent.parent / 'scripts'))
from tg_common import build_client, normalize_chat_ref, init_db, load_json, utc_now_iso
from telethon import errors
from telethon.tl.functions.channels import JoinChannelRequest

BASE = Path(__file__).resolve().parent.parent
LOG = BASE/'data'/'join_attempts.json'
SKIP = set(json.loads(sys.argv[1])) if len(sys.argv) > 1 else set()
DO_JOIN = '--join' in sys.argv

async def main():
    cfg = load_json(BASE/'data'/'config.json', {})
    refs = [normalize_chat_ref(c) for c in cfg.get('chats', [])]
    client, mode = build_client()
    await client.connect()
    if not await client.is_user_authorized():
        print(json.dumps({'status':'unauthorized'})); return
    member_ids = set(); member_users = set()
    async for d in client.iter_dialogs():
        e = d.entity
        if getattr(e, 'left', False): continue
        member_ids.add(e.id)
        if getattr(e,'username',None): member_users.add(e.username.lower())
        for u in getattr(e,'usernames',None) or []:
            member_users.add(u.username.lower())
    real, notmember = [], []
    for r in refs:
        if r['kind']=='public' and r['value'].lower() in member_users: real.append(r['key'])
        else: notmember.append(r)
    out = {'status':'ok','members':len(real),'not_members':len(notmember)}
    log = json.loads(LOG.read_text()) if LOG.exists() else {"attempts": [], "flood_until": None}
    now = datetime.now(timezone.utc)
    realset=set(real)
    attempted={a['chat'] for a in log['attempts']}
    skipped=SKIP
    out['removed']=[a['chat'] for a in log['attempts'] if a['status']=='joined' and a['chat'] not in realset]
    out['pending_approval']=[a['chat'] for a in log['attempts'] if a['status']=='pending_approval' and a['chat'] not in realset]
    def save():
        tmp=LOG.with_suffix('.tmp')
        tmp.write_text(json.dumps(log,ensure_ascii=False,indent=2))
        tmp.replace(LOG)
    if DO_JOIN:
        last=max((datetime.fromisoformat(a['at']) for a in log['attempts']),default=None)
        flood=datetime.fromisoformat(log['flood_until']) if log.get('flood_until') else None
        if flood and now<flood:
            out['skipped']='flood_wait'
        elif last and (now-last).total_seconds()<3600:
            out['skipped']='less_than_one_hour'
        else:
            for r in notmember:
                if r['key'] in skipped or r['key'] in attempted or r['kind']!='public': continue
                a={'chat':r['key'],'at':datetime.now(timezone.utc).isoformat(),'status':'started'}
                log['attempts'].append(a);save()
                try:
                    ent=await client.get_entity(r['value'])
                    count=getattr(ent,'participants_count',None)
                    if count is not None and count<1000:
                        a['status']='too_small';out['too_small']=r['key']
                    elif getattr(ent,'join_request',False):
                        try:
                            await client(JoinChannelRequest(ent))
                            a['status']='pending_approval';out['join_request']=r['key']
                        except errors.InviteRequestSentError:
                            a['status']='pending_approval';out['join_request']=r['key']
                    else:
                        await client(JoinChannelRequest(ent))
                        a['status']='joined';out['joined']=r['key'];out['title']=getattr(ent,'title','')
                except errors.FloodWaitError as e:
                    from datetime import timedelta
                    log['flood_until']=(datetime.now(timezone.utc)+timedelta(seconds=e.seconds)).isoformat()
                    log['attempts'].remove(a)
                    out['flood_wait_seconds']=e.seconds;out['flood_chat']=r['key']
                except errors.InviteRequestSentError:
                    a['status']='pending_approval';out['join_request']=r['key']
                except Exception as e:
                    a['status']='error';a['error']=type(e).__name__
                    out['error_chat']=r['key'];out['error']=type(e).__name__+': '+str(e)[:200]
                finally:
                    save()
                break
    save()
    await client.disconnect()
    print(json.dumps(out, ensure_ascii=False))
if __name__ == '__main__':
    import fcntl
    with open(BASE/'data'/'join.lock','w') as lock:
        fcntl.flock(lock,fcntl.LOCK_EX|fcntl.LOCK_NB)
        asyncio.run(main())
