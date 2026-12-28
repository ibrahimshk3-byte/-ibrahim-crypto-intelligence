"""Run locally. Token is not saved or logged."""
from getpass import getpass
from bot import request
def main():
    token=getpass("BotFather token (hidden): ").strip()
    if not token or ":" not in token:
        print("Invalid token format."); return
    try:
        data=request("https://api.telegram.org/bot"+token+"/getUpdates",retries=0)
        ids={u["message"]["chat"]["id"] for u in data.get("result",[]) if "message" in u and "chat" in u["message"]}
        if ids:
            for cid in sorted(ids): print("Telegram chat ID:",cid)
        else: print("No recent messages. Send /start or another message to your bot and retry.")
    except Exception:
        print("Telegram unavailable or token invalid. Check connection; never share your token.")
if __name__=="__main__": main()
