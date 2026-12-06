import asyncio, json, sys, os
HA="ws://ha.example.lan/api/websocket"
TOKEN=open(os.path.expanduser("~/.config/tent/ha_token.txt")).read().strip()
async def call(msgs):
    import websockets
    out=[]
    async with websockets.connect(HA, max_size=None) as ws:
        await ws.recv()
        await ws.send(json.dumps({"type":"auth","access_token":TOKEN}))
        r=json.loads(await ws.recv())
        if r.get("type")!="auth_ok": raise SystemExit("auth failed")
        for i,m in enumerate(msgs,1):
            m=dict(m); m["id"]=i
            await ws.send(json.dumps(m))
            while True:
                r=json.loads(await asyncio.wait_for(ws.recv(), m.pop("_timeout",600) if False else 600))
                if r.get("id")==i and r.get("type")=="result":
                    out.append(r); break
    return out
def run(msgs): return asyncio.run(call(msgs))
