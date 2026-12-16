#!/usr/bin/env python3
"""posts/<YYYYMMDD>/ 폴더의 JPG 카드(2~20장) + threads.txt 를 스레드 캐러셀로 게시한다.
표준 라이브러리만 사용. 이미 게시한 폴더(threads_published.json 존재)와 threads.txt 없는 폴더는 건너뛴다.
인스타 게시와 독립적으로 동작한다(인스타가 실패해도 스레드는 시도, 반대도 마찬가지).
환경변수: THREADS_TOKEN, THREADS_USER_ID, REPO(owner/name), BRANCH(기본 main),
          [선택] THREADS_MAX_ITEMS(기본 20), DRY_RUN=1, CHECK_ONLY=1(토큰 확인만)
"""
import datetime, json, os, sys, time, glob, urllib.request, urllib.parse, urllib.error

API = os.environ.get("THREADS_API_BASE", "https://graph.threads.net/v1.0").rstrip("/")
TOKEN = os.environ.get("THREADS_TOKEN", "")
UID = os.environ.get("THREADS_USER_ID") or "me"   # 비우면 토큰 주인 계정(me)
REPO = os.environ.get("REPO", "")
BRANCH = os.environ.get("BRANCH", "main")
RAW_BASE = os.environ.get("RAW_BASE", f"https://raw.githubusercontent.com/{REPO}/{BRANCH}").rstrip("/")
MAX_ITEMS = int(os.environ.get("THREADS_MAX_ITEMS", "20"))
MAX_TEXT = 500
# 컨테이너가 FINISHED 가 된 직후 바로 게시하면 "Media Not Found"(code 24 / subcode 4279009)가
# 가끔 난다. Meta 안내대로 게시 전에 잠시 기다린다.
PUBLISH_WAIT = int(os.environ.get("THREADS_PUBLISH_WAIT", "30"))
MEDIA_NOT_FOUND_SUBCODE = 4279009
DRY = os.environ.get("DRY_RUN") == "1"
SUMMARY = os.environ.get("GITHUB_STEP_SUMMARY")


class ApiError(SystemExit):
    """스레드 API 오류. SystemExit 의 code 에 사람이 읽을 메시지를 담는다(threads_failed.json 에 기록됨)."""
    def __init__(self, msg, status=None, code=None, subcode=None):
        super().__init__(msg)
        self.status, self.api_code, self.subcode = status, code, subcode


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
        code = subcode = None
        detail = body[:300]
        try:
            err = json.loads(body).get("error", {})
            code, subcode = err.get("code"), err.get("error_subcode")
            detail = err.get("error_user_msg") or err.get("message") or detail
        except Exception:
            pass
        raise ApiError(f"API 오류 {e.code} ({method} {path}) code={code} subcode={subcode}: {detail}",
                       e.code, code, subcode)


def wait_finished(cid, tries=30):
    for _ in range(tries):
        st = call("GET", cid, {"fields": "status,error_message"})
        s = st.get("status")
        if s == "FINISHED":
            return
        if s in ("ERROR", "EXPIRED"):
            msg = f"컨테이너 {cid} 상태 {s}: {st.get('error_message', '')}"
            note(msg)
            raise SystemExit(msg)
        time.sleep(4)
    msg = f"컨테이너 {cid} 처리 시간 초과"
    note(msg)
    raise SystemExit(msg)


def find_recent_post(text, since):
    """since(epoch) 이후 올라온 캐러셀 중 본문이 같은 글의 id. 없거나 조회 실패면 None."""
    try:
        r = call("GET", f"{UID}/threads", {"fields": "id,media_type,text,timestamp", "limit": "10"})
    except SystemExit:
        return None
    want = text.strip()
    for p in r.get("data", []):
        if p.get("media_type") != "CAROUSEL_ALBUM" or (p.get("text") or "").strip() != want:
            continue
        try:
            ts = datetime.datetime.strptime(p.get("timestamp", ""), "%Y-%m-%dT%H:%M:%S%z").timestamp()
        except ValueError:
            ts = since  # 시각을 못 읽으면 본문 일치만으로 판단
        if ts >= since - 120:
            return p.get("id")
    return None


def publish_container(car, text, since):
    """threads_publish 호출. Media Not Found 면 실제로 올라갔는지 확인하고, 안 올라갔을 때만 한 번 재시도한다."""
    for attempt in (1, 2):
        try:
            return call("POST", f"{UID}/threads_publish", {"creation_id": car})["id"]
        except ApiError as e:
            if e.subcode != MEDIA_NOT_FOUND_SUBCODE:
                raise
            note(f"Media Not Found ({attempt}차): 실제 게시 여부 확인 중")
            time.sleep(15)
            found = find_recent_post(text, since)
            if found:
                note(f"오류 응답이었지만 실제로는 게시됨: media_id={found}")
                return found
            if attempt == 2:
                raise
            note(f"게시된 글 없음: {PUBLISH_WAIT}초 뒤 한 번 다시 시도")
            time.sleep(PUBLISH_WAIT)


def check_token():
    r = call("GET", "me", {"fields": "id,username"})
    note(f"스레드 토큰 확인 결과: username={r.get('username')}")
    if UID != "me" and r.get("id") != UID:
        msg = "THREADS_USER_ID 와 토큰의 계정이 달라요"
        note(msg)
        raise SystemExit(msg)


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
    for bad, msg in ((len(imgs) < 2, f"{date}: JPG가 2장 미만"),
                     (len(imgs) > MAX_ITEMS, f"{date}: {len(imgs)}장 > 스레드 상한 {MAX_ITEMS}장"),
                     (len(text) > MAX_TEXT, f"{date}: 본문 {len(text)}자 > {MAX_TEXT}자")):
        if bad:
            note(msg); raise SystemExit(msg)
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
    since = time.time()
    time.sleep(PUBLISH_WAIT)
    media = publish_container(car, text, since)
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
