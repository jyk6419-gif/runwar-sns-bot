"""RUN WAR SNS bot: posts today's approved item once to each platform. Python stdlib only."""
import base64, hashlib, json, os, subprocess, sys, time, urllib.error, urllib.parse, urllib.request, uuid
from datetime import datetime, timedelta, timezone
E = os.environ.get
ROOT = os.path.dirname(os.path.abspath(__file__))
STATE = os.path.join(ROOT, "posted.json")
XFILE = os.path.join(ROOT, "x_token.enc.json")
IG, TH, FB, X = (E("IG_API", "https://graph.instagram.com/v26.0"), E("TH_API", "https://graph.threads.net/v1.0"),
                 E("FB_API", "https://graph.facebook.com/v26.0"), E("X_API", "https://api.x.com/2"))
WAIT = float(E("POLL_SECONDS", "5"))
NEEDS = {"instagram": ["IG_TOKEN"], "threads": ["TH_TOKEN"], "facebook": ["FB_PAGE_ID", "FB_PAGE_TOKEN"],
         "x": ["X_CLIENT_ID", "X_CLIENT_SECRET", "X_REFRESH_TOKEN"]}

def call(method, url, data=None, headers=None):
    req = urllib.request.Request(url, data=data, method=method, headers=headers or {})
    try:
        with urllib.request.urlopen(req, timeout=60) as r:
            return json.load(r)
    except urllib.error.HTTPError as e:   # body only: never print the URL or headers, they hold keys
        raise RuntimeError(f"HTTP {e.code}: {e.read().decode('utf-8', 'replace')[:400]}") from None

def meta(method, url, token, /, **p):
    h = {"Authorization": f"Bearer {token}"}
    if method == "GET":
        return call("GET", url + "?" + urllib.parse.urlencode(p), headers=h)
    return call("POST", url, urllib.parse.urlencode(p).encode(), h)

def ready(url, token, field):
    for _ in range(24):
        s = meta("GET", url, token, fields=field)[field]
        if s in ("FINISHED", "PUBLISHED"): return
        if s in ("ERROR", "EXPIRED"): raise RuntimeError(f"image was not accepted: {s}")
        time.sleep(WAIT)
    raise RuntimeError("image was not ready in time")

def instagram(text, url, path):
    t = E("IG_TOKEN"); c = meta("POST", f"{IG}/me/media", t, image_url=url, caption=text)["id"]
    ready(f"{IG}/{c}", t, "status_code")
    return meta("POST", f"{IG}/me/media_publish", t, creation_id=c)["id"]

def threads(text, url, path):
    t = E("TH_TOKEN"); c = meta("POST", f"{TH}/me/threads", t, media_type="IMAGE", image_url=url, text=text)["id"]
    ready(f"{TH}/{c}", t, "status")
    return meta("POST", f"{TH}/me/threads_publish", t, creation_id=c)["id"]

def facebook(text, url, path):
    r = meta("POST", f"{FB}/{E('FB_PAGE_ID')}/photos", E("FB_PAGE_TOKEN"), url=url, caption=text)
    return r.get("post_id") or r["id"]

def crypt(data, mode):
    """AES-256 through openssl; the key is the app's client secret, which exists only in GitHub Secrets."""
    r = subprocess.run(["openssl", "enc", mode, "-aes-256-cbc", "-pbkdf2", "-iter", "600000", "-a", "-A", "-pass", "env:X_CLIENT_SECRET"],
                       input=data.encode(), capture_output=True)
    if r.returncode: raise RuntimeError("could not read or write the saved X token")
    return r.stdout.decode()

def x_token():
    """X refresh tokens work once: save the new one, encrypted, before anything else is done."""
    seed = E("X_REFRESH_TOKEN"); tag = hashlib.sha256(seed.encode()).hexdigest()[:16]; refresh = seed
    if os.path.exists(XFILE):
        saved = json.load(open(XFILE))
        if saved["seed"] == tag: refresh = crypt(saved["token"], "-d")   # a newly entered secret wins over the file
    basic = base64.b64encode(f"{E('X_CLIENT_ID')}:{E('X_CLIENT_SECRET')}".encode()).decode()
    r = call("POST", f"{X}/oauth2/token", urllib.parse.urlencode({"grant_type": "refresh_token", "refresh_token": refresh}).encode(),
             {"Authorization": f"Basic {basic}", "Content-Type": "application/x-www-form-urlencoded"})
    if r.get("refresh_token"):
        with open(XFILE, "w") as f: json.dump({"seed": tag, "token": crypt(r["refresh_token"], "-e")}, f)
    return r["access_token"]

def x(text, url, path):
    auth = {"Authorization": f"Bearer {x_token()}"}
    b = uuid.uuid4().hex; img = open(path, "rb").read()
    body = (f'--{b}\r\nContent-Disposition: form-data; name="media_category"\r\n\r\ntweet_image\r\n'
            f'--{b}\r\nContent-Disposition: form-data; name="media"; filename="image.jpg"\r\nContent-Type: image/jpeg\r\n\r\n'
            ).encode() + img + f"\r\n--{b}--\r\n".encode()
    m = call("POST", f"{X}/media/upload", body, {**auth, "Content-Type": f"multipart/form-data; boundary={b}"})["data"]["id"]
    return call("POST", f"{X}/tweets", json.dumps({"text": text, "media": {"media_ids": [m]}}).encode(),
                {**auth, "Content-Type": "application/json"})["data"]["id"]

def main():
    today = E("POST_DATE") or datetime.now(timezone(timedelta(hours=9))).strftime("%Y-%m-%d")
    live = E("LIVE") == "yes"
    item = next((p for p in json.load(open(os.path.join(ROOT, "posts.json"), encoding="utf-8")) if p["date"] == today), None)
    if not item: print(f"{today}: no post planned"); return 0
    if item.get("approved") is not True: print(f"{today}: NOT approved, nothing posted"); return 0
    done = json.load(open(STATE, encoding="utf-8")) if os.path.exists(STATE) else {}
    path = os.path.join(ROOT, "images", item["image"]); url = E("IMAGE_BASE", "").rstrip("/") + "/" + item["image"]
    if not os.path.exists(path): print(f"image missing: {item['image']}"); return 1
    failed = 0
    for name, fn in (("instagram", instagram), ("threads", threads), ("facebook", facebook), ("x", x)):
        if done.get(today, {}).get(name): print(f"{name}: already posted"); continue
        if not all(E(k) for k in NEEDS[name]): print(f"{name}: not connected yet, skipped"); continue
        if not live: print(f"{name}: TEST ONLY, would post"); continue
        try:
            done.setdefault(today, {})[name] = fn(item["text"], url, path); print(f"{name}: posted")
        except Exception as e:
            failed += 1; print(f"{name}: FAILED {e}")
        with open(STATE, "w", encoding="utf-8") as f: json.dump(done, f, indent=1)
    return 1 if failed else 0

if __name__ == "__main__": sys.exit(main())
