"""Показывает контекст сообщения: peek_ctx.py CHANNEL_ID MESSAGE_ID."""
import sys, asyncio, json
from pathlib import Path
sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "scripts"))
from tg_common import build_client
from telethon.tl.types import PeerChannel
async def main():
    cid=int(sys.argv[1]); mid=int(sys.argv[2])
    client, _ = build_client()
    await client.connect()
    ent = await client.get_input_entity(PeerChannel(cid))
    msgs = await client.get_messages(ent, min_id=mid-40, max_id=mid+1, limit=40)
    for m in reversed(msgs):
        s = await m.get_sender() if m.sender_id else None
        name = (getattr(s,'first_name',None) or getattr(s,'title','') or '') + ' ' + (getattr(s,'last_name','') or '')
        print(json.dumps({"id":m.id,"reply_to":m.reply_to_msg_id,"sid":m.sender_id,"u":getattr(s,'username',None),"n":name.strip(),"t":(m.message or '')[:300]}, ensure_ascii=False))
    await client.disconnect()
asyncio.run(main())
