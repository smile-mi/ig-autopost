#!/usr/bin/env python3
"""posts/<YYYYMMDD>/ 폴더의 JPG 카드(2~20장) + threads.txt 를 스레드 캐러셀로 게시한다.
표준 라이브러리만 사용. 이미 게시한 폴더(threads_published.json 존재)와 threads.txt 없는 폴더는 건너뛴다.
인스타 게시와 독립적으로 동작한다(인스타가 실패해도 스레드는 시도, 반대도 마찬가지).
환경변수: THREADS_TOKEN, THREADS_USER_ID, REPO(owner/name), BRANCH(기본 main),
          [선택] THREADS_MAX_ITEMS(기본 20), DRY_RUN=1, CHECK_ONLY=1(토큰 확인만)
"""
import json, os, sys, time, glob, urllib.request, urllib.parse, urllib.error

API = os.environ.get("THREADS_API_BASE", "https://graph.threads.net/v1.0").rstrip("/")
TOKEN = os.environ.get("THREADS_TOKEN", "")
UID = os.environ.get("THREADS_USER_ID") or "me"   # 비우면 토큰 주인 계정(me)
REPO = os.environ.get("REPO", "")
BRANCH = os.environ.get("BRANCH", "main")
RAW_BASE = os.environ.get("RAW_BASE", f"https://raw.githubusercontent.com/{REPO}/{BRANCH}").rstrip("/")
MAX_ITEMS = int(os.environ.get("THREADS_MAX_ITEMS", "20"))
MAX_TEXT = 500
DRY = os.environ.get("DRY_RUN") == "1"
SUMMARY = os.environ.get("GITHUB_STEP_SUMMARY")


def note(msg):
    print(msg)
    if SUMMARY:
        with open(SUMMARY, "a", encoding="utf-8") as f:
            f.write(msg + "\n\n")


def call(method, path, params):
    params = dict(params, access_token=TOKEN)
    url = f"{API}/{path}"
    if method == "GET":
        req = urllib.request.Request(url + "?" + urllib.parse.urlencode(params))
    else:
        req = urllib.request.Request(url, data=urllib.parse.urlencode(params).encode(), method="POST")
    try:
        with urllib.request.urlopen(req, timeout=60) as r:
            return json.loads(r.read())
    except urllib.error.HTTPError as e:
        body = e.read().decode(errors="replace")
        # 토큰이 로그에 찍히지 않게 URL은 출력하지 않는다
        note(f"스레드 API 오류 {e.code} ({method} {path}): {body[:500]}")
        raise SystemExit(1)


def wait_finished(cid, tries=30):
    for _ in range(tries):
        st = call("GET", cid, {"fields": "status,error_message"})
        s = st.get("status")
        if s == "FINISHED":
            return
        if s in ("ERROR", "EXPIRED"):
            note(f"컨테이너 {cid} 상태 {s}: {st.get('error_message', '')}")
            raise SystemExit(1)
        time.sleep(4)
    note(f"컨테이너 {cid} 처리 시간 초과")
    raise SystemExit(1)


def check_token():
    r = call("GET", "me", {"fields": "id,username"})
    note(f"스레드 토큰 확인 결과: username={r.get('username')}")
    if UID != "me" and r.get("id") != UID:
        note("THREADS_USER_ID 와 토큰의 계정이 달라요")
        raise SystemExit(1)


def publish_folder(folder):
    date = os.path.basename(folder.rstrip("/"))
    marker = os.path.join(folder, "threads_published.json")
    txt_path = os.path.join(folder, "threads.txt")
    if os.path.exists(marker):
        print(f"skip {date}: 스레드 이미 게시됨"); return False
    if not os.path.exists(txt_path):
        print(f"skip {date}: threads.txt 없음"); return False
    imgs = sorted(glob.glob(os.path.join(folder, "*.jpg")))
    text = open(txt_path, encoding="utf-8").read().strip()
    if len(imgs) < 2:
        note(f"{date}: JPG가 2장 미만"); raise SystemExit(1)
    if len(imgs) > MAX_ITEMS:
        note(f"{date}: {len(imgs)}장 > 스레드 상한 {MAX_ITEMS}장"); raise SystemExit(1)
    if len(text) > MAX_TEXT:
        note(f"{date}: 본문 {len(text)}자 > {MAX_TEXT}자"); raise SystemExit(1)
    urls = [f"{RAW_BASE}/posts/{date}/{urllib.parse.quote(os.path.basename(p))}" for p in imgs]
    print(f"{date}: 스레드 {len(imgs)}장 게시 준비")
    if DRY:
        print("DRY_RUN 본문:\n" + text); [print(u) for u in urls]; return False
    kids = []
    for u in urls:
        kids.append(call("POST", f"{UID}/threads", {"media_type": "IMAGE", "image_url": u, "is_carousel_item": "true"})["id"])
    for k in kids:
        wait_finished(k)
    car = call("POST", f"{UID}/threads", {"media_type": "CAROUSEL", "children": ",".join(kids), "text": text})["id"]
    wait_finished(car)
    media = call("POST", f"{UID}/threads_publish", {"creation_id": car})["id"]
    json.dump({"media_id": media, "at": time.strftime("%Y-%m-%d %H:%M:%S"), "items": len(imgs)},
              open(marker, "w"), ensure_ascii=False)
    note(f"스레드 게시 완료 {date}: media_id={media}, {len(imgs)}장")
    return True


if __name__ == "__main__":
    if not DRY and not (TOKEN and (REPO or os.environ.get("RAW_BASE"))):
        sys.exit("THREADS_TOKEN / REPO 가 필요해요")
    if not DRY:
        check_token()
    if os.environ.get("CHECK_ONLY") == "1":
        sys.exit(0)
    folders = [a for a in sys.argv[1:]] or sorted(d for d in glob.glob("posts/*") if os.path.isdir(d))
    failed = 0
    for f in folders:
        if os.path.exists(os.path.join(f, "threads_failed.json")):
            print(f"skip {f}: 이전 실패 기록됨(threads_failed.json)"); continue
        try:
            publish_folder(f)
        except SystemExit as e:
            failed += 1
            note(f"스레드 실패 {f}: {e.code}")
            if not DRY and os.path.isdir(f):
                json.dump({"error": str(e.code)[:800], "at": time.strftime("%Y-%m-%d %H:%M:%S")},
                          open(os.path.join(f, "threads_failed.json"), "w"), ensure_ascii=False)
    sys.exit(1 if failed else 0)
