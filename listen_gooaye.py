"""股癌每集「分段聆聽」整理 → gooaye.json(整理文字)+ gooaye_picks.json(他提到的個股,結構化)

r1242(2027-01-01)整支重寫。原因:舊版把整集 50 分鐘的音檔一次丟給模型,模型只聽了開頭幾分鐘
(業配+閒聊),後面整段是憑常識編的:EP727 把「華碩服務 Plus」業配當成個股偏多、EP726 實際在講
美國 S.6088 出口管制與浸潤式 DUV,整理卻寫成「台積電/記憶體族群/散熱族群 偏多」——後兩個還是
提示詞裡的範例字眼被照抄。這違反「網站不能給錯誤訊息」。

新做法(每一步都有檢查,過不了就不存檔,寧可沒有也不要錯的):
  1. 節目 RSS 取集數與 mp3 → ffmpeg 切成每段 10 分鐘(單聲道 16k,約 2.4 MB)。
  2. 每段各問一次 Gemini,只准寫「這一段實際聽到的」,回 JSON:主題、市場看法、提到的個股(要附原話)。
     檢查:模型回報的輸入 token 數要跟音檔長度對得上(沒讀到音檔就不算)、要有主題內容。
  3. 整理文字由程式把各段照順序拼起來(不再請模型「總結」——那一步最容易編)。業配段落整段丟掉。
  4. 個股:代號對站內股票名單(名稱與代號對不上就以名稱為準,查不到就不寫代號);沒有原話的不收。
需要 Secret:GEMINI_KEY(免費 Gemini 金鑰)。排程:每 2 小時(gooaye.yml)。
環境變數 BACKFILL=N:近 20 集裡還不是逐字稿版(v5)的,由新到舊這一班重聽 N 集(最多 5)。排程預設 1。"""
import base64, glob, json, os, re, subprocess, sys, tempfile, time
import requests

GA_ID  = "1500839292"
KEY    = os.environ.get("GEMINI_KEY", "").strip()
MODELS = ["gemini-2.5-flash", "gemini-3.8-flash", "gemini-3.5-flash-lite"]   # 免費額度各自獨立:限流/過載就換下一個
OUT    = "gooaye.json"
PICKS  = "gooaye_picks.json"
UA     = {"User-Agent": "Mozilla/5.0 (gooaye-digest; personal dashboard)"}
SEG    = 600          # 每段秒數
TOK_PER_SEC = 32      # Gemini 音訊:每秒約 32 token
STANCES = ("偏多", "偏空", "中性", "只是舉例")

def log(*a): print(*a, flush=True)

# ── 集數(節目 RSS:權威源、零快取延遲) ─────────────────────────────
def episodes(limit=30):
    j = requests.get(f"https://itunes.apple.com/lookup?id={GA_ID}", headers=UA, timeout=20).json()
    feed = ((j.get("results") or [{}])[0]).get("feedUrl")
    if not feed: return []
    xml = requests.get(feed, headers=UA, timeout=40).text
    out = []
    for blk in re.findall(r"<item>(.*?)</item>", xml, re.S)[:limit]:
        def tag(t):
            mm = re.search(rf"<{t}[^>]*>(.*?)</{t}>", blk, re.S)
            v = (mm.group(1) if mm else "").strip()
            return re.sub(r"^<!\[CDATA\[(.*)\]\]>$", r"\1", v, flags=re.S).strip()
        title = tag("title")
        enc = (re.search(r'<enclosure[^>]*url="([^"]+)"', blk) or [None, ""])[1].replace("&amp;", "&")
        iso = ""
        try:
            from email.utils import parsedate_to_datetime
            iso = parsedate_to_datetime(tag("pubDate")).strftime("%Y-%m-%dT%H:%M:%SZ")
        except Exception: pass
        ep_no = (re.search(r"EP\s?(\d+)", title, re.I) or [None, None])[1]
        if title and enc and ep_no:
            out.append({"t": title, "ep": ep_no, "dt": iso, "mp3": enc, "link": tag("link") or enc})
    return out

# ── 切段 ─────────────────────────────────────────────────────────────
def need_ffmpeg():
    """GitHub 的機器沒有內建 ffmpeg:真的要聽新集時才裝(平常同集已整理直接結束,不花這 30 秒)"""
    import shutil
    if shutil.which("ffmpeg") and shutil.which("ffprobe"): return
    log("  安裝 ffmpeg…")
    subprocess.run("sudo apt-get update -qq && sudo apt-get install -y -qq ffmpeg", shell=True, check=True, timeout=600,
                   stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)

def split_audio(mp3_url):
    need_ffmpeg()
    log(f"  下載音檔 {mp3_url[:80]}…")
    ar = requests.get(mp3_url, headers=UA, timeout=300); ar.raise_for_status()
    d = tempfile.mkdtemp(prefix="ga_")
    src = os.path.join(d, "in.mp3")
    with open(src, "wb") as f: f.write(ar.content)
    subprocess.run(["ffmpeg", "-v", "error", "-y", "-i", src, "-ac", "1", "-ar", "16000", "-b:a", "32k",
                    "-f", "segment", "-segment_time", str(SEG), "-reset_timestamps", "1", os.path.join(d, "c%02d.mp3")],
                   check=True, timeout=900)
    segs = []
    for p in sorted(glob.glob(os.path.join(d, "c*.mp3"))):
        try:
            dur = float(subprocess.run(["ffprobe", "-v", "error", "-show_entries", "format=duration", "-of", "csv=p=0", p],
                                       capture_output=True, text=True, timeout=60).stdout.strip() or 0)
        except Exception: dur = 0
        if dur >= 20: segs.append((open(p, "rb").read(), dur))
    log(f"  音檔 {len(ar.content)/1e6:.1f} MB → {len(segs)} 段,共 {sum(x[1] for x in segs)/60:.0f} 分鐘")
    return segs

# ── 每段聆聽 ─────────────────────────────────────────────────────────
T_PROMPT = """這是台股 Podcast「股癌」(主持人謝孟恭)的一段錄音。請把你聽到的話完整聽寫成繁體中文逐字稿:
從第一句寫到最後一句,不要摘要、不要省略、不要加小標或說明;英文公司名、產品名、代號照他唸的寫成英文;
聽不清楚的地方寫(聽不清),不要自己補內容。只輸出逐字稿本身。"""

HEAD_AUDIO = """這是台股 Podcast「股癌」(主持人謝孟恭){title} 的第 {k}/{n} 段,大約是節目的第 {a}~{b} 分鐘。
請「只根據你在這段音檔裡實際聽到的話」作答,用繁體中文,輸出一個 JSON 物件,不要有其他文字。
{prev}"""
HEAD_TEXT = """下面是台股 Podcast「股癌」(主持人謝孟恭){title} 第 {k}/{n} 段(大約第 {a}~{b} 分鐘)的逐字稿,是語音辨識的結果。
請「只根據這份逐字稿」作答,用繁體中文,輸出一個 JSON 物件,不要有其他文字("heard" 給 true)。
注意:語音辨識常把公司名、英文名詞聽寫錯(同音字、英文被寫成別的詞)。請依上下文還原成正確的名稱;還原不了的就照逐字稿寫,
並在 name 後面加「(聽寫不確定)」。"quote" 和 "first" 必須從逐字稿「原封不動」複製一段,不可以改字。
{prev}
【逐字稿開始】
{text}
【逐字稿結束】
"""
PROMPT = """
JSON 欄位:
- "heard": 你有沒有實際聽到這段音檔的人聲內容(true/false)。聽不到就只回 {"heard": false}。
- "first": 這一段開頭主持人講的第一句話(照他說的,10~30 字)。
- "topics": 陣列,依時間順序,每個主題一個物件:
    "title": 小標(10 字內);
    "detail": 他實際講了什麼,3~6 句,要有他講的具體數字、公司名、事件、比喻和他的結論;
    "ad": 這個主題是不是廠商業配/廣告/贊助(true/false)。節目開頭通常有一段業配。
- "market": 他在這一段對大盤、資金、產業循環的判斷和他給的理由(2~5 句)。這一段沒講就給空字串。
- "stocks": 陣列,他在這一段「以投資的角度」談到的上市櫃公司、美股公司或產業族群,每個一個物件:
    "name": 公司名或族群名(照他說的;公司請寫常用簡稱);
    "code": 台股 4 碼代號或美股代號;你不確定就給空字串,不可以猜;
    "type": "個股" 或 "族群";
    "stance": 他的態度,只能是 "偏多"、"偏空"、"中性"、"只是舉例" 其中之一;
    "holds": 他有沒有說自己的部位,只能是 "有持有"、"有買進"、"有賣出或減碼"、"沒說" 其中之一;
    "quote": 他講到這個標的時的原話(照他說的,15~60 字,連續的一段);
    "why": 他的理由或邏輯(1~2 句)。
- "follow": 陣列,他說接下來要觀察的事件或數據(每項一句);沒有就給空陣列。

嚴格規則:
1. 業配/廣告裡出現的品牌、產品、公司,一律不可以放進 stocks。
   不是投資標的的東西(酒、餐廳、旅遊景點、日用品、球隊、人名)也不可以放進 stocks,就算他說便宜、值得買。
2. 聽眾來信裡提到的股票,只有主持人有回應自己的看法才列,stance 依主持人的回答。
3. 他沒講的不要補。這一段如果完全沒談到投資標的,stocks 就給空陣列——這很正常,不要硬湊。
4. 不要寫任何你從別處知道、但他在這段沒說的公司近況、財報或展望。"""

def transcribe(audio, dur):
    """逐字聽寫一段 → (文字, model) 或 (None, None)。檢查:輸入 token 數對得上音檔長度、字數對得上說話時間。"""
    body = {"contents": [{"role": "user", "parts": [
                {"inline_data": {"mime_type": "audio/mp3", "data": base64.b64encode(audio).decode()}}, {"text": T_PROMPT}]}],
            "generationConfig": {"maxOutputTokens": 16000, "temperature": 0, "thinkingConfig": {"thinkingBudget": 0}}}
    need_tok, need_len = dur * TOK_PER_SEC * 0.6, dur / 60 * 130          # 他講話很快,一分鐘至少 130 字才算有聽完
    for model in MODELS:
        for att in range(1, 4):
            try:
                r = requests.post(f"https://generativelanguage.googleapis.com/v1beta/models/{model}:generateContent?key={KEY}", json=body, timeout=900)
            except Exception as e:
                log(f"    聽寫 {model} 第{att}次連線異常:{str(e)[:80]}"); time.sleep(20); continue
            if r.status_code in (429, 500, 502, 503):
                log(f"    聽寫 {model} 第{att}次 {r.status_code}" + (",45 秒後重試" if att < 3 else ",換下一個模型")); time.sleep(45 if att < 3 else 2); continue
            if not r.ok:
                log(f"    ✗ 聽寫 {model} {r.status_code}: {r.text[:160]},換下一個模型"); break
            j = r.json()
            tok = (j.get("usageMetadata") or {}).get("promptTokenCount") or 0
            cand = (j.get("candidates") or [{}])[0]
            txt = "".join(p.get("text", "") for p in ((cand.get("content") or {}).get("parts") or [])).strip()
            if tok < need_tok: log(f"    ✗ 聽寫 {model} 輸入只有 {tok} token(至少要 {need_tok:.0f})→ 沒讀到音檔"); break
            if len(txt) < need_len:
                log(f"    聽寫 {model} 只有 {len(txt)} 字(這段至少要 {need_len:.0f};finishReason={cand.get('finishReason')}),換下一個模型"); break
            return txt, model
    return None, None

def extract(prompt):
    """從逐字稿整理成 JSON(純文字,不帶音檔)。用跟聽寫不同的模型優先,分散免費額度。"""
    body = {"contents": [{"role": "user", "parts": [{"text": prompt}]}],
            "generationConfig": {"maxOutputTokens": 8192, "temperature": 0.2, "responseMimeType": "application/json",
                                 "thinkingConfig": {"thinkingBudget": 0}}}
    for model in MODELS[1:] + MODELS[:1]:
        for att in range(1, 4):
            try:
                r = requests.post(f"https://generativelanguage.googleapis.com/v1beta/models/{model}:generateContent?key={KEY}", json=body, timeout=300)
            except Exception as e:
                log(f"    整理 {model} 第{att}次連線異常:{str(e)[:80]}"); time.sleep(20); continue
            if r.status_code in (429, 500, 502, 503):
                log(f"    整理 {model} 第{att}次 {r.status_code}" + (",45 秒後重試" if att < 3 else ",換下一個模型")); time.sleep(45 if att < 3 else 2); continue
            if not r.ok:
                log(f"    ✗ 整理 {model} {r.status_code}: {r.text[:160]},換下一個模型"); break
            cand = (r.json().get("candidates") or [{}])[0]
            txt = "".join(p.get("text", "") for p in ((cand.get("content") or {}).get("parts") or [])).strip()
            txt = re.sub(r"^```(?:json)?\s*|\s*```$", "", txt)
            try: obj = json.loads(txt)
            except Exception:
                log(f"    整理 {model} 回的不是 JSON({len(txt)} 字),重試"); time.sleep(8); continue
            if isinstance(obj, list): obj = obj[0] if obj and isinstance(obj[0], dict) else {}
            if obj.get("topics"): return obj, model
            log(f"    整理 {model} 沒有主題,換下一個模型"); break
    return None, None

_SQ = lambda x: re.sub(r"[\W_]", "", str(x or ""))
def in_text(quote, text):
    """原話是不是真的在逐字稿裡:去標點後整段找得到,或 8 字一組至少七成找得到"""
    q, t = _SQ(quote), _SQ(text)
    if len(q) < 8: return False
    if q in t: return True
    g = [q[i:i + 8] for i in range(0, len(q) - 7, 4)]
    return bool(g) and sum(1 for x in g if x in t) / len(g) >= 0.7

def ask(audio, dur, prompt):
    """備援(聽寫失敗時):直接聽音檔回 JSON。回 (obj, model) 或 (None, None)。檢查輸入 token 數:沒真的讀到音檔就不算。"""
    body = {"contents": [{"role": "user", "parts": [
                {"inline_data": {"mime_type": "audio/mp3", "data": base64.b64encode(audio).decode()}}, {"text": prompt}]}],
            "generationConfig": {"maxOutputTokens": 8192, "temperature": 0.2, "responseMimeType": "application/json",
                                 "thinkingConfig": {"thinkingBudget": 0}}}
    need = dur * TOK_PER_SEC * 0.6
    for model in MODELS:
        for att in range(1, 4):
            try:
                r = requests.post(f"https://generativelanguage.googleapis.com/v1beta/models/{model}:generateContent?key={KEY}", json=body, timeout=600)
            except Exception as e:
                log(f"    {model} 第{att}次連線異常:{str(e)[:80]}"); time.sleep(20); continue
            if r.status_code in (429, 500, 502, 503):
                log(f"    {model} 第{att}次 {r.status_code}" + (",45 秒後重試" if att < 3 else ",換下一個模型")); time.sleep(45 if att < 3 else 2); continue
            if not r.ok:
                log(f"    ✗ {model} {r.status_code}: {r.text[:160]},換下一個模型"); break
            j = r.json()
            tok = (j.get("usageMetadata") or {}).get("promptTokenCount") or 0
            cand = (j.get("candidates") or [{}])[0]
            txt = "".join(p.get("text", "") for p in ((cand.get("content") or {}).get("parts") or [])).strip()
            txt = re.sub(r"^```(?:json)?\s*|\s*```$", "", txt)
            try: obj = json.loads(txt)
            except Exception:
                log(f"    {model} 回的不是 JSON(finishReason={cand.get('finishReason')},{len(txt)} 字),重試"); time.sleep(8); continue
            if isinstance(obj, list): obj = obj[0] if obj and isinstance(obj[0], dict) else {}
            if tok < need:
                log(f"    ✗ {model} 輸入只有 {tok} token(這段音檔至少要 {need:.0f})→ 沒讀到音檔,不採用"); break
            if not obj.get("heard") or not obj.get("topics"):
                log(f"    {model} 說沒聽到內容,換下一個模型"); break
            return obj, model
    return None, None

# ── 代號校對(站內股票名單) ──────────────────────────────────────────
def stock_book():
    by_name, by_code = {}, {}
    try:
        for s in json.load(open("data.json", encoding="utf-8")).get("stocks") or []:
            if s.get("market") != "TW" or not s.get("id"): continue
            by_code[str(s["id"])] = s.get("name") or ""
            for nm in {s.get("name"), s.get("full")}:
                if nm: by_name[nm] = str(s["id"])
    except Exception as e: log(f"  [warn] 讀不到站內股票名單:{e}")
    return by_name, by_code

def fix_code(name, code, by_name, by_code):
    """回 (code, 市場)。台股:名稱對得到就用名單的代號;模型給的代號跟名稱對不上就丟掉代號。"""
    name = (name or "").strip(); code = (code or "").strip().upper()
    base = re.sub(r"[\s\-‐–]*(KY|DR|\*)$", "", name)
    for nm in (name, base, name + "-KY"):
        if nm in by_name: return by_name[nm], "TW"
    if re.fullmatch(r"\d{4,6}[A-Z]?", code):
        real = by_code.get(code, "")
        if real and (real in name or base in real or name in real): return code, "TW"
        return "", "TW"                                   # 代號與名稱對不上:不寫代號(不猜)
    if re.fullmatch(r"[A-Z]{1,5}(\.[A-Z])?", code): return code, "US"
    return "", ""

# ── 一集:分段聽 → 程式拼整理 ────────────────────────────────────────
def digest(ep, by_name, by_code):
    segs = split_audio(ep["mp3"])
    if not segs: log("  ✗ 切不出音檔段落"); return None
    n, t0, parts, models = len(segs), 0.0, [], set()
    prev_titles, direct = [], [0]
    for k, (audio, dur) in enumerate(segs, 1):
        a, b = int(t0 // 60), int((t0 + dur) // 60)
        prev = ("前面幾段已經談過的主題(只供你判斷前後文,不要重複寫):" + "、".join(prev_titles[-8:]) + "\n") if prev_titles else ""
        meta = dict(title=ep["t"], k=k, n=n, a=a, b=b, prev=prev)
        text, tm = transcribe(audio, dur)
        obj = model = None
        if text:
            time.sleep(4)
            obj, model = extract(HEAD_TEXT.format(text=text, **meta) + PROMPT)
        if not obj:                                        # 聽寫或整理不成 → 備援:直接聽音檔回 JSON
            log(f"  第 {k}/{n} 段改用備援(直接聽音檔)"); text = None
            obj, model = ask(audio, dur, HEAD_AUDIO.format(**meta) + PROMPT)
        if not obj:
            log(f"  ✗ 第 {k}/{n} 段聽不成,這一集先不存(不留半套)"); return None
        models.add(model); tm and models.add(tm)
        tp = [x for x in (obj.get("topics") or []) if isinstance(x, dict) and (x.get("detail") or "").strip()]
        st = [x for x in (obj.get("stocks") or []) if isinstance(x, dict)]
        if text:                                           # 原話要真的在逐字稿裡,找不到的不收(防編造)
            bad = [str(x.get("name")) for x in st if not in_text(x.get("quote"), text)]
            st = [x for x in st if in_text(x.get("quote"), text)]
            if bad: log(f"    原話對不到逐字稿,不收:{'、'.join(bad)[:120]}")
        else: direct[0] += 1
        log(f"  第 {k}/{n} 段({a}~{b} 分,{'逐字稿 ' + str(len(text)) + ' 字' if text else '直接聽'}):主題 {len(tp)}(業配 {sum(1 for x in tp if x.get('ad'))})、標的 {len(st)};開頭「{(text or str(obj.get('first') or ''))[:24]}」")
        prev_titles += [str(x.get("title") or "")[:12] for x in tp if not x.get("ad")]
        parts.append({"a": a, "b": b, "topics": tp, "market": str(obj.get("market") or "").strip(), "stocks": st,
                      "follow": [str(x).strip() for x in (obj.get("follow") or []) if str(x).strip()]})
        t0 += dur
        time.sleep(7)                                      # 免費額度每分鐘次數有限
    # 個股:沒有原話的不收;業配品牌靠提示詞擋,另外再擋「整段都是業配」的那一段
    picks, seen = [], {}
    for p in parts:
        only_ads = p["topics"] and all(x.get("ad") for x in p["topics"])
        for x in p["stocks"]:
            name, quote = str(x.get("name") or "").strip(), str(x.get("quote") or "").strip()
            stance = str(x.get("stance") or "").strip()
            if not name or len(quote) < 8 or stance not in STANCES or only_ads: continue
            ty = "族群" if str(x.get("type") or "") == "族群" else "個股"
            code, mkt = fix_code(name, x.get("code"), by_name, by_code) if ty == "個股" else ("", "")
            key = code or name
            if key in seen:
                o = seen[key]; o["n"] += 1
                if o["st"] in ("只是舉例", "中性") and stance in ("偏多", "偏空"):     # 後面才表態:以有表態的為準
                    o.update(st=stance, q=quote[:80], w=str(x.get("why") or "").strip()[:120], min=p["a"])
                elif {o["st"], stance} == {"偏多", "偏空"}: o["mix"] = 1                # 同一集前後講法相反:標出來
                if o["h"] == "沒說" and str(x.get("holds") or "") in ("有持有", "有買進", "有賣出或減碼"): o["h"] = x["holds"]
                continue
            h = str(x.get("holds") or "沒說"); h = h if h in ("有持有", "有買進", "有賣出或減碼") else "沒說"
            if not code: mkt = ""                          # 沒有代號就不標市場(日股、未上市等)
            o = {"n": 1, "name": name, "c": code, "mkt": mkt, "ty": ty, "st": stance, "h": h, "q": quote[:80],
                 "w": str(x.get("why") or "").strip()[:120], "min": p["a"]}
            seen[key] = o; picks.append(o)
    # 整理文字:照時間順序拼,業配丟掉(格式沿用舊版,前端「本集提到的個股與產業」卡靠這個格式解析)
    L = ["## 依節目順序"]
    for p in parts:
        for x in p["topics"]:
            if x.get("ad"): continue
            L.append(f"**{str(x.get('title') or '').strip()}**(約第 {p['a']} 分):{str(x.get('detail') or '').strip()}")
    mk = [p["market"] for p in parts if len(p["market"]) >= 10]
    if mk: L += ["", "## 市場/總經觀點"] + mk
    shown = [o for o in picks if o["st"] != "只是舉例"]
    if shown:
        L += ["", "## 提及的個股與族群"]
        for o in shown:
            nm = f"{o['name']}({o['c']})" if o["c"] else o["name"]
            extra = ("。他說自己" + o["h"]) if o["h"] != "沒說" else ""
            L.append(f"* **{nm}**:{o['st']}{'(同一集前後說法不同)' if o.get('mix') else ''}。{o['w']}{extra}(原話:「{o['q']}」,約第 {o['min']} 分)")
    fo = [f for p in parts for f in p["follow"]][:8]
    if fo: L += ["", "## 值得追蹤的後續"] + [f"* {f}" for f in fo]
    mins = int(sum(x[1] for x in segs) // 60)
    how = "逐段聽寫成逐字稿再整理,個股原話逐一對過逐字稿" if not direct[0] else f"其中 {direct[0]} 段聽寫失敗改直接聽、原話未能核對"
    L += ["", f"AI 分段聆聽全集整理({n} 段共 {mins} 分鐘;{how}。語音辨識仍可能把名稱聽錯),觀點屬節目主持人,非投資建議。"]
    s = "\n".join(L)
    if len(s) < 500: log(f"  ✗ 整理只有 {len(s)} 字,不存"); return None
    return {"t": ep["t"], "ep": ep["ep"], "dt": ep["dt"], "yt": ep["link"], "s": s, "v4": 1, "min": mins,
            "m": "+".join(sorted(models)), "v": 5, "chk": 0 if direct[0] else 1, "picks": [{k: v for k, v in o.items() if k != "mix" or v} for o in picks]}

def save(old, recs):
    done = {r["t"] for r in recs}
    eps = [x for x in (old.get("eps") or []) if x.get("t") and x.get("s") and x.get("t") not in done]
    if old.get("t") and old.get("s") and old["t"] not in done and not any(x.get("t") == old["t"] for x in eps):
        eps.append({k: old.get(k) for k in ("t", "ep", "dt", "yt", "s")})   # 舊格式(沒有 eps)的上一集先收進來
    eps = sorted(recs + eps, key=lambda x: x.get("dt") or "", reverse=True)
    top = eps[0]
    with open(OUT, "w", encoding="utf-8") as f:
        json.dump({"v": 3, "t": top["t"], "ep": top.get("ep"), "dt": top.get("dt"), "yt": top.get("yt"), "s": top["s"], "eps": eps[:20]}, f, ensure_ascii=False)
    for rec in recs:                                       # 按月永久歸檔(同一集以新版取代舊版)
        try:
            os.makedirs("gooaye_hist", exist_ok=True)
            hp = os.path.join("gooaye_hist", f"{(rec['dt'] or '')[:7] or 'unknown'}.json")
            H = json.load(open(hp, encoding="utf-8")) if os.path.exists(hp) else []
            H = [x for x in H if x.get("t") != rec["t"]] + [rec]
            H.sort(key=lambda x: x.get("dt") or "", reverse=True)
            json.dump(H, open(hp, "w", encoding="utf-8"), ensure_ascii=False)
        except Exception as e: log(f"  [warn] 月歸檔失敗:{e}")
    # 小檔:他提到的個股(只收分段聆聽版;手機小工具與網站共用)
    P = [{"ep": x.get("ep"), "dt": (x.get("dt") or "")[:10], "t": x["t"], "min": x.get("min"),
          "picks": [p for p in (x.get("picks") or []) if p.get("st") != "只是舉例"]} for x in eps[:20] if x.get("v4") and (x.get("v") or 0) >= 5]
    with open(PICKS, "w", encoding="utf-8") as f:
        json.dump({"v": 1, "u": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()), "note": "AI 分段聆聽整理,非投資建議", "eps": P}, f, ensure_ascii=False)

def main():
    if not KEY: log("✗ 未設定 GEMINI_KEY Secret"); sys.exit(1)
    feed = episodes()
    if not feed: log("⚠ RSS 查無集數"); sys.exit(1)
    log(f"RSS 最新集:{feed[0]['t']}")
    old = {}
    try: old = json.load(open(OUT, encoding="utf-8"))
    except Exception: pass
    v4 = {x.get("t") for x in (old.get("eps") or []) if x.get("v4") and (x.get("v") or 0) >= 5}
    back = int(os.environ.get("BACKFILL") or 0)
    todo = [e for e in feed[:20 if back else 1] if e["t"] not in v4][:max(1, min(back, 5))]   # 由新到舊,一班最多 5 集(90 分鐘上限)
    if not todo: log("最新集已是分段聆聽版,結束(零成本)。"); return
    by_name, by_code = stock_book()
    recs, fail = [], 0
    for e in todo:
        log(f"▶ {e['t']}({e['dt'][:10]})")
        try: rec = digest(e, by_name, by_code)
        except Exception as ex: log(f"  ✗ 例外:{str(ex)[:200]}"); rec = None
        if rec:
            recs.append(rec); save(old, recs)              # 每完成一集就存,中途被限流也不會白做
            log(f"  ✓ {len(rec['s'])} 字、標的 {len(rec['picks'])} 個:" + "、".join(f"{p['name']}{p['c'] and '('+p['c']+')'}{p['st']}" for p in rec["picks"][:12]))
        else: fail += 1
    log(f"完成 {len(recs)} 集,失敗 {fail} 集。")
    if not recs: sys.exit(1)

if __name__ == "__main__":
    main()
